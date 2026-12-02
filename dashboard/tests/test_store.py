import unittest

from motion_dashboard.store import Store

OPEN_A = '{"t_ms":100,"src":"log","event":"open","boot_id":"aaaa","unix_ms":1794665579089}'
OPEN_B = '{"t_ms":100,"src":"log","event":"open","boot_id":"bbbb","unix_ms":1794669999000}'
ACCEL = '{"t_ms":1000,"src":"accel","second":0,"moving":false,"avg_dev_g":0.0058}'
MOVE_START = '{"t_ms":59620,"src":"accel","event":"MOVE_START"}'
FREE_FALL = '{"t_ms":5100,"src":"accel","event":"FREE_FALL","duration_ms":100}'
IMPACT = '{"t_ms":5400,"src":"accel","event":"IMPACT","magnitude_g":4.5000}'
MARK_1 = '{"t_ms":2000,"src":"ui","event":"MARK","n":1}'
MARK_2 = '{"t_ms":3000,"src":"ui","event":"MARK","n":2}'
SHUTDOWN = '{"t_ms":9000,"src":"ui","event":"SHUTDOWN"}'
GPS_OK = '{"t_ms":21000,"src":"gps","fix":true,"lat":50.450100,"lon":30.523400,"speed_knots":0.30,"sats":8,"utc":"2026-11-15T12:00:08Z","alt_m":180.0,"course_deg":90.0,"hdop":1.20}'
GPS_LIMA = '{"t_ms":22000,"src":"gps","fix":true,"lat":-12.0464,"lon":-77.0428,"speed_knots":109.0,"sats":6,"utc":"2028-03-02T10:11:12Z","hdop":0.9}'
GPS_NOFIX = '{"t_ms":3000,"src":"gps","fix":false,"sats":0}'


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.store = Store(clock=self.clock)

    def feed(self, *lines, dedupe=False):
        return [self.store.ingest_line(x, dedupe=dedupe) for x in lines]

    def test_counters_and_events(self):
        self.feed(OPEN_A, ACCEL, MOVE_START, FREE_FALL, IMPACT)
        snap = self.store.snapshot()
        c = snap["counters"]
        self.assertEqual(c["lines"], 5)
        self.assertEqual(c["events_total"], 3)
        self.assertEqual(c["events"], {"MOVE_START": 1, "FREE_FALL": 1, "IMPACT": 1})
        self.assertEqual([e["event"] for e in snap["events"]], ["MOVE_START", "FREE_FALL", "IMPACT"])
        self.assertEqual(snap["events"][1]["duration_ms"], 100)
        self.assertEqual(snap["events"][2]["magnitude_g"], 4.5)
        self.assertEqual(len(snap["accel"]), 1)
        self.assertEqual(snap["boot"]["boot_id"], "aaaa")

    def test_button_events_are_listed_numbered_and_counted(self):
        self.feed(OPEN_A, ACCEL, MARK_1, MARK_2, IMPACT, SHUTDOWN)
        snap = self.store.snapshot()
        c = snap["counters"]
        self.assertEqual(c["events"], {"MARK": 2, "IMPACT": 1, "SHUTDOWN": 1})
        self.assertEqual(c["events_total"], 4)
        names = [(e["event"], e.get("n")) for e in snap["events"]]
        self.assertEqual(names, [("MARK", 1), ("MARK", 2), ("IMPACT", None), ("SHUTDOWN", None)])
        self.assertEqual(snap["events"][0]["t_ms"], 2000)

    def test_button_events_do_not_change_the_motion_phase(self):
        self.feed(OPEN_A, MOVE_START)
        self.assertEqual(self.store.snapshot()["phase"], "moving")
        self.feed(MARK_1, SHUTDOWN)
        self.assertEqual(self.store.snapshot()["phase"], "moving")     # позначка й вимкнення стану руху не чіпають

    def test_unknown_ui_row_without_event_is_ignored(self):
        self.feed(OPEN_A, '{"t_ms":5,"src":"ui","level":1}')
        snap = self.store.snapshot()
        self.assertEqual(snap["counters"]["events_total"], 0)
        self.assertEqual(snap["counters"]["bad_lines"], 0)

    def test_bad_and_empty_lines_do_not_break_or_count_as_rows(self):
        r = self.feed(OPEN_A, "", ACCEL[:30], "garbage", MOVE_START)
        self.assertEqual(r, ["ok", "empty", "bad", "bad", "ok"])
        c = self.store.snapshot()["counters"]
        self.assertEqual(c["lines"], 2)
        self.assertEqual(c["bad_lines"], 2)

    def test_gps_marks_suspicious_and_counts_nofix(self):
        self.feed(OPEN_A, GPS_NOFIX, GPS_OK, GPS_LIMA)
        snap = self.store.snapshot()
        c = snap["counters"]
        self.assertEqual((c["gps_fix"], c["gps_nofix"], c["gps_suspicious"]), (2, 1, 1))
        good, bad = snap["gps"]
        self.assertFalse(good["suspicious"])
        self.assertTrue(bad["suspicious"])
        self.assertIn("outside_region", bad["reasons"])
        self.assertIn("utc_far_from_clock", bad["reasons"])

    def test_gps_without_fix_has_no_point(self):
        self.feed(OPEN_A, GPS_NOFIX)
        self.assertEqual(self.store.snapshot()["gps"], [])

    def test_new_boot_resets_chart_series_but_keeps_events(self):
        self.feed(OPEN_A, ACCEL, MOVE_START, OPEN_B)
        snap = self.store.snapshot()
        self.assertEqual(snap["counters"]["boots"], 2)
        self.assertEqual(snap["accel"], [])  # графік лише для останнього запуску
        self.assertEqual(snap["counters"]["events_total"], 1)

    def test_duplicates_dropped_only_with_dedupe(self):
        # після перепідключення SSH tail присилає рядки вдруге
        self.assertEqual(self.feed(OPEN_A, ACCEL, ACCEL, dedupe=True), ["ok", "ok", "dup"])
        self.assertEqual(self.store.snapshot()["counters"]["duplicates"], 1)
        self.assertEqual(self.store.ingest_line(ACCEL, dedupe=False), "ok")

    def test_dedupe_forgets_old_boot_lines(self):
        self.feed(OPEN_A, ACCEL, OPEN_B, dedupe=True)
        self.assertEqual(self.store.ingest_line(ACCEL, dedupe=True), "ok")  # той самий текст у новому запуску

    def test_rate_uses_recent_window(self):
        for i in range(20):
            self.clock.t = i * 0.5
            self.store.ingest_line(ACCEL)
        self.clock.t = 9.5
        rate = self.store.snapshot()["counters"]["rate_lines_s"]
        self.assertTrue(1.5 < rate < 2.5, rate)
        self.clock.t = 100.0
        self.assertEqual(self.store.snapshot()["counters"]["rate_lines_s"], 0.0)

    def test_empty_snapshot(self):
        snap = self.store.snapshot()
        self.assertEqual(snap["counters"]["lines"], 0)
        self.assertEqual(snap["events"], [])
        self.assertEqual(snap["gps"], [])

    # --- GPS разом із рухом ---------------------------------------------------
    def test_gps_point_gets_moving_flag_from_accel(self):
        self.feed(OPEN_A, '{"t_ms":20002,"src":"accel","second":19,"moving":true,"avg_dev_g":0.2}', GPS_OK)
        self.assertIs(self.store.snapshot()["gps"][0]["moving"], True)
        self.feed('{"t_ms":22002,"src":"accel","second":21,"moving":false,"avg_dev_g":0.002}',
                  GPS_OK.replace('"t_ms":21000', '"t_ms":22400'))
        self.assertIs(self.store.snapshot()["gps"][1]["moving"], False)

    def test_gps_moving_is_none_without_recent_accel(self):
        self.feed(OPEN_A, GPS_OK)  # accel ще нема
        self.assertIsNone(self.store.snapshot()["gps"][0]["moving"])
        self.feed('{"t_ms":1002,"src":"accel","second":0,"moving":true,"avg_dev_g":0.2}', GPS_OK.replace('"t_ms":21000', '"t_ms":30000'))
        self.assertIsNone(self.store.snapshot()["gps"][1]["moving"])  # accel на 29 с старший за 1,5 с

    def test_event_gets_position_of_nearest_good_gps(self):
        self.feed(OPEN_A, GPS_OK, '{"t_ms":21400,"src":"accel","event":"IMPACT","magnitude_g":3.1}')
        ev = self.store.snapshot()["events"][0]
        self.assertEqual((ev["lat"], ev["lon"]), (50.4501, 30.5234))
        self.assertEqual(ev["gps_dt_ms"], -400)

    def test_event_picks_closer_of_two_neighbours(self):
        second = GPS_OK.replace('"t_ms":21000', '"t_ms":23000').replace("50.450100", "50.450900")
        self.feed(OPEN_A, GPS_OK, second, '{"t_ms":22700,"src":"accel","event":"FREE_FALL","duration_ms":100}')
        ev = self.store.snapshot()["events"][0]
        self.assertEqual(ev["lat"], 50.4509)

    def test_event_far_from_any_gps_has_no_position(self):
        self.feed(OPEN_A, GPS_OK, '{"t_ms":29000,"src":"accel","event":"MOVE_START"}')
        ev = self.store.snapshot()["events"][0]
        self.assertNotIn("lat", ev)

    def test_event_ignores_suspicious_gps_and_other_boots(self):
        self.feed(OPEN_A, GPS_LIMA, '{"t_ms":22100,"src":"accel","event":"MOVE_START"}')
        self.assertNotIn("lat", self.store.snapshot()["events"][0])  # єдина точка підозріла
        self.feed(OPEN_B, '{"t_ms":22200,"src":"accel","event":"MOVE_STOP"}')
        self.assertNotIn("lat", self.store.snapshot()["events"][1])  # GPS іншого запуску не підходить


if __name__ == "__main__":
    unittest.main()
