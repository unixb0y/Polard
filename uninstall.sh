#!/usr/bin/env bash
# Remove polard (leaves Mosquitto installed). Run as root.  Keeps /var/lib/polard
# (config, events) unless you pass --purge.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
systemctl disable --now polard 2>/dev/null || true
rm -f /etc/systemd/system/polard.service /etc/mosquitto/conf.d/polard.conf
systemctl daemon-reload
systemctl restart mosquitto 2>/dev/null || true
rm -rf /opt/polard
if [ "${1:-}" = "--purge" ]; then
  rm -rf /var/lib/polard
  echo "purged /var/lib/polard (config + events gone)"
else
  echo "kept /var/lib/polard (use --purge to remove config + events)"
fi
echo "done. Mosquitto itself was left installed; remove it with: apt-get remove mosquitto"
