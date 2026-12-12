"""What every PETLIBRO feeder needs from its "cloud", whatever the model.

All models seen so far (Polar PLAF109, Air PLAF108) share the topic scheme
dl/<MODEL>/<serial>/device/<kind>/post|sub, the NTP handshake, the HEARTBEAT and the
DEVICE_START / ATTR_PUSH events. A device class adds its own commands on top.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone

import protocol as p

LOG = logging.getLogger("polard")


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def hhmm(s):
    """'HH:MM' -> minutes after midnight (0 if malformed)."""
    try:
        h, m = s.split(":")
        return int(h) * 60 + int(m)
    except (ValueError, AttributeError):
        return 0


class Device:
    MODEL = ""            # MQTT model, e.g. "PLAF109"
    TYPE = ""             # config "type", e.g. "polar"
    DEFAULTS: dict = {}   # per-device config defaults
    CFG_KEYS: tuple = ()  # settings the web UI may read and change
    STATE_KEEP: tuple = ()  # state keys that survive a restart
    ONLINE_AFTER_S = 150  # offline when no heartbeat for this long

    def __init__(self, hub, dcfg: dict):
        self.hub = hub
        for k, v in self.DEFAULTS.items():
            dcfg.setdefault(k, json.loads(json.dumps(v)))   # deep copy of lists/dicts
        self.cfg = dcfg              # this device's entry in config["devices"] (edited in place)
        self.id = dcfg["id"]
        self.serial = dcfg["serial"]
        self.base = f"dl/{self.MODEL}/{self.serial}/device"
        self.lock = threading.RLock()
        self.state_path = hub.state_path(self.id)
        self.state = {"online": False, "rssi": None, "firmware": None, "hardware": None,
                      "mac": None, "last_seen": None}
        self.state.update(self.initial_state())
        self.state.update(hub.load_state(self.id))
        self.state["online"] = False
        self._last_heart = 0.0

    # ── hooks for subclasses ──
    def initial_state(self) -> dict:
        return {}

    def subscriptions(self) -> list[str]:
        return [f"{self.base}/+/post"]

    def on_connect(self):
        """Called after the broker connection is (re)established and topics are subscribed."""

    def on_message(self, kind: str, cmd: str, data: dict):
        """Held under self.lock. Everything except heartbeat and NTP."""

    def on_topic(self, topic: str, payload: bytes):
        """A subscribed topic outside the device's own (e.g. the camera). Not under self.lock."""

    def apply_config(self, newcfg: dict):
        raise ValueError("this device has no settings")

    def start(self):
        """Start the device's background threads (after the MQTT client runs)."""
        threading.Thread(target=self._watchdog, daemon=True, name=f"{self.id}-watchdog").start()

    # ── shared plumbing ──
    @property
    def tz(self):
        return self.hub.tz

    def log_event(self, etype, **data):
        self.hub.events.log(self.id, etype, **data)

    def read_events(self, limit=300, types=None):
        return self.hub.events.read(limit, types, dev=self.id)

    def _publish(self, kind, payload):
        payload.setdefault("ts", p.now_ms())
        self.hub.publish(f"{self.base}/{kind}/sub", json.dumps(payload))
        LOG.debug("%s -> %s %s", self.id, kind, payload)

    def _save_state(self):
        with self.lock:
            keep = {k: self.state[k] for k in self.STATE_KEEP if self.state.get(k) is not None}
        save_json(self.state_path, keep)

    def handle(self, kind: str, data: dict):
        """A message from the device (topic .../<kind>/post)."""
        cmd = data.get("cmd", "")
        LOG.debug("%s <- %s %s", self.id, kind, data)
        with self.lock:
            self.state["last_seen"] = datetime.now(timezone.utc).isoformat()
            if kind == "heart" and cmd == "HEARTBEAT":
                self._last_heart = time.time()
                if data.get("temperature") is not None:
                    self.state["temperature"] = round(float(data["temperature"]), 1)
                self.state["rssi"] = data.get("rssi")
                self.state["online"] = True
            elif kind == "ntp" and cmd == "NTP":
                self._publish("ntp", self.ntp_reply(data))
            else:
                self.on_message(kind, cmd, data)
        self._save_state()

    def ntp_reply(self, data):
        reply = p.ntp_reply(data.get("msgId", ""), self.tz)
        # the cloud sets calibrationTag only when the device clock was off (seen: 190 s and
        # 377 s -> true, 0.4 s and 1.1 s -> false); it means "I corrected your clock"
        try:
            drift = abs(p.now_ms() - int(data.get("ts")))
        except (TypeError, ValueError):
            drift = 10 ** 9
        reply["calibrationTag"] = drift > 10_000
        return reply

    def _watchdog(self):
        while True:
            time.sleep(15)
            with self.lock:
                alive = self._last_heart and (time.time() - self._last_heart) < self.ONLINE_AFTER_S
                if bool(alive) != self.state["online"]:
                    self.state["online"] = bool(alive)
                    self.log_event("online" if alive else "offline")

    # ── web API ──
    def status(self) -> dict:
        with self.lock:
            st = dict(self.state)
        st.update(dev=self.id, type=self.TYPE, serial=self.serial, timezone=self.hub.cfg["timezone"],
                  now=datetime.now(self.tz).strftime("%Y-%m-%d %H:%M:%S"))
        return st

    def config_view(self) -> dict:
        view = {k: self.cfg.get(k) for k in self.CFG_KEYS}
        if "timezone" in self.CFG_KEYS:
            view["timezone"] = self.hub.cfg["timezone"]
        return view

    def config_rev(self) -> str:
        """Fingerprint of the settings the web UI edits; a page saving with an older one is stale."""
        import hashlib
        blob = json.dumps(self.config_view(), sort_keys=True)
        return hashlib.sha1(blob.encode()).hexdigest()[:12]

    def control(self, action: str, body: dict):
        raise ValueError("unknown action")
