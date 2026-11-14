import http.client
import json
import math
import os
import random
import tempfile
import threading
import unittest

from motion_dashboard import orientation as ori
from motion_dashboard.calibration import Calibration
from motion_dashboard.server import make_server
from motion_dashboard.store import Store


def rotation(rng):
    """Випадкова ортонормована права трійка (рядки) = «істинна» матриця з осей датчика в осі моделі."""
    while True:
        a = [rng.gauss(0, 1) for _ in range(3)]
        b = [rng.gauss(0, 1) for _ in range(3)]
        x = ori._unit(a)
        z = ori._unit(ori._cross(x, b)) if ori._norm(ori._cross(x, b)) > 0.2 else None
        if z is None:
            continue
        y = ori._cross(z, x)
        return [x, y, z]


def to_sensor(m_true, up_b):
    """Вектор «вгору» в моделі -> у системі датчика: v_s = M^T v_B."""
    return [sum(m_true[r][c] * up_b[r] for r in range(3)) for c in range(3)]


class MathTests(unittest.TestCase):
    def test_flat_mode_recovers_known_rotation(self):
        rng = random.Random(7)
        for _ in range(50):
            m_true = rotation(rng)
            th = math.radians(rng.uniform(15, 50))
            a0 = to_sensor(m_true, [0, 0, 1])
            aR = to_sensor(m_true, [-math.sin(th), 0, math.cos(th)])        # праве ребро вниз
            m = ori.compute_matrix([v * 0.95 for v in a0], [v * 0.95 for v in aR], "flat")   # довжина 0,95 g, як у MPU
            for r in range(3):
                for c in range(3):
                    self.assertAlmostEqual(m[r][c], m_true[r][c], places=3)

    def test_held_mode_relabels_axes(self):
        rng = random.Random(11)
        for _ in range(30):
            m_true = rotation(rng)                       # з датчика в «світові» осі (x вправо, y вперед, z вгору) на початку
            th = math.radians(30)
            a0 = to_sensor(m_true, [0, 0, 1])
            aR = to_sensor(m_true, [-math.sin(th), 0, math.cos(th)])
            m = ori.compute_matrix(a0, aR, "held")
            # у стійці «лицем до себе» «вгору» світу = короткий бік плати (y моделі), нормаль плати дивиться на користувача (z моделі = −y світу)
            self.assertEqual([round(x, 3) for x in ori.apply(m, a0)], [0.0, 1.0, 0.0])
            up_b = ori.apply(m, aR)
            self.assertAlmostEqual(up_b[0], -math.sin(th), places=3)     # нахил вправо дає зсув «вгору» ліворуч у моделі
            self.assertAlmostEqual(up_b[1], math.cos(th), places=3)
            self.assertAlmostEqual(up_b[2], 0.0, places=3)

    def test_matrix_is_orthonormal_and_right_handed(self):
        for mode in ori.MODES:
            m = ori.compute_matrix([0.1, -0.05, 0.94], [-0.3, -0.05, 0.9], mode)
            for i in range(3):
                for j in range(3):
                    dot = sum(m[i][k] * m[j][k] for k in range(3))
                    self.assertAlmostEqual(dot, 1.0 if i == j else 0.0, places=3)
            cross = ori._cross(m[0], m[1])
            self.assertAlmostEqual(sum(cross[k] * m[2][k] for k in range(3)), 1.0, places=3)

    def test_roman_case_axes_swapped_by_90_degrees_is_fixed(self):
        # Датчик: його X дивиться «вперед», Y «вліво», Z «вгору» (поворот на 90° навколо вертикалі відносно моделі).
        def sensor(up_b):          # істинна матриця з датчика в модель: x_B = −y_s, y_B = x_s, z_B = z_s
            return [up_b[1], -up_b[0], up_b[2]]

        th = math.radians(30)
        a0 = sensor([0, 0, 1])
        aR = sensor([-math.sin(th), 0, math.cos(th)])
        m = ori.compute_matrix(a0, aR, "flat")
        right_tilt = ori.apply(m, aR)
        self.assertAlmostEqual(right_tilt[0], -math.sin(th), places=3)   # модель нахиляється вправо, а не вперед
        self.assertAlmostEqual(right_tilt[1], 0.0, places=3)
        forward_tilt_s = sensor([0, -math.sin(th), math.cos(th)])         # передній край вниз
        got = ori.apply(m, forward_tilt_s)
        self.assertAlmostEqual(got[1], -math.sin(th), places=3)

    def test_rejects_bad_input(self):
        good = ([0.0, 0.0, 1.0], [-0.5, 0.0, 0.866])
        with self.assertRaises(ori.OrientationError):
            ori.compute_matrix(good[0], good[1], "sideways")
        with self.assertRaises(ori.OrientationError) as cm:
            ori.compute_matrix(good[0], [0.0, 0.05, 0.998], "flat")        # нахил ≈ 3°
        self.assertIn("замалий", str(cm.exception))
        with self.assertRaises(ori.OrientationError):
            ori.compute_matrix([0, 0, 2.5], good[1], "flat")               # не 1 g
        with self.assertRaises(ori.OrientationError):
            ori.compute_matrix(good[0], good[0], "flat")                    # та сама стійка

    def test_summarize_requires_steady_board(self):
        steady = [{"ax": 0.1, "ay": 0.0, "az": 0.95, "gx": -3.7, "gy": 0.4, "gz": -1.0} for _ in range(60)]
        m = ori.summarize(steady)
        self.assertAlmostEqual(m["az"], 0.95)
        shaky = [dict(s, ax=0.1 + (0.2 if i % 2 else -0.2)) for i, s in enumerate(steady)]
        with self.assertRaises(ori.OrientationError) as cm:
            ori.summarize(shaky)
        self.assertIn("нерухомо", str(cm.exception))
        spinning = [dict(s, gz=-1.0 + (80 if i % 2 else -80)) for i, s in enumerate(steady)]
        with self.assertRaises(ori.OrientationError):
            ori.summarize(spinning)
        with self.assertRaises(ori.OrientationError):
            ori.summarize(steady[:5])


class FakeLive:
    """Підміна LiveSource: віддає потрібний вектор «вгору», lazily збільшуючи лічильник при кожному touch()."""

    def __init__(self):
        self.vec = [0.0, 0.0, 1.0]
        self.n = 0
        self.scales = (0.000598, 0.001064724)
        self.status = "streaming"

    def touch(self):
        self.n += 3        # «нові відліки» з'являються, поки хтось дивиться

    def info(self):
        return {"status": self.status, "error": "", "rate_hz": 33.0, "last_n": self.n}

    def since(self, n):
        return [{"n": i, "t": i * 0.03, "ax": self.vec[0], "ay": self.vec[1], "az": self.vec[2], "gx": -3.7, "gy": 0.4, "gz": -1.0}
                for i in range(n + 1, self.n + 1)]


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "cal.json")
        self.live = FakeLive()
        self.store = Store(calibration=Calibration(self.path))
        self.server = make_server(self.store, "127.0.0.1", 0, live=self.live, token="tok")
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        # швидкий годинник у capture: не чекаємо справжні секунди
        self._sleep, self._clock = ori.time.sleep, ori.time.monotonic
        ori.time.sleep = lambda s: None
        t = [0.0]

        def fake_clock():
            t[0] += 0.05
            return t[0]

        ori.time.monotonic = fake_clock
        ori.capture.__defaults__ = (3.0, 12.0, ori.time.sleep, fake_clock)

    def tearDown(self):
        ori.time.sleep, ori.time.monotonic = self._sleep, self._clock
        ori.capture.__defaults__ = (3.0, 12.0, self._sleep, self._clock)
        self.server.shutdown()
        self.server.server_close()

    def post(self, path, body, token="tok"):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("POST", path, body=json.dumps(body), headers={"Host": "127.0.0.1:%d" % self.port, "Content-Type": "application/json", "X-Dash-Token": token})
        r = c.getresponse()
        return r.status, json.loads(r.read())

    def state(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", "/api/state", headers={"Host": "127.0.0.1:%d" % self.port})
        return json.loads(c.getresponse().read())

    def test_two_step_flow_saves_matrix_and_persists(self):
        th = math.radians(30)
        self.live.vec = [0.1, -0.05, 0.94]
        s, r = self.post("/api/calibration/orientation/capture", {"pose": "hold", "mode": "flat"})
        self.assertEqual((s, r["step"]), (200, "hold"))
        self.live.vec = [-0.45, -0.05, 0.84]
        s, r = self.post("/api/calibration/orientation/capture", {"pose": "right"})
        self.assertEqual(s, 200, r)
        self.assertEqual(r["orientation"]["mode"], "flat")
        self.assertEqual(len(r["orientation"]["matrix"]), 3)
        self.assertEqual(self.state()["orientation"]["matrix"], r["orientation"]["matrix"])
        self.assertEqual(Calibration(self.path).orientation["matrix"], r["orientation"]["matrix"])   # пережило перезапуск
        s, r = self.post("/api/calibration/orientation/reset", {})
        self.assertEqual(s, 200)
        self.assertIsNone(self.state()["orientation"])
        self.assertFalse(os.path.exists(self.path))

    def test_right_before_hold_and_bad_inputs(self):
        s, r = self.post("/api/calibration/orientation/capture", {"pose": "right"})
        self.assertEqual(s, 409)
        self.assertIn("стійку", r["error"])
        self.assertEqual(self.post("/api/calibration/orientation/capture", {"pose": "left"})[0], 400)
        self.assertEqual(self.post("/api/calibration/orientation/capture", {"pose": "hold", "mode": "x"})[0], 400)
        self.assertEqual(self.post("/api/calibration/orientation/capture", {"pose": "hold", "seconds": "abc"})[0], 400)
        self.assertEqual(self.post("/api/calibration/orientation/capture", {"pose": "hold"}, token="bad")[0], 403)

    def test_small_tilt_is_rejected_and_hold_survives(self):
        self.live.vec = [0.0, 0.0, 1.0]
        self.post("/api/calibration/orientation/capture", {"pose": "hold"})
        self.live.vec = [0.0, 0.03, 1.0]
        s, r = self.post("/api/calibration/orientation/capture", {"pose": "right"})
        self.assertEqual(s, 409)
        self.assertIn("замалий", r["error"])
        self.live.vec = [-0.5, 0.0, 0.866]
        s, r = self.post("/api/calibration/orientation/capture", {"pose": "right"})
        self.assertEqual(s, 200, r)                              # «стійка» після невдачі зберігається: можна повторити лише другий крок

    def test_no_stream_error(self):
        self.live.status = "connecting"
        s, r = self.post("/api/calibration/orientation/capture", {"pose": "hold"})
        self.assertEqual(s, 409)
        self.assertIn("потік", r["error"])

    def test_gyro_calibration_keeps_orientation(self):
        cal = Calibration(self.path)
        cal.set_orientation({"matrix": [[1, 0, 0], [0, 1, 0], [0, 0, 1]], "mode": "flat"})
        cal.reset()                                               # скидання нуля гіроскопа не стирає осі
        self.assertIsNotNone(Calibration(self.path).orientation)
        cal.clear_orientation()
        self.assertFalse(os.path.exists(self.path))


if __name__ == "__main__":
    unittest.main()
