#!/usr/bin/env bash
# Install the per-login topic rules (mosquitto/polard.acl) and turn them on with a reload, so
# connected clients (the feeders) stay connected.
#   sudo scripts/install-acl.sh <login>:<MODEL> [<login>:<MODEL> ...]
#   e.g.  sudo scripts/install-acl.sh 4GOW…:PLAF109 G7AV…:PLAF108      (Polar PLAF109, Air PLAF108)
# Without arguments: the one login in /etc/mosquitto/passwd that isn't polard or polarcam, as a Polar.
# Undo:  sudo rm /etc/mosquitto/conf.d/polard-acl.conf && sudo systemctl reload mosquitto
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
HERE="$(cd "$(dirname "$0")/.." && pwd)"
PW=/etc/mosquitto/passwd

feeders=("$@")
if [ ${#feeders[@]} -eq 0 ]; then
  mapfile -t others < <(cut -d: -f1 "$PW" | grep -vxE 'polard|polarcam')
  if [ "${#others[@]}" -ne 1 ]; then
    echo "found ${#others[@]} feeder logins (${others[*]:-none}); name them: sudo $0 <login>:PLAF109 <login>:PLAF108"
    exit 1
  fi
  feeders=("${others[0]}:PLAF109")
fi

blocks=""
listed="polard|polarcam"
for f in "${feeders[@]}"; do
  login="${f%%:*}"; model="${f#*:}"
  [[ "$f" == *:* && "$model" =~ ^PLAF[0-9]+$ ]] || { echo "'$f': expected <login>:<MODEL>, e.g. abc:PLAF108"; exit 1; }
  grep -q "^${login}:" "$PW" || { echo "no login '$login' in $PW"; exit 1; }
  blocks+="user ${login}\ntopic write dl/${model}/+/device/+/post\ntopic read  dl/${model}/+/device/+/sub\ntopic read  dl/${model}/device/broadcast/sub\n\n"
  listed+="|${login}"
done
cut -d: -f1 "$PW" | grep -qx polarcam || echo "note: no 'polarcam' login yet (scripts/add-camera-login.sh)"
for u in $(cut -d: -f1 "$PW" | grep -vxE "$listed"); do
  echo "warning: login '$u' is not in the ACL and loses all access"
done

awk -v b="$blocks" '$0=="# FEEDERS"{gsub(/\\n/,"\n",b); printf "%s", b; next} {print}' \
  "$HERE/mosquitto/polard.acl" > /etc/mosquitto/polard.acl
chown root:mosquitto /etc/mosquitto/polard.acl
chmod 640 /etc/mosquitto/polard.acl   # mosquitto re-reads it on reload as its own user
install -m 644 "$HERE/mosquitto/polard-acl.conf" /etc/mosquitto/conf.d/polard-acl.conf
command -v restorecon >/dev/null 2>&1 && restorecon /etc/mosquitto/polard.acl /etc/mosquitto/conf.d/polard-acl.conf || true

systemctl reload mosquitto
sleep 2
systemctl is-active --quiet mosquitto || { echo "mosquitto is not running! journalctl -u mosquitto -n 30"; exit 1; }
echo "ACL active for: ${feeders[*]}, polard, polarcam."
echo "check: the feeders still report (polard web UI: online, events)."
