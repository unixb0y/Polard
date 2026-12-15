#!/usr/bin/env bash
# MQTT over TLS on port 8883 with Caddy's Let's Encrypt certificate (for the cat camera's photos).
#   sudo bash scripts/install-mqtt-tls.sh <domain>      e.g. polar.example.com (a site Caddy serves)
# Installs: /usr/local/sbin/polard-mqtt-cert, the daily timer polard-mqtt-cert@<domain>.timer,
# /etc/mosquitto/conf.d/polard-tls.conf; opens 8883/tcp in firewalld. Restarts Mosquitto once
# (all clients reconnect by themselves).
# Also open 8883/tcp in the hoster's firewall, only from your home IP (like 1883).
# Undo:  sudo systemctl disable --now polard-mqtt-cert@<domain>.timer
#        sudo rm /etc/mosquitto/conf.d/polard-tls.conf && sudo systemctl restart mosquitto
#        sudo firewall-cmd --permanent --remove-port=8883/tcp && sudo firewall-cmd --reload
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root (sudo bash $0 <domain>)"; exit 1; }
D="${1:?usage: sudo bash $0 <domain>}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"

install -m 0755 "$HERE/scripts/mqtt-cert-sync.sh" /usr/local/sbin/polard-mqtt-cert
install -m 0644 "$HERE/systemd/polard-mqtt-cert@.service" "$HERE/systemd/polard-mqtt-cert@.timer" /etc/systemd/system/
systemctl daemon-reload

# certificate first: Mosquitto won't start with a listener whose files are missing
/usr/local/sbin/polard-mqtt-cert "$D"
install -m 0644 "$HERE/mosquitto/polard-tls.conf" /etc/mosquitto/conf.d/polard-tls.conf
command -v restorecon >/dev/null 2>&1 && restorecon /etc/mosquitto/conf.d/polard-tls.conf /usr/local/sbin/polard-mqtt-cert || true
systemctl restart mosquitto
sleep 2
systemctl is-active --quiet mosquitto || { echo "mosquitto is not running! journalctl -u mosquitto -n 30"; exit 1; }
systemctl enable --now "polard-mqtt-cert@$D.timer"

if command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
  firewall-cmd --permanent --add-port=8883/tcp >/dev/null && firewall-cmd --reload >/dev/null
  echo "firewalld: 8883/tcp open"
fi
ss -ltn | grep -q ':8883 ' && echo "Mosquitto listens on 8883 (TLS)" || echo "warning: nothing listens on 8883"
echo "test from the Mac:  openssl s_client -connect $D:8883 -servername $D </dev/null 2>/dev/null | grep -E 'subject=|Verify return'"
