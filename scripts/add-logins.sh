#!/usr/bin/env bash
# Add the two Mosquitto logins: the Polar's own (from credentials.json) and the daemon's.
# Usage:  sudo scripts/add-logins.sh <device-username> <device-password> <daemon-password>
set -euo pipefail
PW=/etc/mosquitto/passwd
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
[ $# -eq 3 ] || { echo "usage: sudo $0 <device-username> <device-password> <daemon-password>"; exit 1; }

HERE="$(cd "$(dirname "$0")" && pwd)"
# mosquitto_passwd on 2.0.19+ wants the file root-owned while it writes; create/own it as root
# up front so there are no warnings, then fix-passwd-perms sets the final owner for this version.
[ -f "$PW" ] || { touch "$PW"; chmod 640 "$PW"; }
chown root:root "$PW" 2>/dev/null || true
if [ -s "$PW" ]; then FIRST=""; else FIRST="-c"; fi
# shellcheck disable=SC2086
mosquitto_passwd $FIRST -b "$PW" "$1" "$2"   # the Polar
mosquitto_passwd -b "$PW" polard "$3"        # the daemon
bash "$HERE/fix-passwd-perms.sh" "$PW"
systemctl reload mosquitto 2>/dev/null || systemctl restart mosquitto 2>/dev/null || true
echo "added logins for '$1' (device) and 'polard' (daemon); remember to put the daemon password in config.json too."
