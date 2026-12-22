#!/usr/bin/env python3
"""irlp-ircbot: read-only IRC status reporter for an IRLP node.

Observes IRLP state files, the process list, IRLP's public status feed and one
DNS name, and reports to an IRC channel. It never writes to or executes
anything belonging to IRLP. Python standard library only.
"""
import argparse
import bz2
import configparser
import os
import re
import select
import signal
import socket
import ssl
import sys
import threading
import time
import urllib.request
from collections import deque

VERSION = "1.0.0"

DEFAULT_CONFIG = """
[irc]
server = irc.scuttled.net
port = 6697
tls = yes
nick = IRLP-stn4594
channel = #hamradio
realname = IRLP node status bot
colors = yes

[irlp]
node = 4594
dir = /home/irlp
poll_interval = 5
# every pattern must appear in some running process for IRLP to count as "up"
process_patterns = irlpd
# polls a changed enable/process state must persist before it is announced
debounce_polls = 3

[feed]
url = https://status.irlp.net/nohtmlstatus.txt
refresh = 900
refresh_when_down = 120

[ddns]
hostname = stn4594.dyn.2600.chat
check_interval = 300
failures_before_alarm = 3

[report]
interval = 1800
status_cooldown = 60
lag_interval = 300

[flood]
burst_count = 6
burst_window = 60
quiet_start = 60
quiet_max = 300
reset_after = 3600

[messages]
# Tokens: {B} bold {G} green {R} red {Y} orange {C} cyan {M} grey {X} reset
online = {G}◉{X} {B}{me}{X} {G}ONLINE{X} │ IRLP {irlp} │ {enabled} │ {link} │ {ddns}
connect = {G}▲{X} {B}{node}{X} {G}connected{X}{dir} ⇢ {C}{target}{X}
disconnect = {R}▼{X} {B}{node}{X} {R}disconnected{X} from {C}{target}{X} after {dur}
disabled = {Y}■{X} {B}{node}{X} node {Y}disabled{X}
enabled = {G}□{X} {B}{node}{X} node {G}enabled{X}
irlp_down = {R}✖{X} {B}{node}{X} {R}IRLP DOWN{X}: {reason}
irlp_up = {G}✔{X} {B}{node}{X} {G}IRLP up{X}
ddns_ok = {G}✔{X} DDNS updated OK - {C}{host}{X}
ddns_fail = {R}✖{X} DDNS FAILING - {C}{host}{X} does not resolve
report_ref = {Y}◷{X} {B}{node}{X} on {C}{target}{X} {dur} │ {count} stations: {calls} │ IRC lag {lag}
report_node = {Y}◷{X} {B}{node}{X} with {C}{target}{X} {dur} │ IRC lag {lag}
status = {C}ℹ{X} {B}{me}{X} │ IRLP {irlp} │ {enabled} │ {link} │ {ddns} │ IRC lag {lag} │ {M}https://irlp.net{X}
flood = {M}…{X} {B}{node}{X} {n} updates held back │ now: IRLP {irlp} │ {enabled} │ {link}
quit = {node} bot shutting down
"""

IRC_CODES = {"B": "\x02", "G": "\x0303", "R": "\x0304", "Y": "\x0307",
             "C": "\x0310", "M": "\x0314", "X": "\x0f"}
ANSI = [("\x0303", "\033[32m"), ("\x0304", "\033[31m"), ("\x0307", "\033[33m"),
        ("\x0310", "\033[36m"), ("\x0314", "\033[90m"), ("\x02", "\033[1m"),
        ("\x0f", "\033[0m")]
MAX_LINE = 400          # bytes of message text per IRC line
REASON_LOCAL = "local processes not running"
REASON_FEED = "IRLP status server lists node as {}"


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, file=sys.stderr, flush=True)


def clean(s, n=60):
    """Strip control characters from untrusted text and cap its length."""
    s = "".join(ch for ch in str(s) if ch >= " " and ch != "\x7f").strip()
    return s[:n]


def fmt_dur(sec):
    sec = int(max(0, sec))
    h, m = divmod(sec // 60, 60)
    if h:
        return "%dh %02dm" % (h, m)
    if m:
        return "%dm" % m
    return "%ds" % sec


def redact(line):
    line = re.sub(r"\b\d{1,3}(\.\d{1,3}){3}\b", "<ip>", line)
    return re.sub(r"(DTMF = |command length: )\S+", r"\1<redacted>", line)


class SafeDict(dict):
    def __missing__(self, key):
        return ""


def parse_feed(raw):
    if raw[:3] == b"BZh":
        raw = bz2.decompress(raw)
    nodes = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        f = line.split("\t")
        if len(f) < 6 or not f[0].isdigit():
            continue
        nodes[f[0]] = {"call": clean(f[1], 12), "city": clean(f[2], 40),
                       "st": clean(f[3], 8), "country": clean(f[4], 20),
                       "status": clean(f[5], 12)}
    if len(nodes) < 50:
        raise ValueError("status feed looks truncated (%d rows)" % len(nodes))
    return nodes


class Worker(threading.Thread):
    """Background network lookups so they never stall the IRC connection."""

    def __init__(self, cfg):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.lock = threading.Lock()
        self.feed = None
        self.feed_time = 0.0
        self.ddns = None            # True / False / None (unknown)
        self.ddns_checked = False
        self._ddns_fail = 0
        self.kick = threading.Event()
        self.fast = False           # refresh the feed more often while down
        self._next_feed = 0.0
        self._next_dns = 0.0

    def run(self):
        while True:
            now = time.time()
            if now >= self._next_feed or self.kick.is_set():
                self.kick.clear()
                self._fetch_feed()
                key = "refresh_when_down" if self.fast else "refresh"
                self._next_feed = time.time() + self.cfg.getfloat("feed", key)
            if now >= self._next_dns:
                self._check_dns()
                self._next_dns = time.time() + self.cfg.getfloat("ddns", "check_interval")
            self.kick.wait(5)

    def _fetch_feed(self):
        try:
            req = urllib.request.Request(self.cfg.get("feed", "url"),
                                         headers={"User-Agent": "irlp-ircbot/" + VERSION})
            with urllib.request.urlopen(req, timeout=40) as r:
                raw = r.read(8 * 1024 * 1024)
            nodes = parse_feed(raw)
            with self.lock:
                self.feed, self.feed_time = nodes, time.time()
        except Exception as e:
            log("feed fetch failed:", type(e).__name__, e)

    def _check_dns(self):
        host = self.cfg.get("ddns", "hostname").strip()
        if not host:
            return
        try:
            socket.getaddrinfo(host, None)
            ok = True
        except OSError:
            ok = False
        with self.lock:
            self.ddns_checked = True
            if ok:
                self._ddns_fail, self.ddns = 0, True
            else:
                self._ddns_fail += 1
                if self._ddns_fail >= self.cfg.getint("ddns", "failures_before_alarm"):
                    self.ddns = False


class LogTail:
    """Follow IRLP's messages log across its monthly rotation (read-only)."""

    def __init__(self, path):
        self.path, self.f, self.ino = path, None, None
        self._open(seek_end=True)

    def _open(self, seek_end):
        try:
            self.f = open(self.path, "r", errors="replace")
            self.ino = os.fstat(self.f.fileno()).st_ino
            if seek_end:
                self.f.seek(0, os.SEEK_END)
        except OSError:
            self.f = None

    def poll(self):
        try:
            st = os.stat(self.path)
        except OSError:
            return []
        if self.f is None or st.st_ino != self.ino or st.st_size < self.f.tell():
            if self.f:
                self.f.close()
            self._open(seek_end=False)
        if self.f is None:
            return []
        return [l.rstrip("\n") for l in self.f.readlines()]


class FloodGate:
    def __init__(self, cfg):
        g = lambda k: cfg.getfloat("flood", k)
        self.count, self.window = int(g("burst_count")), g("burst_window")
        self.q_start, self.q_max, self.reset = g("quiet_start"), g("quiet_max"), g("reset_after")
        self.times = deque()
        self.quiet_until = None
        self.held = 0
        self.level = 0
        self.last_burst = 0.0

    def allow(self, now):
        if self.quiet_until is not None:
            self.held += 1
            return False
        while self.times and now - self.times[0] > self.window:
            self.times.popleft()
        if len(self.times) >= self.count:
            period = min(self.q_start * (2 ** self.level), self.q_max)
            self.quiet_until, self.held = now + period, 1
            self.level += 1
            self.last_burst = now
            return False
        self.times.append(now)
        return True

    def tick(self, now):
        """Returns the number of held events when a quiet period ends."""
        if self.quiet_until is not None and now >= self.quiet_until:
            n, self.held, self.quiet_until = self.held, 0, None
            self.times.clear()
            return n
        if self.level and self.quiet_until is None and now - self.last_burst > self.reset:
            self.level = 0
        return 0


class IRC:
    def __init__(self, cfg, on_join, on_status):
        c = lambda k: cfg.get("irc", k).strip()
        self.server, self.port = c("server"), cfg.getint("irc", "port")
        self.tls = cfg.getboolean("irc", "tls")
        self.nick, self.channel, self.realname = c("nick"), c("channel"), c("realname")
        self.lag_interval = cfg.getfloat("report", "lag_interval")
        self.on_join, self.on_status = on_join, on_status
        self.sock = None
        self.buf = b""
        self.joined = False
        self.cur_nick = self.nick
        self.backoff = 10
        self.next_attempt = 0.0
        self.outq = deque()
        self.last_send = 0.0
        self.lag = None
        self.ping_sent = None
        self.ping_token = ""
        self.next_ping = 0.0
        self.next_nick_retry = 0.0
        self.next_join = None
        self.quit_msg = None

    # -- connection -------------------------------------------------------
    def _connect(self):
        log("irc: connecting to %s:%d" % (self.server, self.port))
        raw = socket.create_connection((self.server, self.port), timeout=20)
        if self.tls:
            raw = ssl.create_default_context().wrap_socket(raw, server_hostname=self.server)
        raw.settimeout(20)
        self.sock, self.buf, self.joined = raw, b"", False
        self.cur_nick, self.ping_sent, self.lag = self.nick, None, None
        self.outq.clear()
        self._raw("NICK " + self.cur_nick)
        self._raw("USER irlp 0 * :" + self.realname)

    def _drop(self, why):
        log("irc: disconnected (%s); retry in %ds" % (why, self.backoff))
        try:
            if self.sock:
                self.sock.close()
        except OSError:
            pass
        self.sock, self.joined = None, False
        self.next_attempt = time.time() + self.backoff
        self.backoff = min(self.backoff * 2, 300)

    def _raw(self, line):
        line = line.replace("\r", " ").replace("\n", " ")
        self.sock.sendall(line.encode("utf-8", "replace")[:500] + b"\r\n")

    def say(self, text):
        if self.joined:
            self.outq.append(text)

    def close(self, msg):
        if self.sock:
            try:
                self._raw("QUIT :" + msg)
                time.sleep(0.5)
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    # -- main loop hooks --------------------------------------------------
    def fileno_list(self):
        return [self.sock] if self.sock else []

    def tick(self, now):
        if self.sock is None:
            if now >= self.next_attempt:
                try:
                    self._connect()
                except (OSError, ssl.SSLError) as e:
                    self._drop("%s: %s" % (type(e).__name__, e))
            return
        try:
            if self.outq and now - self.last_send >= 1.5:
                self._raw("PRIVMSG %s :%s" % (self.channel, self.outq.popleft()))
                self.last_send = now
            if self.joined and self.ping_sent is None and now >= self.next_ping:
                self.ping_token = "lag%d" % int(now * 1000)
                self._raw("PING :" + self.ping_token)
                self.ping_sent = now
            if self.ping_sent is not None and now - self.ping_sent > 120:
                return self._drop("ping timeout")
            if self.joined and self.cur_nick != self.nick and now >= self.next_nick_retry:
                self._raw("NICK " + self.nick)
                self.next_nick_retry = now + 300
            if self.next_join is not None and now >= self.next_join:
                self.next_join = None
                self._raw("JOIN " + self.channel)
        except (OSError, ssl.SSLError) as e:
            self._drop("%s: %s" % (type(e).__name__, e))

    def read(self):
        try:
            data = self.sock.recv(4096)
            while self.tls and self.sock.pending():
                data += self.sock.recv(4096)
        except (ssl.SSLWantReadError, socket.timeout):
            return
        except (OSError, ssl.SSLError) as e:
            return self._drop("%s: %s" % (type(e).__name__, e))
        if not data:
            return self._drop("closed by server")
        self.buf += data
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            try:
                self._handle(line.rstrip(b"\r").decode("utf-8", "replace"))
            except (OSError, ssl.SSLError) as e:
                return self._drop("%s: %s" % (type(e).__name__, e))
            if self.sock is None:
                return

    def _handle(self, line):
        prefix = ""
        if line.startswith(":"):
            prefix, _, line = line[1:].partition(" ")
        if " :" in line:
            head, _, trail = line.partition(" :")
            params = head.split() + [trail]
        else:
            params = line.split()
        if not params:
            return
        cmd, params = params[0].upper(), params[1:]
        who = prefix.split("!")[0]
        now = time.time()
        if cmd == "PING":
            self._raw("PONG :" + (params[-1] if params else ""))
        elif cmd == "001":
            self.backoff = 10
            if params:
                self.cur_nick = params[0]
            self._raw("JOIN " + self.channel)
        elif cmd == "433":
            if not self.joined:
                self.cur_nick = (self.cur_nick + "_")[:30]
                self._raw("NICK " + self.cur_nick)
                self.next_nick_retry = now + 300
        elif cmd == "NICK" and who.lower() == self.cur_nick.lower() and params:
            self.cur_nick = params[0]
        elif cmd == "JOIN" and who.lower() == self.cur_nick.lower():
            if params and params[0].lower() == self.channel.lower() and not self.joined:
                self.joined = True
                self.next_ping = now + 5
                log("irc: joined %s as %s" % (self.channel, self.cur_nick))
                self.on_join()
        elif cmd == "KICK" and len(params) >= 2 and params[1].lower() == self.cur_nick.lower():
            self.joined = False
            self.next_join = now + 30
        elif cmd in ("471", "473", "474", "475"):
            log("irc: cannot join %s (%s); retrying in 60s" % (self.channel, cmd))
            self.next_join = now + 60
        elif cmd == "PONG" and params and params[-1] == self.ping_token:
            if self.ping_sent is not None:
                self.lag = now - self.ping_sent
            self.ping_sent = None
            self.next_ping = now + self.lag_interval
        elif cmd == "PRIVMSG" and len(params) >= 2:
            if params[0].lower() == self.channel.lower() and params[1].strip().lower() == "!status":
                self.on_status()
        elif cmd == "ERROR":
            self._drop("server ERROR: " + clean(" ".join(params), 120))


class DryIRC:
    """Stand-in used by --dry-run: prints channel lines to the terminal."""
    lag = None
    joined = True

    def __init__(self, on_join):
        self._first, self.on_join = True, on_join

    def say(self, text):
        for code, ansi in ANSI:
            text = text.replace(code, ansi)
        print(text + "\033[0m", flush=True)

    def tick(self, now):
        if self._first:
            self._first = False
            self.on_join()

    def fileno_list(self):
        return []

    def read(self):
        pass

    def close(self, msg):
        print("(quit) " + msg, flush=True)


class Bot:
    def __init__(self, cfg, dry_run=False, verbose=False):
        self.cfg, self.verbose = cfg, verbose
        self.node = "stn" + cfg.get("irlp", "node").strip()
        self.node_num = cfg.get("irlp", "node").strip()
        self.dir = cfg.get("irlp", "dir").rstrip("/")
        self.poll_interval = cfg.getfloat("irlp", "poll_interval")
        self.debounce = max(1, cfg.getint("irlp", "debounce_polls"))
        self.patterns = [p.strip() for p in cfg.get("irlp", "process_patterns").split(",") if p.strip()]
        self.colors = cfg.getboolean("irc", "colors")
        self.report_interval = cfg.getfloat("report", "interval")
        self.status_cooldown = cfg.getfloat("report", "status_cooldown")
        self.worker = Worker(cfg)
        self.gate = FloodGate(cfg)
        self.tail = LogTail(self.dir + "/log/messages")
        self.irc = DryIRC(self.on_join) if dry_run else IRC(cfg, self.on_join, self.on_status)
        self.stop = False
        # observed state
        self.initialized = False
        self.active = None
        self.outbound = False
        self.since = 0.0
        self.enabled = None
        self.local_up = None
        self._pending = {}
        self.down_reasons = []
        self.ddns_announced = None
        self.next_report = None
        self.last_status = 0.0

    # -- formatting -------------------------------------------------------
    def fmt(self, key, **kw):
        d = SafeDict(kw)
        d.setdefault("node", self.node)
        for k, v in IRC_CODES.items():
            d[k] = v if self.colors else ""
        try:
            return self.cfg.get("messages", key).format_map(d)
        except (ValueError, IndexError, KeyError) as e:
            log("bad template [messages] %s: %s" % (key, e))
            return "%s %s" % (self.node, key)

    def feed(self):
        with self.worker.lock:
            return self.worker.feed or {}

    def me(self):
        row = self.feed().get(self.node_num)
        if not row:
            return self.node
        loc = ", ".join(x for x in (row["city"], row["st"]) if x)
        return " ".join(x for x in (self.node, row["call"], loc) if x)

    def describe(self, active):
        m = re.match(r"^(ref|stn)(\d{3,5})$", active)
        if not m:
            return active
        kind, num = m.groups()
        feed = self.feed()
        row = feed.get(num)
        if kind == "ref":
            row = row or feed.get(num[:-1] + "0")
            parts = [row["city"], row["st"], row["country"]] if row else []
        else:
            parts = [row["call"], row["city"], row["st"], row["country"]] if row else []
        parts = [p for p in parts if p]
        if not parts:
            return active
        return active + " " + ", ".join(parts)

    def lag_text(self):
        return "n/a" if self.irc.lag is None else "%d ms" % int(self.irc.lag * 1000)

    def summary(self):
        now = time.time()
        if self.down_reasons:
            irlp = "DOWN (%s)" % "; ".join(self.down_reasons)
        elif self.local_up is None:
            irlp = "state unknown"
        else:
            irlp = "up"
        enabled = {True: "enabled", False: "disabled", None: "enable state unknown"}[self.enabled]
        link = "idle"
        if self.active:
            link = "⇄ %s (%s)" % (self.describe(self.active), fmt_dur(now - self.since))
        host = self.cfg.get("ddns", "hostname").strip()
        with self.worker.lock:
            d = self.worker.ddns
        ddns = "" if not host else {True: "DDNS OK - ", False: "DDNS FAILING - ", None: "DDNS unknown - "}[d] + host
        return dict(me=self.me(), irlp=irlp, enabled=enabled, link=link, ddns=ddns, lag=self.lag_text())

    # -- output -----------------------------------------------------------
    def announce(self, text, gated=True):
        if not self.irc.joined:
            log("not in channel, dropped:", clean(text, 200))
            return
        if gated and not self.gate.allow(time.time()):
            return
        self.irc.say(text)

    def on_join(self):
        if not self.initialized:
            self.observe()
        with self.worker.lock:
            self.ddns_announced = self.worker.ddns
        self.announce(self.fmt("online", **self.summary()))

    def on_status(self):
        now = time.time()
        if now - self.last_status < self.status_cooldown:
            return
        self.last_status = now
        self.announce(self.fmt("status", **self.summary()), gated=False)

    def report(self):
        now = time.time()
        target, dur = self.describe(self.active), fmt_dur(now - self.since)
        m = re.match(r"^ref(\d+)$", self.active)
        feed = self.feed()
        if m and feed:
            members = [r for n, r in sorted(feed.items()) if r["status"] == m.group(1)]
            calls = [r["call"] for n, r in sorted(feed.items())
                     if r["status"] == m.group(1) and n != self.node_num and r["call"]]
            shown = list(calls)
            while True:
                more = len(calls) - len(shown)
                text = " ".join(shown) + (" (+%d more)" % more if more else "")
                line = self.fmt("report_ref", target=target, dur=dur, count=len(members),
                                calls=text, lag=self.lag_text())
                if len(line.encode("utf-8")) <= MAX_LINE or not shown:
                    break
                shown.pop()
        else:
            line = self.fmt("report_node", target=target, dur=dur, lag=self.lag_text())
        self.announce(line, gated=False)

    # -- observation (read-only) -----------------------------------------
    def read_active(self):
        """Returns (known, value). value is None when idle."""
        path = self.dir + "/local/active"
        try:
            with open(path, "r", errors="replace") as f:
                raw = f.read(64).strip()
            mtime = os.stat(path).st_mtime
        except FileNotFoundError:
            return True, None, 0.0
        except OSError:
            return False, None, 0.0
        if not re.match(r"^[A-Za-z0-9_-]{1,24}$", raw):
            return False, None, 0.0        # being written, or unexpected content
        return True, raw, mtime

    def procs_up(self):
        if not self.patterns:
            return None
        seen = set()
        try:
            pids = [p for p in os.listdir("/proc") if p.isdigit()]
        except OSError:
            return None
        readable = 0
        for pid in pids:
            try:
                with open("/proc/%s/cmdline" % pid, "rb") as f:
                    cmd = f.read(2048).replace(b"\0", b" ").decode("utf-8", "replace")
            except OSError:
                continue
            readable += 1
            for pat in self.patterns:
                if pat in cmd:
                    seen.add(pat)
        if readable < 3:
            return None                    # /proc hidden from this user
        return len(seen) == len(self.patterns)

    def _debounced(self, name, raw, current):
        if raw is None or raw == current:
            self._pending[name] = 0
            return current
        self._pending[name] = self._pending.get(name, 0) + 1
        if current is None or self._pending[name] >= self.debounce:
            self._pending[name] = 0
            return raw
        return current

    def observe(self):
        now = time.time()
        first = not self.initialized
        # connection
        known, act, mtime = self.read_active()
        if known and act != self.active:
            old, old_since = self.active, self.since
            self.active = act
            if act:
                self.since = mtime or now
                self.outbound = os.path.exists(self.dir + "/local/calledip")
                self.next_report = now + self.report_interval
                self.worker.kick.set()
            else:
                self.next_report = None
            if not first:
                if old:
                    self.announce(self.fmt("disconnect", target=self.describe(old),
                                           dur=fmt_dur(now - old_since)))
                if act:
                    if not self.outbound:
                        try:
                            log("direction unknown for %s; local/ holds: %s"
                                % (act, " ".join(sorted(os.listdir(self.dir + "/local")))))
                        except OSError:
                            pass
                    self.announce(self.fmt("connect", target=self.describe(act),
                                           dir=" (out)" if self.outbound else ""))
        # enabled
        try:
            raw_en = os.path.exists(self.dir + "/local/enable") if os.path.isdir(self.dir + "/local") else None
        except OSError:
            raw_en = None
        new_en = self._debounced("enable", raw_en, self.enabled)
        if new_en != self.enabled:
            was, self.enabled = self.enabled, new_en
            if not first and was is not None:
                self.announce(self.fmt("enabled" if new_en else "disabled"))
        # IRLP up/down: local processes, and IRLP's own view from the feed
        self.local_up = self._debounced("procs", self.procs_up(), self.local_up)
        reasons = []
        if self.local_up is False:
            reasons.append(REASON_LOCAL)
        row = self.feed().get(self.node_num)
        if row and row["status"].upper() in ("DOWN", "OFFLINE"):
            reasons.append(REASON_FEED.format(row["status"].upper()))
        if bool(reasons) != bool(self.down_reasons) and not first:
            if reasons:
                self.down_reasons = reasons
                self.announce(self.fmt("irlp_down", reason="; ".join(reasons)))
            else:
                self.down_reasons = reasons
                self.announce(self.fmt("irlp_up"))
        self.down_reasons = reasons
        self.worker.fast = bool(reasons)
        # DDNS
        with self.worker.lock:
            d = self.worker.ddns
        if d is not None and d != self.ddns_announced and not first and self.irc.joined:
            host = self.cfg.get("ddns", "hostname").strip()
            if self.ddns_announced is not None or d is False:
                self.announce(self.fmt("ddns_ok" if d else "ddns_fail", host=host))
            self.ddns_announced = d
        # IRLP log: kept for the journal only (later: admin channel)
        for line in self.tail.poll():
            if self.verbose:
                log("irlp-log:", redact(clean(line, 200)))
        self.initialized = True

    # -- main loop --------------------------------------------------------
    def run(self):
        signal.signal(signal.SIGTERM, lambda *a: setattr(self, "stop", True))
        signal.signal(signal.SIGINT, lambda *a: setattr(self, "stop", True))
        self.worker.start()
        self.wait_first_lookups(20)
        next_poll = 0.0
        while not self.stop:
            now = time.time()
            self.irc.tick(now)
            socks = self.irc.fileno_list()
            try:
                r, _, _ = select.select(socks, [], [], 1.0)
            except (OSError, ValueError):
                r = []
            if r:
                self.irc.read()
            now = time.time()
            if now >= next_poll:
                next_poll = now + self.poll_interval
                self.observe()
                if self.active and self.next_report and now >= self.next_report:
                    self.next_report = now + self.report_interval
                    self.report()
            held = self.gate.tick(now)
            if held:
                self.announce(self.fmt("flood", n=held, **self.summary()), gated=False)
        self.irc.close(self.fmt("quit"))

    def wait_first_lookups(self, seconds):
        end = time.time() + seconds
        while time.time() < end and not self.stop:
            with self.worker.lock:
                if self.worker.feed is not None and self.worker.ddns_checked:
                    return
            time.sleep(0.5)

    def once(self):
        self.worker.start()
        self.wait_first_lookups(60)
        self.observe()
        self.irc.say(self.fmt("online", **self.summary()))
        self.irc.say(self.fmt("status", **self.summary()))
        if self.active:
            self.report()


def load_config(path):
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read_string(DEFAULT_CONFIG)
    if path:
        if not cfg.read(path, encoding="utf-8"):
            sys.exit("cannot read config file: " + path)
    return cfg


def main():
    ap = argparse.ArgumentParser(description="Read-only IRC status reporter for an IRLP node")
    ap.add_argument("--config", help="path to config.ini")
    ap.add_argument("--dry-run", action="store_true", help="print channel lines to the terminal; no IRC connection")
    ap.add_argument("--once", action="store_true", help="with --dry-run: print the current status lines and exit")
    ap.add_argument("--verbose", action="store_true", help="also log IRLP log lines (IPs and DTMF redacted) to stderr")
    ap.add_argument("--version", action="version", version=VERSION)
    a = ap.parse_args()
    bot = Bot(load_config(a.config), dry_run=a.dry_run or a.once, verbose=a.verbose)
    if a.once:
        bot.once()
    else:
        bot.run()


if __name__ == "__main__":
    main()
