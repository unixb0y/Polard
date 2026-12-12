# polard-cam — cat detection camera

ESP-IDF firmware for the **DFRobot DFR1154 ESP32-S3 AI Camera (PCB V1.1)**. It runs Espressif's
`cat_detect` model (`espdet_pico_224_224_cat`, ~120 ms per frame) on the camera image and tells
polard over MQTT when the cat is at the feeder, also with the lid closed.

## What it does

- **Presence → polard:** `polar/cam/presence` = `NEAR` / `LEAVE` (retained). `NEAR` after
  `near_frames` cat frames in a row, `LEAVE` after `leave_s` seconds without one. The MQTT Last Will
  is `LEAVE`, so if the camera drops off, polard doesn't keep a stale "cat present".
- **Status:** `polar/cam/state`, a JSON object (score, box, fps, lux, IR, RSSI, IP), retained,
  every 30 s and on each change.
- **IR at night:** the LTR-308 light sensor switches the 940 nm IR LED on below `ir_on_lux` and off
  above `ir_off_lux`. While it's on, the camera checks the room light once a minute with the LED
  briefly off, so its own reflection can't keep it on. While IR is on, the model gets a grayscale
  image (the IR picture has no real colour anyway).
- **Web page (home network only):** `http://polard-cam/` (or its IP) shows a snapshot with the
  detection boxes, the live status and the settings, and takes firmware updates. It's behind the
  login from `site_config.h`.
  - **Snapshot boxes:** blue = region of interest, red = counts as cat, yellow = seen but below the
    threshold.
- **Settings without reflashing:** threshold, debounce, region of interest, IR mode/thresholds/
  brightness, flip/mirror. They're stored on the camera and active right away.
- **Updates over Wi-Fi with rollback:** if new firmware doesn't get the camera and Wi-Fi up within
  2 minutes, the next restart goes back to the previous one.

## Setup

1. **Broker login** (on the server, from the repo's `scripts/`):
   `sudo scripts/add-camera-login.sh '<a-new-password>'` adds the user `polarcam`.
2. **Site config:** `cp main/site_config.example.h main/site_config.h` and fill in Wi-Fi, the
   VPS address, the `polarcam` password and a web login. The file is gitignored.
3. **Build and flash** (ESP-IDF 5.4 or newer, including 6.x; the first build downloads the camera driver,
   esp-dl and the model):
   ```
   cd camera
   idf.py set-target esp32s3      # once
   idf.py build
   idf.py -p /dev/cu.usbmodem* flash monitor
   ```
   If flashing doesn't start, hold **BOOT**, tap **RST**, let go of BOOT, and try again.
4. **Check the log:**
   - **Camera:** `camera sensor PID 0x3660` (OV3660).
   - **Model:** `cat_detect model loaded`.
   - **Light sensor:** `LTR-308 ready`.
   - **Network:** `Wi-Fi up, IP …`, then `MQTT connected`.
   - **On the server:** `mosquitto_sub -u polard -P … -t 'polar/cam/#' -v` should show the
     state messages.
5. **Later updates over Wi-Fi:** use the web page's upload box, or run
   `curl -u admin:<pass> --data-binary @build/polard-cam.bin http://polard-cam/update`.

## Mounting

The model learned from ordinary photos of cats, mostly taken from the side at cat height or
slightly above. A wall mount looking from the side matches that well. Top-down views are the
weak spot.

- **Height:** about 20–40 cm, tilted slightly down, so the cat's head and body at the bowl are in
  profile or three-quarter view.
- **Distance:** the model sees 224×224 pixels, and the 160° lens makes everything small. A cat
  should cover about a fifth of the image width or more, which means roughly 0.5–1 m from the
  feeder. Farther away, use the region of interest: set `roi_*` to the area around the feeder
  (in 640×480 frame pixels) and the model gets only that crop, so the cat appears bigger.
- **Light:** no window or lamp behind the feeder in the image (backlight makes a dark silhouette).
  The IR LED reaches about 1 m usefully.
- **Region of interest:** besides making the cat bigger, a region around the feeder means a cat
  passing in the background doesn't count as "at the feeder".

**Tuning:** watch the snapshot with auto refresh while the cat eats.
- **Missed visits:** if the red boxes come and go, lower `score` a little or raise `leave_s`.
- **False alarms:** if things other than the cat get boxes, raise `score`.

## Troubleshooting

- **Frame errors in the log** (`FB-OVF`, `NO-EOI`): RGB565 at 640×480 is a lot of data for the
  camera bus. In `main/board.h`, set `CAM_FRAMESIZE` to `FRAMESIZE_HVGA` (480×320) or
  `FRAMESIZE_QVGA` (320×240) and `FRAME_W`/`FRAME_H` to match.
- **Strange colours in the snapshot:** the sensor has no IR-cut filter, so a pink tint by day is
  normal.
- **`LTR-308 not found`:** IR auto mode keeps the LED off. Set `ir_mode` to 1 (on) or 2 (off) by
  hand, and tell Claude the part ID from the log.

## Files

```
main/board.h          pins (from DFRobot's CameraWebServer example), frame size, version
main/detector.cpp     camera capture, model, NEAR/LEAVE logic, annotated snapshots
main/light.cpp        LTR-308 + IR LED
main/net.cpp          Wi-Fi, MQTT
main/web.cpp          web page, settings, firmware upload
main/settings.cpp     runtime settings in NVS
main/status.cpp       status JSON (MQTT + web)
partitions.csv        16 MB, two app slots for updates
sdkconfig.defaults    octal PSRAM, 240 MHz, shared I2C bus, rollback
```
