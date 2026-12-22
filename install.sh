#!/bin/bash
# irlp-ircbot 1.0.0
# irlp-ircbot installer. Run on the node from the directory holding these files:
#   sudo ./install.sh              install (does not start the service)
#   sudo ./install.sh --uninstall  remove everything this script created
#
# Creates exactly:
#   system user   irlpbot (no login shell, no home, no sudo)
#   directory     /opt/irlp-ircbot/  with irlp_ircbot.py and config.ini
#   systemd unit  /etc/systemd/system/irlp-ircbot.service (enabled at boot)
# Touches nothing under /home/irlp.
set -euo pipefail
DEST=/opt/irlp-ircbot
UNIT=/etc/systemd/system/irlp-ircbot.service
HERE="$(cd "$(dirname "$0")" && pwd)"

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo."; exit 1; }

if [ "${1:-}" = "--uninstall" ]; then
  systemctl disable --now irlp-ircbot 2>/dev/null || true
  rm -f "$UNIT"
  systemctl daemon-reload
  rm -f "$DEST/irlp_ircbot.py" "$DEST/config.ini" "$DEST/config.ini.new"
  rmdir "$DEST" 2>/dev/null || echo "Left $DEST in place (not empty)."
  id irlpbot >/dev/null 2>&1 && userdel irlpbot
  echo "Uninstalled."
  exit 0
fi

for f in irlp_ircbot.py config.ini irlp-ircbot.service; do
  [ -f "$HERE/$f" ] || { echo "Missing $HERE/$f"; exit 1; }
done

id irlpbot >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin irlpbot
install -d -o root -g root -m 755 "$DEST"
install -o root -g root -m 755 "$HERE/irlp_ircbot.py" "$DEST/irlp_ircbot.py"
if [ -f "$DEST/config.ini" ]; then
  install -o root -g root -m 644 "$HERE/config.ini" "$DEST/config.ini.new"
  echo "Kept your existing config.ini; new defaults written to config.ini.new"
else
  install -o root -g root -m 644 "$HERE/config.ini" "$DEST/config.ini"
fi
install -o root -g root -m 644 "$HERE/irlp-ircbot.service" "$UNIT"
systemctl daemon-reload
systemctl enable irlp-ircbot >/dev/null

echo "Checking what irlpbot can read:"
for p in /home/irlp/local /home/irlp/local/enable /home/irlp/log/messages; do
  if sudo -u irlpbot test -r "$p"; then echo "  ok       $p"; else echo "  NO READ  $p"; fi
done
echo
echo "Installed, not started. Preview without touching IRC:"
echo "  sudo -u irlpbot python3 $DEST/irlp_ircbot.py --config $DEST/config.ini --once"
echo "Start:  sudo systemctl start irlp-ircbot"
echo "Logs:   journalctl -u irlp-ircbot -f"
