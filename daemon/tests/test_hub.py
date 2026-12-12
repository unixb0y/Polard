"""polard core + Polar device, without a broker: a fake MQTT client records what would be sent.

Run from daemon/:  python3 -m unittest discover -s tests -v
Needs only the standard library (no paho-mqtt).
"""
import hashlib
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

OLD_FLAT_CONFIG = {
    "mqtt_host": "127.0.0.1", "mqtt_port": 1883, "mqtt_user": "polard", "mqtt_pass": "pw",
    "serial": SN, "timezone": "Europe/Berlin", "web_host": "127.0.0.1", "web_port": 8080,
    "web_password": "", "ir_timeout": 2, "default_duration": 45, "close_door_time": 30,
    "plan_horizon_days": 7, "max_plans": 3, "meal_bite_minutes": 5, "chime_on_open": True,
    "reopen_cooldown": 20, "cam_presence_topic": "polar/cam/presence",
    # disabled: a camera NEAR during an active window would also open the lid (time-dependent test)
    "windows": [{"enabled": False, "start": "07:00", "cup": 1, "duration": 45, "mode": "meal"}],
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
                          state_path=os.path.join(d, "state.json"),
                          events_path=os.path.join(d, "events.jsonl"))
        self.client = FakeClient()

    def tearDown(self):
        self.dir.cleanup()

    def hub(self, cfg=None):
        cfg, _ = polard.migrate_config(json.loads(json.dumps(cfg or OLD_FLAT_CONFIG)))
        return polard.Hub(cfg, client=self.client, **self.paths)

    def msg(self, hub, kind, data, retain=False):
        hub.route(f"{BASE}/{kind}/post", json.dumps(data).encode(), retain)

    # ── config ──
    def test_migrate_flat_config(self):
        cfg, changed = polard.migrate_config(dict(OLD_FLAT_CONFIG))
        self.assertTrue(changed)
        self.assertEqual(cfg["mqtt_pass"], "pw")
        self.assertNotIn("serial", cfg)
        self.assertNotIn("windows", cfg)
        (dev,) = cfg["devices"]
        self.assertEqual((dev["id"], dev["type"], dev["serial"]), ("polar", "polar", SN))
        self.assertEqual(dev["windows"], OLD_FLAT_CONFIG["windows"])
        self.assertEqual(dev["cam_presence_topic"], "polar/cam/presence")
        again, changed = polard.migrate_config(cfg)
        self.assertFalse(changed)
        self.assertIs(again, cfg)

    def test_config_rev_unchanged_by_migration(self):
        """A page opened before the update keeps saving without a spurious 409."""
        keys = ("timezone", "default_duration", "close_door_time", "ir_timeout", "meal_bite_minutes",
                "chime_on_open", "reopen_cooldown", "plan_horizon_days", "windows")
        blob = json.dumps({k: OLD_FLAT_CONFIG.get(k) for k in keys}, sort_keys=True)
        old_rev = hashlib.sha1(blob.encode()).hexdigest()[:12]
        self.assertEqual(self.hub().devices["polar"].config_rev(), old_rev)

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
    def test_state_file_per_device_and_legacy_state(self):
        with open(self.paths["state_path"], "w") as f:
            json.dump({"plate": 3, "firmware": "2.0.38"}, f)
        h = self.hub()
        self.assertEqual(h.devices["polar"].state["plate"], 3)
        self.msg(h, "heart", {"cmd": "HEARTBEAT", "rssi": -50})
        with open(os.path.join(self.dir.name, "state-polar.json")) as f:
            self.assertEqual(json.load(f)["firmware"], "2.0.38")

    def test_legacy_events_belong_to_polar(self):
        with open(self.paths["events_path"], "w") as f:
            f.write(json.dumps({"t": 1, "type": "pet_near"}) + "\n")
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
