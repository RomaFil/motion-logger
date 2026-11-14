import math
import unittest

from motion_dashboard import analysis

BIAS = (-3.0, 0.5, -1.0)


def accel_rows(boot, start_s, end_s, moving):
    return [{"boot": boot, "t_ms": s * 1000 + 1, "moving": moving, "avg_dev_g": 0.12 if moving else 0.002}
            for s in range(start_s, end_s)]


def gyro_rows(boot, start_s, end_s, rate_z, bias=BIAS):
    return [{"boot": boot, "t_ms": s * 1000 + 500, "x_dps": bias[0], "y_dps": bias[1], "z_dps": bias[2] + rate_z,
             "temp_c": 20.0} for s in range(start_s, end_s)]


def accel2_rows(boot, start_s, end_s, up=(0.0, 0.0, 1.0)):
    return [{"boot": boot, "t_ms": s * 1000 + 100, "x_g": up[0], "y_g": up[1], "z_g": up[2]} for s in range(start_s, end_s)]


class FindSessionsTests(unittest.TestCase):
    def test_merges_short_gaps_and_drops_blips(self):
        acc = accel_rows(1, 0, 20, False) + accel_rows(1, 20, 40, True) + accel_rows(1, 40, 43, False) \
            + accel_rows(1, 43, 60, True) + accel_rows(1, 60, 100, False) + accel_rows(1, 100, 103, True) \
            + accel_rows(1, 103, 140, False)
        sessions = analysis.find_sessions(acc)
        self.assertEqual(len(sessions), 1)            # пауза 3 с склеєна, спалах 3 с відкинуто
        self.assertEqual(sessions[0]["start_ms"], 20001)
        self.assertEqual(sessions[0]["end_ms"], 59001)
        self.assertAlmostEqual(sessions[0]["duration_s"], 40.0)

    def test_long_gap_splits_and_boots_are_separate(self):
        acc = accel_rows(1, 0, 20, True) + accel_rows(1, 20, 40, False) + accel_rows(1, 40, 60, True) \
            + accel_rows(2, 0, 20, True)
        s = analysis.find_sessions(acc)
        self.assertEqual([(x["boot"], x["start_ms"]) for x in s], [(1, 1), (1, 40001), (2, 1)])


class BiasTests(unittest.TestCase):
    def test_bias_ignores_samples_near_motion(self):
        acc = accel_rows(1, 0, 30, False) + accel_rows(1, 30, 60, True) + accel_rows(1, 60, 90, False)
        gyro = gyro_rows(1, 0, 30, 0) + gyro_rows(1, 30, 60, 50) + gyro_rows(1, 60, 90, 0)
        bias, n = analysis.estimate_gyro_bias(gyro, acc, 1)
        self.assertEqual(bias, BIAS)
        self.assertGreater(n, 40)

    def test_no_rest_samples_gives_zero(self):
        self.assertEqual(analysis.estimate_gyro_bias(gyro_rows(1, 0, 10, 5), accel_rows(1, 0, 10, True), 1), ((0.0, 0.0, 0.0), 0))


def circle_gps(boot, start_s, seconds, speed, rate_dps, lat0=50.0, lon0=30.0):
    """Точки GPS по колу: напрям крутиться проти годинникової з rate_dps, швидкість speed м/с."""
    kx = 111320.0 * math.cos(math.radians(lat0))
    x = y = 0.0
    out = []
    for i in range(seconds):
        h = math.radians(rate_dps * (i + 0.5))
        out.append({"boot": boot, "t_ms": (start_s + i) * 1000 + 700, "lat": lat0 + y / 110574.0, "lon": lon0 + x / kx,
                    "suspicious": False})
        x += speed * math.cos(h)
        y += speed * math.sin(h)
    return out


class AnalyzeSessionTests(unittest.TestCase):
    def setUp(self):
        # 10 с спокою, 72 с кола проти годинникової (10 °/с = 2 оберти), 10 с спокою.
        self.acc = accel_rows(1, 0, 10, False) + accel_rows(1, 10, 82, True) + accel_rows(1, 82, 92, False)
        self.gyro = gyro_rows(1, 0, 10, 0) + gyro_rows(1, 10, 82, 10.0) + gyro_rows(1, 82, 92, 0)
        self.a2 = accel2_rows(1, 0, 92)
        self.session = analysis.find_sessions(self.acc)[0]

    def test_turns_and_direction(self):
        r = analysis.analyze_session(self.session, self.acc, self.a2, self.gyro, [])
        self.assertAlmostEqual(r["turns"], 2.0, delta=0.05)
        self.assertEqual(r["direction"], "проти годинникової")
        self.assertEqual(r["gyro_bias"], [-3.0, 0.5, -1.0])
        self.assertEqual(r["speed_source"], "припущення")

    def test_clockwise_is_negative(self):
        gyro = gyro_rows(1, 0, 10, 0) + gyro_rows(1, 10, 82, -10.0) + gyro_rows(1, 82, 92, 0)
        r = analysis.analyze_session(self.session, self.acc, self.a2, gyro, [])
        self.assertLess(r["turns"], -1.9)
        self.assertEqual(r["direction"], "за годинниковою")

    def test_board_on_its_edge_still_measures_yaw_about_vertical(self):
        # плата стоїть на ребрі: «вгору» це вісь X; обертання навколо вертикалі видно в гіроскопі по X
        gyro = [{"boot": 1, "t_ms": s * 1000 + 500, "x_dps": 10.0 if 10 <= s < 82 else 0.0, "y_dps": 0.0, "z_dps": 0.0, "temp_c": 20}
                for s in range(92)]
        r = analysis.analyze_session(self.session, self.acc, accel2_rows(1, 0, 92, up=(1.0, 0.0, 0.0)), gyro, [])
        self.assertAlmostEqual(r["turns"], 2.0, delta=0.05)

    def test_dead_reckoning_circle_closes(self):
        # 36 с по 10 °/с = рівно одне коло; радіус v/ω = 1 / 0.1745 ≈ 5.7 м
        acc = accel_rows(1, 0, 10, False) + accel_rows(1, 10, 46, True) + accel_rows(1, 46, 56, False)
        gyro = gyro_rows(1, 0, 10, 0) + gyro_rows(1, 10, 46, 10.0) + gyro_rows(1, 46, 56, 0)
        s = analysis.find_sessions(acc)[0]
        r = analysis.analyze_session(s, acc, accel2_rows(1, 0, 56), gyro, [], speed_ms=1.0)
        end, start = r["path"][-1], r["path"][0]
        self.assertLess(math.hypot(end[0] - start[0], end[1] - start[1]), 0.8)
        self.assertEqual(len(r["path"]), len(r["samples"]) + 1)

    def test_gps_agreement(self):
        gps = circle_gps(1, 10, 72, speed=1.0, rate_dps=10.0)
        r = analysis.analyze_session(self.session, self.acc, self.a2, self.gyro, gps)
        self.assertEqual(r["speed_source"], "GPS")
        self.assertAlmostEqual(r["speed_ms"], 1.0, delta=0.1)
        # хорди по 4 с гублять частину повороту на краях (тут 72 с, ≈ 1,8 з 2 обертів); на довшому треку похибка менша
        self.assertAlmostEqual(abs(r["gps_turning_deg"]) / 360, 2.0, delta=0.3)
        self.assertTrue(r["gps_same_direction"])
        self.assertGreater(r["gps_agreement_pct"], 80)

    def test_gps_speed_above_walking_is_not_trusted(self):
        gps = circle_gps(1, 10, 72, speed=8.0, rate_dps=10.0)
        r = analysis.analyze_session(self.session, self.acc, self.a2, self.gyro, gps)
        self.assertEqual(r["speed_source"], "припущення")
        self.assertEqual(r["speed_ms"], analysis.DEFAULT_SPEED_MS)

    def test_suspicious_gps_is_ignored(self):
        gps = circle_gps(1, 10, 72, speed=1.0, rate_dps=10.0)
        for p in gps:
            p["suspicious"] = True
        r = analysis.analyze_session(self.session, self.acc, self.a2, self.gyro, gps)
        self.assertIsNone(r["gps_turning_deg"])
        self.assertIsNone(r["gps_agreement_pct"])

    def test_no_gyro_gives_none(self):
        self.assertIsNone(analysis.analyze_session(self.session, self.acc, self.a2, [], []))

    def test_summary_has_no_bulk(self):
        r = analysis.analyze_session(self.session, self.acc, self.a2, self.gyro, [])
        s = analysis.session_summary(r)
        self.assertNotIn("samples", s)
        self.assertNotIn("path", s)
        self.assertIn("turns", s)


if __name__ == "__main__":
    unittest.main()
