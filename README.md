# polard — run your PETLIBRO feeders from your own server (no cloud, no Docker)

A tiny local "cloud" for PETLIBRO feeders. The feeders talk **plain MQTT** to your own Mosquitto
broker instead of PetLibro's; a small daemon plays the part of the cloud (answers the devices'
NTP, echoes the events they expect, writes feeding plans) and gives you a web UI for status,
schedules, manual control and an event log.

Supported devices:

| Device | Model | What polard does |
|---|---|---|
| **Polar** wet food feeder | PLAF109 | three cups, lid, feeding windows (scheduled / meal / on‑cat), thaw, cat presence from the bowl IR or a camera |
| **Air WiFi** dry food feeder | PLAF108 | weekly meal schedule in portions, feed now, light, battery / mains, hopper level |

```
Polar ─┐                                                   ┌─► web UI (127.0.0.1:8080)
Air  ──┼─ plain MQTT 1883 ─►  Mosquitto  ◄── polard daemon ─┤   "Polar · Air" switcher
camera ┘   (router sends the feeders' 1883 traffic here)    └─► one config, one event log
```

Two systemd services on your server — `mosquitto` (broker) and `polard` (daemon). The Polar's
protocol is vendored from `sweidinger/ha-polar-local` (MIT); the Air's is documented in
[docs/API-air.md](docs/API-air.md). No Docker, no Home Assistant. Footprint is tiny (well under
~80 MB RAM).

> ⚠️ Unofficial, and it drives devices that feed an animal. Test with the bowl **empty** while
> you're at home. The daemon never sends NTP code 2030 and never writes the Polar's anti‑pinch
> thresholds — both would be dangerous (see "Safety").

---

## Before you start

- A server (Debian/Ubuntu or Fedora/RHEL/Rocky) with root/sudo, reachable from your home.
- A home router that can redirect one device's traffic (e.g. a MikroTik dst‑nat rule), or
  control of the DNS your feeders use.
- Each feeder set up **once in the PetLibro app** (provisions Wi‑Fi + broker + its per‑device
  MQTT login over Bluetooth). You don't need the app afterwards — the Air's schedule then lives
  in polard's web UI.

## Step 1 — Capture each feeder's MQTT login (one time per feeder)

Every feeder logs in with its own username/password, only visible when it connects.
`tools/mqtt_relay.py` forwards to the real PetLibro broker (so the feeder keeps working) and
writes the login to `credentials.json`. Run it on your Mac/NAS on the same LAN:

```zsh
dig +short mqtt.us.petlibro.com          # the REAL broker IP, before you redirect anything
mkdir -p capture
UPSTREAM_HOST=<broker IP> DATA_DIR="$PWD/capture" python3 tools/mqtt_relay.py
```

(`scripts/capture-credentials.sh` wraps this.) Redirect the feeder to this host, power‑cycle it,
and after a few seconds `capture/credentials.json` has `client_id` (= serial), `username`,
`password`. Ctrl‑C, undo the redirect, and keep the file private. The relay is pure
standard‑library Python — no Docker or pip needed.

## Step 2 — Install on the server

```bash
sudo ./install.sh
```

Installs Mosquitto + the daemon (in a venv), creates a `polard` service user, writes the
systemd unit and the Mosquitto listener drop‑in. It does **not** start `polard` yet.

## Step 3 — Broker logins and access rules

```bash
sudo scripts/add-logins.sh '<polar-username>' '<polar-password>' '<a-long-daemon-password>'
sudo scripts/add-device-login.sh /path/to/air/credentials.json     # more feeders, straight from the file
sudo scripts/add-camera-login.sh '<camera-password>'               # optional cat camera
sudo scripts/install-acl.sh <polar-username>:PLAF109 <air-username>:PLAF108
```

`add-logins.sh` sets the first feeder's login and the daemon's (`polard`). `install-acl.sh` limits
every login to its own topics (a feeder only to its model's `dl/<MODEL>/…`, the camera only to
`polar/cam/#` plus polard's live-view command); it reloads Mosquitto, so connected feeders stay connected. A login that isn't in
the ACL gets no access.

## Step 4 — Configure and start

```bash
sudoedit /var/lib/polard/config.json
sudo systemctl start polard
journalctl -u polard -f
```

One file for everything. Shared settings at the top, one entry per feeder in `devices`:

```json
{
  "mqtt_host": "127.0.0.1", "mqtt_user": "polard", "mqtt_pass": "<daemon password from step 3>",
  "timezone": "Europe/Berlin", "web_host": "127.0.0.1", "web_port": 8080,
  "devices": [
    {"id": "polar", "type": "polar", "serial": "AF05…", "windows": [ … ]},
    {"id": "air",   "type": "air",   "serial": "AF04…", "plans": []}
  ]
}
```

- `serial` = `client_id` from that feeder's `credentials.json`.
- Feeding windows (Polar) and meals (Air) are easiest to set in the web UI afterwards.
- `install.sh` copies `data/config.example.json` here: one Polar and one Air with placeholder
  serials. Remove the entry for a feeder you don't have.

## Step 5 — Point the feeders at your broker

The feeders connect to `mqtt.us.petlibro.com:1883`. Redirect that traffic to your server:

- **Router rule (recommended):** give the feeders static DHCP leases, put them in an address list,
  and add one dst‑nat rule sending only their TCP 1883 traffic to the server. MikroTik example:
  ```
  /ip firewall address-list add list=petlibro address=<polar-ip> comment="Polar"
  /ip firewall address-list add list=petlibro address=<air-ip> comment="Air"
  /ip firewall nat add chain=dstnat src-address-list=petlibro protocol=tcp dst-port=1883 \
      action=dst-nat to-addresses=<server-ip> comment="PETLIBRO feeders -> own MQTT"
  ```
  The feeders ask public DNS themselves, so a router rule is more reliable than DNS.
- **DNS override:** `mqtt.us.petlibro.com → <server IP>`. It moves *every* PetLibro device at
  once, including any you haven't moved to polard yet, which then stop working.

Power‑cycle the feeders. In the log you'll see each one's heartbeat, an NTP request answered, a
`DEVICE_START_EVENT`, and its plans being pushed (and, for the Air, `plans_acked`).

## Step 6 — Lock it down

1. **Firewall the broker.** 1883 must be reachable from your home only (e.g. a cloud‑firewall
   rule, or `ufw allow from <home-IP> to any port 1883 proto tcp` + `ufw deny 1883`).
2. **Web UI** is bound to `127.0.0.1:8080`. Put it behind your reverse proxy with **TinyAuth**
   (a Caddy/Traefik/nginx vhost that forward‑auths to TinyAuth and proxies to
   `http://127.0.0.1:8080`). If you ever expose it without a proxy, set `web_password` and use TLS.

---

## The web UI

The title doubles as the switcher: **Polar · Air** — the feeder you're looking at in full, the
other one faint; `#air` / `#polar` in the URL keeps the choice. Each feeder has its own view:

- **Polar:** status strip, today's agenda with thaw steps and visit bars, earlier meals, the cup
  at the opening, feeding windows (edit mode), manual control (rotate, open for N minutes,
  close, bell, reset).
- **Air:** status strip (last meal, next meal), today's meals (fed / not fed / next), food and
  power tiles, light switch, schedule editor (time, portions, weekdays, chime), feed now.
- **Event log** (both): filtered to the feeder you're viewing.

## How feeding works

Both feeders run their plans from their own memory, so meals still happen if the server is down.

**Polar** — each feeding window becomes a dated plan the daemon writes (a few at a time):

- **scheduled** — opens at the window's start. The feeder thaws and turns the cup to the front
  ~30 min before, opens the lid, and closes it `duration` minutes later (or `close_door_time`
  seconds after the pet leaves).
- **meal** — opens for a short bite at the start, then reopens whenever the cat comes back,
  until the window ends.
- **on‑cat** — no fixed time; opens when a pet is seen **during** the window.

Presence comes from the feeder's bowl IR sensor (lid open only) and, if you have it, the cat
camera in [camera/](camera/README.md), which publishes `NEAR` / `LEAVE` on `cam_presence_topic`
(default `polar/cam/presence`) — also with the lid closed.

**Cat camera pictures** — with the camera connected over TLS (`mqtts://`, port 8883), the Polar
view gets a **Camera** card: the latest photo, a **live view** (about one frame per second while
the card is watching, stopped after 5 minutes), and **Cat photos**, a gallery by day and visit.
The camera sends a photo when the cat arrives and then every `photo_every_s` seconds while it
stays (at most `photo_max` per visit; both are set on the camera's web page). polard keeps them in
`/var/lib/polard/photos/<date>/` and deletes days older than `camera.keep_days` (default 30).
Live frames are only kept in memory. Over plain `mqtt://` the camera sends no pictures at all.
Turn the camera part off with `"camera": {"topic_prefix": ""}`.

TLS for the broker reuses the certificate Caddy already has for the web UI's domain:

```bash
sudo bash scripts/install-mqtt-tls.sh polar.example.com
```

It adds a listener on 8883 (the feeders stay on 1883), copies the certificate, and checks it
daily, restarting Mosquitto after a renewal. Open 8883/tcp in your hoster's firewall too, only
from your home IP.

**Air** — weekly meals: time, portions (1–10), weekdays, chime. polard keeps them in local time
and sends them in UTC, as the feeder expects. The firmware doesn't move plans when daylight
saving time starts or ends, so polard re‑sends them with the new offset; when the clocks go back
it tells the feeder to skip a meal that already ran, so the cat isn't fed twice. Unacknowledged
lists are re‑sent. Hopper running low, battery and the switch between battery and mains show up
in the UI and the event log; events polard doesn't know yet are logged as `device_event`.

## Safety (from the firmware analysis)

- **Polar cooling is autonomous** in the firmware and *cannot* be turned off over MQTT — the
  daemon doesn't try.
- **Never** is NTP code 2030 sent (it unbinds the Polar and stops cooling). The vendored
  `protocol.py` only ever sends code 0, for both feeders.
- The daemon never writes the Polar's `doorStuckCurrent` / `plateStuckCurrent` (anti‑pinch
  thresholds).
- Keep the bowl empty while testing.

## Reverting to the PetLibro cloud

Remove the feeder from the router rule (or the DNS override) and power‑cycle it. Its cloud login
still works — you only redirected it. Note that the Air's schedule was managed by polard in the
meantime; set it up in the app again.

## Updating / removing

```bash
# from a copy of the repo on the server (e.g. rsync'ed to ~/polard):
sudo ~/polard/daemon/polard-deploy.sh ~/polard/daemon   # syntax check, backup, restart, status
sudo ./install.sh            # or: re-run the installer (keeps config)
sudo ./uninstall.sh          # remove polard (keeps /var/lib/polard)
sudo ./uninstall.sh --purge  # also delete config + events
```

Tests (standard library only, no broker or feeder needed):

```bash
cd daemon && python3 -m unittest discover -s tests -v
```

## Files

```
install.sh / uninstall.sh        one-shot installer (mosquitto + daemon + systemd) and its undo
scripts/capture-credentials.sh   run the relay to capture a device login
scripts/add-logins.sh            first feeder + daemon logins
scripts/add-device-login.sh      another feeder's login, from the relay's credentials.json
scripts/add-camera-login.sh      the cat camera's login
scripts/install-acl.sh           per-login topic rules (<login>:<MODEL> …)
scripts/install-mqtt-tls.sh      MQTT over TLS on 8883 with Caddy's certificate (for the camera)
scripts/mqtt-cert-sync.sh        copies the certificate when it changes (run daily by a timer)
systemd/polard.service           the daemon
systemd/polard-air-relay.service the relay as a service, only to learn an unsupported model's protocol
systemd/polard-mqtt-cert@.*      daily certificate check for the TLS listener
mosquitto/polard.conf            listener drop-in -> /etc/mosquitto/conf.d/
mosquitto/polard-tls.conf        TLS listener on 8883 (install-mqtt-tls.sh)
mosquitto/polard.acl             ACL template (feeder blocks filled in by install-acl.sh)
daemon/polard.py                 core: config, MQTT routing, event log, web API
daemon/devices/base.py           what every feeder needs (NTP, heartbeat, state)
daemon/devices/polar.py          Polar (PLAF109)
daemon/devices/air.py            Air (PLAF108)
daemon/camera.py                 the cat camera's photos and live view
daemon/protocol.py               vendored verbatim from sweidinger/ha-polar-local (MIT)
daemon/webui.html                the web UI
daemon/polard-deploy.sh          deploy from a folder with backup + status
daemon/tests/                    unit tests
docs/API.md, docs/API-air.md     MQTT protocol notes (Polar, Air)
data/config.example.json         starting config (copied by install.sh)
camera/                          cat detection camera firmware (ESP-IDF), see camera/README.md
tools/mqtt_relay.py              capture relay (from sweidinger/ha-polar-local)
```

Credit: the Polar's MQTT protocol and the relay come from
**[sweidinger/ha-polar-local](https://github.com/sweidinger/ha-polar-local)** (MIT). This project
reuses its `protocol.py` unchanged and reimplements the thin broker/scheduler/web layer so it
runs standalone as plain systemd services. The Air's plan format was confirmed against the
Granary notes in **[ethayer/petlibro-local](https://github.com/ethayer/petlibro-local)** (MIT),
whose daylight‑saving approach polard follows.
