#!/usr/bin/env bash
# Add a feeder's own MQTT login to Mosquitto, straight from the credentials.json the relay
# captured (tools/mqtt_relay.py), so the password is never typed or shown.
# Usage:  sudo scripts/add-device-login.sh /var/lib/polard-air/credentials.json
# Reloads Mosquitto (SIGHUP): connected clients stay connected.
set -euo pipefail
PW=/etc/mosquitto/passwd
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
[ $# -eq 1 ] && [ -f "$1" ] || { echo "usage: sudo $0 <credentials.json from the relay>"; exit 1; }

HERE="$(cd "$(dirname "$0")" && pwd)"
USER_NAME="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["username"])' "$1")"
CLIENT_ID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("client_id",""))' "$1")"
chown root:root "$PW"
# the password goes from the file straight to mosquitto_passwd, never to the terminal
python3 -c 'import json,sys,subprocess; c=json.load(open(sys.argv[1])); sys.exit(subprocess.call(["mosquitto_passwd","-b",sys.argv[2],c["username"],c["password"]]))' "$1" "$PW"
bash "$HERE/fix-passwd-perms.sh" "$PW"
systemctl reload mosquitto || echo "reload failed: restart Mosquitto by hand (feeders reconnect within a minute)"
echo "login '$USER_NAME' added (device serial / client id: $CLIENT_ID)."
echo "next: put it in the ACL, e.g.  sudo scripts/install-acl.sh <polar-login>:PLAF109 $USER_NAME:PLAF108"
