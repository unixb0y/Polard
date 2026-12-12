#!/usr/bin/env bash
# Add (or change) the Mosquitto login for the cat camera (camera/ firmware).
# Usage:  sudo scripts/add-camera-login.sh <password> [username, default polarcam]
# Reloads Mosquitto (SIGHUP): connected clients such as the feeder stay connected.
set -euo pipefail
PW=/etc/mosquitto/passwd
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
[ $# -ge 1 ] || { echo "usage: sudo $0 <password> [username]"; exit 1; }
USER_NAME="${2:-polarcam}"

HERE="$(cd "$(dirname "$0")" && pwd)"
chown root:root "$PW"
mosquitto_passwd -b "$PW" "$USER_NAME" "$1"
bash "$HERE/fix-passwd-perms.sh" "$PW"
systemctl reload mosquitto || echo "reload failed: restart Mosquitto by hand (the feeder reconnects within a minute)"
echo "login '$USER_NAME' added; put the same name and password in camera/main/site_config.h"
