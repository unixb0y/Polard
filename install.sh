#!/usr/bin/env bash
# polard installer — no Docker. Sets up Mosquitto + the polard daemon as
# systemd services on Debian/Ubuntu. Run as root:  sudo ./install.sh
set -euo pipefail

PREFIX=/opt/polard
DATADIR=/var/lib/polard
SRC="$(cd "$(dirname "$0")" && pwd)"

[ "$(id -u)" = 0 ] || { echo "run as root: sudo ./install.sh"; exit 1; }

echo "==> installing packages (mosquitto, python3, venv)"
if command -v dnf >/dev/null 2>&1; then
  dnf install -y mosquitto python3 rsync       # python3 ships venv on Fedora/RHEL
elif command -v apt-get >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -q
  apt-get install -y mosquitto python3 python3-venv rsync
else
  echo "need apt-get (Debian/Ubuntu) or dnf (Fedora/RHEL)"; exit 1
fi

echo "==> service user + directories"
id -u polard >/dev/null 2>&1 || useradd --system --home "$DATADIR" --shell /usr/sbin/nologin polard
install -d -o polard -g polard "$PREFIX" "$DATADIR"

echo "==> daemon files -> $PREFIX"
rsync -a --delete "$SRC/daemon/" "$PREFIX/"
python3 -m venv "$PREFIX/venv"
"$PREFIX/venv/bin/pip" install --quiet --upgrade pip
"$PREFIX/venv/bin/pip" install --quiet -r "$PREFIX/requirements.txt"
chown -R polard:polard "$PREFIX"

echo "==> config"
if [ ! -f "$DATADIR/config.json" ]; then
  install -o polard -g polard -m 600 "$SRC/data/config.example.json" "$DATADIR/config.json"
  echo "    wrote $DATADIR/config.json (EDIT IT: mqtt_pass, timezone, and one entry per feeder in 'devices')"
else
  echo "    kept existing $DATADIR/config.json"
fi

echo "==> mosquitto listener + auth"
# Debian ships the conf.d include; Fedora's default mosquitto.conf may not — ensure it.
mkdir -p /etc/mosquitto/conf.d
if [ -f /etc/mosquitto/mosquitto.conf ] && ! grep -q "^include_dir /etc/mosquitto/conf.d" /etc/mosquitto/mosquitto.conf; then
  echo "include_dir /etc/mosquitto/conf.d" >> /etc/mosquitto/mosquitto.conf
fi
install -m 644 "$SRC/mosquitto/polard.conf" /etc/mosquitto/conf.d/polard.conf

# Password-file ownership depends on the mosquitto version:
#   >= 2.0.19 (e.g. Rocky/RHEL 2.0.23) reads it AS ROOT and warns/refuses unless root-owned;
#   <  2.0.19 (e.g. Debian/Ubuntu 2.0.11/2.0.18) reads it AFTER dropping to the mosquitto user,
#            so it must be readable by that user. Pick the right owner.
[ -f /etc/mosquitto/passwd ] || { touch /etc/mosquitto/passwd; echo "    created empty /etc/mosquitto/passwd — add logins with scripts/add-logins.sh"; }
bash "$SRC/scripts/fix-passwd-perms.sh" /etc/mosquitto/passwd

systemctl enable mosquitto >/dev/null 2>&1 || true
if systemctl restart mosquitto 2>/dev/null; then
  echo "    mosquitto running (owner of passwd: $MQ_USER)"
else
  echo "    note: mosquitto not started yet — add logins then: sudo systemctl restart mosquitto"
fi

echo "==> polard service"
install -m 644 "$SRC/systemd/polard.service" /etc/systemd/system/polard.service
# Fedora/RHEL: give the files the default SELinux contexts so systemd can exec them.
command -v restorecon >/dev/null 2>&1 && restorecon -R /opt/polard /var/lib/polard 2>/dev/null || true
systemctl daemon-reload
systemctl enable polard >/dev/null 2>&1 || true

cat <<EOF

Installed. Next:
  1. Capture the feeder's MQTT login (if not done):   scripts/capture-credentials.sh
  2. Add the broker logins (device + daemon):         sudo scripts/add-logins.sh <device-user> <device-pass> <daemon-pass>
  3. Edit the config:                                 sudoedit $DATADIR/config.json
       set 'mqtt_pass' (the daemon password from step 2), 'timezone', and per feeder in 'devices':
       'serial' (= client_id from its credentials.json); remove the example feeder you don't have
  4. Start it:                                         sudo systemctl start polard
       logs:                                           journalctl -u polard -f
  5. Firewall port 1883 to your home IP, block the Polar's internet (see README step 6).
  6. Point the web UI (127.0.0.1:8080) at your reverse proxy + TinyAuth.
EOF
