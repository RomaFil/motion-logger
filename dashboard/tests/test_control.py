import unittest

from motion_dashboard import control
from motion_dashboard.control import Control, ControlError

WIFI_TXT = "# мережі\nCOUNTRY=UA\nSSID=Home\nPSK=homepass1\nSSID2=Phone\nPSK2=phonepass\n"
STATUS_OUT = ("uptime_s=8771.34\ntemp_c=40.8\nssid=Home\nsignal_dbm=-72\nip_wlan=192.168.0.240\nip_eth=\n"
              "logger=running\nleds=auto\ndata_used_pct=1%\nlog_bytes=2479077\nkernel=6.12.61-v8-16k\n"
              "opts=--iio @mpu6050 --log /data/motion.jsonl --log-max-mb 50 --log-keep 10 --ui-gpio gpiochip0\nlog_total_bytes=5013333\n"
              "pi_unix=1790000000\nwg=up\nwg_ip=10.0.0.5/24\nwg_handshake=1789999940\nwg_transfer=2048 4096\nwg_pubkey=BOARDPUB=\n")
SCAN_OUT = ("bssid / frequency / signal level / flags / ssid\n"
            "b8:fb\t2437\t-70\t[WPA2-PSK-CCMP][ESS]\tHome\n"
            "fa:32\t2437\t-75\t[WPA2-PSK-CCMP][ESS]\tHome\n"
            "b8:fc\t5220\t-77\t[WPA2-PSK-CCMP][ESS]\tHome_5G\n"
            "ba:fb\t2437\t-78\t[WPA2-PSK-CCMP][ESS]\t\n"
            "aa:bb\t2412\t-60\t[ESS]\tCaf\\xd0\\xb5\n")


class FakeBoard:
    """Підміняє ssh: записує команди й stdin, віддає потрібний вивід."""

    def __init__(self, wifi=WIFI_TXT, status=STATUS_OUT, code=0):
        self.wifi, self.status, self.code = wifi, status, code
        self.log_reply = "changed\n"
        self.calls = []

    def __call__(self, cmd, stdin=None):
        self.calls.append((cmd, stdin))
        if self.code:
            return self.code, "", "ssh: connect to host: Connection timed out"
        if cmd.startswith("cat /boot/wifi.txt"):
            return 0, self.wifi, ""
        if cmd == control.STATUS_CMD:
            return 0, self.status, ""
        if cmd == control.SCAN_CMD:
            return 0, SCAN_OUT, ""
        if cmd == control.WIFI_WRITE_CMD:
            self.wifi = stdin.decode("utf-8")
            return 0, "written\n", ""
        if "--log-max-mb {" in cmd or "sed -i -e 's/--log-max-mb" in cmd:
            return 0, self.log_reply, ""
        if cmd == control.LED_AUTO_CMD:
            return 0, "auto\n", ""
        if "gpioset -m" in cmd:
            return 0, "manual\n", ""
        return 0, "started\n", ""


class WifiFileTests(unittest.TestCase):
    def test_parse_and_render_keep_other_lines(self):
        nets, other = control.parse_wifi_conf(WIFI_TXT)
        self.assertEqual([n["ssid"] for n in nets], ["Home", "Phone"])
        self.assertEqual(other, ["# мережі", "COUNTRY=UA"])
        self.assertEqual(control.render_wifi_conf(nets, other), WIFI_TXT)

    def test_parse_tolerates_crlf_and_gaps(self):
        nets, _ = control.parse_wifi_conf("SSID=A\r\nPSK=\r\nSSID3=C\r\nPSK3=ccccccccc\r\n")
        self.assertEqual([(n["slot"], n["ssid"], n["psk"]) for n in nets], [(1, "A", ""), (3, "C", "ccccccccc")])
        # після запису слоти щільні: 1 і 2
        self.assertIn("SSID2=C", control.render_wifi_conf(nets, []))

    def test_validation(self):
        for bad in ("", " x", "a\nb", 'q"uote', "back\\slash", "x" * 33, None, "ж" * 17):
            with self.assertRaises(ControlError, msg=repr(bad)):
                control.validate_ssid(bad)
        self.assertEqual(control.validate_ssid("Мій Wi-Fi"), "Мій Wi-Fi")
        for bad in ("short", "x" * 64, "pass\nword1", 'with"quote1', "кирилиця123"):
            with self.assertRaises(ControlError, msg=repr(bad)):
                control.validate_psk(bad)
        self.assertEqual(control.validate_psk(""), "")
        self.assertEqual(control.validate_psk(None), "")

    def test_scan_parse(self):
        found = control.parse_scan(SCAN_OUT)
        self.assertEqual([f["ssid"] for f in found], ["Cafе", "Home", "Home_5G"])   # без прихованої, найсильніші першими
        home = found[1]
        self.assertEqual(home["signal_dbm"], -70)
        self.assertTrue(home["secured"])
        self.assertFalse(found[0]["secured"])


class ControlTests(unittest.TestCase):
    def test_status(self):
        st = Control(FakeBoard()).status()
        self.assertEqual(st["ssid"], "Home")
        self.assertEqual(st["signal_dbm"], -72)
        self.assertEqual(st["temp_c"], 40.8)
        self.assertEqual(st["logger"], "running")
        self.assertIsNone(st["ip_eth"])
        self.assertEqual(st["log_bytes"], 2479077)

    def test_ssh_failure_is_502(self):
        with self.assertRaises(ControlError) as cm:
            Control(FakeBoard(code=255)).status()
        self.assertEqual(cm.exception.status, 502)
        self.assertIn("Connection timed out", cm.exception.message)

    def test_wifi_list_hides_passwords_and_marks_current(self):
        r = Control(FakeBoard()).wifi_list()
        self.assertEqual([(n["ssid"], n["current"], n["secured"]) for n in r["networks"]], [("Home", True, True), ("Phone", False, True)])
        self.assertNotIn("homepass1", str(r))

    def test_add_network_password_only_via_stdin(self):
        board = FakeBoard()
        r = Control(board).run("wifi_add", {"ssid": "Cafe", "psk": "cafepass123"})
        self.assertTrue(r["saved"])
        self.assertFalse(r["updated"])
        self.assertIn("SSID3=Cafe\nPSK3=cafepass123\n", board.wifi)
        self.assertIn("COUNTRY=UA", board.wifi)            # чужі рядки збережено
        for cmd, _ in board.calls:
            self.assertNotIn("cafepass123", cmd)            # пароль ніколи не в командному рядку
        self.assertTrue(any(stdin and b"cafepass123" in stdin for _, stdin in board.calls))

    def test_add_when_full(self):
        full = "SSID=A\nPSK=\nSSID2=B\nPSK2=\nSSID3=C\nPSK3=\nSSID4=D\nPSK4=\n"
        with self.assertRaises(ControlError) as cm:
            Control(FakeBoard(wifi=full)).wifi_add("E", "")
        self.assertEqual(cm.exception.code, "full")

    def test_changing_current_network_needs_confirmation(self):
        board = FakeBoard()
        with self.assertRaises(ControlError) as cm:
            Control(board).wifi_add("Home", "newpassword1")
        self.assertEqual(cm.exception.code, "current")
        self.assertEqual(board.wifi, WIFI_TXT)              # нічого не записано
        r = Control(board).wifi_add("Home", "newpassword1", force_current=True)
        self.assertTrue(r["updated"])
        self.assertIn("PSK=newpassword1", board.wifi)

    def test_update_other_network_without_confirmation(self):
        board = FakeBoard()
        self.assertTrue(Control(board).wifi_add("Phone", "another-pass")["updated"])
        self.assertIn("PSK2=another-pass", board.wifi)

    def test_remove_other_network_compacts_slots(self):
        board = FakeBoard(wifi=WIFI_TXT + "SSID3=Cafe\nPSK3=cafepass123\n")
        Control(board).wifi_remove("Phone")
        self.assertIn("SSID2=Cafe", board.wifi)
        self.assertNotIn("Phone", board.wifi)

    def test_cannot_remove_last_or_current_without_force(self):
        with self.assertRaises(ControlError) as cm:
            Control(FakeBoard(wifi="SSID=Home\nPSK=homepass1\n")).wifi_remove("Home", force_current=True)
        self.assertEqual(cm.exception.code, "last")
        board = FakeBoard()
        with self.assertRaises(ControlError) as cm:
            Control(board).wifi_remove("Home")
        self.assertEqual(cm.exception.code, "current")
        self.assertEqual(board.wifi, WIFI_TXT)
        Control(board).wifi_remove("Home", force_current=True)
        self.assertNotIn("Home", board.wifi)

    def test_remove_unknown(self):
        with self.assertRaises(ControlError) as cm:
            Control(FakeBoard()).wifi_remove("Nope")
        self.assertEqual(cm.exception.status, 404)

    def test_led_command_has_only_pins_and_bits(self):
        board = FakeBoard()
        r = Control(board).run("led_set", {"levels": {"1": True, "2": False, "3": True}})
        self.assertEqual(r["mode"], "manual")
        cmd = board.calls[-1][0]
        self.assertIn("gpioset -m signal -b gpiochip0 22=1 6=0 27=1", cmd)
        self.assertIn("sleep 600", cmd)                    # сторожовий таймер повертає автоматичний режим

    def test_led_rejects_non_booleans(self):
        for levels in ({"1": "1; reboot", "2": False, "3": False}, {"1": 1, "2": 0, "3": 0}, {"1": True}, "all", None):
            with self.assertRaises(ControlError, msg=repr(levels)):
                Control(FakeBoard()).run("led_set", {"levels": levels})

    def test_led_auto_and_simple_actions(self):
        board = FakeBoard()
        self.assertEqual(Control(board).run("led_auto", {})["mode"], "auto")
        for action in ("wifi_apply", "logger_restart", "reboot"):
            self.assertTrue(Control(board).run(action, {})["started"])

    def test_status_reports_log_limit_and_window(self):
        st = Control(FakeBoard()).status()
        self.assertEqual((st["log_max_mb"], st["log_keep"], st["log_total_bytes"]), (50, 10, 5013333))
        self.assertEqual(list(st["log_window_days"]), [14.7, 22.9])     # 10×50 МБ / 34 МБ на добу … 11×50 МБ / 24 МБ на добу

    def test_log_limit_edits_only_two_numbers(self):
        board = FakeBoard()
        r = Control(board).run("log_limit", {"max_mb": 12, "keep": 3})
        cmd = [c for c, _ in board.calls if "sed -i" in c][0]
        self.assertIn("--log-max-mb 12", cmd)
        self.assertIn("--log-keep 3", cmd)
        self.assertIn("bak-dashboard", cmd)                    # копія до першої зміни
        self.assertEqual(r["total_mb_max"], 48)
        self.assertEqual(list(r["window_days"]), [1.1, 2.0])         # від 3×12/34 до 4×12/24 діб
        self.assertTrue(any("S99motion_logger restart" in c for c, _ in board.calls))   # і перезапуск запису

    def test_log_limit_rejects_bad_numbers_and_injection(self):
        for args in ({"max_mb": 0, "keep": 3}, {"max_mb": 51, "keep": 3}, {"max_mb": 12, "keep": 0}, {"max_mb": 12, "keep": 21},
                     {"max_mb": "12; reboot", "keep": 3}, {"max_mb": 12.5, "keep": 3}, {"max_mb": True, "keep": 3}, {}):
            board = FakeBoard()
            with self.assertRaises(ControlError, msg=repr(args)):
                Control(board).run("log_limit", args)
            self.assertFalse(any("sed -i" in c for c, _ in board.calls))

    def test_log_limit_when_file_has_no_parameters(self):
        board = FakeBoard()
        board.log_reply = "missing\n"
        with self.assertRaises(ControlError) as cm:
            Control(board).run("log_limit", {"max_mb": 12, "keep": 3})
        self.assertEqual(cm.exception.status, 409)
        self.assertFalse(any("S99motion_logger restart" in c for c, _ in board.calls))

    def test_status_reports_tunnel(self):
        st = Control(FakeBoard()).status()
        self.assertEqual((st["wg_state"], st["wg_ip"], st["wg_handshake_age_s"]), ("up", "10.0.0.5/24", 60))
        self.assertEqual((st["wg_rx"], st["wg_tx"], st["wg_pubkey"]), (2048, 4096, "BOARDPUB="))

    def test_tunnel_states_without_handshake_or_in_old_image(self):
        base = STATUS_OUT.replace("wg=up", "wg=up").replace("wg_handshake=1789999940", "wg_handshake=0")
        self.assertIsNone(Control(FakeBoard(status=base)).status()["wg_handshake_age_s"])
        absent = STATUS_OUT.replace("wg=up", "wg=absent")
        st = Control(FakeBoard(status=absent)).status()
        self.assertEqual(st["wg_state"], "absent")
        with self.assertRaises(ControlError) as cm:
            Control(FakeBoard(status=absent)).run("wg_restart", {})
        self.assertEqual(cm.exception.code, "absent")

    def test_tunnel_restart(self):
        board = FakeBoard()
        self.assertTrue(Control(board).run("wg_restart", {})["started"])
        self.assertTrue(any("S42wireguard restart" in c for c, _ in board.calls))

    def test_unknown_action_is_rejected(self):
        with self.assertRaises(ControlError) as cm:
            Control(FakeBoard()).run("rm_rf", {})
        self.assertEqual(cm.exception.status, 404)

    def test_scan(self):
        self.assertEqual(Control(FakeBoard()).wifi_scan()["found"][1]["ssid"], "Home")


if __name__ == "__main__":
    unittest.main()
