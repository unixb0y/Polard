# polard — run your PETLIBRO feeders from your own server (no cloud, no Docker)

A tiny local "cloud" for one Polar (PLAF109). The feeder talks **plain MQTT** to your own
Mosquitto broker instead of PetLibro's; a small daemon plays the part of the cloud (answers
the device's NTP, echoes the events it expects, writes feeding plans) and gives you a web UI
for status, manual control and an event log.

```
Polar ──plain MQTT 1883──►  Mosquitto  ◄── polard daemon ──► web UI (127.0.0.1:8080)
   (home)   DNS: mqtt.us.petlibro.com → droplet      (both systemd services)
```

Two systemd services on the droplet — `mosquitto` (broker) and `polard` (daemon, which vendors
the protocol from `sweidinger/ha-polar-local`, MIT). No Docker, no Home Assistant. Footprint is
tiny (well under ~80 MB RAM).

> ⚠️ Unofficial, and it drives a device that feeds an animal. Test with the bowl **empty**
> while you're at home. The daemon never sends NTP code 2030 and never writes the anti‑pinch
> thresholds — both would be dangerous (see "Safety").

---

## Before you start

- A droplet (Debian/Ubuntu) with root/sudo.
- Control of the **DNS your Polar uses** (your home router / Pi‑hole / AdGuard) — one host record.
- The Polar already set up **once in the PetLibro app** (provisions Wi‑Fi + broker + its
  per‑device MQTT login over Bluetooth). You don't need the app afterwards.

## Step 1 — Capture the Polar's MQTT credentials (one time)

The feeder logs in with its own per‑device username/password, only visible when it connects.
The relay forwards to the real PetLibro broker (so the feeder keeps working) and writes the
login to `credentials.json`. **Easiest to run on your Mac/NAS on the same LAN as the Polar:**

```zsh
# resolve the REAL broker IP first, BEFORE you change DNS
dig +short mqtt.us.petlibro.com          # note an IP
ipconfig getifaddr en0                    # your Mac's LAN IP (en1 on Wi‑Fi-only Macs)

mkdir -p capture
UPSTREAM_HOST=<broker IP> DATA_DIR="$PWD/capture" python3 tools/mqtt_relay.py
```

(The relay is pure standard‑library Python — no Docker or pip needed. There's also
`scripts/capture-credentials.sh` which wraps this.) Now, on your router, add the DNS record and
power‑cycle the feeder:

```
mqtt.us.petlibro.com  →  <the host running the relay>
```

After a few seconds `capture/credentials.json` has `client_id` (= serial), `username`,
`password`. Stop the relay (Ctrl‑C), revert the DNS for now, and keep that file private.
`scp` it to the droplet.

## Step 2 — Install on the droplet

```bash
sudo ./install.sh
```

Installs Mosquitto + the daemon (in a venv), creates a `polard` service user, writes the
systemd unit and the Mosquitto listener drop‑in. It does **not** start `polard` yet.

## Step 3 — Broker logins

```bash
sudo scripts/add-logins.sh '<device-username>' '<device-password>' '<a-long-daemon-password>'
```

The first two come from `credentials.json` (the Polar); the third you choose for the daemon.

## Step 4 — Configure and start

```bash
sudoedit /var/lib/polard/config.json     # set serial, timezone, mqtt_pass, windows
sudo systemctl start polard
journalctl -u polard -f
```

- `serial` = `client_id` from `credentials.json`
- `mqtt_pass` = the daemon password you chose in step 3
- `windows` = your feeding schedule (see "How feeding works")

## Step 5 — Point the Polar at your broker

On your router, set the DNS record to the droplet and power‑cycle the Polar:

```
mqtt.us.petlibro.com  →  <droplet public IP>
```

In the logs you'll see its heartbeat, an NTP request answered, a `DEVICE_START_EVENT`, and the
plans being pushed.

## Step 6 — Lock it down

1. **Firewall the broker.** 1883 is internet‑reachable so the feeder can connect, but only your
   home should:
   ```bash
   sudo ufw allow from <your-home-public-IP> to any port 1883 proto tcp
   sudo ufw deny 1883
   ```
   (Dynamic home IP? Drive this rule from a DynDNS name with a small cron.)
2. **Block the Polar's internet** at your router (except to the droplet). The firmware falls
   back to public DNS (8.8.4.4) and could otherwise reach the real cloud again.
3. **Web UI** is bound to `127.0.0.1:8080`. Put it behind your reverse proxy with **TinyAuth** —
   e.g. a Caddy/Traefik/nginx vhost that forward‑auths to TinyAuth and proxies to
   `http://127.0.0.1:8080`. (You can leave `web_password` empty in the config since TinyAuth is
   doing the auth. If you ever expose it without a proxy, set `web_password` and use TLS.)

Done — your feeder is local, with a TinyAuth‑gated dashboard.

---

## How feeding works

The feeder runs **feeding plans** stored in its own memory, so they fire even if the droplet is
down. Each window becomes a plan the daemon writes (and refreshes daily):

- **scheduled** — the feeder opens at the window's start time. It thaws and rotates to the cup
  itself ~30 min before, opens the lid, and closes it `duration` minutes later (or after the pet
  leaves, `close_door_time` seconds later).
- **on‑cat** — no fixed time; the daemon opens the lid when a pet is seen **during** the window.
  Today that's the feeder's own bowl IR sensor (`PET_DETECT_EVENT`); when the camera board
  arrives it publishes cat presence to the MQTT topic in `cam_presence_topic` (default
  `polar/cam/presence`, payloads `NEAR`/`LEAVE`) and drives the same path — no change here.

Manual control (web UI): open now, close, bell, and rotate to any cup.

## Safety (from the firmware analysis)

- **Cooling is autonomous** in the firmware and *cannot* be turned off over MQTT — reassuring
  for food safety. The daemon doesn't try.
- **Never** is NTP code 2030 sent (it unbinds the device and stops cooling). The vendored
  `protocol.py` only ever sends code 0.
- The daemon never writes `doorStuckCurrent` / `plateStuckCurrent` (anti‑pinch thresholds).
- Keep the bowl empty while testing.

## Reverting to the PetLibro cloud

Remove the DNS override (and the firewall block) so `mqtt.us.petlibro.com` resolves normally
again, and power‑cycle the Polar. Its cloud login still works — you only redirected it.

## Updating / removing

```bash
sudo ./install.sh          # re-run to update the daemon files (keeps config)
sudo ./uninstall.sh        # remove polard (keeps /var/lib/polard)
sudo ./uninstall.sh --purge  # also delete config + events
```

## Files

```
install.sh                 one-shot installer (mosquitto + daemon + systemd)
uninstall.sh
scripts/capture-credentials.sh   run the relay to capture the device login
scripts/add-logins.sh            add the device + daemon logins to Mosquitto
systemd/polard.service
mosquitto/polard.conf       listener drop-in -> /etc/mosquitto/conf.d/
mosquitto/polard.acl        per-login topic rules, installed by scripts/install-acl.sh
camera/                    cat detection camera firmware (ESP-IDF), see camera/README.md
daemon/polard.py           the local-cloud daemon (MQTT glue + scheduler + web)
daemon/protocol.py         vendored verbatim from sweidinger/ha-polar-local (MIT)
daemon/webui.html          the web UI
daemon/requirements.txt    paho-mqtt
data/config.example.json   copied to /var/lib/polard/config.json by install.sh
tools/mqtt_relay.py        credential-capture relay (from the same repo)
```

Credit: the MQTT protocol and the relay come from
**[sweidinger/ha-polar-local](https://github.com/sweidinger/ha-polar-local)** (MIT). This
project reuses its `protocol.py` unchanged and reimplements the thin broker/scheduler/web layer
so it runs standalone as plain systemd services.
