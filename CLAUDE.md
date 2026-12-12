# polard — project notes

polard: local cloud for PETLIBRO feeders. Devices: the Polar wet-food feeder (PLAF109, firmware 2.0.38, hardware
5.2.0) and the Air WiFi dry-food feeder (PLAF108, firmware 2.0.14, hardware 1.0.0). Owner: Dave. Timezone
Europe/Berlin. The cat eats from the Polar's three cups (meals planned per cup) and from the Air.

The real server, network, domain and logins are in `CLAUDE.local.md` (gitignored). Never put any of that in a tracked
file, a commit message or a test: use placeholders (`polar.example.com`, `<server>`, `AF05XXXX…`, 192.168.1.x).

## How it runs
- Mosquitto on 1883 (plain MQTT, as the feeders require), firewalled to the home IP; TLS listener on 8883 for the
  camera (`scripts/install-mqtt-tls.sh`). `/etc/mosquitto` must stay group-readable for `mosquitto`; a
  `no-watchdog.conf` drop-in sets `WatchdogSec=0` (the stock unit killed the broker every 180 s). Per-login ACL
  `mosquitto/polard.acl`, filled in by `scripts/install-acl.sh <login>:<MODEL> …`; a login missing from it gets no
  access.
- `polard` (this repo's `daemon/`) as a systemd service, code in `/opt/polard/`, state and config in
  `/var/lib/polard/` (`config.json` with a `devices` list, `state-<id>.json`, one `events.jsonl` with a `dev` field).
  Web UI on 127.0.0.1:8080 behind a reverse proxy with auth; the title "Polar · Air" switches feeders (`#air`).
- Deploy: sync the repo to `~/polard` on the server (rsync without `.git` and `camera/`), then
  `sudo ~/polard-deploy.sh ~/polard/daemon` (syntax check, backup incl. `devices/` and `icons/`, restart, status).
- Tests: `cd daemon && python3 -m unittest discover -s tests -v` (stdlib only; run on the Mac, no Python in Claude's env).
  The server runs Python 3.9: no newer syntax.
- Feeders are redirected by a router dst-nat rule for their TCP 1883 traffic only; a DNS override broke the Air.
- **Air:** schedule lives only in polard (the Petlibro app can't reach it): local times in config, sent as UTC,
  re-sent at DST changes with a double-meal guard (`skipEndTime`), see `daemon/devices/air.py`.
  Protocol in `docs/API-air.md` (from a relay capture, kept outside the repo). Weekly plans like the Granary (PLAF103)
  in ethayer/petlibro-local. Unknown events get logged as `device_event` (hopper empty, jam … not seen yet).
  `systemd/polard-air-relay.service` stays in the repo for snooping the next device (install steps in its header).

## Repo
- Git repo in the folder `polard/`. Edit files here; no separate copies for deploying. `data/config.example.json` is the
  dummy config; the real config and all captures are gitignored.
- CI (`.github/workflows/`): `tests.yml` (unit tests 3.10–3.13 on ubuntu-latest and 3.9 on ubuntu-24.04, which still
  has a 3.9 build; shellcheck errors only; pushes `badges/tests.json` to the `badges` branch for the README badge),
  `firmware.yml` (ESP-IDF v6.0.1 build with the example site config).
- Icon: `docs/img/icon-violet.png` (Canva, Dave picked it 2026-12-16; corners cut at 15.7 % radius like Canva's;
  full-size originals in ../icon-drafts/high-res/), navy/cyan kept. polard serves `daemon/icons/` (favicon 32/64,
  apple-touch 180) from a fixed list `ICONS`.
- License GPL-3.0-or-later (Dave, 2026-12-16); vendored MIT files listed in `THIRD_PARTY_LICENSES.md`.

## Hard rules
- Never write `doorStuckCurrent` / `plateStuckCurrent` (motor anti-pinch protection). Never send NTP code 2030.
- Device credentials (`credentials.json`, the MQTT password) and `traffic.jsonl` stay private; never commit them.
  The same goes for logins, serials, domains, IPs and hoster/firewall details (see `CLAUDE.local.md`).
- Dave doesn't want artificial delays on manual opens.

## What we learned about firmware 2.0.38 (see docs/API.md)
- Plans are one-shot (date + UTC time), stored on the device, and survive reconnects and power cycles.
  Push = `WET_GRAIN_FEEDING_PLAN_SERVICE` with `plans: []` (clear), wait for its ack, then the list.
  **The device silently drops a list of 19 plans (2.7 KB); 3 plans work** → `max_plans` = 3, topped up after each feed.
- **A clear cancels a running feed** (lid closes). So: no plan pushes while a feed runs (from thaw = start − 35 min to
  end + 10 min), and Open is refused while the lid is open (`open_skipped`).
- Instant open = a one-off plan `planId 666666666` (feedNowState) after a clear, the same pair the app sends.
- The device reconnects every 30 min (`DEVICE_START`); not a reboot. Don't re-push plans on it unless they changed.
- `zeroState` TIMEOUT happens after the cat nudges the plate; feeds still work. Only a power cycle clears it.
  `DEVICE_RESUME_SERVICE` got no reply (untested with an active error). Error 2086 = plate stall (seen once).
- `GET_SOME_ATTR_SERVICE` answers `zeroState` (and plate) only; lid state comes from `WET_GRAIN_OUTPUT_EVENT` steps and
  `doorState` in `ATTR_PUSH_EVENT`.
- IR: `PET_DETECT_EVENT` NEAR/LEAVE and `MACHINE_INFRARED_EVENT` (raw beam; NEAR is the same signal with 2 s debounce).
  All seen only with the lid open. Visit stats merge gaps < 15 s; < 10 s = quick look.
- Log reports (`DEVICE_LOG_REPORT_EVENT`): `io:10` plate home sensor, `io:19` lid, `io:20` IR; `plate_adc` ~110–190 turning,
  > 400 = stall limit.

## Web UI (daemon/webui.html)
Light design: status strip, "Today" agenda with thaw steps, a dotted "now" line, per-meal visit bars with clickable visit
times, earlier meals (collapsed), cups at the opening, feeding windows (toggles only in Edit mode), manual control
(collapsed; rotate, duration chips + minutes, open/close/bell/reset), event log (collapsed, live toggle).
Stale-tab protection: config has a `rev`; saving with an old one returns 409.

## Open items
1. **Cat-detection camera (`camera/`, working end to end):** DFRobot DFR1154 PCB V1.1, built and flashed on Dave's Mac
   with ESP-IDF 6.0.1 (mqtt + cjson come from the registry there). RGB565 VGA → optional ROI crop → `cat_detect` 224
   model; NEAR/LEAVE retained on `polar/cam/presence` (LWT = LEAVE), JSON on `polar/cam/state`. LTR-308 shares the
   camera's I2C bus (port 1, GPIO 8/9, addr 0x53); IR LED GPIO 47 on LEDC timer 1. Web page on the home LAN only
   (Dave's choice): snapshot with boxes, settings in NVS, OTA upload with rollback. Secrets in
   `camera/main/site_config.h` (gitignored). Broker login `polarcam` via `scripts/add-camera-login.sh`.
   Case: MakerWorld model 1981916 (has a V1.1 remix).
2. **Camera pictures in polard (working; live view confirmed 2026-12-16):** Dave's decision: full frame, never in
   cleartext, over MQTT with TLS. Firmware 0.2.0 (`camera/main/photos.cpp`): photos on `polar/cam/photo` (arrival +
   every `photo_every_s` while present, max `photo_max`), live frames on `polar/cam/frame` while polard asks via
   `polar/cam/cmd/live` `{"seconds":N}`; refuses to send pictures unless the URI is `mqtts://`. Broker:
   `scripts/install-mqtt-tls.sh <domain>` → listener 8883 with Caddy's cert, daily `polard-mqtt-cert@<domain>.timer`;
   the hoster's firewall needs 8883 from the home IP. Re-run `install-acl.sh` with both feeder logins after ACL changes.
   polard: `daemon/camera.py`, photos in `/var/lib/polard/photos/<date>/`, `camera.keep_days` 30; UI: Camera card
   (latest/live) + "Cat photos" gallery. Why not embed the camera's LAN page: an HTTPS page can't load its http://
   image (mixed content, Basic auth on subresources, Chrome's local-network block). microSD on the board unused
   (SD only as a possible offline buffer later). Night picture brightness (`night_boost`) still to judge.
3. Stored cycle state with Stop/Resume; test plan push without the clear; remove debug logging (no longer needed:
   `device_event` now keeps the whole message, up to 4000 chars). Air: confirm hopper-empty / jam events when they
   happen (logged as `device_event`). Disk use is capped (events 180 d / 50 MB, photos 30 d / 2000 MB default,
   10 deploy backups).
4. **Only one feeder (Dave, 2026-12-12, later):** make a setup with just a Polar or just an Air work cleanly, the UI
   showing only that device (no switcher, no other view). The example config has both; check a one-device config end to
   end (UI, tests).
