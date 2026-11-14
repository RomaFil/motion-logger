import unittest

from motion_dashboard.parse import GpsChecker, haversine_m, parse_line, parse_utc

# Рядки взято з реального виводу `motion_logger --replay` на записі 01.11.2026 (accel, події, open)
# і з прикладів у README репозиторію (gps).
OPEN = '{"t_ms":81227,"src":"log","event":"open","boot_id":"7d077c30-39b1-42ae-912e-a5056ba8dc0c","unix_ms":1794665579089}'
ACCEL = '{"t_ms":1000,"src":"accel","second":0,"moving":false,"avg_dev_g":0.0058}'
MOVE = '{"t_ms":59620,"src":"accel","event":"MOVE_START"}'
GPS_OK = '{"t_ms":21000,"src":"gps","fix":true,"lat":50.450100,"lon":30.523400,"speed_knots":0.30,"sats":8,"utc":"2026-11-15T12:00:08Z","alt_m":180.0,"course_deg":90.0,"hdop":1.20}'


class ParseLineTests(unittest.TestCase):
    def test_real_accel_line(self):
        obj = parse_line(ACCEL)
        self.assertEqual(obj["src"], "accel")
        self.assertEqual(obj["second"], 0)
        self.assertFalse(obj["moving"])
        self.assertAlmostEqual(obj["avg_dev_g"], 0.0058)

    def test_real_event_line_with_newline_and_crlf(self):
        self.assertEqual(parse_line(MOVE + "\n")["event"], "MOVE_START")
        self.assertEqual(parse_line(MOVE + "\r\n")["event"], "MOVE_START")

    def test_bytes_input(self):
        self.assertEqual(parse_line(MOVE.encode("utf-8"))["t_ms"], 59620)

    def test_empty_and_whitespace_lines(self):
        self.assertIsNone(parse_line(""))
        self.assertIsNone(parse_line("\n"))
        self.assertIsNone(parse_line("   \t \r\n"))

    def test_truncated_last_line(self):
        # так виглядає рядок, недописаний при вимкненні живлення
        for cut in (5, 20, len(MOVE) - 1):
            self.assertIsNone(parse_line(MOVE[:cut]), msg="cut=%d" % cut)
        self.assertIsNone(parse_line(GPS_OK[: len(GPS_OK) // 2]))

    def test_garbage_and_wrong_shapes(self):
        self.assertIsNone(parse_line("not json"))
        self.assertIsNone(parse_line("[1,2,3]"))
        self.assertIsNone(parse_line('{"src":"accel"}'))  # нема t_ms
        self.assertIsNone(parse_line('{"t_ms":5}'))  # нема src
        self.assertIsNone(parse_line('{"t_ms":true,"src":"accel"}'))
        self.assertIsNone(parse_line(b"\xff\xfe{"))  # не UTF-8


class GpsCheckerTests(unittest.TestCase):
    def setUp(self):
        self.checker = GpsChecker()
        self.checker.new_boot(parse_line(OPEN))

    def row(self, **kw):
        base = parse_line(GPS_OK)
        base.update(kw)
        return base

    def test_genuine_position_in_kyiv_is_not_suspicious(self):
        self.assertEqual(self.checker.check(self.row(utc="2026-11-15T12:00:08Z")), [])

    def test_lima_with_2028_date_is_suspicious(self):
        # підмінений сигнал: позиція в Лімі й дата 2028 року
        reasons = self.checker.check(self.row(lat=-12.0464, lon=-77.0428, utc="2028-03-02T10:11:12Z"))
        self.assertIn("outside_region", reasons)
        self.assertIn("utc_far_from_clock", reasons)

    def test_wrong_date_alone_is_suspicious(self):
        reasons = self.checker.check(self.row(utc="2028-03-02T10:11:12Z"))
        self.assertEqual(reasons, ["utc_far_from_clock"])

    def test_position_outside_region_alone(self):
        reasons = self.checker.check(self.row(lat=48.8566, lon=2.3522))  # Париж
        self.assertEqual(reasons, ["outside_region"])

    def test_jump_between_fixes(self):
        self.assertEqual(self.checker.check(self.row(t_ms=1000, utc="2026-11-15T12:00:08Z")), [])
        reasons = self.checker.check(self.row(t_ms=2000, lat=50.9, lon=30.9, utc="2026-11-15T12:00:09Z"))
        self.assertEqual(reasons, ["jump"])

    def test_slow_walk_is_not_a_jump(self):
        self.checker.check(self.row(t_ms=1000))
        self.assertEqual(self.checker.check(self.row(t_ms=2000, lat=50.45011, lon=30.52341)), [])

    def test_untrustworthy_reference_clock_skips_time_check(self):
        # годинник Pi до NTP (1970): дату GPS не порівнюємо
        checker = GpsChecker()
        checker.new_boot({"t_ms": 10, "unix_ms": 5000})
        self.assertEqual(checker.check(self.row()), [])

    def test_missing_utc_skips_time_check(self):
        row = self.row()
        del row["utc"]
        self.assertEqual(self.checker.check(row), [])

    def test_custom_region(self):
        checker = GpsChecker(region=(-13.0, -11.0, -78.0, -76.0))
        checker.new_boot(parse_line(OPEN))
        self.assertEqual(checker.check(self.row(lat=-12.0464, lon=-77.0428)), [])


class HelperTests(unittest.TestCase):
    def test_parse_utc(self):
        self.assertEqual(parse_utc("2026-11-15T12:00:08Z").year, 2026)
        self.assertIsNone(parse_utc("2026-11-15 12:00:08"))
        self.assertIsNone(parse_utc(None))

    def test_haversine_known_distance(self):
        # Київ — Львів ≈ 470 км
        d = haversine_m(50.4501, 30.5234, 49.8397, 24.0297)
        self.assertTrue(460000 < d < 480000, d)


if __name__ == "__main__":
    unittest.main()
