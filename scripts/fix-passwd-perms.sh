#!/usr/bin/env bash
# Set owner/mode/SELinux-context on the mosquitto password file so it works on every
# mosquitto 2.0.x:
#   * owner root       -> satisfies the 2.0.19+ "password file should be root-owned" check
#   * group mosquitto  -> the broker can still read it when it reads the file AFTER dropping
#                         privileges to the mosquitto user (older 2.0.x behaviour)
#   * mode 640         -> owner rw, group r, others none
# This single ownership works whether the broker reads the file as root or as mosquitto.
set -eu
PW="${1:-/etc/mosquitto/passwd}"
[ -f "$PW" ] || { echo "no such file: $PW" >&2; exit 1; }

owner="root:mosquitto"
id mosquitto >/dev/null 2>&1 || owner="root:root"   # fall back if the package made no mosquitto user

chown "$owner" "$PW"
chmod 640 "$PW"
# SELinux (Rocky/RHEL/Fedora): restorecon doesn't always label a 'passwd' file, so also copy
# the context from the main config, which the broker is known to read.
if command -v restorecon >/dev/null 2>&1; then
  restorecon "$PW" 2>/dev/null || true
  if command -v chcon >/dev/null 2>&1 && [ -f /etc/mosquitto/mosquitto.conf ]; then
    chcon --reference=/etc/mosquitto/mosquitto.conf "$PW" 2>/dev/null || true
  fi
fi
echo "    passwd set to ${owner} 640"
