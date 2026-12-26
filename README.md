# irlp-ircbot

An IRC status bot for an [IRLP](https://irlp.net) node. It idles in a channel for as long as the
node is online and reports what the node is doing: connects, disconnects, enabled/disabled,
IRLP up/down, periodic reports and `!status` on demand.

It is a **read-only observer**. It does not use IRLP's `custom_on`/`custom_off` hooks, does not
edit the IRLP environment, and never writes to or runs anything under `/home/irlp`. It cannot
control the node.

Written for node stn4594 on irc.scuttled.net (2600net) `#hamradio`; everything node-specific is in
`config.ini`.

## What it posts

```
◉ stn4594 K6ADS Earth, FL ONLINE │ IRLP up │ enabled │ ⇄ ref9050 East Coast Reflector, MI, USA (1h 30m) │ DDNS OK - stn4594.dyn.2600.chat
▲ stn4594 connected (out) ⇢ stn4243 W0NWA, Pinnacle Pk. North Scottsdale, AZ, USA
▼ stn4594 disconnected from ref9050 East Coast Reflector, MI, USA after 5h 44m
◷ stn4594 on ref9050 East Coast Reflector, MI, USA 1h 30m │ 23 stations: VE3BZ KB6KPK W7RAT … (+8 more) │ IRC lag 80 ms
■ stn4594 node disabled
✖ stn4594 IRLP DOWN: local processes not running
```

Lines are coloured with standard IRC colour codes. Every line is a template in `config.ini`.

`!status` in the channel (anyone, at most once a minute) returns one line with the current state.

The bot never posts IP addresses or DTMF digits.

## How it works

| What | Where it comes from |
|---|---|
| Connected, and to what | `/home/irlp/local/active` |
| Outbound call | `/home/irlp/local/calledip` exists |
| Enabled | `/home/irlp/local/enable` exists |
| IRLP running | an `irlpd` process is present |
| Callsign, location, reflector membership, IRLP's own view of the node | `https://status.irlp.net/nohtmlstatus.txt` |
| DDNS | the configured hostname resolves in DNS |
| IRC lag | PING/PONG on the bot's own connection |

State files are polled (default every 5 seconds). The status feed is fetched on each connect and
every 15 minutes.

## Requirements

- A stock IRLP node whose `/home/irlp/local` and `/home/irlp/log` are world-readable (the default
  on the node this was built on).
- Python 3, standard library only. Tested on 3.10 and 3.11; runs on Raspberry Pi OS 12 (bookworm).
- systemd, and outbound access to your IRC server and status.irlp.net.

## Try it without installing

Copy this directory to the node, edit `config.ini`, then:

```bash
python3 irlp_ircbot.py --config config.ini --once       # print current status lines and exit
python3 irlp_ircbot.py --config config.ini --dry-run    # keep running, print what would be posted
```

Neither mode connects to IRC. Add `--verbose` to also see IRLP log lines (redacted) on stderr.

## Install

```bash
sudo ./install.sh
sudo systemctl start irlp-ircbot
journalctl -u irlp-ircbot -f
```

The installer creates exactly three things and does not start the service:

- system user `irlpbot` (no login shell, no home directory, no sudo)
- `/opt/irlp-ircbot/` containing `irlp_ircbot.py` and `config.ini`
- `/etc/systemd/system/irlp-ircbot.service`, enabled at boot

Re-running it upgrades the bot and keeps your `config.ini`; new defaults are written beside it as
`config.ini.new`.

Remove everything with `sudo ./install.sh --uninstall`.

## Configuration

Edit `/opt/irlp-ircbot/config.ini`, then `sudo systemctl restart irlp-ircbot`. Times are in seconds.

| Section | Settings |
|---|---|
| `[irc]` | `server`, `port`, `tls`, `nick`, `channel`, `realname`, `colors` |
| `[irlp]` | `node`, `dir`, `poll_interval`, `process_patterns`, `debounce_polls` |
| `[feed]` | `url`, `refresh`, `refresh_when_down` |
| `[ddns]` | `hostname` (leave empty to turn the check off), `check_interval`, `failures_before_alarm` |
| `[report]` | `interval`, `status_cooldown`, `lag_interval` |
| `[flood]` | `burst_count`, `burst_window`, `quiet_start`, `quiet_max`, `reset_after` |
| `[messages]` | one template per line posted |

Template tokens: `{B}` bold, `{G}` green, `{R}` red, `{Y}` orange, `{C}` cyan, `{M}` grey,
`{X}` reset. Set `colors = no` to drop them all.

## Behaviour worth knowing

- **Nick in use:** falls back to the nick with `_` appended and retries the real one every 5 minutes.
  The nick is not registered and the bot does not talk to NickServ.
- **Reconnects:** automatic, backing off from 10 seconds to 5 minutes. The online line is posted on
  every (re)join. Events that happen while the bot is off IRC are not replayed.
- **Flood control:** more than 6 posts in 60 seconds starts a quiet period (60 seconds, doubling to
  at most 5 minutes on repeated bursts), followed by one summary line.
- **Debounce:** enabled/disabled and IRLP up/down must hold for 3 polls before being announced.
- **IRLP DOWN** is announced when the local `irlpd` process is missing, or when IRLP's status feed
  lists the node as `DOWN` or `OFFLINE`; the line says which.
- **Power or network loss** cannot be announced. The channel sees the bot time out.

## Known limitations

- **Inbound calls:** direction is shown only for outbound calls. No completed inbound call was
  available to learn from. When a connect has no outbound marker, the bot logs the names of the
  files in `/home/irlp/local` to the journal so detection can be added.
- **DDNS:** the check confirms the hostname resolves, not that the address behind it is current.
- **Last station transmitted** is not recorded by an IRLP node and is not reported.
- Failed call attempts, busy and call-waiting events are not posted.

## Files

| File | Purpose |
|---|---|
| `irlp_ircbot.py` | the bot |
| `config.ini` | all settings and message templates |
| `irlp-ircbot.service` | systemd unit |
| `install.sh` | installer / uninstaller |
| `docs/DESIGN.md` | design record and decisions |
| `CHANGELOG.md` | release history |

## License

MIT. See [LICENSE](LICENSE).
