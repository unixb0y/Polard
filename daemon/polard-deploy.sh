#!/usr/bin/env bash
# Deploys polard.py / camera.py / webui.html / protocol.py / devices/*.py / icons/*.png to /opt/polard: checks the Python files parse,
# keeps a backup of what it replaces, restarts polard and shows the first log lines.
#   sudo ~/polard-deploy.sh                  from your home folder (files are removed after deploying)
#   sudo ~/polard-deploy.sh ~/polard/daemon  from a repo copy (files stay)
set -euo pipefail

HOME_DIR="${SUDO_USER:+$(getent passwd "$SUDO_USER" | cut -d: -f6)}"
HOME_DIR="${HOME_DIR:-$HOME}"
SRC="$(cd "${1:-$HOME_DIR}" && pwd)"
CLEANUP=no; [ "$SRC" = "$HOME_DIR" ] && CLEANUP=yes
DEST=/opt/polard
BACKUP="$DEST/backup/$(date +%Y%m%d-%H%M%S)"

files=()
for f in polard.py camera.py webui.html protocol.py $(cd "$SRC" && ls devices/*.py icons/*.png 2>/dev/null); do
  [ -f "$SRC/$f" ] && files+=("$f")
done
if [ ${#files[@]} -eq 0 ]; then
  echo "Nothing to deploy: no polard.py, webui.html or protocol.py in $SRC"
  ls "$SRC" | grep -Ei 'polard|webui|protocol' && echo "(downloads with another name? rename them first)"
  exit 1
fi

for f in "${files[@]}"; do
  case "$f" in
    *.py) python3 -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" "$SRC/$f" \
            || { echo "$f has a syntax error - nothing deployed"; exit 1; } ;;
  esac
done

mkdir -p "$BACKUP"
for f in "${files[@]}"; do
  if [ -f "$DEST/$f" ]; then mkdir -p "$BACKUP/$(dirname "$f")"; cp -p "$DEST/$f" "$BACKUP/$f"; fi
  install -D -m 0644 "$SRC/$f" "$DEST/$f"
  [ "$CLEANUP" = yes ] && rm -f "$SRC/$f"
  echo "deployed $f"
done
echo "backup of the old files: $BACKUP"
# keep the 10 newest backups
ls -1d "$DEST"/backup/*/ 2>/dev/null | sort | head -n -10 | xargs -r rm -rf

systemctl restart polard
sleep 6
if systemctl is-active --quiet polard; then
  echo "polard is running"
else
  echo "polard did NOT start - last log lines:"
  journalctl -u polard -n 30 --no-pager
  echo "to roll back:  sudo cp -r $BACKUP/. $DEST/ && sudo systemctl restart polard"
  exit 1
fi
journalctl -u polard --since "-10s" --no-pager | grep -E "INFO|WARNING|ERROR" | tail -8
curl -s localhost:8080/api/status | python3 -c "import json,sys; s=json.load(sys.stdin); print({k: s.get(k) for k in ('online','lid_open','plate','zero_state')})" || true
