# IRLP stn4594 IRC status bot — design for sign-off

Status: built and running as 1.0.0. This is the original design record; sections 13 to 15 hold the final decisions.
Evidence: read-only surveys of the node run on 21 Dec 2026 (kept out of the repository; they contain IP addresses).

## 1. Purpose
The node keeps an IRC client in #hamradio for as long as it is online and reports its state:
online/offline, enabled/disabled, connects and disconnects, periodic reports, and `!status` on demand.

## 2. Ground rules (agreed)
- Observe only. Nothing under /home/irlp is created, edited or executed. No IRLP hooks.
- Never post DTMF digits or IP addresses.
- #hamradio gets successful connects/disconnects and state changes only. Failed attempts,
  busy/call-waiting and other verbose events are held for a later admin channel.
- The bot never controls the node. `!status` is read-only and open to anyone.

## 3. Deployment (agreed)
| Item | Value |
|---|---|
| Language | Python 3.11.2 (on the node), standard library only |
| User | `irlpbot`, dedicated, unprivileged, no sudo, no write access to /home/irlp |
| Location | /opt/irlp-ircbot (code + config) |
| Supervision | one systemd unit, restart on failure, start at boot |
| Installer | one script you read and run with sudo; lists everything it creates; has an uninstall |

Sandboxing in the unit **[CONFIRM]**: read-only filesystem except its own state dir, no new privileges.

## 4. IRC (agreed unless marked)
| Item | Value |
|---|---|
| Server | irc.scuttled.net, port 6697, TLS, certificate + hostname verified (tested OK from the node) |
| Nick | IRLP-stn4594, unregistered, no NickServ step |
| Channel | #hamradio |
| Reconnect | automatic, with increasing backoff |
| Nick in use | **[CONFIRM]** fall back to `IRLP-stn4594_` and retry the real nick periodically |

## 5. What the bot watches (all confirmed readable without privileges)
| Signal | Source | Seen in survey |
|---|---|---|
| Connected, and to what | /home/irlp/local/active | `ref9050` |
| Outbound call | /home/irlp/local/calledip exists | present during outbound reflector call |
| Enabled | /home/irlp/local/enable exists | present; log also writes `Node Enabled` |
| Events | /home/irlp/log/messages (rotates monthly) | lines below |
| IRLP running | processes `mynetd … irlpd` and `dtmf` owned by `repeater` | both running |
| Node/callsign/location, reflector membership, IRLP's view of 4594 | https://status.irlp.net/nohtmlstatus.txt (bzip2, 18 tab-separated fields) | 4594 = K6ADS, Earth, FL, USA, status 9050; 23 nodes on 9050 |
| DDNS | DNS lookup of stn4594.dyn.2600.chat | not yet tested from the node |

Log lines used: `Node Connected to reflector refN on channel N`, `IRLP call initiated to stnN`,
`stnN reply connectok …`, `Node Disconnect  from X`, `Node Disconnect pttlock from X`, `Node Enabled`.

Poll interval: 5 seconds, configurable (agreed).
Status feed refresh **[CONFIRM]**: on each connect, and every 15 minutes otherwise (about 36 KB per fetch).

## 6. Known gaps (not guessed)
- **Inbound calls**: no completed inbound call exists in six months of log. Direction is shown as
  "out" when calledip exists; otherwise it is shown without a direction until a live inbound test
  call after install shows what the node writes.
- **Disabled**: no `Node Disabled` line appears in the logs sampled; the bot relies on the
  `enable` file disappearing. To verify with a live disable/enable after install.
- **Last station transmitted**: not recorded anywhere on the node. Dropped (agreed).
- **DDNS freshness**: the bot can tell that the name resolves, not that the address is current.

## 7. Announcements in #hamradio
Wording is a proposal **[CONFIRM]**; examples use real survey data.

| Event | Example |
|---|---|
| Bot joins | `stn4594 K6ADS Earth, FL online. IRLP up, enabled, connected to ref9050 East Coast Reflector. DDNS OK - stn4594.dyn.2600.chat` |
| Connect (reflector) | `stn4594 connected (out) to ref9050 East Coast Reflector, MI, USA` |
| Connect (node) | `stn4594 connected (out) to stn4243 W0NWA, Pinnacle Pk. North Scottsdale, AZ, USA` |
| Disconnect | `stn4594 disconnected from ref9050 after 5h 44m` |
| Disabled / enabled | `stn4594 node disabled` / `stn4594 node enabled` |
| IRLP down | `stn4594 IRLP DOWN: local processes not running` or `…: IRLP status server lists node as DOWN` |
| IRLP back | `stn4594 IRLP up` |
| DDNS change | `DDNS FAILING - stn4594.dyn.2600.chat does not resolve` / `DDNS updated OK - stn4594.dyn.2600.chat` |
| Clean shutdown | IRC quit message `stn4594 bot shutting down` |

Power loss or network loss cannot be announced; the channel sees the connection time out.

## 8. Reports
Every 30 minutes (configurable) while connected to a reflector or a node (agreed).

- Reflector: `stn4594 on ref9050 East Coast Reflector 1h 30m | 23 stations: VE3BZ KB6KPK W7RAT NZ6L N5YTT … (+N more) | ping 42 ms, IRC lag 80 ms`
- Node: `stn4594 with stn4243 W0NWA, Pinnacle Pk. North Scottsdale, AZ 0h 30m | ping 42 ms, IRC lag 80 ms`

Callsign list **[CONFIRM]**: as many as fit on one IRC line, then `(+N more)`.

`!status` (anyone, read-only): one line with IRLP up/down, enabled/disabled, current connection and
duration, DDNS line, ping and IRC lag. **[CONFIRM]** answered at most once every 30 seconds per channel.

## 9. Ping
- IRC lag: measured over the bot's own IRC connection.
- Internet ping: TCP connect time to rodent.2600.chat (agreed). **[CONFIRM] which port?**
  Measured every 5 minutes **[CONFIRM]**, shown only in reports and `!status`.

## 10. Flood control (agreed: adaptive)
Proposal **[CONFIRM]**: normal events post immediately. If more than 4 events occur within 60 seconds,
the bot stops posting each one and posts a single summary when things settle, with the quiet period
doubling on repeated bursts (up to 15 minutes) and resetting after an hour of calm.

## 11. Later, not in this version
Verbose admin channel; QRZ lookup; NickServ registration; DDNS freshness via ddclient's cache.

## 12. Build and test order
1. Bot code + config + unit + installer written into this folder for your review.
2. Dry run on the node as your own user, printing to the terminal, not connecting to IRC.
3. Install, join #hamradio.
4. Live tests: reflector connect/disconnect, node call, inbound call, disable/enable, stop IRLP.

## 13. Sign-off decisions (22 Dec 2026) — these replace the [CONFIRM] markers above
- Internet ping to rodent.2600.chat: cancelled. IRC lag only, measured every 5 minutes.
- Message wording approved, with Unicode symbols and IRC colours added. All lines are templates
  in config.ini `[messages]`; `colors = no` turns colour off.
- Nick fallback `IRLP-stn4594_`, retrying the real nick every 5 minutes: yes.
- Status feed refresh on each connect and every 15 minutes: yes.
- Callsign list: as many as fit on one line, then `(+N more)`: yes.
- `!status`: at most one reply per minute.
- Flood control, gentle: more than 6 posts in 60 s starts a 60 s quiet period (doubling to at most
  5 minutes on repeat bursts, resetting after an hour), followed by one summary line.
- No systemd sandboxing.

## 14. Choices made while building (please review)
- "IRLP up" checks only the `irlpd` listener process, not `dtmf`, because it is unknown whether
  disabling the node stops `dtmf`. Change `process_patterns` in config.ini to tighten it.
- While IRLP is down the status feed is re-read every 2 minutes so recovery is noticed sooner.
- The online line is posted each time the bot (re)joins the channel.
- Events that happen while the bot is disconnected from IRC are not replayed; the online line on
  rejoin shows the current state.
- Enabled/disabled and IRLP up/down must hold for 3 polls (15 s) before being announced.

## 15. Test status
Tested off-node against a simulated IRLP directory, a copy of the feed layout and a stand-in IRC
server: nick fallback, join, online line, connect/disconnect, reports, `!status` cooldown, lag,
disable/enable, IRLP down/up, flood hold-back, clean quit. Not yet run on stn4594 or real IRC.
