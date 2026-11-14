import math
import random
import unittest

from motion_dashboard import orientation as ori


def rotation(rng):
    """Випадкова ортонормована права трійка (рядки): «істинна» матриця з осей датчика в осі плати."""
    while True:
        a = [rng.gauss(0, 1) for _ in range(3)]
        b = [rng.gauss(0, 1) for _ in range(3)]
        x = ori._unit(a)
        c = ori._cross(x, b)
        if ori._norm(c) < 0.2:
            continue
        z = ori._unit(c)
        return [x, ori._cross(z, x), z]


def simulate(rng, noise=0.0, bias=(0.14, -0.06, 0.0), scale=0.95, m_true=None):
    """Показання «датчика» в шести положеннях: v_s = scale * M^T up_B + bias (+ шум)."""
    m = m_true or rotation(rng)
    out = {}
    for p in ori.POSITIONS:
        up = p["up_b"]
        v = [sum(m[r][c] * up[r] for r in range(3)) * scale + bias[c] + rng.gauss(0, noise) for c in range(3)]
        out[p["id"]] = v
    return m, out


class SolveTests(unittest.TestCase):
    def test_recovers_rotation_bias_and_scale(self):
        rng = random.Random(3)
        for _ in range(60):
            bias = (rng.uniform(-0.2, 0.2), rng.uniform(-0.2, 0.2), rng.uniform(-0.2, 0.2))
            scale = rng.uniform(0.9, 1.05)
            m_true, vecs = simulate(rng, 0.002, bias, scale)
            r = ori.solve(vecs)
            for i in range(3):
                for j in range(3):
                    self.assertAlmostEqual(r["matrix"][i][j], m_true[i][j], delta=0.01)
                self.assertAlmostEqual(r["accel_bias"][i], bias[i], delta=0.01)
            self.assertAlmostEqual(r["accel_scale"], scale, delta=0.005)
            self.assertEqual(r["quality"], "добра")

    def test_corrected_vectors_match_expected_axes(self):
        rng = random.Random(5)
        m_true, vecs = simulate(rng, 0.0, (0.15, -0.07, 0.03), 0.952)
        r = ori.solve(vecs)
        for p in ori.POSITIONS:
            got = ori.apply(r, vecs[p["id"]])
            for i in range(3):
                self.assertAlmostEqual(got[i], p["up_b"][i], places=3)

    def test_roman_case_axes_turned_by_90_degrees(self):
        # датчик повернуто на 90° навколо вертикалі плати: його X дивиться «вперед», Y «вліво»
        m_true = [[0, -1, 0], [1, 0, 0], [0, 0, 1]]      # x_B = −y_s, y_B = x_s
        _, vecs = simulate(random.Random(1), 0.0, (0.15, -0.07, 0.0), 0.95, m_true=m_true)
        r = ori.solve(vecs)
        right_tilt_sensor = [vecs["top"][i] * 0.9 + vecs["right"][i] * 0.1 for i in range(3)]       # трохи нахилена вправо
        up_b = ori.apply(r, right_tilt_sensor)
        self.assertLess(up_b[0], -0.05)                    # модель нахиляється вправо, а не вперед
        self.assertAlmostEqual(up_b[1], 0.0, places=2)

    def test_gyro_bias_is_mean_of_windows(self):
        _, vecs = simulate(random.Random(2))
        r = ori.solve(vecs, [[-3.5, 0.4, -1.0], [-3.7, 0.5, -1.2], [-3.6, 0.45, -1.1]])
        self.assertEqual(r["gyro_bias"], [-3.6, 0.45, -1.1])
        self.assertIsNone(ori.solve(vecs)["gyro_bias"])

    def test_mirrored_assembly_is_rejected(self):
        rng = random.Random(4)
        _, vecs = simulate(rng)
        vecs["left"], vecs["right"] = vecs["right"], vecs["left"]          # переплутані ліве й праве
        with self.assertRaises(ori.OrientationError) as cm:
            ori.solve(vecs)
        self.assertIn("дзеркальн", str(cm.exception))

    def test_missing_or_unchanged_positions_are_rejected(self):
        _, vecs = simulate(random.Random(6))
        partial = dict(vecs)
        del partial["left"]
        with self.assertRaises(ori.OrientationError):
            ori.solve(partial)
        same = {k: vecs["top"] for k in vecs}                              # плату не рухали
        with self.assertRaises(ori.OrientationError) as cm:
            ori.solve(same)
        self.assertIn("замала", str(cm.exception))

    def test_poor_quality_is_reported(self):
        rng = random.Random(8)
        _, vecs = simulate(rng, 0.0)
        vecs["front"] = [v + 0.25 for v in vecs["front"]]                  # одне положення «поплило»
        r = ori.solve(vecs)
        self.assertNotEqual(r["quality"], "добра")
        self.assertGreater(r["residual_g"], 0.05)

    def test_entry_is_tagged(self):
        _, vecs = simulate(random.Random(9))
        e = ori.entry(ori.solve(vecs), now=lambda: 1790000000)
        self.assertEqual((e["mode"], e["created_unix"]), ("six", 1790000000))


class PositionCheckTests(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(12)
        _, self.vecs = simulate(self.rng, 0.0)
        self.order = [p["id"] for p in ori.POSITIONS]

    def test_accepts_each_expected_position_in_order(self):
        captured = []
        for i, pid in enumerate(self.order):
            ok, why = ori.check_position(i, self.vecs[pid], captured)
            self.assertTrue(ok, (pid, why))
            captured.append(self.vecs[pid])

    def test_rejects_wrong_position(self):
        captured = [self.vecs["top"]]
        # на передньому ребрі очікується, а плату лишили лежати верхом угору
        ok, why = ori.check_position(1, self.vecs["top"], captured)
        self.assertFalse(ok)
        self.assertIn("не те положення", why)
        # на передньому ребрі очікується, а плату поклали на бік (праве ребро): теж кут 90°, але до третього положення це розрізнить
        ok, _ = ori.check_position(1, self.vecs["right"], captured)
        self.assertTrue(ok)               # перше ребро від «верхом угору» неможливо відрізнити; це перевіряється наступними
        captured = [self.vecs["top"], self.vecs["front"]]
        ok, why = ori.check_position(2, self.vecs["top"], captured)         # «верхом донизу» очікується, а лежить угору
        self.assertFalse(ok)

    def test_rejects_wrong_length(self):
        ok, why = ori.check_position(0, [0.0, 0.0, 2.0], [])
        self.assertFalse(ok)
        self.assertIn("довжина", why)

    def test_stillness_stats(self):
        still = [{"ax": 0.1, "ay": 0.0, "az": 0.95, "gx": -3.7, "gy": 0.4, "gz": -1.0} for _ in range(40)]
        st = ori.window_stats(still)
        self.assertTrue(ori.is_still(st))
        shaky = [dict(s, ax=0.1 + (0.1 if i % 2 else -0.1)) for i, s in enumerate(still)]
        self.assertFalse(ori.is_still(ori.window_stats(shaky)))
        spinning = [dict(s, gz=-1.0 + (30 if i % 2 else -30)) for i, s in enumerate(still)]
        self.assertFalse(ori.is_still(ori.window_stats(spinning)))


if __name__ == "__main__":
    unittest.main()
