#!/usr/bin/env bash
# One-time rename of a live install from the old "polar-droplet" paths to "polard":
#   /opt/polar-droplet       -> /opt/polard        (venv rebuilt, it has absolute paths)
#   /var/lib/polar-droplet   -> /var/lib/polard    (config, state, events kept as they are)
#   conf.d/polar.conf        -> conf.d/polard.conf (same content, Mosquitto is NOT restarted)
#   polard.service + drop-ins rewritten to the new paths
# Stops polard for about a minute. Plans live on the feeder, so feeds still happen, but don't run
# it during a feed (thaw start - 35 min to end + 10 min).  Usage:  sudo ./migrate-from-polar-droplet.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }

OLD_OPT=/opt/polar-droplet;     NEW_OPT=/opt/polard
OLD_VAR=/var/lib/polar-droplet; NEW_VAR=/var/lib/polard
UNIT=/etc/systemd/system/polard.service

[ -d "$OLD_OPT" ] || { echo "$OLD_OPT not found - already migrated?"; exit 1; }
for d in "$NEW_OPT" "$NEW_VAR"; do
  [ -e "$d" ] && { echo "$d already exists - nothing changed"; exit 1; }
done

echo "==> stopping polard"
systemctl stop polard

echo "==> moving directories"
mv "$OLD_OPT" "$NEW_OPT"
mv "$OLD_VAR" "$NEW_VAR"
usermod -d "$NEW_VAR" polard

echo "==> rebuilding the venv"
rm -rf "$NEW_OPT/venv"
python3 -m venv "$NEW_OPT/venv"
"$NEW_OPT/venv/bin/pip" install --quiet --upgrade pip
"$NEW_OPT/venv/bin/pip" install --quiet -r "$NEW_OPT/requirements.txt"
chown -R polard:polard "$NEW_OPT"

echo "==> systemd unit + drop-ins"
sed -i "s#$OLD_OPT#$NEW_OPT#g; s#$OLD_VAR#$NEW_VAR#g" "$UNIT"
for f in /etc/systemd/system/polard.service.d/*.conf; do
  [ -f "$f" ] && sed -i "s#$OLD_OPT#$NEW_OPT#g; s#$OLD_VAR#$NEW_VAR#g" "$f"
done

if [ -f /etc/mosquitto/conf.d/polar.conf ]; then
  echo "==> mosquitto drop-in renamed (takes effect at the next broker restart, content unchanged)"
  mv /etc/mosquitto/conf.d/polar.conf /etc/mosquitto/conf.d/polard.conf
fi

command -v restorecon >/dev/null 2>&1 && restorecon -R "$NEW_OPT" "$NEW_VAR" /etc/mosquitto/conf.d 2>/dev/null || true
systemctl daemon-reload

echo "==> starting polard"
systemctl start polard
sleep 6
if systemctl is-active --quiet polard; then
  echo "polard is running from $NEW_OPT"
else
  echo "polard did NOT start - last log lines:"
  journalctl -u polard -n 30 --no-pager
  exit 1
fi
if grep -rn "polar-droplet" "$UNIT" /etc/systemd/system/polard.service.d/ 2>/dev/null; then
  echo "warning: old path still referenced above"
fi
echo "done. Replace ~/polar-deploy.sh with polard-deploy.sh from the repo."
