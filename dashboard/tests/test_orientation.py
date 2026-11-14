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


def reading(m, up, scale, bias, rng=None, noise=0.0):
    """Показання датчика, коли «вгору» в осях плати дорівнює up: v_s = scale * M^T up + bias (+ шум)."""
    return [sum(m[r][c] * up[r] for r in range(3)) * scale + bias[c] + (rng.gauss(0, noise) if rng else 0.0) for c in range(3)]


def simulate(rng, noise=0.0, bias=(0.14, -0.06, 0.0), scale=0.95, m_true=None, lean_deg=0.0):
    """Показання «датчика» в п'яти положеннях. lean_deg: випадковий нахил стоячої плати від вертикалі (рука не тримає ідеально)."""
    m = m_true or rotation(rng)
    out = {}
    for p in ori.POSITIONS:
        up = list(p["up_b"])
        if lean_deg and p["id"] in ("front", "back", "right"):
            t = math.radians(rng.uniform(-lean_deg, lean_deg))
            other = [0, 0, 1] if p["id"] != "right" else [0, 1, 0]
            up = ori._unit([up[i] * math.cos(t) + other[i] * math.sin(t) for i in range(3)])
        out[p["id"]] = reading(m, up, scale, bias, rng, noise)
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

    def test_hand_held_edges_do_not_spoil_bias_and_scale(self):
        # плату тримають рукою: нахил до 5° від вертикалі в кожному положенні. Точки лежать на тій самій сфері, тож зміщення й масштаб точні
        rng = random.Random(21)
        for _ in range(40):
            bias = (rng.uniform(-0.2, 0.2), rng.uniform(-0.2, 0.2), rng.uniform(-0.2, 0.2))
            scale = rng.uniform(0.9, 1.05)
            m_true, vecs = simulate(rng, 0.001, bias, scale, lean_deg=5.0)
            r = ori.solve(vecs)
            for i in range(3):
                self.assertAlmostEqual(r["accel_bias"][i], bias[i], delta=0.01)
            self.assertAlmostEqual(r["accel_scale"], scale, delta=0.005)
            for i in range(3):          # осі відхиляються не більш ніж на ~8° (нахил руки)
                dot = sum(r["matrix"][i][j] * m_true[i][j] for j in range(3))
                self.assertGreater(dot, math.cos(math.radians(8)))

    def test_corrected_vectors_match_expected_axes(self):
        rng = random.Random(5)
        m_true, vecs = simulate(rng, 0.0, (0.15, -0.07, 0.03), 0.952)
        r = ori.solve(vecs)
        for p in ori.POSITIONS:
            got = ori.apply(r, vecs[p["id"]])
            for i in range(3):
                self.assertAlmostEqual(got[i], p["up_b"][i], places=3)

    def test_roman_case_sensor_turned_in_the_board(self):
        # датчик повернуто на 90° навколо вертикалі плати: його X дивиться «вперед», Y «вліво»
        m_true = [[0, -1, 0], [1, 0, 0], [0, 0, 1]]      # x_B = −y_s, y_B = x_s
        _, vecs = simulate(random.Random(1), 0.0, (0.15, -0.07, 0.0), 0.95, m_true=m_true)
        r = ori.solve(vecs)
        # плату нахилили вправо (праве ребро вниз): up_B = (−s, 0, c) у осях плати
        tilt = reading(m_true, [-0.1, 0.0, 0.995], 0.95, (0.15, -0.07, 0.0))
        up_b = ori.apply(r, tilt)
        self.assertLess(up_b[0], -0.05)                    # праве ребро вниз = x-складова вгору від'ємна
        self.assertAlmostEqual(up_b[1], 0.0, places=2)
        # і вперед (ближнє ребро вгору, далеке вниз): up_B = (0, −s, c)
        up_b = ori.apply(r, reading(m_true, [0.0, -0.1, 0.995], 0.95, (0.15, -0.07, 0.0)))
        self.assertLess(up_b[1], -0.05)
        self.assertAlmostEqual(up_b[0], 0.0, places=2)

    def test_gyro_bias_is_mean_of_windows(self):
        _, vecs = simulate(random.Random(2))
        r = ori.solve(vecs, [[-3.5, 0.4, -1.0], [-3.7, 0.5, -1.2], [-3.6, 0.45, -1.1]])
        self.assertEqual(r["gyro_bias"], [-3.6, 0.45, -1.1])
        self.assertIsNone(ori.solve(vecs)["gyro_bias"])

    def test_left_edge_instead_of_right_is_rejected_as_mirrored(self):
        rng = random.Random(4)
        m, vecs = simulate(rng)
        vecs["right"] = reading(m, [1, 0, 0], 0.95, (0.14, -0.06, 0.0))      # поставили на ліве ребро
        with self.assertRaises(ori.OrientationError) as cm:
            ori.solve(vecs)
        self.assertIn("дзеркальн", str(cm.exception))

    def test_front_and_back_swapped_is_rejected(self):
        # ближнє й далеке переплутані: вісь y міняє знак, праве ребро це викриває дзеркальністю
        rng = random.Random(7)
        _, vecs = simulate(rng)
        vecs["front"], vecs["back"] = vecs["back"], vecs["front"]
        with self.assertRaises(ori.OrientationError):
            ori.solve(vecs)

    def test_missing_or_unchanged_positions_are_rejected(self):
        _, vecs = simulate(random.Random(6))
        partial = dict(vecs)
        del partial["right"]
        with self.assertRaises(ori.OrientationError):
            ori.solve(partial)
        same = {k: vecs["top"] for k in vecs}                              # плату не рухали
        with self.assertRaises(ori.OrientationError) as cm:
            ori.solve(same)
        self.assertIn("збігаються", str(cm.exception))

    def test_poor_quality_is_reported(self):
        rng = random.Random(8)
        _, vecs = simulate(rng, 0.0)
        vecs["home"] = [v + 0.3 for v in vecs["home"]]                      # повернули не туди, де лежала на початку
        r = ori.solve(vecs)
        self.assertNotEqual(r["quality"], "добра")
        self.assertGreater(r["home_offset_deg"], 5.0)

    def test_entry_is_tagged_and_keeps_geometry(self):
        _, vecs = simulate(random.Random(9))
        e = ori.entry(ori.solve(vecs), now=lambda: 1790000000)
        self.assertEqual((e["mode"], e["created_unix"], e["long_side"]), ("five", 1790000000, "across"))
        self.assertEqual(ori.entry(ori.solve(vecs), long_side="away")["long_side"], "away")
        self.assertEqual(ori.entry(ori.solve(vecs), long_side="що завгодно")["long_side"], "across")


class LevelTests(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(30)
        self.m, vecs = simulate(self.rng, 0.0)
        self.entry = ori.entry(ori.solve(vecs), now=lambda: 1790000000)

    def test_level_makes_the_current_pose_flat(self):
        # плата лежить на столі, але з нахилом 4° уперед і 2° вправо (стіл чи опора під роз'ємом)
        up = ori._unit([-math.sin(math.radians(2)), math.sin(math.radians(4)) * -1, 1.0])
        v = reading(self.m, up, 0.95, (0.14, -0.06, 0.0))
        before = ori.apply(self.entry, v)
        self.assertGreater(math.degrees(math.acos(before[2] / ori._norm(before))), 3.0)
        new, tilt = ori.level(self.entry, v, now=lambda: 1790000100)
        after = ori.apply(new, v)
        self.assertAlmostEqual(after[0], 0.0, places=3)
        self.assertAlmostEqual(after[1], 0.0, places=3)
        self.assertGreater(after[2], 0.999)
        self.assertAlmostEqual(tilt, 4.5, delta=0.5)
        self.assertEqual(new["updated_unix"], 1790000100)
        self.assertEqual(new["created_unix"], 1790000000)
        self.assertEqual(self.entry["matrix"], ori.entry(ori.solve(simulate(random.Random(30), 0.0)[1]), now=lambda: 1)["matrix"])   # оригінал не змінено

    def test_level_keeps_matrix_orthonormal_and_axes_roughly_in_place(self):
        up = ori._unit([0.06, -0.07, 1.0])
        v = reading(self.m, up, 0.95, (0.14, -0.06, 0.0))
        new, _ = ori.level(self.entry, v)
        mm = new["matrix"]
        for i in range(3):
            self.assertAlmostEqual(ori._norm(mm[i]), 1.0, places=3)
            for j in range(i + 1, 3):
                self.assertAlmostEqual(ori._dot(mm[i], mm[j]), 0.0, places=3)
        front = ori.apply(new, reading(self.m, [0, 1, 0], 0.95, (0.14, -0.06, 0.0)))
        self.assertGreater(front[1], 0.95)                       # ближнє ребро все ще «y вгору»

    def test_too_tilted_or_wrong_length_is_rejected(self):
        steep = reading(self.m, ori._unit([0.7, 0.0, 0.7]), 0.95, (0.14, -0.06, 0.0))
        with self.assertRaises(ori.OrientationError) as cm:
            ori.level(self.entry, steep)
        self.assertIn("нахилена", str(cm.exception))
        with self.assertRaises(ori.OrientationError):
            ori.level(self.entry, [0.0, 0.0, 2.0])


class PositionCheckTests(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(12)
        _, self.vecs = simulate(self.rng, 0.0)
        self.order = [p["id"] for p in ori.POSITIONS]

    def test_five_positions_in_order(self):
        self.assertEqual(self.order, ["top", "front", "back", "right", "home"])

    def test_accepts_each_expected_position_in_order(self):
        captured = []
        for i, pid in enumerate(self.order):
            ok, why = ori.check_position(i, self.vecs[pid], captured)
            self.assertTrue(ok, (pid, why))
            captured.append(self.vecs[pid])

    def test_rejects_wrong_position(self):
        captured = [self.vecs["top"]]
        # на ближньому ребрі очікується, а плату лишили лежати верхом угору
        ok, why = ori.check_position(1, self.vecs["top"], captured)
        self.assertFalse(ok)
        self.assertIn("не те положення", why)
        # далеке ребро має бути протилежним ближньому: те саме положення замість нього відхиляється
        captured = [self.vecs["top"], self.vecs["front"]]
        ok, _ = ori.check_position(2, self.vecs["front"], captured)
        self.assertFalse(ok)
        ok, _ = ori.check_position(2, self.vecs["back"], captured)
        self.assertTrue(ok)

    def test_home_must_return_to_the_first_position(self):
        captured = [self.vecs[p] for p in ("top", "front", "back", "right")]
        ok, why = ori.check_position(4, self.vecs["front"], captured)        # лишили на ребрі
        self.assertFalse(ok)
        self.assertIn("не те положення", why)
        # нахил на 25° від початкового домашнього теж відхиляється (допуск ≈ 14°)
        t = math.radians(25)
        m = rotation(random.Random(12))
        tilted = reading(m, [math.sin(t), 0.0, math.cos(t)], 0.95, (0.14, -0.06, 0.0))
        ok, _ = ori.check_position(4, tilted, captured)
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
