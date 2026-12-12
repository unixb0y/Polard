"""PETLIBRO Polar (PLAF109) wet food feeder: lid, three cups, dated one-shot plans, meal mode,
cat presence from the feeder's IR and the camera.

Safety notes carried over from the upstream analysis (sweidinger/ha-polar-local):
  * NEVER send NTP code 2030 — the firmware unbinds itself and STOPS COOLING. protocol.ntp_reply
    always sends code 0; we never call anything else.
  * Cooling is autonomous in the firmware and cannot be turned off over MQTT; we don't try.
  * doorStuckCurrent / plateStuckCurrent are anti-pinch thresholds — we never write them.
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


class Polar(Device):
    MODEL = p.MODEL   # "PLAF109"
    TYPE = "polar"
    DEFAULTS = {
        "ir_timeout": 2,
        "default_duration": 45,      # minutes the lid stays open for a feed
        "close_door_time": 30,       # seconds after the pet leaves before the lid closes
        "plan_horizon_days": 7, "max_plans": 3,       # days of dated plans pushed to the device (server-outage buffer)
        "meal_bite_minutes": 5,      # meal mode: lid-open minutes per visit (native postpone extends it while she eats)
        "chime_on_open": True,       # ring one bell when a scheduled/meal plan opens the lid
        "reopen_cooldown": 20,       # meal mode: minimum seconds between presence re-opens
        "cam_presence_topic": "polar/cam/presence",   # camera/ publishes NEAR/LEAVE here
        # three feeding windows. mode: "scheduled" (open at start, stays open for duration),
        # "meal" (thaw+open at start with a single chime, then re-open on her return until the window
        # ends, device closes after she leaves), or "on_cat" (open only when a pet is seen in the window).
        "windows": [
            {"enabled": False, "start": "07:00", "cup": 1, "duration": 45, "mode": "scheduled"},
            {"enabled": False, "start": "13:00", "cup": 2, "duration": 45, "mode": "scheduled"},
            {"enabled": False, "start": "19:00", "cup": 3, "duration": 45, "mode": "on_cat"},
        ],
    }
    CFG_KEYS = ("timezone", "default_duration", "close_door_time", "ir_timeout", "meal_bite_minutes",
                "chime_on_open", "reopen_cooldown", "plan_horizon_days", "windows")
    STATE_KEEP = ("plate", "firmware", "hardware", "mac", "plans", "lid_open", "plan_id", "step", "error_code")

    def __init__(self, hub, dcfg):
        super().__init__(hub, dcfg)
        self._pending = {}
        self._last_feed = {}          # window index -> epoch of last on_cat feed
        self._manual_until = 0.0      # suppress meal-mode plate-hold after a manual action
        self._pending_open = None     # (plate,dur,reason,link) waiting for zeroState=SUCCESS
        self._boot_link = None        # linkId of our DEVICE_START echo (the cloud reuses it)
        self._boot_done = True        # False between DEVICE_START and the device finishing zeroing
        self._pushed_plans_key = None

    def initial_state(self):
        return {"temperature": None, "plate": None, "lid_open": False, "step": None, "plan_id": None,
                "event_code": None, "pet_near": False, "zero_state": None, "plans": [], "cam_cat": False}

    # ── visit stats (from the feeder IR's pet_near / pet_left events) ──
    def visits(self, days=7, merge_gap=None):
        """Her visits at the bowl, grouped by day and meal.

        The IR flickers while she eats (LEAVE then NEAR again 1-5 s later), so segments with
        a gap below ``merge_gap`` seconds count as one visit. A visit belongs to the enabled
        window whose [start, start+duration) holds its start, else to "outside a window".
        """
        merge_gap = int(merge_gap if merge_gap is not None else self.cfg.get("visit_merge_gap", 15))
        since = time.time() - days * 86400
        evs = sorted((e for e in self.read_events(100000, ["pet_near", "pet_left"]) if e["t"] >= since),
                     key=lambda e: e["t"])
        segs, start = [], None
        for e in evs:
            if e["type"] == "pet_near":
                if start is None:
                    start = e["t"]
            elif start is not None:
                segs.append([start, max(e["t"], start + 1)])
                start = None
        ongoing = start is not None
        if ongoing:
            segs.append([start, int(time.time())])
        visits = []
        for a, b in segs:
            if visits and a - visits[-1]["end"] < merge_gap:
                v = visits[-1]
                v["end"], v["at_bowl"], v["pieces"] = b, v["at_bowl"] + (b - a), v["pieces"] + 1
            else:
                visits.append({"start": a, "end": b, "at_bowl": b - a, "pieces": 1})
        if visits and ongoing:
            visits[-1]["ongoing"] = True

        wins = [w for w in self.cfg["windows"] if w.get("enabled")]
        out = {}
        for v in visits:
            t = datetime.fromtimestamp(v["start"], self.tz)
            day, label = t.strftime("%Y-%m-%d"), "outside a window"
            for w in wins:
                if self._window_active(w, t):
                    label = f'{w["start"]} · cup {w["cup"]}'
                    if t.hour * 60 + t.minute < hhmm(w["start"]):     # window from the evening before
                        day = (t - timedelta(days=1)).strftime("%Y-%m-%d")
                    break
            v["span"] = v["end"] - v["start"]
            v["time"] = t.strftime("%H:%M")
            d = out.setdefault(day, {"date": day, "visits": 0, "at_bowl": 0, "meals": {}})
            m = d["meals"].setdefault(label, {"label": label, "visits": []})
            m["visits"].append(v)
            d["visits"] += 1
            d["at_bowl"] += v["at_bowl"]
        result = []
        for day in sorted(out, reverse=True):
            d = out[day]
            d["meals"] = sorted(d["meals"].values(), key=lambda m: m["visits"][0]["start"])
            for m in d["meals"]:
                m["at_bowl"] = sum(v["at_bowl"] for v in m["visits"])
            result.append(d)
        return {"merge_gap": merge_gap, "days": result}

    # ── MQTT ──
    def subscriptions(self):
        subs = super().subscriptions()
        if self.cfg.get("cam_presence_topic"):
            subs.append(self.cfg["cam_presence_topic"])
        return subs

    def start(self):
        super().start()
        threading.Thread(target=self._scheduler, daemon=True, name=f"{self.id}-scheduler").start()

    def on_connect(self):
        # GET_SOME_ATTR only answers zeroState, so the lid can't be asked for. If the last feed
        # step we saw was OPEN_DOOR and that plan is still within its time, the lid is open.
        if (not self.state.get("lid_open") and self.state.get("step") == "OPEN_DOOR"
                and self._plan_running(margin_min=0) == self.state.get("plan_id")):
            self.state["lid_open"] = True
            LOG.info("lid assumed open after restart (plan %s still running)", self.state.get("plan_id"))
        # Ask for the current plate state right away, instead of showing "unknown" until the
        # feeder's next half-hourly report. Same query the open path uses; harmless if offline.
        threading.Timer(2.0, lambda: self._publish("service", p.service(
            "GET_SOME_ATTR_SERVICE", attrKeys=["zeroState", "platePosition", "doorState"], code=0))).start()

    def on_topic(self, topic, payload):
        """A non-device topic this device subscribed to: the camera's presence."""
        if topic == self.cfg.get("cam_presence_topic"):
            self._on_cam(payload)

    def on_message(self, kind, cmd, data):
        if kind == "event":
            self._event(cmd, data)
            echo = p.event_echo(data)
            if echo:
                if cmd == "WET_GRAIN_OUTPUT_EVENT":
                    echo["msgId"] = data.get("msgId", "")   # the 2.0.38 cloud keeps it
                if cmd == "DEVICE_START_EVENT":
                    self._boot_link = echo["linkId"]
                self._publish("event", echo)
        elif kind == "config" and cmd == "ATTR_SET_SERVICE":
            change = self._pending.pop(data.get("msgId", ""), None)
            if change and data.get("code") == 0:
                self.state.update(change)
        elif kind == "service" and cmd == "ATTR_PUSH_EVENT":
            self._attrs(data)
        elif kind == "service" and isinstance(data.get("code"), int):
            if data["code"] != 0:
                self.log_event("device_reject", cmd=cmd, code=data["code"])
                LOG.warning("device rejected %s with code %s", cmd, data["code"])
            elif cmd == "WET_GRAIN_FEEDING_PLAN_SERVICE":
                mid = data.get("msgId", "")
                q = getattr(self, "_plan_queue", None)
                if q and q["clear_id"] == mid:
                    self.log_event("device_ack", cmd=cmd, what="clear")
                    threading.Timer(0.5, self._send_plan_list, args=(mid, "clear ack")).start()
                else:
                    if getattr(self, "_plan_list_id", None) == mid:
                        self._plan_list_id = None
                    synced = [x.get("planId") for x in data.get("plans", [])]
                    self.log_event("device_ack", cmd=cmd, what="plans", synced=len(synced))
            elif cmd in ("WET_FOOD_FEED_NOW_SERVICE", "WET_FOOD_FEED_STOP_SERVICE"):
                self.log_event("device_ack", cmd=cmd, code=0)

    def _attrs(self, d):
        if "zeroState" in d:
            self.state["zero_state"] = d["zeroState"]
            if d["zeroState"] == "SUCCESS":
                self.state["error_code"] = None
        if "platePosition" in d:
            # After a failed zeroing (TIMEOUT) the feeder reports 1 whatever is really in front
            # (2026-12-08 17:00: reported 1, cup 2 was at the open lid). Keep the feed's cup then.
            unsure = self.state.get("zero_state") != "SUCCESS"
            if not (unsure and self.state.get("lid_open")):
                self.state["plate"] = d["platePosition"]
            self.state["plate_unsure"] = unsure
        if d.get("doorState") in ("OPEN", "CLOSE"):
            # The feeder also reports the lid here, e.g. when a cleared plan closes it
            # (2026-12-07 22:31) without a WET_GRAIN_OUTPUT_EVENT.
            is_open = d["doorState"] == "OPEN"
            if is_open != bool(self.state.get("lid_open")):
                self.log_event("lid_open" if is_open else "lid_close", source="doorState")
            self.state["lid_open"] = is_open
        if "zeroState" in d:
            self.state["zero_state"] = d["zeroState"]
            self.log_event("zero_state", state=d["zeroState"])
            if d["zeroState"] == "SUCCESS" and not self._boot_done:
                threading.Timer(2.0, self._finish_boot, args=("zeroed",)).start()
            # Only an unfinished zeroing (PROCESSING) stops a feed. TIMEOUT doesn't: the
            # 2026-12-07 22:30 plan opened the lid with zeroState=TIMEOUT.
            if d["zeroState"] in ("SUCCESS", "TIMEOUT") and self._pending_open:
                po = self._pending_open
                self._pending_open = None
                self._send_feed_now(*po)

    def _event(self, cmd, d):
        s = self.state
        if cmd == "ATTR_PUSH_EVENT":
            self._attrs(d)
        elif cmd == "DEVICE_START_EVENT":
            s["firmware"] = d.get("softwareVersion")
            s["hardware"] = d.get("hardwareVersion")
            s["mac"] = d.get("mac")
            if not self._plan_running():
                s["lid_open"] = False     # the feeder re-announces itself every 30 min, mid-feed too
            self.log_event("device_start", firmware=s["firmware"], hardware=s["hardware"])
            self._boot_done = False
            threading.Timer(1.0, self._after_start).start()
        elif cmd == "WET_GRAIN_OUTPUT_EVENT":
            step = d.get("execStep")
            s["step"] = step
            s["plan_id"] = d.get("planId", s["plan_id"])
            if step == "OPEN_DOOR":
                s["lid_open"] = True
                pid = d.get("planId")
                self.log_event("lid_open", plate=d.get("plate", s.get("plate")), plan_id=pid)
                # one chime when a scheduled/meal plan opens (not on manual or presence re-opens)
                if self.cfg.get("chime_on_open", True) and pid not in (None, p.MANUAL_PLAN_ID):
                    self._publish("service", p.service("DEVICE_FUNCTION_TEST_SERVICE", action="AUDIO"))
                    self.log_event("cmd_bell", reason="plan open")
            elif step in ("CLOSE_DOOR", "GRAIN_END"):
                if s["lid_open"]:
                    self.log_event("lid_close", plan_id=d.get("planId"), step=step)
                s["lid_open"] = False
                if step == "GRAIN_END" and d.get("planId") == p.MANUAL_PLAN_ID:
                    threading.Timer(3.0, self._push_plans, kwargs={"force": True}).start()
            elif step == "GRAIN_THAW":
                self.log_event("thaw", plate=d.get("plate", s.get("plate")))
            if "plate" in d:
                s["plate"] = d["plate"]
        elif cmd == "WET_GRAIN_MULTI_EVENT":
            s["event_code"] = d.get("eventCode")
            self.log_event("event_code", code=d.get("eventCode"))
        elif cmd == "ERROR_EVENT":
            s["error_code"] = d.get("errorCode")
            self.log_event("device_error", code=d.get("errorCode"))
        elif cmd == "MACHINE_INFRARED_EVENT":
            self.log_event("ir_beam", on=bool(d.get("irState")))
        elif cmd == "PET_DETECT_EVENT":
            near = d.get("type") == "NEAR"
            if near != s["pet_near"]:
                self.log_event("pet_near" if near else "pet_left", source="feeder_ir")
            s["pet_near"] = near
            if near:
                self._maybe_feed_on_presence()
            else:
                self._on_pet_leave()

    def _on_cam(self, payload: bytes):
        """Cat presence from the camera (camera/): NEAR / LEAVE, retained; its Last Will is LEAVE.
        Also accepts a JSON object with a boolean "cat"."""
        raw = payload.decode("utf-8", "replace").strip()
        if raw.startswith("{"):
            try:
                cat = json.loads(raw).get("cat") is True
            except (ValueError, AttributeError):
                cat = False
        else:
            cat = raw.upper() in ("NEAR", "CAT", "1", "TRUE")
        with self.lock:
            if cat != self.state["cam_cat"]:
                self.log_event("cam_cat" if cat else "cam_cat_gone", source="camera")
            self.state["cam_cat"] = cat
            if cat:
                self._maybe_feed_on_presence(source="camera")

    def _after_start(self):
        """Mirror the real cloud's boot burst exactly (same linkId as the DEVICE_START echo):
        platePosition query, irSensorIdenTimeout, DEVICE_CONFIG_SYNC. Then send NOTHING else
        until the device reports zeroState=SUCCESS (the cloud leaves it alone ~10 s while it
        zeroes the plate). Plans and extra settings follow in _finish_boot."""
        with self.lock:
            link = self._boot_link or p.new_id()
            self._publish("service", {**p.service(
                "GET_SOME_ATTR_SERVICE", attrKeys=["platePosition"], code=0), "linkId": link})
            self._publish("service", {**p.service(
                "ATTR_SET_SERVICE", irSensorIdenTimeout=self.cfg.get("ir_timeout", 2), code=0),
                "linkId": link})
            self._publish("service", {**p.service(
                "DEVICE_CONFIG_SYNC",
                mqttAddr=[{"host": self.cfg.get("cloud_mqtt_host", "mqtt.us.petlibro.com"),
                           "port": int(self.cfg.get("cloud_mqtt_port", 1883))}],
                httpsAddr=self.cfg.get("cloud_https_host", "api.us.petlibro.com")), "linkId": link})
        threading.Timer(60.0, self._finish_boot, args=("timeout",)).start()

    def _finish_boot(self, trigger):
        """Second half of the start-up, after the plate has zeroed (or 60 s passed)."""
        with self.lock:
            if self._boot_done:
                return
            self._boot_done = True
            self._publish("service", p.service(
                "ATTR_SET_SERVICE", closeDoorTime=int(self.cfg.get("close_door_time", 30)),
                temperatureCheckSwitch=False, code=0))
        self.log_event("boot_setup", trigger=trigger, zero_state=self.state.get("zero_state"))
        # The feeder sends DEVICE_START every 30 min and keeps its plans across real restarts
        # (seen 2026-12-08 00:40). Re-sending every time cleared them mid-thaw (15:00), so only
        # send when they changed or the feeder never confirmed them.
        self._push_plans(force=False)

    # ── commands ──
    def control(self, action, b):
        if action == "rotate":
            self.set_plate(b["cup"])
        elif action == "open":
            self.feed_now(b.get("cup"), b.get("duration"), reason="manual (web)")
        elif action == "close":
            self.stop_feeding("manual (web)")
        elif action == "resume":
            self.resume("manual (web)")
        elif action == "bell":
            self.bell("manual (web)")
        else:
            raise ValueError("unknown action")

    def set_plate(self, plate):
        with self.lock:
            self._manual_until = time.time() + 300
            self._publish("service", p.service("SET_PLATE_POS_SERVICE", platePosition=int(plate)))
        self.log_event("cmd_rotate", cup=int(plate))

    def _open_now(self, plate, duration, reason):
        """Held under self.lock. Open the lid the app's way on 2.0.38: clear the schedule
        (plans:[]), query zeroState, and send the single feed-now plan only once the device
        reports the plate homed (zeroState=SUCCESS). Sending clear+feed back-to-back is accepted
        (code 0) but not executed; the device needs the gap/homing confirmation in between.
        Leaves the device schedule empty until the next force re-push (reconnect / config save)."""
        link = p.new_id()
        self._pending_open = (int(plate), int(duration), reason, link)
        self._pushed_plans_key = None     # the clear below empties the feeder's schedule
        self._publish("service", p.service("WET_GRAIN_FEEDING_PLAN_SERVICE", plans=[]))
        self._publish("service", {**p.service("GET_SOME_ATTR_SERVICE", attrKeys=["zeroState"], code=0),
                                  "linkId": link})
        threading.Timer(20.0, self._open_fallback, args=(link,)).start()
        self.log_event("cmd_open", cup=int(plate), duration=int(duration), reason=reason)

    def _send_feed_now(self, plate, duration, reason, link):
        """Send the actual feed-now plan (the step that opens the lid)."""
        local_now = datetime.now(self.tz)
        plan = p.feed_now_plan(int(plate), int(duration), local_now)
        if self.cfg.get("silent_manual_open", True):
            # Documented for 3.0.18; on 2.0.38 still a test. A rejected plan shows up as
            # device_reject - then set "silent_manual_open": false in config.json.
            plan["enableAudio"] = False
        self._publish("service", {**p.service("WET_GRAIN_FEEDING_PLAN_SERVICE",
                      plans=[plan]), "linkId": link})
        self.log_event("feed_now_sent", cup=int(plate), duration=int(duration), reason=reason)

    def _open_fallback(self, link):
        """No usable zeroState reply within 20 s (zeroing still PROCESSING): the device would
        store but not run a feed-now, so don't send one. Log why, and put the schedule back."""
        with self.lock:
            if not (self._pending_open and self._pending_open[3] == link):
                return
            plate, _, reason, _ = self._pending_open
            self._pending_open = None
        self.log_event("open_blocked", cup=plate, reason=reason,
                       zero_state=self.state.get("zero_state"))
        LOG.warning("open blocked: plate not zeroed (zeroState=%s)", self.state.get("zero_state"))
        self._push_plans(force=True)

    def feed_now(self, plate=None, duration=None, reason="manual"):
        with self.lock:
            if self.state.get("lid_open"):
                # Opening starts with a clear, and a clear cancels the running feed: the lid
                # then closes (2026-12-08 09:49: open while the 06:45 feed ran -> CLOSE 12 s later).
                self.log_event("open_skipped", reason=reason, why="lid already open")
                raise ValueError("The lid is already open")
            plate = int(plate or self.state.get("plate") or 1)
            duration = int(duration or self.cfg.get("default_duration", 45))
            self._manual_until = time.time() + 300
            self._open_now(plate, duration, reason)

    def stop_feeding(self, reason="manual"):
        with self.lock:
            self._publish("service", p.service(
                "WET_FOOD_FEED_STOP_SERVICE", planId=self.state.get("plan_id") or p.MANUAL_PLAN_ID))
        self.log_event("cmd_close", reason=reason)

    def resume(self, reason="manual"):
        """DEVICE_RESUME_SERVICE: clears an error state (door/plate motor stuck, ...).
        Known only from the firmware; on 2.0.38 still a test whether it also re-zeroes."""
        with self.lock:
            msg = p.service("DEVICE_RESUME_SERVICE")
            if self.state.get("error_code"):
                msg["errorCode"] = self.state["error_code"]
            self._publish("service", msg)
        self.log_event("cmd_resume", reason=reason, error_code=self.state.get("error_code"))
        # the reply / a new zeroState shows whether it did anything
        threading.Timer(15, lambda: self._publish("service", p.service(
            "GET_SOME_ATTR_SERVICE", attrKeys=["zeroState"], code=0))).start()

    def bell(self, reason="manual"):
        with self.lock:
            self._publish("service", p.service("DEVICE_FUNCTION_TEST_SERVICE", action="AUDIO"))
        self.log_event("cmd_bell", reason=reason)

    def _window_active(self, w, now=None):
        """True if ``now`` (local) is inside window ``w``'s [start, start+duration)."""
        now = now or datetime.now(self.tz)
        m = now.hour * 60 + now.minute
        start = hhmm(w["start"])
        end = (start + int(w.get("duration", 45))) % 1440
        return start <= m < end if start < end else (m >= start or m < end)

    def _maybe_feed_on_presence(self, source="feeder_ir"):
        """Held under self.lock. Open on presence during an on_cat or meal window.

        on_cat: the only way the lid ever opens. meal: re-open when she returns after
        the lid has closed between bites, until the window ends.
        """
        if self.state["lid_open"]:
            return
        for i, w in enumerate(self.cfg["windows"]):
            mode = w.get("mode")
            if not w.get("enabled") or mode not in ("on_cat", "meal"):
                continue
            if not self._window_active(w):
                continue
            # for on_cat the gate is the full window (one feed); for meal it is a short cooldown
            gate = int(w.get("duration", 45)) * 60 if mode == "on_cat" \
                else int(self.cfg.get("reopen_cooldown", 20))
            if time.time() - self._last_feed.get(i, 0) < gate:
                continue
            self._last_feed[i] = time.time()
            plate = int(w["cup"])
            dur = int(self.cfg.get("meal_bite_minutes", 5)) if mode == "meal" \
                else int(w.get("duration", 45))
            self._open_now(plate, dur, f"{source} in {mode} window {i + 1}")
            break

    def _on_pet_leave(self):
        """Held under self.lock. Keep the meal plate at the front for her next visit.

        Rotation is refused while a pet is detected, so we can only do this once she's gone.
        The device closes the lid closeDoorTime after she leaves; we just make sure the right
        cup is staged. Only rotates when the lid is already closed (never mid-feed)."""
        if self.state["lid_open"]:
            return
        for w in self.cfg["windows"]:
            if not w.get("enabled") or w.get("mode") != "meal" or not self._window_active(w):
                continue
            if self.state.get("plate") != int(w["cup"]):
                self._publish("service", p.service("SET_PLATE_POS_SERVICE", platePosition=int(w["cup"])))
                self.log_event("cmd_rotate", cup=int(w["cup"]), reason="stage plate after leave")
            break

    # ── scheduler: push plans for the "scheduled" windows (device runs them from NVS) ──
    def desired_plans(self):
        plans = []
        now_local = datetime.now(self.tz)
        for w in self.cfg["windows"]:
            mode = w.get("mode", "scheduled")
            if not w.get("enabled") or mode not in ("scheduled", "meal"):
                continue
            h, mi = divmod(hhmm(w["start"]), 60)
            # meal mode opens for a short "bite" (presence re-opens handle the rest); scheduled
            # mode stays open for the whole window duration
            dur = int(self.cfg.get("meal_bite_minutes", 5)) if mode == "meal" \
                else int(w.get("duration", 45))
            # start at yesterday so a window running past midnight stays in the list until it ends
            for dd in range(-1, int(self.cfg.get("plan_horizon_days", 7))):
                day = (now_local + timedelta(days=dd)).replace(hour=h, minute=mi, second=0, microsecond=0)
                if day < now_local - timedelta(minutes=dur):
                    continue                # already over
                plans.append(p.plan_entry(int(w["cup"]), day, dur, need_thaw=True))
        plans.sort(key=lambda x: (x["executionDay"], x["executionTime"]))
        # 2.0.38 silently drops a plan list of 19 plans (2.7 KB). Send only the next few; the
        # scheduler tops the list up whenever the oldest one has finished.
        return plans[:max(1, int(self.cfg.get("max_plans", 3)))]

    def _push_plans(self, force=False):
        plans = self.desired_plans()
        key = json.dumps([(x["planId"], x["executionDay"], x["executionTime"]) for x in plans])
        if not force and key == self._pushed_plans_key:
            return
        running = self._plan_running()
        if running or self.state.get("lid_open"):
            # Sending the list starts with a clear, and a clear cancels the running feed
            # (seen 2026-12-07: lid closed 1 min after opening). Retry once the feed is over.
            if key != getattr(self, "_deferred_key", None):
                self._deferred_key = key
                self.log_event("plans_deferred", reason="feed running", plan=running)
            self._pushed_plans_key = None
            return
        self._deferred_key = None
        self._pushed_plans_key = key
        link = p.new_id()
        with self.lock:
            clear = {**p.service("WET_GRAIN_FEEDING_PLAN_SERVICE", plans=[]), "linkId": link}
            # Like the cloud: send the list only after the device confirmed the clear.
            # Sent back to back, the device answers the clear and silently drops the list.
            self._plan_queue = {"clear_id": clear["msgId"], "plans": plans, "link": link}
            self._publish("service", clear)
            self.state["plans"] = plans
            threading.Timer(5, self._send_plan_list, args=(clear["msgId"], "timeout")).start()
        self.log_event("plans_pushed", count=len(plans),
                       plans=[f'{x["executionDay"]} {x["executionTime"]} cup{x["plate"]}' for x in plans])

    def _plan_running(self, margin_min=10):
        """planId of a pushed plan whose feeding time covers now (plus a margin), else None."""
        now = datetime.now(timezone.utc)
        for x in self.state.get("plans") or []:
            try:
                start = datetime.strptime(f'{x["executionDay"]} {x["executionTime"]}',
                                          "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
            except (KeyError, ValueError):
                continue
            # from the thaw (the feeder turns the plate 30 min before start) to the end + margin
            if start - timedelta(minutes=35) <= now < start + timedelta(minutes=int(x.get("feedingDuration", 0)) + margin_min):
                return x.get("planId")
        return None

    def _send_plan_list(self, clear_id, why):
        with self.lock:
            q = getattr(self, "_plan_queue", None)
            if not q or q["clear_id"] != clear_id:
                return                      # already sent, or superseded by a newer push
            self._plan_queue = None
            if not q["plans"]:
                return
            msg = {**p.service("WET_GRAIN_FEEDING_PLAN_SERVICE", plans=q["plans"]), "linkId": q["link"]}
            self._plan_list_id = msg["msgId"]
            self._publish("service", msg)
        LOG.info("plan list sent after %s (%d plans, %d bytes)", why, len(q["plans"]), len(json.dumps(msg)))
        threading.Timer(15, self._check_plan_ack, args=(msg["msgId"], len(q["plans"]))).start()

    def _check_plan_ack(self, msg_id, n):
        if getattr(self, "_plan_list_id", None) == msg_id:
            self.log_event("plans_unacked", count=n)
            self._pushed_plans_key = None    # retry on the next scheduler pass
            LOG.warning("feeder did not confirm the plan list (%d plans) within 15 s", n)

    def _scheduler(self):
        while True:
            if self.state.get("online") and self._boot_done:
                try:
                    self._push_plans()
                    self._hold_meal_plates()
                except Exception as e:      # never let the scheduler die
                    LOG.exception("scheduler: %s", e)
            time.sleep(120)

    def _hold_meal_plates(self):
        """Counter the idle cooling rotation: keep an active meal window's cup staged."""
        with self.lock:
            if (self.state["lid_open"] or self.state.get("pet_near") or time.time() < self._manual_until
                    or self.state.get("zero_state") != "SUCCESS"):
                return
            for w in self.cfg["windows"]:
                if not w.get("enabled") or w.get("mode") != "meal" or not self._window_active(w):
                    continue
                if self.state.get("plate") != int(w["cup"]):
                    self._publish("service", p.service("SET_PLATE_POS_SERVICE", platePosition=int(w["cup"])))
                    self.log_event("cmd_rotate", cup=int(w["cup"]), reason="hold plate in meal window")
                break

    # ── settings from the web UI ──
    def apply_config(self, newcfg):
        if "timezone" in newcfg:
            self.hub.set_timezone(newcfg["timezone"])
        for k in ("default_duration", "close_door_time", "ir_timeout",
                  "meal_bite_minutes", "chime_on_open", "reopen_cooldown", "plan_horizon_days", "max_plans", "windows"):
            if k in newcfg:
                self.cfg[k] = newcfg[k]
        self.hub.save_config()
        self.log_event("config_changed",
                       windows=[f'{w["start"]} cup{w["cup"]} {w["mode"]}{" " if w["enabled"] else "(off)"}'
                                for w in self.cfg["windows"]])
        self._push_plans(force=True)
