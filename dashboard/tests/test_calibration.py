import collections
import http.client
import json
import os
import tempfile
import threading
import unittest

from motion_dashboard import stillness
from motion_dashboard.calibration import Calibration, CalibrationError
from motion_dashboard.server import make_server
from motion_dashboard.store import Store

OPEN = '{"t_ms":100,"src":"log","event":"open","boot_id":"aaaa","unix_ms":1794665579089}'
BIAS = (-3.6, 0.1, -1.2)
ACC = (0.02, -0.06, 1.05)


def rows(seconds, moving=False, bias=BIAS, acc=ACC, noise=0.0):
    gyro, accel2, accel = [], [], []
    for s in range(seconds):
        n = noise * (1 if s % 2 else -1)
        gyro.append({"boot": 1, "t_ms": s * 1000 + 500, "x_dps": bias[0] + n, "y_dps": bias[1], "z_dps": bias[2], "temp_c": 18.5})
        accel2.append({"boot": 1, "t_ms": s * 1000 + 100, "x_g": acc[0], "y_g": acc[1], "z_g": acc[2] + n * 0.01})
        accel.append({"boot": 1, "t_ms": s * 1000 + 1, "moving": moving, "avg_dev_g": 0.13 if moving else 0.002})
    return gyro, accel2, accel


class CalibrationTests(unittest.TestCase):
    def test_gyro_bias_and_magnitude_scale(self):
        gyro, a2, ac = rows(70)
        cal = Calibration(None)
        d = cal.compute(gyro, a2, ac, 1, 60)
        self.assertEqual(d["gyro_bias"], [-3.6, 0.1, -1.2])
        self.assertEqual(d["temp_c"], 18.5)
        x, y, z = cal.correct_accel(*ACC)
        self.assertAlmostEqual((x * x + y * y + z * z) ** 0.5, 1.0, places=3)      # довжина вектора стала 1 g
        self.assertAlmostEqual(x / z, ACC[0] / ACC[2], places=3)                    # напрям не змінився

    def test_level_mode_zeroes_xy_and_makes_length_one(self):
        gyro, a2, ac = rows(70)
        cal = Calibration(None)
        cal.compute(gyro, a2, ac, 1, 60, level=True)
        x, y, z = cal.correct_accel(*ACC)
        self.assertAlmostEqual(x, 0.0, places=3)
        self.assertAlmostEqual(y, 0.0, places=3)
        self.assertAlmostEqual(z, 1.0, places=3)

    def test_level_mode_rejects_tilted_board(self):
        gyro, a2, ac = rows(70, acc=(0.5, 0.0, 0.87))
        with self.assertRaises(CalibrationError) as cm:
            Calibration(None).compute(gyro, a2, ac, 1, 60, level=True)
        self.assertIn("не лежить рівно", str(cm.exception))

    def test_refuses_when_moving_noisy_or_short(self):
        for args, text in (
            (dict(moving=True), "рух"),
            (dict(noise=2.0), "Гіроскоп шумить"),
        ):
            gyro, a2, ac = rows(70, **args)
            with self.assertRaises(CalibrationError, msg=text) as cm:
                Calibration(None).compute(gyro, a2, ac, 1, 60)
            self.assertIn(text, str(cm.exception))
        gyro, a2, ac = rows(10)
        with self.assertRaises(CalibrationError) as cm:
            Calibration(None).compute(gyro, a2, ac, 1, 60)
        self.assertIn("Замало даних", str(cm.exception))
        with self.assertRaises(CalibrationError):
            Calibration(None).compute([], [], [], 1, 60)

    def test_one_moving_second_inside_window_is_refused(self):
        gyro, a2, ac = rows(70)
        ac[40]["moving"] = True
        with self.assertRaises(CalibrationError):
            Calibration(None).compute(gyro, a2, ac, 1, 60)

    def test_persistence_and_reset(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "cal.json")
            gyro, a2, ac = rows(70)
            Calibration(path).compute(gyro, a2, ac, 1, 60)
            again = Calibration(path)
            self.assertEqual(again.gyro_bias, (-3.6, 0.1, -1.2))
            again.reset()
            self.assertFalse(os.path.exists(path))
            self.assertIsNone(Calibration(path).gyro_bias)

    def test_corrupt_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "cal.json")
            with open(path, "w") as f:
                f.write("{not json")
            self.assertIsNone(Calibration(path).gyro_bias)

    def test_temperature_warning(self):
        gyro, a2, ac = rows(70)
        cal = Calibration(None)
        cal.compute(gyro, a2, ac, 1, 60)
        self.assertFalse(cal.summary(20.0)["temp_warning"])
        self.assertTrue(cal.summary(25.0)["temp_warning"])


class StillnessTests(unittest.TestCase):
    def assess(self, moving=False, noise=0.0, bias=BIAS, rot=0.0):
        gyro, a2, ac = rows(8, moving=moving, noise=noise)
        for g in gyro:
            g["z_dps"] += rot
        return stillness.assess(collections.deque(ac), collections.deque(a2), collections.deque(gyro), bias, 1)

    def test_still_board_with_constant_bias_is_still(self):
        r = self.assess()
        self.assertTrue(r["still"])
        self.assertLess(r["gyro_peak_dps"], 0.1)          # зміщення нуля віднято

    def test_moving_board_is_not_still(self):
        r = self.assess(moving=True)
        self.assertFalse(r["still"])
        self.assertTrue(any("відхилення" in x for x in r["reasons"]))

    def test_slow_rotation_that_accelerometer_cannot_see(self):
        r = self.assess(rot=8.0)                           # акселерометр спокійний, але плата крутиться
        self.assertFalse(r["still"])
        self.assertTrue(any("обертання" in x for x in r["reasons"]))

    def test_without_bias_correction_a_still_board_would_look_rotating(self):
        r = self.assess(bias=(0.0, 0.0, 0.0))
        self.assertFalse(r["still"])                       # саме тому калібрування потрібне

    def test_too_little_data(self):
        self.assertIsNone(stillness.assess(collections.deque(), collections.deque(), collections.deque(), BIAS, 1))


class StoreRateAndApiTests(unittest.TestCase):
    def make_store(self, calibration=None):
        store = Store(calibration=calibration)
        store.ingest_line(OPEN)
        gyro, a2, ac = rows(60)
        for g, a, c in zip(gyro, a2, ac):
            store.ingest_line(json.dumps(dict(g, src="gyro")))
            store.ingest_line(json.dumps(dict(a, src="accel2")))
            store.ingest_line(json.dumps(dict(c, src="accel", second=c["t_ms"] // 1000)))
            store.ingest_line('{"t_ms":%d,"src":"gps","fix":false,"sats":0}' % (c["t_ms"] + 700))
        return store

    def test_log_rate_is_whole_number_even_when_lines_arrive_in_a_burst(self):
        snap = self.make_store().snapshot(light=True)
        self.assertEqual(snap["rate_log_lines_s"], 4.0)     # 4 рядки на секунду за часом лога, незалежно від прибуття
        self.assertTrue(snap["stillness"]["still"])

    def test_accel2_mean_is_steady(self):
        snap = self.make_store().snapshot(light=True)
        avg = snap["accel2_avg"]
        self.assertAlmostEqual(avg["z_g"], ACC[2])
        self.assertEqual(avg["n"], 30)

    def test_snapshot_uses_calibration_bias(self):
        cal = Calibration(None)
        store = self.make_store(cal)
        self.assertEqual(store.snapshot(light=True)["gyro_bias_source"], "оцінка за спокоєм")
        store.calibrate(30)
        snap = store.snapshot(light=True)
        self.assertEqual(snap["gyro_bias_source"], "калібрування")
        self.assertEqual(snap["gyro_bias"], [-3.6, 0.1, -1.2])
        self.assertEqual(snap["calibration"]["gyro_bias"], [-3.6, 0.1, -1.2])
        store.calibration_reset()
        self.assertIsNone(store.snapshot(light=True)["calibration"])

    def test_http_endpoints_need_token(self):
        store = self.make_store()
        server = make_server(store, "127.0.0.1", 0, token="tok")
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            def post(path, body, token="tok"):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", path, body=json.dumps(body), headers={"Host": "127.0.0.1:%d" % port, "Content-Type": "application/json", "X-Dash-Token": token})
                r = c.getresponse()
                return r.status, json.loads(r.read())
            self.assertEqual(post("/api/calibration/run", {}, token="bad")[0], 403)
            status, body = post("/api/calibration/run", {"window_s": 30})
            self.assertEqual(status, 200)
            self.assertEqual(body["calibration"]["gyro_bias"], [-3.6, 0.1, -1.2])
            status, body = post("/api/calibration/run", {"window_s": "abc"})
            self.assertEqual(status, 400)
            self.assertEqual(post("/api/calibration/reset", {})[0], 200)
            self.assertEqual(post("/api/calibration/nope", {})[0], 404)
        finally:
            server.shutdown()
            server.server_close()


class EventDurationTests(unittest.TestCase):
    def test_pairs_get_duration_peak_and_age_basis(self):
        store = Store()
        store.ingest_line(OPEN)
        def second(sec):
            dev = 0.09 if 5 <= sec <= 7 else 0.002
            store.ingest_line('{"t_ms":%d,"src":"accel","second":%d,"moving":%s,"avg_dev_g":%s}' % (sec * 1000 + 1, sec, "true" if 5 <= sec <= 7 else "false", dev))
        for sec in range(6):
            second(sec)
        store.ingest_line('{"t_ms":5200,"src":"accel","event":"MOVE_START"}')
        for sec in range(6, 8):
            second(sec)
        store.ingest_line('{"t_ms":7900,"src":"accel","event":"MOVE_STOP"}')
        for sec in range(8, 20):          # рядки лога йдуть за зростанням часу
            second(sec)
        snap = store.snapshot(light=True)
        start, stop = snap["events"]
        self.assertNotIn("duration_ms", start)
        self.assertEqual(stop["duration_ms"], 2700)
        self.assertEqual(stop["peak_dev_g"], 0.09)
        self.assertEqual(snap["now_t_ms"], 19001)          # «скільки тому» рахується за часом лога поточного запуску


class WallClockTests(unittest.TestCase):
    def feed(self, store, lines):
        for l in lines:
            store.ingest_line(l)

    def test_gps_utc_gives_real_time_for_events(self):
        store = Store(wall_clock=lambda: 0)
        # open без синхронізованого годинника (unix_ms безглуздий): час беремо з GPS
        self.feed(store, ['{"t_ms":100,"src":"log","event":"open","boot_id":"b1","unix_ms":28085}',
                          '{"t_ms":5200,"src":"accel","event":"MOVE_START"}',
                          '{"t_ms":10000,"src":"gps","fix":true,"lat":50.0,"lon":30.0,"sats":6,"utc":"2026-11-14T18:00:10Z","hdop":1.2}'])
        ev = store.snapshot(light=True)["events"][0]
        self.assertEqual(ev["wall_src"], "час GPS")
        import datetime
        self.assertEqual(datetime.datetime.fromtimestamp(ev["wall_ms"] / 1000, datetime.timezone.utc).strftime("%H:%M:%S"), "18:00:05")   # 5,2 с від старту, GPS: 10 с = 18:00:10

    def test_valid_board_clock_beats_gps_and_arrival(self):
        store = Store(wall_clock=lambda: 1794679300.0)
        self.feed(store, ['{"t_ms":1000,"src":"log","event":"open","boot_id":"b2","unix_ms":1794679200000}',
                          '{"t_ms":4000,"src":"accel","event":"MOVE_START"}',
                          '{"t_ms":9000,"src":"gps","fix":true,"lat":50.0,"lon":30.0,"sats":6,"utc":"2026-11-14T10:00:00Z"}'])
        ev = store.snapshot(light=True)["events"][0]
        self.assertEqual(ev["wall_src"], "годинник плати")
        self.assertEqual(ev["wall_ms"], 1794679200000 - 1000 + 4000)

    def test_arrival_time_is_only_a_fallback_for_live_rows(self):
        store = Store(wall_clock=lambda: 2000.0)          # «зараз» = 2000 с
        self.feed(store, ['{"t_ms":100,"src":"log","event":"open","boot_id":"b3","unix_ms":28085}',
                          '{"t_ms":10000,"src":"accel","event":"MOVE_START"}'])
        ev = store.snapshot(light=True)["events"][0]
        self.assertEqual(ev["wall_src"], "час прибуття (приблизно)")
        self.assertEqual(ev["wall_ms"], 2000000)          # останній рядок t=10 с прибув «зараз»: подія на ту саму мить

    def test_catching_up_history_gets_no_arrival_time(self):
        store = Store(wall_clock=lambda: 2000.0)
        self.feed(store, ['{"t_ms":100,"src":"log","event":"open","boot_id":"b4","unix_ms":28085}'])
        for i in range(120):                              # історія приходить пачкою: хибний «живий» час не ставимо
            store.ingest_line('{"t_ms":%d,"src":"accel2","x_g":0,"y_g":0,"z_g":1}' % (200 + i * 1000))
        store.ingest_line('{"t_ms":50000,"src":"accel","event":"MOVE_START"}')
        ev = store.snapshot(light=True)["events"][0]
        self.assertIsNotNone(ev["wall_src"])               # перші 80 рядків ще могли дати «приблизно», але не після пачки
        self.assertLessEqual(2000000 - ev["wall_ms"], 200000)


if __name__ == "__main__":
    unittest.main()
