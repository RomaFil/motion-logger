import inspect
import json
import re
import threading
import unittest
import urllib.error
import urllib.request

from motion_dashboard.__main__ import build_parser
from motion_dashboard.server import make_server
from motion_dashboard.store import Store

OPEN = '{"t_ms":100,"src":"log","event":"open","boot_id":"aaaa","unix_ms":1794665579089}'
MOVE = '{"t_ms":59620,"src":"accel","event":"MOVE_START"}'


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = Store()
        cls.store.ingest_line(OPEN)
        cls.store.ingest_line(MOVE)
        cls.server = make_server(cls.store, "127.0.0.1", 0)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def get(self, path):
        return urllib.request.urlopen("http://127.0.0.1:%d%s" % (self.port, path), timeout=5)

    def test_binds_to_loopback_by_default(self):
        # сторінка без пароля: типово слухає лише цей комп'ютер
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertEqual(inspect.signature(make_server).parameters["host"].default, "127.0.0.1")
        self.assertEqual(build_parser().parse_args(["--file", "x"]).host, "127.0.0.1")

    def test_state_json(self):
        r = self.get("/api/state")
        self.assertEqual(r.status, 200)
        self.assertIn("application/json", r.headers["Content-Type"])
        snap = json.loads(r.read())
        self.assertEqual(snap["counters"]["events"], {"MOVE_START": 1})

    def test_index_and_static(self):
        self.assertIn(b"Motion Logger", self.get("/").read())
        self.assertIn("text/javascript", self.get("/static/app.js").headers["Content-Type"])
        self.assertIn("text/css", self.get("/static/style.css").headers["Content-Type"])
        self.assertIn("text/javascript", self.get("/static/calib.js").headers["Content-Type"])
        self.assertIn("image/svg+xml", self.get("/static/favicon.svg").headers["Content-Type"])

    def test_every_static_file_of_the_page_is_served(self):
        page = self.get("/").read().decode("utf-8")
        local = re.findall(r'(?:src|href)="(/static/[^"]+)"', page)
        self.assertIn("/static/favicon.svg", local)
        self.assertIn("/static/calib.js", local)
        for path in local:
            self.assertEqual(self.get(path).status, 200, path)

    def test_unknown_and_traversal_paths_are_404(self):
        for path in ("/nope", "/static/../server.py", "/static/..%2fserver.py", "/static/sub/app.js", "/static/"):
            with self.assertRaises(urllib.error.HTTPError, msg=path) as cm:
                self.get(path)
            self.assertEqual(cm.exception.code, 404, path)

    def test_post_not_allowed(self):
        req = urllib.request.Request("http://127.0.0.1:%d/api/state" % self.port, data=b"x", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 405)


if __name__ == "__main__":
    unittest.main()
