"""Web server: the page and its icons, on a real HTTP socket (127.0.0.1, random port).

Run from daemon/:  python3 -m unittest discover -s tests -v
"""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import polard  # noqa: E402
from test_hub import CONFIG, FakeClient  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n"


class WebTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = self.dir.name
        hub = polard.Hub(json.loads(json.dumps(CONFIG)), config_path=os.path.join(d, "config.json"),
                         state_dir=d, events_path=os.path.join(d, "events.jsonl"), client=FakeClient())
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), polard.make_handler(hub))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.dir.cleanup()

    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        c.request("GET", path)
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, r.getheader("Content-Type"), body

    def test_page_links_the_icons(self):
        status, ctype, body = self.get("/")
        self.assertEqual(status, 200)
        for path in polard.ICONS:
            self.assertIn(path.lstrip("/").encode(), body)

    def test_icons_served_as_png(self):
        for path in polard.ICONS:
            status, ctype, body = self.get(path)
            self.assertEqual((status, ctype), (200, "image/png"), path)
            self.assertTrue(body.startswith(PNG), path)

    def test_no_other_files(self):
        for path in ("/icons/../polard.py", "/icons/%2e%2e/polard.py", "/icons/x.png", "/polard.py"):
            status, ctype, body = self.get(path)
            self.assertNotEqual(ctype, "image/png", path)
            self.assertNotIn(b"import", body, path)


if __name__ == "__main__":
    unittest.main()
