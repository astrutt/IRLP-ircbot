# Changelog

## 1.0.0 - 2026-12-22
First release.
- Read-only observation of an IRLP node: connection, direction (outbound), enabled state, IRLP processes.
- Callsign, location and reflector membership from IRLP's public status feed.
- IRC over TLS with nick fallback, automatic reconnect and lag measurement.
- Channel announcements: online, connect, disconnect, enabled/disabled, IRLP down/up, DDNS state.
- Periodic report while connected, and `!status` on demand.
- Adaptive flood control.
- `--dry-run` and `--once` modes for testing without IRC.
- Installer with uninstall; runs as a dedicated unprivileged user under systemd.
