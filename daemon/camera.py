"""The cat camera's pictures (camera/ firmware, sent over MQTT with TLS).

  <prefix>/photo     JPEG on arrival and while the cat stays -> saved as photos/<YYYY-MM-DD>/<HH-MM-SS>.jpg
  <prefix>/frame     JPEG, ~1/s while someone watches the live view -> kept in memory only
  <prefix>/state     the camera's JSON status (retained) -> online, IP, IR …
  <prefix>/cmd/live  polard -> camera: {"seconds": N} = send live frames for N more seconds

Presence (<prefix>/presence) belongs to the Polar device (devices/polar.py), not here.
Photos older than keep_days are deleted (whole days), and if they still take more than max_mb, the
oldest days go too (never today).
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
from datetime import datetime, timedelta

LOG = logging.getLogger("polard")

DEFAULTS = {"topic_prefix": "polar/cam", "keep_days": 30, "max_mb": 2000}
MAX_JPEG = 3 * 1024 * 1024
FRAME_FRESH_S = 6        # a live frame older than this is not shown
LIVE_S = 45              # one request keeps the camera sending this long; the UI repeats it while open
STATE_FRESH_S = 90       # the camera sends its state every 30 s
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})/(\d{2}-\d{2}-\d{2}(?:-\d{1,3})?\.jpg)$")


def is_jpeg(b: bytes) -> bool:
    return len(b) > 4 and b[:2] == b"\xff\xd8"


class Camera:
    def __init__(self, hub, ccfg: dict, photo_dir: str):
        for k, v in DEFAULTS.items():
            ccfg.setdefault(k, v)
        self.hub = hub
        self.cfg = ccfg
        self.prefix = ccfg["topic_prefix"].rstrip("/")
        self.dir = photo_dir
        self.lock = threading.Lock()
        self.frame = None            # (time, jpeg bytes)
        self.state = None            # last JSON state
        self.state_t = 0.0           # when a live (not retained) state arrived
        self._last_live_req = 0.0
        self._last_prune = 0.0

    # ── MQTT ──
    def subscriptions(self):
        return [f"{self.prefix}/{t}" for t in ("photo", "frame", "state")]

    def handles(self, topic):
        return topic in self.subscriptions()

    def on_message(self, topic, payload: bytes, retain=False):
        kind = topic.rsplit("/", 1)[-1]
        if kind == "state":
            try:
                st = json.loads(payload)
            except ValueError:
                return
            if isinstance(st, dict):
                with self.lock:
                    self.state = st
                    if not retain:
                        self.state_t = time.time()
            return
        if retain or not is_jpeg(payload) or len(payload) > MAX_JPEG:
            return                   # a retained picture would be saved again on every reconnect
        if kind == "photo":
            self.save_photo(payload)
        elif kind == "frame":
            with self.lock:
                self.frame = (time.time(), bytes(payload))

    def request_live(self, seconds=LIVE_S):
        """Ask the camera for live frames. Several open tabs ask often; pass on at most every 5 s."""
        now = time.time()
        with self.lock:
            if now - self._last_live_req < 5:
                return
            self._last_live_req = now
        self.hub.publish(f"{self.prefix}/cmd/live", json.dumps({"seconds": int(seconds)}))

    # ── photos on disk ──
    def save_photo(self, jpeg: bytes, when: float | None = None) -> str:
        dt = datetime.fromtimestamp(when or time.time(), self.hub.tz)
        day = dt.strftime("%Y-%m-%d")
        stem = dt.strftime("%H-%M-%S")
        with self.lock:
            d = os.path.join(self.dir, day)
            os.makedirs(d, exist_ok=True)
            name, n = f"{stem}.jpg", 1
            while os.path.exists(os.path.join(d, name)):
                n += 1
                name = f"{stem}-{n}.jpg"
            tmp = os.path.join(d, "." + name + ".tmp")
            with open(tmp, "wb") as f:
                f.write(jpeg)
            os.replace(tmp, os.path.join(d, name))
        LOG.info("camera photo %s/%s (%d bytes)", day, name, len(jpeg))
        self.prune()
        return f"{day}/{name}"

    def prune(self, now: float | None = None, force=False):
        """Delete whole days older than keep_days (checked at most once an hour)."""
        now = now or time.time()
        if not force and now - self._last_prune < 3600:
            return
        self._last_prune = now
        keep = int(self.cfg.get("keep_days") or 0)
        today = datetime.fromtimestamp(now, self.hub.tz)
        days = self.days()                                   # newest first
        if keep > 0:
            oldest = (today - timedelta(days=keep)).strftime("%Y-%m-%d")
            for day in [d for d in days if d["date"] < oldest]:
                self._delete_day(day["date"], f"older than {keep} days")
            days = [d for d in days if d["date"] >= oldest]
        limit = float(self.cfg.get("max_mb") or 0) * 1024 * 1024
        if limit > 0:
            sizes = {d["date"]: self._day_bytes(d["date"]) for d in days}
            total = sum(sizes.values())
            for day in reversed(days):                       # oldest first
                if total <= limit or day["date"] == today.strftime("%Y-%m-%d"):
                    break
                self._delete_day(day["date"], f"photos over {self.cfg['max_mb']} MB")
                total -= sizes[day["date"]]

    def _day_bytes(self, date):
        d = os.path.join(self.dir, date)
        return sum(os.path.getsize(os.path.join(d, f)) for f in os.listdir(d))

    def _delete_day(self, date, why):
        shutil.rmtree(os.path.join(self.dir, date), ignore_errors=True)
        LOG.info("camera photos of %s deleted (%s)", date, why)

    def days(self):
        """[{date, count}], newest first."""
        try:
            names = os.listdir(self.dir)
        except FileNotFoundError:
            return []
        out = []
        for n in sorted(names, reverse=True):
            if DATE_RE.match(n) and os.path.isdir(os.path.join(self.dir, n)):
                count = sum(1 for f in os.listdir(os.path.join(self.dir, n)) if NAME_RE.match(f"{n}/{f}"))
                if count:
                    out.append({"date": n, "count": count})
        return out

    def photos(self, date: str):
        """Photos of one day, oldest first: [{name, t}] (t = unix seconds)."""
        if not DATE_RE.match(date or ""):
            return []
        d = os.path.join(self.dir, date)
        try:
            # 18-04-12.jpg, 18-04-12-2.jpg, … 18-04-12-10.jpg in the order they were taken
            files = sorted(os.listdir(d), key=lambda f: (f[:8], int(f[9:-4]) if f[8:9] == "-" and f[9:-4].isdigit() else 1))
        except FileNotFoundError:
            return []
        out = []
        for f in files:
            m = NAME_RE.match(f"{date}/{f}")
            if not m:
                continue
            hh, mm, ss = (int(x) for x in f[:8].split("-"))
            y, mo, da = (int(x) for x in date.split("-"))
            t = datetime(y, mo, da, hh, mm, ss, tzinfo=self.hub.tz).timestamp()
            out.append({"name": f"{date}/{f}", "t": int(t)})
        return out

    def photo_path(self, name: str):
        """Path of a stored photo, or None (only names of the form <date>/<time>.jpg)."""
        if not NAME_RE.match(name or ""):
            return None
        p = os.path.join(self.dir, *name.split("/"))
        return p if os.path.isfile(p) else None

    # ── for the web UI ──
    def live_frame(self):
        with self.lock:
            if self.frame and time.time() - self.frame[0] < FRAME_FRESH_S:
                return self.frame[1]
        return None

    def status(self):
        days = self.days()
        latest = None
        if days:
            ph = self.photos(days[0]["date"])
            latest = ph[-1] if ph else None
        with self.lock:
            st = dict(self.state or {})
            online = time.time() - self.state_t < STATE_FRESH_S
            live = bool(self.frame and time.time() - self.frame[0] < FRAME_FRESH_S)
        return {"online": online, "cat": st.get("cat"), "ir": st.get("ir"), "ip": st.get("ip"),
                "fw": st.get("fw"), "rssi": st.get("rssi"), "latest": latest, "days": days[:60],
                "live": live, "keep_days": self.cfg.get("keep_days")}
