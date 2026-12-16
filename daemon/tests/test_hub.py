"""polard core + Polar device, without a broker: a fake MQTT client records what would be sent.

Run from daemon/:  python3 -m unittest discover -s tests -v
Needs only the standard library (no paho-mqtt).
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import polard  # noqa: E402
from devices.polar import Polar  # noqa: E402

SN = "AF05TESTSERIAL0001"
BASE = f"dl/PLAF109/{SN}/device"

CONFIG = {
    "mqtt_host": "127.0.0.1", "mqtt_port": 1883, "mqtt_user": "polard", "mqtt_pass": "pw",
    "timezone": "Europe/Berlin", "web_host": "127.0.0.1", "web_port": 8080, "web_password": "",
    "devices": [{
        "id": "polar", "type": "polar", "serial": SN, "cam_presence_topic": "polar/cam/presence",
        # disabled: a camera NEAR during an active window would also open the lid (time-dependent test)
        "windows": [{"enabled": False, "start": "07:00", "cup": 1, "duration": 45, "mode": "meal"}],
    }],
}


class FakeClient:
    def __init__(self):
        self.sent = []
        self.subs = []

    def publish(self, topic, payload, qos=0):
        self.sent.append((topic, json.loads(payload)))

    def subscribe(self, topic, qos=0):
        self.subs.append(topic)


class HubTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = self.dir.name
        self.paths = dict(config_path=os.path.join(d, "config.json"),
                          state_dir=d,
                          events_path=os.path.join(d, "events.jsonl"))
        self.client = FakeClient()

    def tearDown(self):
        self.dir.cleanup()

    def hub(self, cfg=None):
        cfg = json.loads(json.dumps(cfg or CONFIG))
        return polard.Hub(cfg, client=self.client, **self.paths)

    def msg(self, hub, kind, data, retain=False):
        hub.route(f"{BASE}/{kind}/post", json.dumps(data).encode(), retain)

    # ── config ──
    # ── routing ──
    def test_subscriptions(self):
        h = self.hub()
        h._on_connect(self.client, None, None, 0)
        self.assertIn(f"{BASE}/+/post", self.client.subs)
        self.assertIn("polar/cam/presence", self.client.subs)

    def test_heartbeat_sets_online(self):
        h = self.hub()
        self.msg(h, "heart", {"cmd": "HEARTBEAT", "rssi": -60, "temperature": 4.26})
        st = h.devices["polar"].status()
        self.assertTrue(st["online"])
        self.assertEqual(st["rssi"], -60)
        self.assertEqual(st["temperature"], 4.3)
        self.assertEqual((st["dev"], st["type"], st["serial"]), ("polar", "polar", SN))

    def test_ntp_reply(self):
        h = self.hub()
        self.msg(h, "ntp", {"cmd": "NTP", "msgId": "m1", "ts": polard.time.time() * 1000})
        topic, reply = self.client.sent[-1]
        self.assertEqual(topic, f"{BASE}/ntp/sub")
        self.assertEqual(reply["code"], 0)          # never 2030
        self.assertEqual(reply["msgId"], "m1")
        self.assertFalse(reply["calibrationTag"])

    def test_retained_and_foreign_messages_ignored(self):
        h = self.hub()
        self.msg(h, "heart", {"cmd": "HEARTBEAT", "rssi": -1}, retain=True)
        h.route("dl/PLAF109/OTHER/device/heart/post", b'{"cmd": "HEARTBEAT"}')
        h.route(f"{BASE}/heart/post", b"not json")
        self.assertFalse(h.devices["polar"].state["online"])
        self.assertEqual(self.client.sent, [])

    def test_feed_event_echo_and_lid(self):
        h = self.hub()
        self.msg(h, "event", {"cmd": "WET_GRAIN_OUTPUT_EVENT", "msgId": "e1", "execStep": "OPEN_DOOR",
                              "planId": 666666666, "plate": 2})
        dev = h.devices["polar"]
        self.assertTrue(dev.state["lid_open"])
        self.assertEqual(dev.state["plate"], 2)
        topic, echo = self.client.sent[-1]
        self.assertEqual(topic, f"{BASE}/event/sub")
        self.assertEqual((echo["cmd"], echo["msgId"], echo["execStep"], echo["code"]),
                         ("WET_GRAIN_OUTPUT_EVENT", "e1", "OPEN_DOOR", 0))
        self.assertEqual(dev.read_events(1)[0]["type"], "lid_open")

    def test_camera_presence(self):
        h = self.hub()
        h.route("polar/cam/presence", b"NEAR", retain=True)
        self.assertTrue(h.devices["polar"].state["cam_cat"])
        h.route("polar/cam/presence", b'{"cat": false}')
        self.assertFalse(h.devices["polar"].state["cam_cat"])
        types = [e["type"] for e in h.devices["polar"].read_events(10)]
        self.assertEqual(types, ["cam_cat_gone", "cam_cat"])

    # ── files ──
    def test_state_file_per_device(self):
        with open(os.path.join(self.dir.name, "state-polar.json"), "w") as f:
            json.dump({"plate": 3, "firmware": "2.0.38"}, f)
        h = self.hub()
        self.assertEqual(h.devices["polar"].state["plate"], 3)
        self.msg(h, "heart", {"cmd": "HEARTBEAT", "rssi": -50})
        with open(os.path.join(self.dir.name, "state-polar.json")) as f:
            self.assertEqual(json.load(f)["firmware"], "2.0.38")

    def test_events_per_device(self):
        with open(self.paths["events_path"], "w") as f:
            f.write(json.dumps({"t": 1, "dev": "polar", "type": "pet_near"}) + "\n")
            f.write(json.dumps({"t": 2, "dev": "air", "type": "feed"}) + "\n")
        h = self.hub()
        self.assertEqual([e["type"] for e in h.devices["polar"].read_events()], ["pet_near"])
        self.assertEqual(len(h.events.read()), 2)


class DeviceTypesTest(unittest.TestCase):
    def test_registry(self):
        from devices import DEVICE_TYPES
        self.assertIs(DEVICE_TYPES["polar"], Polar)


if __name__ == "__main__":
    unittest.main()


class EventLogTrimTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "events.jsonl")

    def tearDown(self):
        self.dir.cleanup()

    def write(self, ts):
        with open(self.path, "w") as f:
            for t in ts:
                f.write(json.dumps({"t": t, "dev": "polar", "type": "pet_near", "pad": "x" * 100}) + "\n")

    def test_old_events_dropped(self):
        now = 1_800_000_000
        self.write([now - 200 * 86400, now - 100 * 86400, now - 10])
        log = polard.EventLog(self.path, keep_days=180, max_mb=50)
        log.trim(now=now, force=True)
        self.assertEqual([e["t"] for e in log.read()], [now - 10, now - 100 * 86400])

    def test_size_cap_keeps_newest(self):
        now = 1_800_000_000
        self.write([now - i for i in range(2000, 0, -1)])       # ~250 KB, oldest first
        log = polard.EventLog(self.path, keep_days=180, max_mb=0.1)
        log.trim(now=now, force=True)
        self.assertLessEqual(os.path.getsize(self.path), 0.1 * 1024 * 1024)
        self.assertEqual(log.read(1)[0]["t"], now - 1)            # the newest survived

    def test_nothing_to_do_leaves_file(self):
        now = 1_800_000_000
        self.write([now - 5, now - 1])
        before = os.stat(self.path).st_mtime_ns
        polard.EventLog(self.path).trim(now=now, force=True)
        self.assertEqual(os.stat(self.path).st_mtime_ns, before)
