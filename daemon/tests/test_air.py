"""The Air (PLAF108): UTC conversion, DST handling, plan editing and the message flow from the
2026-12-12 capture (docs/API-air.md). Run from daemon/:  python3 -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import polard  # noqa: E402
from devices.air import dst_effects, next_run, normalize_plans, to_wire  # noqa: E402
from test_hub import FakeClient  # noqa: E402

BERLIN = ZoneInfo("Europe/Berlin")
ALL = [1, 2, 3, 4, 5, 6, 7]
SN_AIR = "AF04TESTSERIAL0002"
SN_POLAR = "AF05TESTSERIAL0001"
AIR = f"dl/PLAF108/{SN_AIR}/device"


def plan(pid, t, portions=1, days=ALL, **kw):
    return {"id": pid, "time": t, "portions": portions, "days": days, "enabled": True, "chime": True,
            "audio_times": 2, "sync": 1791792032000, **kw}


# Dave's schedule as captured: one portion every 3 hours (local), sent as these UTC times in winter.
DAVE = [plan(6122553, "00:00"), plan(6122589, "03:00"), plan(6116694, "06:00"), plan(6122525, "09:00"),
        plan(6122531, "12:00"), plan(6122534, "15:00"), plan(6122538, "18:00"), plan(6122542, "21:00")]


class WireTest(unittest.TestCase):
    def test_matches_capture_in_winter(self):
        wire = {w["planId"]: w for w in (to_wire(pl, 60) for pl in DAVE)}
        self.assertEqual(wire[6122589]["executionTime"], "02:00")
        self.assertEqual(wire[6122542]["executionTime"], "20:00")
        self.assertEqual(wire[6122553]["executionTime"], "23:00")
        self.assertEqual(wire[6122553]["repeatDay"], ALL)
        w = wire[6122542]
        self.assertEqual((w["grainNum"], w["enableAudio"], w["audioTimes"], w["syncTime"]),
                         (1, True, 2, 1791792032000))
        self.assertNotIn("skipEndTime", w)

    def test_weekdays_move_with_midnight(self):
        # 00:30 Monday in Berlin (summer, +2 h) is 22:30 Sunday UTC
        self.assertEqual(to_wire(plan(1, "00:30", days=[1]), 120)["repeatDay"], [7])
        self.assertEqual(to_wire(plan(1, "00:30", days=[1, 3]), 120)["repeatDay"], [2, 7])
        # positive shift (a time zone west of UTC): 23:00 Sunday at -2 h is 01:00 Monday UTC
        w = to_wire(plan(1, "23:00", days=[7]), -120)
        self.assertEqual((w["executionTime"], w["repeatDay"]), ("01:00", [1]))

    def test_skip(self):
        self.assertEqual(to_wire(plan(1, "03:00"), 60, 123)["skipEndTime"], 123)

    def test_next_run(self):
        after = datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc)      # a Monday
        w = to_wire(plan(1, "03:00", days=[3]), 60)                    # Wednesdays 02:00 UTC
        self.assertEqual(next_run(w, after), datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc))


class DstTest(unittest.TestCase):
    # 2027-10-31: clocks go back in Berlin at 03:00 CEST = 01:00 UTC (offset 120 -> 60)
    BACK = datetime(2027, 10, 31, 1, 0, 30, tzinfo=timezone.utc)
    # 2027-03-28: clocks go forward at 02:00 CET = 01:00 UTC (offset 60 -> 120)
    FWD = datetime(2027, 3, 28, 1, 0, 30, tzinfo=timezone.utc)

    def test_offsets_around_the_changes(self):
        from devices.air import utc_offset_min
        self.assertEqual(utc_offset_min(BERLIN, datetime(2027, 10, 31, 0, 59, tzinfo=timezone.utc)), 120)
        self.assertEqual(utc_offset_min(BERLIN, self.BACK), 60)
        self.assertEqual(utc_offset_min(BERLIN, datetime(2027, 3, 28, 0, 59, tzinfo=timezone.utc)), 60)
        self.assertEqual(utc_offset_min(BERLIN, self.FWD), 120)

    def test_clocks_back_skips_the_meal_that_already_ran(self):
        # 03:00 local ran at 01:00 UTC under summer time; with winter time it would run again at 02:00 UTC
        plans = DAVE + [plan(7, "02:30")]       # 02:30 CEST (00:30 UTC) ran; 02:30 CET would be 01:30 UTC
        skips, missed = dst_effects(plans, 120, 60, self.BACK)
        self.assertEqual(missed, [])
        self.assertEqual(set(skips), {6122589, 7})
        self.assertEqual(skips[6122589], int(datetime(2027, 10, 31, 2, 1, tzinfo=timezone.utc).timestamp() * 1000))
        self.assertEqual(skips[7], int(datetime(2027, 10, 31, 1, 31, tzinfo=timezone.utc).timestamp() * 1000))

    def test_clocks_back_late_push_still_no_double_meal(self):
        # polard offline until 06:30 UTC: 08:00 local ran at 06:00 UTC, would run again at 07:00 UTC
        late = datetime(2027, 10, 31, 6, 30, tzinfo=timezone.utc)
        skips, _ = dst_effects([plan(1, "08:00"), plan(2, "10:00")], 120, 60, late)
        self.assertEqual(set(skips), {1})

    def test_clocks_forward_reports_lost_meal(self):
        # 03:00 local under summer time is 01:00 UTC: already past when the new list arrives;
        # under the old offset it would have been 02:00 UTC, still ahead -> lost
        skips, missed = dst_effects(DAVE, 60, 120, self.FWD)
        self.assertEqual(skips, {})
        self.assertEqual(missed, [6122589])

    def test_no_change(self):
        self.assertEqual(dst_effects(DAVE, 60, 60, self.BACK), ({}, []))


class NormalizeTest(unittest.TestCase):
    def test_ids_and_sync(self):
        old = [plan(6122542, "21:00")]
        new = normalize_plans([{"id": 6122542, "time": "21:00", "portions": 1, "days": ALL},
                               {"time": "07:15", "portions": 2, "days": [1, 2]}], old, 5000)
        self.assertEqual([x["time"] for x in new], ["07:15", "21:00"])
        self.assertEqual(new[1]["sync"], 1791792032000)          # unchanged plan keeps its sync time
        self.assertEqual((new[0]["id"], new[0]["sync"]), (90000001, 5000))
        moved = normalize_plans([{"id": 6122542, "time": "21:05", "portions": 1, "days": ALL}], old, 6000)
        self.assertEqual(moved[0]["sync"], 6000)

    def test_rejects_bad_input(self):
        for bad in ({"time": "7:00", "portions": 1, "days": ALL}, {"time": "25:00", "portions": 1, "days": ALL},
                    {"time": "07:00", "portions": 0, "days": ALL}, {"time": "07:00", "portions": 11, "days": ALL},
                    {"time": "07:00", "portions": 1, "days": []}, {"time": "07:00", "portions": 1, "days": [8]}):
            with self.assertRaises(ValueError, msg=bad):
                normalize_plans([bad], [], 1)
        with self.assertRaises(ValueError):
            normalize_plans([{"time": "07:00", "portions": 1, "days": ALL}] * 2, [], 1)


class AirFlowTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = self.dir.name
        self.client = FakeClient()
        cfg = {"mqtt_host": "x", "mqtt_port": 1883, "mqtt_user": "polard", "mqtt_pass": "", "timezone": "Europe/Berlin",
               "web_host": "127.0.0.1", "web_port": 8080, "web_password": "",
               "devices": [{"id": "polar", "type": "polar", "serial": SN_POLAR},
                           {"id": "air", "type": "air", "serial": SN_AIR, "plans": json.loads(json.dumps(DAVE))}]}
        self.hub = polard.Hub(cfg, client=self.client, config_path=os.path.join(d, "config.json"),
                              state_path=os.path.join(d, "state.json"), events_path=os.path.join(d, "events.jsonl"))
        self.air = self.hub.devices["air"]

    def tearDown(self):
        self.dir.cleanup()

    def msg(self, kind, data):
        self.hub.route(f"{AIR}/{kind}/post", json.dumps(data).encode())

    def sent(self, kind):
        return [m for t, m in self.client.sent if t == f"{AIR}/{kind}/sub"]

    def test_routing_keeps_devices_apart(self):
        self.msg("heart", {"cmd": "HEARTBEAT", "count": 1, "rssi": -55, "wifiType": 1})
        self.assertTrue(self.air.state["online"])
        self.assertFalse(self.hub.devices["polar"].state["online"])

    def test_start_up_like_the_cloud(self):
        self.msg("event", {"cmd": "ATTR_PUSH_EVENT", "msgId": "a1", "powerType": 2, "electricQuantity": 80,
                           "batteryState": "USING", "surplusGrain": True, "lightSwitch": True})
        self.msg("event", {"cmd": "GET_FEEDING_PLAN_EVENT", "msgId": "g1"})
        self.msg("event", {"cmd": "DEVICE_START_EVENT", "msgId": "s1", "pid": "PLAF108",
                           "hardwareVersion": "1.0.0", "softwareVersion": "2.0.14"})
        echoes = {m["cmd"]: m for m in self.sent("event")}
        self.assertEqual(echoes["ATTR_PUSH_EVENT"]["msgId"], "a1")
        self.assertEqual(len(echoes["GET_FEEDING_PLAN_EVENT"]["plans"]), 8)
        self.assertEqual(echoes["DEVICE_START_EVENT"]["code"], 0)
        cmds = [m["cmd"] for m in self.sent("service")]
        self.assertEqual(cmds, ["DEVICE_CONFIG_SYNC", "FEEDING_PLAN_SERVICE"])
        st = self.air.status()
        self.assertEqual((st["battery"], st["power"], st["food_ok"], st["light"], st["firmware"]),
                         (80, "battery", True, True, "2.0.14"))

    def test_plan_ack(self):
        self.air._push_plans("test", offset=60)
        push = self.sent("service")[-1]
        self.assertEqual(push["cmd"], "FEEDING_PLAN_SERVICE")
        self.assertFalse(self.air.state["plans_acked"])
        self.msg("service", {"cmd": "FEEDING_PLAN_SERVICE", "code": 0, "msgId": push["msgId"],
                             "plans": [{"planId": x["planId"], "syncTime": x["syncTime"]} for x in push["plans"]]})
        self.assertTrue(self.air.state["plans_acked"])
        self.assertEqual(self.air.state["pushed_offset"], 60)

    def test_feed_now_and_result(self):
        self.air.control("feed", {"portions": 2})
        cmd = self.sent("service")[-1]
        self.assertEqual((cmd["cmd"], cmd["grainNum"]), ("MANUAL_FEEDING_SERVICE", 2))
        mid = cmd["msgId"]
        self.msg("service", {"cmd": "MANUAL_FEEDING_SERVICE", "code": 0, "msgId": mid})
        self.msg("event", {"cmd": "GRAIN_OUTPUT_EVENT", "msgId": mid, "finished": False, "type": 2,
                           "actualGrainNum": 0, "expectGrainNum": 2, "execStep": "GRAIN_START"})
        self.assertIsNotNone(self.air.state["feeding"])
        with self.assertRaises(ValueError):
            self.air.control("feed", {"portions": 1})            # busy
        self.msg("event", {"cmd": "GRAIN_OUTPUT_EVENT", "msgId": mid, "finished": True, "type": 2,
                           "actualGrainNum": 2, "expectGrainNum": 2, "execStep": "GRAIN_END"})
        echo = self.sent("event")[-1]
        self.assertEqual((echo["msgId"], echo["execStep"], echo["code"]), (mid, "GRAIN_END", 0))
        self.assertIsNone(self.air.state["feeding"])
        self.assertEqual(self.air.state["last_feed"]["portions"], 2)
        self.assertEqual(self.air.status()["today"]["manual"][0]["portions"], 2)
        with self.assertRaises(ValueError):
            self.air.control("feed", {"portions": 11})

    def test_scheduled_feed_marks_meal_done(self):
        self.msg("event", {"cmd": "GRAIN_OUTPUT_EVENT", "msgId": "x", "finished": True, "planId": 6122542,
                           "type": 1, "actualGrainNum": 1, "expectGrainNum": 1, "execStep": "GRAIN_END"})
        at = datetime.now(BERLIN).replace(hour=21, minute=10, second=0, microsecond=0)
        # the feed event was logged "now"; pretend now is just after 21:00 to match it
        self.air._feeds[-1]["t"] = int(at.replace(minute=0, second=3).timestamp())
        meals = {m["time"]: m for m in self.air.today(at)["meals"]}
        self.assertEqual((meals["21:00"]["state"], meals["21:00"]["fed"]), ("done", 1))
        self.assertEqual(meals["18:00"]["state"], "missed")
        self.assertNotIn("next", [m["state"] for m in meals.values()])

    def test_hopper_and_power_events(self):
        self.msg("event", {"cmd": "ATTR_PUSH_EVENT", "msgId": "1", "surplusGrain": True, "powerType": 2})
        self.msg("event", {"cmd": "ATTR_PUSH_EVENT", "msgId": "2", "surplusGrain": False, "powerType": 3})
        types = [e["type"] for e in self.air.read_events(10)]
        self.assertIn("food_low", types)
        self.assertIn("power", types)
        self.assertEqual(self.air.state["power"], "mains")

    def test_unknown_event_is_logged(self):
        self.msg("event", {"cmd": "SOMETHING_NEW_EVENT", "msgId": "z", "x": 1})
        self.assertEqual(self.air.read_events(1)[0]["type"], "device_event")

    def test_edit_plans_pushes_and_persists(self):
        new = [{"id": pl["id"], "time": pl["time"], "portions": pl["portions"], "days": pl["days"]} for pl in DAVE]
        new[0]["portions"] = 2
        self.air.apply_config({"plans": new})
        push = self.sent("service")[-1]
        self.assertEqual(push["cmd"], "FEEDING_PLAN_SERVICE")
        midnight = next(x for x in push["plans"] if x["planId"] == 6122553)
        self.assertEqual(midnight["grainNum"], 2)
        with open(self.hub.config_path) as f:
            saved = json.load(f)
        self.assertEqual(saved["devices"][1]["plans"][0]["portions"], 2)

    def test_light(self):
        self.air.control("light", {"on": False})
        m = self.sent("service")[-1]
        self.assertEqual((m["cmd"], m["lightSwitch"], m["lightingStartTime"]), ("ATTR_SET_SERVICE", False, "08:00"))


if __name__ == "__main__":
    unittest.main()
