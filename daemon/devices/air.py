"""PETLIBRO Air WiFi (PLAF108) dry food feeder: weekly plans, feed now, light, battery, hopper.

Protocol from the 2026-12-12 relay capture, see docs/API-air.md. Plans are kept here in local
time and sent in UTC; the firmware does not move them at a DST change (petlibro-local,
docs/feeding-plan-dst.md), so polard re-sends them with the new offset and guards against a
double meal when the clocks go back.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

import protocol as p

from .base import Device, hhmm

LOG = logging.getLogger("polard")

MAX_PORTIONS = 10
FIRST_OWN_PLAN_ID = 90000001
RESEND_AFTER_S = 300      # plan list not acknowledged: send again after 5 min ...
RESEND_MAX = 24           # ... at most 24 times (2 h); the feeder also gets them at its next start
POWER = {1: "no battery", 2: "battery", 3: "mains"}


# ── pure helpers (unit tested) ──
def utc_offset_min(tz, at: datetime) -> int:
    return int(at.astimezone(tz).utcoffset().total_seconds() // 60)


def to_wire(plan: dict, offset_min: int, skip_until_ms: int | None = None) -> dict:
    """One plan from config (local time, local weekdays Mon=1..Sun=7) as the feeder wants it:
    UTC time and UTC weekdays. A time that moves across midnight moves its weekdays too."""
    m = hhmm(plan["time"]) - offset_min
    shift = 0
    if m < 0:
        m, shift = m + 1440, -1
    elif m >= 1440:
        m, shift = m - 1440, 1
    days = sorted({(d - 1 + shift) % 7 + 1 for d in plan["days"]})
    w = {"planId": int(plan["id"]), "executionTime": f"{m // 60:02d}:{m % 60:02d}", "repeatDay": days,
         "enableAudio": bool(plan.get("chime", True)), "audioTimes": int(plan.get("audio_times", 2)),
         "grainNum": int(plan["portions"]), "syncTime": int(plan.get("sync", 0))}
    if skip_until_ms:
        w["skipEndTime"] = int(skip_until_ms)
    return w


def next_run(wire: dict, after: datetime) -> datetime:
    """Next time (UTC) after ``after`` at which a wire plan runs."""
    h, m = divmod(hhmm(wire["executionTime"]), 60)
    day = after.astimezone(timezone.utc).date()
    for k in range(9):
        d = day + timedelta(days=k)
        if d.isoweekday() in wire["repeatDay"]:
            t = datetime(d.year, d.month, d.day, h, m, tzinfo=timezone.utc)
            if t > after:
                return t
    raise ValueError("plan without weekdays")


def dst_effects(plans: list, old_off: int, new_off: int, now: datetime):
    """What re-sending the plans with a new UTC offset does to the next meals.

    Clocks back (new_off < old_off): the same local time is later in UTC. A meal whose old UTC
    time has already passed (or is under 2 min away) but whose new one hasn't would run twice:
    returns {planId: skip_until_ms} for those. Clocks forward: a meal whose new UTC time has
    already passed but whose old one hasn't is lost; returns those plan ids as ``missed``."""
    skips, missed = {}, []
    delta = timedelta(minutes=old_off - new_off)
    for plan in plans:
        if not plan.get("enabled", True) or not plan.get("days"):
            continue
        if new_off < old_off:
            new_t = next_run(to_wire(plan, new_off), now)
            if new_t - delta <= now + timedelta(minutes=2):
                skips[int(plan["id"])] = int((new_t + timedelta(minutes=1)).timestamp() * 1000)
        elif new_off > old_off:
            old_t = next_run(to_wire(plan, old_off), now)
            if old_t + delta <= now:      # delta is negative here
                missed.append(int(plan["id"]))
    return skips, missed


def normalize_plans(new: list, old: list, now_ms: int) -> list:
    """Validate plans from the web UI; keep ids, give new plans an id, bump ``sync`` on change."""
    if not isinstance(new, list) or len(new) > 20:
        raise ValueError("plans must be a list of at most 20 entries")
    by_id = {int(x["id"]): x for x in old if "id" in x}
    next_id = max([FIRST_OWN_PLAN_ID - 1, *by_id]) + 1
    out = []
    for x in new:
        t = str(x.get("time", ""))
        if len(t) != 5 or t[2] != ":" or not (0 <= hhmm(t) < 1440) or t != f"{hhmm(t) // 60:02d}:{hhmm(t) % 60:02d}":
            raise ValueError(f"time must be HH:MM, got {t!r}")
        portions = int(x.get("portions", 0))
        if not 1 <= portions <= MAX_PORTIONS:
            raise ValueError(f"portions must be 1..{MAX_PORTIONS}")
        days = sorted({int(d) for d in x.get("days", [])})
        if not days or not all(1 <= d <= 7 for d in days):
            raise ValueError("pick at least one weekday")
        plan = {"time": t, "portions": portions, "days": days, "enabled": bool(x.get("enabled", True)),
                "chime": bool(x.get("chime", True)), "audio_times": int(x.get("audio_times", 2))}
        prev = by_id.get(int(x["id"])) if x.get("id") is not None else None
        if prev:
            plan["id"] = int(prev["id"])
            same = all(prev.get(k) == plan[k] for k in ("time", "portions", "days", "enabled", "chime", "audio_times"))
            plan["sync"] = prev.get("sync", now_ms) if same else now_ms
        else:
            plan["id"], plan["sync"] = next_id, now_ms
            next_id += 1
        out.append(plan)
    times = [(pl["time"], tuple(pl["days"])) for pl in out if pl["enabled"]]
    if len(times) != len(set(times)):
        raise ValueError("two meals at the same time")
    return sorted(out, key=lambda pl: pl["time"])


class Air(Device):
    MODEL = "PLAF108"
    TYPE = "air"
    ONLINE_AFTER_S = 300      # heartbeat every 2 min
    DEFAULTS = {
        "name": "Air",
        "plans": [],          # [{id, time "HH:MM" local, portions, days [1..7 local, Mon=1], enabled, chime, sync}]
        "light_start": "08:00", "light_end": "20:00",   # what the app sends with the light switch (local)
        "feed_portions": 1,
    }
    CFG_KEYS = ("timezone", "plans", "feed_portions")
    STATE_KEEP = ("firmware", "hardware", "mac", "battery", "power", "battery_state", "food_ok", "light",
                  "last_feed", "plans_acked", "pushed_offset", "skips", "pending_push")

    def __init__(self, hub, dcfg):
        super().__init__(hub, dcfg)
        # feed events of the last two days, for today's agenda without re-reading the log each poll
        since = time.time() - 2 * 86400
        self._feeds = [e for e in reversed(self.read_events(500, ["feed"])) if e["t"] >= since]

    def initial_state(self):
        return {"battery": None, "power": None, "battery_state": None, "food_ok": None, "light": None,
                "motor_state": None, "feeding": None, "last_feed": None, "plans_acked": False,
                "pushed_offset": None, "skips": {}, "pending_push": None}

    def start(self):
        super().start()
        threading.Thread(target=self._scheduler, daemon=True, name=f"{self.id}-scheduler").start()

    # ── messages ──
    def on_message(self, kind, cmd, data):
        if kind == "event":
            self._event(cmd, data)
        elif kind == "service" and isinstance(data.get("code"), int):
            self._service_ack(cmd, data)

    def _echo(self, data, **extra):
        self._publish("event", {"cmd": data.get("cmd"), "ts": p.now_ms(), "msgId": data.get("msgId", ""),
                                "code": 0, **extra, "linkId": p.new_id()})

    def _event(self, cmd, d):
        s = self.state
        if cmd == "ATTR_PUSH_EVENT":
            self._attrs(d)
            self._echo(d)
        elif cmd == "DEVICE_START_EVENT":
            s["firmware"], s["hardware"], s["mac"] = d.get("softwareVersion"), d.get("hardwareVersion"), d.get("mac")
            self.log_event("device_start", firmware=s["firmware"], hardware=s["hardware"])
            self._echo(d)
            # like the cloud: where to connect, then the full plan list
            self._publish("service", p.service(
                "DEVICE_CONFIG_SYNC",
                mqttAddr=[{"host": self.cfg.get("cloud_mqtt_host", "mqtt.us.petlibro.com"),
                           "port": int(self.cfg.get("cloud_mqtt_port", 1883))}],
                httpsAddr=self.cfg.get("cloud_https_host", "api.us.petlibro.com")))
            self._push_plans("device start")
        elif cmd == "GET_FEEDING_PLAN_EVENT":
            self._echo(d, plans=self.wire_plans())
        elif cmd == "GRAIN_OUTPUT_EVENT":
            self._echo(d, execStep=d.get("execStep", ""))
            self._grain(d)
        elif cmd == "DEVICE_LOG_REPORT_EVENT":
            pass
        else:
            # not seen in the capture yet (hopper empty, jam, ...): keep it for the protocol notes
            # whole message (up to 4000 chars), so new events can be decoded without debug logging
            self.log_event("device_event", cmd=cmd, data=json.dumps(d)[:4000])

    def _attrs(self, d):
        s = self.state
        if "electricQuantity" in d:
            old = s.get("battery")
            s["battery"] = d["electricQuantity"]
            if old is not None and old >= 20 > s["battery"]:
                self.log_event("battery_low", level=s["battery"])
        if "powerType" in d:
            power = POWER.get(d["powerType"], str(d["powerType"]))
            if s.get("power") not in (None, power):
                self.log_event("power", source=power)
            s["power"] = power
        if "batteryState" in d:
            s["battery_state"] = d["batteryState"]
        if "surplusGrain" in d:
            ok = bool(d["surplusGrain"])
            if s.get("food_ok") is not None and ok != s["food_ok"]:
                self.log_event("food_ok" if ok else "food_low")
            s["food_ok"] = ok
        if "lightSwitch" in d:
            s["light"] = bool(d["lightSwitch"])
        if "motorState" in d:
            s["motor_state"] = d["motorState"]

    def _grain(self, d):
        s = self.state
        source = "schedule" if d.get("type") == 1 else "manual" if d.get("type") == 2 else str(d.get("type"))
        if d.get("execStep") == "GRAIN_START":
            s["feeding"] = {"expected": d.get("expectGrainNum"), "source": source, "plan_id": d.get("planId")}
        elif d.get("finished") or d.get("execStep") == "GRAIN_END":
            s["feeding"] = None
            fed = {"t": int(time.time()), "portions": d.get("actualGrainNum"), "expected": d.get("expectGrainNum"),
                   "source": source}
            if d.get("planId") is not None:
                fed["plan_id"] = d["planId"]
            s["last_feed"] = fed
            self.log_event("feed", **{k: v for k, v in fed.items() if k != "t"})
            self._feeds = [e for e in self._feeds if e["t"] >= fed["t"] - 2 * 86400] + [{**fed, "type": "feed"}]
            if (d.get("actualGrainNum") or 0) < (d.get("expectGrainNum") or 0):
                self.log_event("feed_short", portions=d.get("actualGrainNum"), expected=d.get("expectGrainNum"))

    def _service_ack(self, cmd, d):
        if d["code"] != 0:
            self.log_event("device_reject", cmd=cmd, code=d["code"])
            LOG.warning("%s rejected %s with code %s", self.id, cmd, d["code"])
            return
        if cmd == "FEEDING_PLAN_SERVICE":
            pend = self.state.get("pending_push")
            if pend and pend.get("msg_id") == d.get("msgId"):
                self.state["pending_push"] = None
                self.state["plans_acked"] = True
                self.state["pushed_offset"] = pend["offset"]
                self.log_event("plans_acked", count=len(d.get("plans", [])))

    # ── plans ──
    def _offset_now(self):
        return utc_offset_min(self.tz, datetime.now(timezone.utc))

    def wire_plans(self, offset=None):
        offset = self._offset_now() if offset is None else offset
        now_ms = p.now_ms()
        skips = self.state.get("skips") or {}
        return [to_wire(pl, offset, skips.get(str(pl["id"])) if skips.get(str(pl["id"]), 0) > now_ms else None)
                for pl in self.cfg["plans"] if pl.get("enabled", True)]

    def _push_plans(self, reason, offset=None):
        """Held under self.lock or not; sends the full list (the feeder replaces its list)."""
        with self.lock:
            offset = self._offset_now() if offset is None else offset
            msg = p.service("FEEDING_PLAN_SERVICE", plans=self.wire_plans(offset))
            prev = self.state.get("pending_push") or {}
            tries = prev.get("tries", 0) + 1 if reason == "resend" else 1
            self.state["pending_push"] = {"msg_id": msg["msgId"], "offset": offset, "at": time.time(), "tries": tries}
            self.state["plans_acked"] = False
            self._publish("service", msg)
        self.log_event("plans_pushed", count=len(msg["plans"]), reason=reason,
                       plans=[f'{x["executionTime"]}Z×{x["grainNum"]}' for x in msg["plans"]])

    def _check_dst(self):
        """Re-send the plans when the UTC offset changed since the last acknowledged list."""
        with self.lock:
            old, new = self.state.get("pushed_offset"), self._offset_now()
            if old is None or old == new:
                return
            pend = self.state.get("pending_push")
            if pend and pend.get("offset") == new:
                return                      # already sent with the new offset, waiting for the ack
            skips, missed = dst_effects([pl for pl in self.cfg["plans"]], old, new, datetime.now(timezone.utc))
            st_skips = dict(self.state.get("skips") or {})
            for pid, until in skips.items():
                st_skips[str(pid)] = until
                self.log_event("dst_skip", plan_id=pid, reason="clocks went back, this meal already ran")
            for pid in missed:
                self.log_event("dst_missed", plan_id=pid, reason="clocks went forward past this meal")
            self.state["skips"] = st_skips
            self.log_event("dst_shift", old_offset_min=old, new_offset_min=new)
        self._push_plans("dst change", offset=new)

    def _scheduler(self):
        while True:
            time.sleep(30)
            try:
                if not self.state.get("online"):
                    continue
                self._check_dst()
                pend = self.state.get("pending_push")
                if pend and time.time() - pend.get("at", 0) > RESEND_AFTER_S:
                    if pend.get("tries", 1) < RESEND_MAX:
                        self._push_plans("resend", offset=pend.get("offset"))
                    elif not pend.get("gave_up"):
                        pend["gave_up"] = True
                        self.log_event("plans_unacked", count=len(self.cfg["plans"]))
            except Exception as e:          # never let the scheduler die
                LOG.exception("%s scheduler: %s", self.id, e)

    # ── commands ──
    def control(self, action, b):
        if action == "feed":
            portions = int(b.get("portions") or self.cfg.get("feed_portions", 1))
            if not 1 <= portions <= MAX_PORTIONS:
                raise ValueError(f"portions must be 1..{MAX_PORTIONS}")
            with self.lock:
                if self.state.get("feeding"):
                    raise ValueError("The feeder is dispensing right now")
                self._publish("service", p.service("MANUAL_FEEDING_SERVICE", grainNum=portions))
            self.log_event("cmd_feed", portions=portions, reason="manual (web)")
        elif action == "light":
            on = bool(b.get("on"))
            off = self._offset_now()

            def utc(s):
                m = (hhmm(s) - off) % 1440
                return f"{m // 60:02d}:{m % 60:02d}"
            st, en = self.cfg.get("light_start", "08:00"), self.cfg.get("light_end", "20:00")
            with self.lock:
                # the same fields the app sends (it gives the light times in UTC and local)
                self._publish("service", p.service(
                    "ATTR_SET_SERVICE", lightSwitch=on, lightAgingType=1,
                    lightingStartTimeUtc=utc(st), lightingStartTime=st,
                    lightingEndTimeUtc=utc(en), lightingEndTime=en, filterLedSwitch=True))
            self.log_event("cmd_light", on=on)
        else:
            raise ValueError("unknown action")

    def apply_config(self, newcfg):
        if "timezone" in newcfg:
            self.hub.set_timezone(newcfg["timezone"])
        with self.lock:
            if "plans" in newcfg:
                old = self.cfg["plans"]
                plans = normalize_plans(newcfg["plans"], old, p.now_ms())
                changed = {pl["id"] for pl in plans} ^ {pl["id"] for pl in old} | \
                    {pl["id"] for pl in plans if pl["sync"] != next((o.get("sync") for o in old if o["id"] == pl["id"]), None)}
                skips = {k: v for k, v in (self.state.get("skips") or {}).items() if int(k) not in changed}
                self.state["skips"] = skips
                self.cfg["plans"] = plans
            if "feed_portions" in newcfg:
                n = int(newcfg["feed_portions"])
                if not 1 <= n <= MAX_PORTIONS:
                    raise ValueError(f"portions must be 1..{MAX_PORTIONS}")
                self.cfg["feed_portions"] = n
        self.hub.save_config()
        self.log_event("config_changed", plans=[f'{pl["time"]}×{pl["portions"]}{"" if pl["enabled"] else " (off)"}'
                                                for pl in self.cfg["plans"]])
        if "plans" in newcfg:
            self._push_plans("settings")

    # ── web API ──
    def today(self, now=None):
        """Today's meals (local), each with what happened: done (with the portions actually
        given), skipped, missed, next or later. Plus the manual feeds of today."""
        now = now or datetime.now(self.tz)
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        feeds = [e for e in self._feeds if e["t"] >= midnight.timestamp()]
        skips = self.state.get("skips") or {}
        meals, seen_next = [], False
        for pl in self.cfg["plans"]:
            if not pl.get("enabled", True) or now.isoweekday() not in pl["days"]:
                continue
            h, m = divmod(hhmm(pl["time"]), 60)
            at = midnight.replace(hour=h, minute=m)
            done = [e for e in feeds if e.get("plan_id") == pl["id"] and abs(e["t"] - at.timestamp()) < 1800]
            meal = {"time": pl["time"], "portions": pl["portions"], "plan_id": pl["id"]}
            if done:
                meal.update(state="done", fed=done[0].get("portions"))
            elif skips.get(str(pl["id"]), 0) / 1000 > at.timestamp():
                meal["state"] = "skipped"
            elif at <= now - timedelta(minutes=5):
                meal["state"] = "missed"
            else:
                meal["state"] = "later"
            meals.append(meal)
        for meal in sorted(meals, key=lambda x: x["time"]):
            if meal["state"] == "later" and not seen_next:
                meal["state"], seen_next = "next", True
        manual = [{"time": datetime.fromtimestamp(e["t"], self.tz).strftime("%H:%M"), "portions": e.get("portions")}
                  for e in reversed(feeds) if e.get("source") == "manual"]
        return {"meals": sorted(meals, key=lambda x: x["time"]), "manual": manual}

    def status(self):
        st = super().status()
        st["today"] = self.today()
        return st
