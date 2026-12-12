#!/usr/bin/env bash
# Install the per-login topic rules (mosquitto/polard.acl) and turn them on with a reload, so
# connected clients (the feeder) stay connected.  Usage:  sudo scripts/install-acl.sh [feeder-username]
# Without a username it takes the one login in /etc/mosquitto/passwd that isn't polard or polarcam.
# Undo:  sudo rm /etc/mosquitto/conf.d/polard-acl.conf && sudo systemctl reload mosquitto
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
HERE="$(cd "$(dirname "$0")/.." && pwd)"
PW=/etc/mosquitto/passwd

FEEDER="${1:-}"
if [ -z "$FEEDER" ]; then
  mapfile -t others < <(cut -d: -f1 "$PW" | grep -vxE 'polard|polarcam')
  if [ "${#others[@]}" -ne 1 ]; then
    echo "found ${#others[@]} other logins (${others[*]:-none}); name the feeder's: sudo $0 <feeder-username>"
    exit 1
  fi
  FEEDER="${others[0]}"
fi
grep -q "^${FEEDER}:" "$PW" || { echo "no login '$FEEDER' in $PW"; exit 1; }
cut -d: -f1 "$PW" | grep -qx polarcam || echo "note: no 'polarcam' login yet (scripts/add-camera-login.sh)"
for u in $(cut -d: -f1 "$PW" | grep -vxE "polard|polarcam|${FEEDER}"); do
  echo "warning: login '$u' is not in the ACL and loses all access"
done

sed "s/^user FEEDER_USER$/user ${FEEDER}/" "$HERE/mosquitto/polard.acl" > /etc/mosquitto/polard.acl
chown root:mosquitto /etc/mosquitto/polard.acl
chmod 640 /etc/mosquitto/polard.acl   # mosquitto re-reads it on reload as its own user
install -m 644 "$HERE/mosquitto/polard-acl.conf" /etc/mosquitto/conf.d/polard-acl.conf
command -v restorecon >/dev/null 2>&1 && restorecon /etc/mosquitto/polard.acl /etc/mosquitto/conf.d/polard-acl.conf || true

systemctl reload mosquitto
sleep 2
systemctl is-active --quiet mosquitto || { echo "mosquitto is not running! journalctl -u mosquitto -n 30"; exit 1; }
echo "ACL active for feeder '$FEEDER', polard, polarcam."
echo "check: the feeder still reports (polard web UI: online, events), and"
echo "       mosquitto_pub -u polarcam -P <pw> -t dl/PLAF109/x/device/service/sub -m test  is dropped silently."
