import unittest

from motion_dashboard.store import Store

OPEN_A = '{"t_ms":100,"src":"log","event":"open","boot_id":"aaaa","unix_ms":1794665579089}'
OPEN_B = '{"t_ms":100,"src":"log","event":"open","boot_id":"bbbb","unix_ms":1794669999000}'
ACCEL = '{"t_ms":1000,"src":"accel","second":0,"moving":false,"avg_dev_g":0.0058}'
MOVE_START = '{"t_ms":59620,"src":"accel","event":"MOVE_START"}'
FREE_FALL = '{"t_ms":5100,"src":"accel","event":"FREE_FALL","duration_ms":100}'
IMPACT = '{"t_ms":5400,"src":"accel","event":"IMPACT","magnitude_g":4.5000}'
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


if __name__ == "__main__":
    unittest.main()
