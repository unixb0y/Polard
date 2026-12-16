"""Camera pictures: photos saved per day, old days deleted, live frames, the web API paths.

Run from daemon/:  python3 -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import polard  # noqa: E402
from test_hub import CONFIG, FakeClient  # noqa: E402  (discover puts tests/ on the path)

JPEG = b"\xff\xd8\xff\xe0" + b"x" * 100 + b"\xff\xd9"


class CameraTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = self.dir.name
        self.client = FakeClient()
        self.hub = polard.Hub(json.loads(json.dumps(CONFIG)), config_path=os.path.join(d, "config.json"),
                              state_dir=d, events_path=os.path.join(d, "events.jsonl"), client=self.client)
        self.cam = self.hub.camera

    def tearDown(self):
        self.dir.cleanup()

    def test_on_by_default_and_subscribed(self):
        self.assertIsNotNone(self.cam)
        self.hub._on_connect(self.client, None, None, 0)
        for t in ("polar/cam/photo", "polar/cam/frame", "polar/cam/state", "polar/cam/presence"):
            self.assertIn(t, self.client.subs)

    def test_off_with_empty_prefix(self):
        cfg = json.loads(json.dumps(CONFIG))
        cfg["camera"] = {"topic_prefix": ""}
        h = polard.Hub(cfg, config_path=os.path.join(self.dir.name, "c.json"), state_dir=self.dir.name,
                       events_path=os.path.join(self.dir.name, "e.jsonl"), client=FakeClient())
        self.assertIsNone(h.camera)

    def test_photo_saved_and_listed(self):
        self.hub.route("polar/cam/photo", JPEG)
        self.hub.route("polar/cam/photo", JPEG)          # same second: a second file, not overwritten
        days = self.cam.days()
        self.assertEqual(len(days), 1)
        self.assertEqual(days[0]["count"], 2)
        photos = self.cam.photos(days[0]["date"])
        self.assertEqual(len(photos), 2)
        self.assertLess(abs(photos[0]["t"] - time.time()), 5)
        with open(self.cam.photo_path(photos[0]["name"]), "rb") as f:
            self.assertEqual(f.read(), JPEG)
        self.assertEqual(self.cam.status()["latest"]["name"], photos[-1]["name"])

    def test_same_second_kept_in_order(self):
        t = time.time()
        names = [self.cam.save_photo(JPEG, when=t) for _ in range(11)]
        self.assertTrue(names[1].endswith("-2.jpg"))
        self.assertEqual([p["name"] for p in self.cam.photos(names[0].split("/")[0])], names)

    def test_not_saved_retained_or_not_jpeg(self):
        self.hub.route("polar/cam/photo", JPEG, retain=True)
        self.hub.route("polar/cam/photo", b"hello")
        self.assertEqual(self.cam.days(), [])

    def test_photo_path_rejects_other_names(self):
        self.hub.route("polar/cam/photo", JPEG)
        good = self.cam.status()["latest"]["name"]
        self.assertIsNotNone(self.cam.photo_path(good))
        for bad in ("../config.json", good.replace("/", "/../"), "2026-01-01/../../x.jpg", "", "/etc/passwd"):
            self.assertIsNone(self.cam.photo_path(bad), bad)
        self.assertEqual(self.cam.photos("../.."), [])

    def test_old_days_pruned(self):
        old = time.time() - 40 * 86400
        self.cam.save_photo(JPEG, when=old)
        self.cam.save_photo(JPEG)
        self.cam.prune(force=True)
        days = [d["date"] for d in self.cam.days()]
        self.assertEqual(days, [datetime.fromtimestamp(time.time(), self.hub.tz).strftime("%Y-%m-%d")])

    def test_size_cap_deletes_oldest_days_not_today(self):
        self.cam.cfg["max_mb"] = 0.0005                       # ~520 bytes: room for about four photos
        now = time.time()
        for d in (3, 2, 1):
            for _ in range(3):
                self.cam.save_photo(JPEG, when=now - d * 86400)
        for _ in range(8):
            self.cam.save_photo(JPEG, when=now)
        self.cam.prune(now=now, force=True)
        days = self.cam.days()
        self.assertEqual([d["date"] for d in days],
                         [datetime.fromtimestamp(now, self.hub.tz).strftime("%Y-%m-%d")])
        self.assertEqual(days[0]["count"], 8)                  # today is never deleted

    def test_live_frame_and_request(self):
        self.assertIsNone(self.cam.live_frame())
        self.hub.route("polar/cam/frame", JPEG)
        self.assertEqual(self.cam.live_frame(), JPEG)
        self.assertEqual(self.cam.days(), [])               # live frames are not stored
        self.cam.request_live()
        self.cam.request_live()                              # throttled
        sent = [s for s in self.client.sent if s[0] == "polar/cam/cmd/live"]
        self.assertEqual(sent, [("polar/cam/cmd/live", {"seconds": 45})])

    def test_state_online_only_when_live(self):
        self.hub.route("polar/cam/state", b'{"cat": false, "ip": "192.168.1.50"}', retain=True)
        st = self.cam.status()
        self.assertFalse(st["online"])                       # retained = maybe old
        self.assertEqual(st["ip"], "192.168.1.50")
        self.hub.route("polar/cam/state", b'{"cat": true}')
        self.assertTrue(self.cam.status()["online"])

    def test_presence_still_reaches_the_polar(self):
        self.hub.route("polar/cam/presence", b"NEAR")
        self.assertTrue(self.hub.devices["polar"].state["cam_cat"])


if __name__ == "__main__":
    unittest.main()
