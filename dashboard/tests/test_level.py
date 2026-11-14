import http.client
import json
import random
import threading
import unittest

from motion_dashboard import orientation as ori
from motion_dashboard.server import make_server
from motion_dashboard.store import Store
from tests.test_orientation import reading, rotation, simulate

BIAS = (0.14, -0.06, 0.0)


class FakeLive:
    def __init__(self, vec, shaky=False):
        self.vec, self.shaky, self.touched = vec, shaky, 0

    def touch(self):
        self.touched += 1

    def window(self, seconds):
        rng = random.Random(1)
        amp = 0.15 if self.shaky else 0.001
        return [{"ax": self.vec[0] + rng.gauss(0, amp), "ay": self.vec[1] + rng.gauss(0, amp), "az": self.vec[2] + rng.gauss(0, amp),
                 "gx": -3.6, "gy": 0.4, "gz": -1.1, "t": i / 30.0} for i in range(30)]


class LevelEndpointTests(unittest.TestCase):
    def start(self, live, entry=True):
        self.store = Store()
        self.m, vecs = simulate(random.Random(30), 0.0)
        if entry:
            self.store.set_orientation(ori.entry(ori.solve(vecs), now=lambda: 1790000000))
        self.server = make_server(self.store, "127.0.0.1", 0, live=live, token="tok")
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close()))

    def post(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("POST", "/api/calibration/orientation/level", body="{}",
                  headers={"Host": "127.0.0.1:%d" % self.port, "Content-Type": "application/json", "X-Dash-Token": "tok"})
        r = c.getresponse()
        return r.status, json.loads(r.read())

    def test_level_applies_and_saves(self):
        m = rotation(random.Random(30))
        self.start(FakeLive(reading(m, ori._unit([0.05, -0.07, 1.0]), 0.95, BIAS)))
        s, r = self.post()
        self.assertEqual((s, r["ok"]), (200, True))
        self.assertGreater(r["level_deg"], 3.0)
        new = self.store.get_orientation()
        self.assertEqual(new["level_deg"], r["level_deg"])
        got = ori.apply(new, reading(m, ori._unit([0.05, -0.07, 1.0]), 0.95, BIAS))
        self.assertGreater(got[2] / ori._norm(got), 0.9999)

    def test_refuses_when_moving_or_without_axes(self):
        m = rotation(random.Random(30))
        self.start(FakeLive(reading(m, [0, 0, 1], 0.95, BIAS), shaky=True))
        s, r = self.post()
        self.assertEqual(s, 409)
        self.assertIn("рухається", r["error"])
        self.start(FakeLive(reading(m, [0, 0, 1], 0.95, BIAS)), entry=False)
        s, r = self.post()
        self.assertEqual(s, 409)
        self.assertIn("Спершу", r["error"])


if __name__ == "__main__":
    unittest.main()
