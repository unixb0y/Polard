#!/usr/bin/env bash
# Capture the Polar's per-device MQTT login. Run this where the Polar will be
# DNS-redirected to (your Mac/NAS on the LAN, or the droplet). Needs port 1883 free.
#
#   UPSTREAM_HOST=<real broker IP>  scripts/capture-credentials.sh
#
# Resolve the real broker BEFORE you change DNS:  dig +short mqtt.us.petlibro.com
# Then point DNS mqtt.us.petlibro.com -> this host, power-cycle the Polar, wait, Ctrl-C.
# The login lands in ./capture/credentials.json  (keep it private).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
HOST="${1:-${UPSTREAM_HOST:-}}"
[ -n "$HOST" ] || { echo "set UPSTREAM_HOST to the real broker IP (dig +short mqtt.us.petlibro.com)"; exit 1; }

if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet mosquitto; then
  echo "note: local mosquitto is using port 1883 — stop it first:  sudo systemctl stop mosquitto"
  echo "      (restart it after capture:  sudo systemctl start mosquitto)"
  exit 1
fi

mkdir -p "$HERE/../capture"
echo "relay listening on :1883, forwarding to $HOST — point DNS here and power-cycle the Polar. Ctrl-C when done."
UPSTREAM_HOST="$HOST" DATA_DIR="$HERE/../capture" LISTEN_PORT=1883 python3 "$HERE/../tools/mqtt_relay.py"
