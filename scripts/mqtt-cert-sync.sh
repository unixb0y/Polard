#!/usr/bin/env bash
# Copy Caddy's certificate for <domain> to /etc/mosquitto/certs/ and restart Mosquitto when it changed.
# Installed as /usr/local/sbin/polard-mqtt-cert and run daily by polard-mqtt-cert@<domain>.timer
# (scripts/install-mqtt-tls.sh). Caddy renews about 30 days before expiry, so a daily check is plenty.
#   polard-mqtt-cert <domain>        CADDY_DATA=<dir> to look somewhere else than /var/lib/caddy
set -euo pipefail
D="${1:?usage: $0 <domain>}"
DATA="${CADDY_DATA:-/var/lib/caddy}"
OUT=/etc/mosquitto/certs

# Caddy keeps one folder per CA (Let's Encrypt, ZeroSSL …); take the newest certificate for the domain.
crt="$(find "$DATA" -path "*/certificates/*/$D/$D.crt" -printf '%T@ %p\n' 2>/dev/null | sort -n | tail -1 | cut -d' ' -f2-)"
[ -n "$crt" ] || { echo "no Caddy certificate for $D under $DATA"; exit 1; }
key="${crt%.crt}.key"
[ -f "$key" ] || { echo "certificate without key: $crt"; exit 1; }

install -d -m 0750 -o root -g mosquitto "$OUT"
if cmp -s "$crt" "$OUT/mqtt.crt" && cmp -s "$key" "$OUT/mqtt.key"; then
  exit 0
fi
install -m 0644 -o root -g mosquitto "$crt" "$OUT/mqtt.crt"
install -m 0640 -o root -g mosquitto "$key" "$OUT/mqtt.key"
command -v restorecon >/dev/null 2>&1 && restorecon -R "$OUT" || true
echo "certificate for $D updated ($(openssl x509 -noout -enddate -in "$OUT/mqtt.crt" 2>/dev/null || echo '?'))"
# A restart drops all clients for a moment; the feeders, polard and the camera reconnect by themselves.
if systemctl is-active --quiet mosquitto; then
  systemctl restart mosquitto
fi
