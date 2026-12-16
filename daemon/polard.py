#!/usr/bin/env python3
"""
polard — a tiny local "cloud" for PETLIBRO feeders.

It plays the part of the Petlibro cloud over your own Mosquitto broker: it answers the
devices' NTP requests (without which plans never run), echoes the events the firmware
expects, writes feeding plans, and exposes manual control + status + an event log over a
small web UI. One MQTT connection serves all configured devices; devices/ holds one class
per model.

The Polar's wire protocol lives in protocol.py, vendored verbatim from
sweidinger/ha-polar-local (MIT).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

from camera import Camera
from devices import DEVICE_TYPES
from devices.base import load_json, save_json

LOG = logging.getLogger("polard")
HERE = os.path.dirname(os.path.abspath(__file__))

GLOBAL_DEFAULTS = {
    "mqtt_host": "mosquitto",
    "mqtt_port": 1883,
    "mqtt_user": "polard",
    "mqtt_pass": "",
    "timezone": "Europe/Berlin",
    "web_host": "127.0.0.1",
    "web_port": 8080,
    "web_password": "",          # if set, the web UI requires it (HTTP Basic, any username)
    # cat camera pictures (camera.py); "topic_prefix": "" turns it off. Photos in <state dir>/photos/
    "camera": {"topic_prefix": "polar/cam", "keep_days": 30, "max_mb": 2000},
    "events_keep_days": 180,     # event log: older events are deleted (visit stats need up to 60 days)
    "events_max_mb": 50,         # … and it never grows past this
    "devices": [],
}

CONFIG_PATH = os.environ.get("POLARD_CONFIG", "/data/config.json")
STATE_DIR = os.environ.get("POLARD_STATE_DIR") or os.path.dirname(CONFIG_PATH)   # state-<device>.json
EVENTS_PATH = os.environ.get("POLARD_EVENTS", "/data/events.jsonl")


class EventLog:
    """events.jsonl, one JSON object per line, each with "dev" (the device id).
    Trimmed at most once an hour: events older than keep_days go, and if the file is still over
    max_mb, the oldest go until it is at 80 % of that."""

    def __init__(self, path, keep_days=180, max_mb=50):
        self.path = path
        self.keep_days = keep_days
        self.max_bytes = int(max_mb * 1024 * 1024)
        self.lock = threading.Lock()
        self._last_trim = 0.0

    def log(self, dev, etype, **data):
        rec = {"t": int(time.time()), "dev": dev, "type": etype, **data}
        with self.lock:
            with open(self.path, "a") as f:
                f.write(json.dumps(rec) + "\n")
        LOG.info("event %s %s %s", dev, etype, data)
        self.trim()

    @staticmethod
    def _t(line):
        try:
            return int(json.loads(line).get("t", 0))
        except (ValueError, AttributeError, TypeError):
            return 0

    def trim(self, now=None, force=False):
        now = now or time.time()
        if not force and now - self._last_trim < 3600:
            return
        self._last_trim = now
        cutoff = now - self.keep_days * 86400
        with self.lock:
            try:
                size = os.path.getsize(self.path)
                with open(self.path) as f:
                    first = f.readline()
            except FileNotFoundError:
                return
            if size <= self.max_bytes and self._t(first) >= cutoff:
                return                    # nothing to do (the common case: no full read)
            with open(self.path) as f:
                lines = f.readlines()
            keep = [ln for ln in lines if self._t(ln) >= cutoff]
            total = sum(len(ln.encode()) for ln in keep)
            drop = 0
            if total > self.max_bytes:
                while drop < len(keep) and total > self.max_bytes * 0.8:
                    total -= len(keep[drop].encode())
                    drop += 1
            keep = keep[drop:]
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                f.writelines(keep)
            os.replace(tmp, self.path)
        LOG.info("event log trimmed: %d of %d events kept", len(keep), len(lines))

    def read(self, limit=300, types=None, dev=None):
        try:
            with self.lock, open(self.path) as f:
                lines = f.readlines()
        except FileNotFoundError:
            return []
        out = []
        for line in reversed(lines):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if dev and r.get("dev") != dev:
                continue
            if types and r.get("type") not in types:
                continue
            out.append(r)
            if len(out) >= limit:
                break
        return out


class Hub:
    """Config, the one MQTT connection, the event log, and the devices."""

    def __init__(self, cfg, config_path=CONFIG_PATH, state_dir=STATE_DIR, events_path=EVENTS_PATH,
                 client=None):
        self.cfg = cfg
        self.config_path = config_path
        self.state_dir = state_dir or "."
        self.tz = ZoneInfo(cfg["timezone"])
        self.cfg_lock = threading.Lock()
        self.events = EventLog(events_path, keep_days=cfg.get("events_keep_days", 180),
                               max_mb=cfg.get("events_max_mb", 50))
        self.devices = {}
        for dcfg in cfg["devices"]:
            cls = DEVICE_TYPES.get(dcfg.get("type"))
            if not cls:
                raise SystemExit(f"unknown device type {dcfg.get('type')!r} in config.json")
            if dcfg["id"] in self.devices:
                raise SystemExit(f"device id {dcfg['id']!r} is used twice in config.json")
            self.devices[dcfg["id"]] = cls(self, dcfg)
        if "camera" not in cfg:
            cfg["camera"] = json.loads(json.dumps(GLOBAL_DEFAULTS["camera"]))
        ccfg = cfg["camera"] if isinstance(cfg["camera"], dict) else {}
        ccfg.setdefault("topic_prefix", "polar/cam")   # off only with "topic_prefix": "" (or "camera": null)
        self.camera = (Camera(self, ccfg, os.path.join(self.state_dir, "photos"))
                       if isinstance(cfg["camera"], dict) and ccfg["topic_prefix"] else None)
        first = next(iter(self.devices.values()))
        self.client = client or self._make_client(f"polard-{first.serial}")

    def _make_client(self, client_id):
        import paho.mqtt.client as mqtt
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        if self.cfg.get("mqtt_user"):
            c.username_pw_set(self.cfg["mqtt_user"], self.cfg.get("mqtt_pass", ""))
        c.on_connect = self._on_connect
        c.on_message = self._on_message
        return c

    # ── files ──
    def state_path(self, dev_id):
        return os.path.join(self.state_dir, f"state-{dev_id}.json")

    def load_state(self, dev_id):
        return load_json(self.state_path(dev_id), {})

    def save_config(self):
        with self.cfg_lock:
            save_json(self.config_path, self.cfg)

    def set_timezone(self, name):
        self.tz = ZoneInfo(name)
        self.cfg["timezone"] = name

    # ── MQTT ──
    def start(self):
        while True:
            try:
                self.client.connect(self.cfg["mqtt_host"], int(self.cfg["mqtt_port"]), keepalive=30)
                break
            except OSError as e:
                LOG.warning("broker not ready (%s), retrying in 3s", e)
                time.sleep(3)
        self.client.loop_start()
        for d in self.devices.values():
            d.start()

    def publish(self, topic, payload):
        self.client.publish(topic, payload, qos=0)

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        LOG.info("connected to broker (%s)", reason_code)
        for d in self.devices.values():
            for t in d.subscriptions():
                client.subscribe(t, qos=1 if t.startswith("dl/") else 0)
            d.on_connect()
        if self.camera:
            for t in self.camera.subscriptions():
                client.subscribe(t, qos=0)

    def _on_message(self, client, userdata, msg):
        self.route(msg.topic, msg.payload, msg.retain)

    def route(self, topic, payload: bytes, retain=False):
        """Hand a message to its device: device topics by their dl/<model>/<serial>/device
        prefix, the camera's pictures to self.camera, other subscribed topics (camera presence)
        by exact match."""
        if self.camera and self.camera.handles(topic):
            try:
                self.camera.on_message(topic, payload, retain)
            except OSError as e:
                LOG.error("camera: %s", e)
            return
        for d in self.devices.values():
            if topic.startswith(d.base + "/"):
                if retain:
                    return
                try:
                    data = json.loads(payload)
                except ValueError:
                    return
                if isinstance(data, dict):
                    d.handle(topic.rsplit("/", 2)[-2], data)
                return
        for d in self.devices.values():
            if topic in d.subscriptions():
                d.on_topic(topic, payload)


# ── web UI ──
# the only files served besides webui.html (fixed list, so no path from the URL reaches the disk)
ICONS = {f"/icons/{n}" for n in ("favicon-32.png", "favicon-64.png", "apple-touch-icon.png")}


def make_handler(hub):
    html_path = os.path.join(HERE, "webui.html")
    from urllib.parse import urlparse, parse_qs

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _auth_ok(self):
            pw = hub.cfg.get("web_password")
            if not pw:
                return True
            import base64
            h = self.headers.get("Authorization", "")
            if h.startswith("Basic "):
                try:
                    _, got = base64.b64decode(h[6:]).decode().split(":", 1)
                    return got == pw
                except Exception:
                    return False
            return False

        def _deny(self):
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="polard"')
            self.end_headers()

        def _json(self, obj, status=200):
            body = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _jpeg(self, body, cache="no-store"):
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(body)

        def _camera_get(self, path):
            cam = hub.camera
            if cam is None:
                return self._json({"error": "no camera configured"}, 404)
            if path == "/api/cam":
                return self._json(cam.status())
            if path == "/api/cam/photos":
                date = self._query().get("date", [""])[0]
                return self._json({"date": date, "photos": cam.photos(date)})
            if path == "/api/cam/frame.jpg":
                f = cam.live_frame()
                return self._jpeg(f) if f else self._json({"error": "no live frame"}, 404)
            if path.startswith("/api/cam/photo/"):
                p = cam.photo_path(path[len("/api/cam/photo/"):])
                if not p:
                    return self._json({"error": "not found"}, 404)
                with open(p, "rb") as f:
                    return self._jpeg(f.read(), "private, max-age=31536000, immutable")
            return self._json({"error": "not found"}, 404)

        def _body(self):
            n = int(self.headers.get("Content-Length", 0))
            try:
                return json.loads(self.rfile.read(n)) if n else {}
            except ValueError:
                return {}

        def _query(self):
            return parse_qs(urlparse(self.path).query)

        def _device(self):
            """The device named by ?dev=<id>; without it the first one (the Polar)."""
            want = self._query().get("dev", [""])[0]
            if not want:
                return next(iter(hub.devices.values()))
            return hub.devices.get(want)

        def do_GET(self):
            if not self._auth_ok():
                return self._deny()
            path = self.path.split("?")[0]
            if path == "/":
                try:
                    with open(html_path, "rb") as f:
                        body = f.read()
                except FileNotFoundError:
                    body = b"webui.html missing"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if path in ICONS:
                try:
                    with open(os.path.join(HERE, "icons", path[len("/icons/"):]), "rb") as f:
                        body = f.read()
                except OSError:
                    return self._json({"error": "not found"}, 404)
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "max-age=86400")
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/devices":
                return self._json([{"id": d.id, "type": d.TYPE, "serial": d.serial,
                                    "name": d.cfg.get("name") or d.TYPE.capitalize()}
                                   for d in hub.devices.values()])
            if path == "/api/cam" or path.startswith("/api/cam/"):
                return self._camera_get(path)
            dev = self._device()
            if dev is None:
                return self._json({"error": "unknown device"}, 404)
            if path == "/api/status":
                self._json(dev.status())
            elif path == "/api/config":
                self._json({**dev.config_view(), "rev": dev.config_rev()})
            elif path == "/api/visits":
                if not hasattr(dev, "visits"):
                    return self._json({"error": "no visit stats for this device"}, 404)
                try:
                    days = max(1, min(60, int(self._query().get("days", ["7"])[0])))
                except ValueError:
                    days = 7
                self._json(dev.visits(days))
            elif path == "/api/events":
                q = self._query()
                types = q.get("type", [""])[0]
                limit = int(q.get("limit", ["300"])[0])
                self._json(dev.read_events(limit, types.split(",") if types else None))
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self):
            if not self._auth_ok():
                return self._deny()
            path = self.path.split("?")[0]
            if path == "/api/cam/live":
                if hub.camera is None:
                    return self._json({"ok": False, "error": "no camera configured"}, 404)
                hub.camera.request_live()
                return self._json({"ok": True})
            dev = self._device()
            if dev is None:
                return self._json({"error": "unknown device"}, 404)
            b = self._body()
            if path == "/api/config":
                if b.get("rev") and b["rev"] != dev.config_rev():
                    # saved from a tab opened before someone else changed the settings
                    return self._json({"ok": False, "stale": True, "error":
                                       "Settings were changed elsewhere since this page loaded. "
                                       "Reload to see them; nothing was saved."}, 409)
                b.pop("rev", None)
                try:
                    dev.apply_config(b)
                except ValueError as e:
                    return self._json({"ok": False, "error": str(e)}, 400)
                self._json({"ok": True, "rev": dev.config_rev()})
            elif path == "/api/control":
                try:
                    dev.control(b.get("action"), b)
                except Exception as e:
                    return self._json({"ok": False, "error": str(e)}, 400)
                self._json({"ok": True})
            else:
                self._json({"error": "not found"}, 404)

    return Handler


def load_config():
    cfg = load_json(CONFIG_PATH, {})
    for k, v in GLOBAL_DEFAULTS.items():
        cfg.setdefault(k, json.loads(json.dumps(v)))
    for k in ("MQTT_HOST", "MQTT_PORT", "MQTT_USER", "MQTT_PASS", "WEB_PASSWORD", "WEB_HOST", "WEB_PORT"):
        if os.environ.get(k):
            cfg[k.lower()] = os.environ[k]
    if not cfg["devices"]:
        raise SystemExit("no devices in config.json (add one with id, type and serial)")
    for d in cfg["devices"]:
        if not d.get("serial") or not d.get("id"):
            raise SystemExit(f"device {d!r} in config.json needs an 'id' and a 'serial' (= MQTT client_id)")
    return cfg


def main():
    logging.basicConfig(level=os.environ.get("LOGLEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config()
    hub = Hub(cfg)
    hub.save_config()             # writes missing defaults into config.json
    hub.start()
    server = ThreadingHTTPServer((cfg["web_host"], int(cfg["web_port"])), make_handler(hub))
    LOG.info("web UI on http://%s:%s  (tz %s, devices: %s)", cfg["web_host"], cfg["web_port"], cfg["timezone"],
             ", ".join(f"{d.id} {d.MODEL} {d.serial}" for d in hub.devices.values()))
    server.serve_forever()


if __name__ == "__main__":
    main()
