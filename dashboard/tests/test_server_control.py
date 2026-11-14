import http.client
import json
import threading
import unittest

from motion_dashboard.control import ControlError
from motion_dashboard.server import make_server
from motion_dashboard.store import Store

OPEN = '{"t_ms":100,"src":"log","event":"open","boot_id":"aaaa","unix_ms":1794665579089}'
TOKEN = "secret-token"


class FakeControl:
    def __init__(self):
        self.calls = []

    def status(self):
        return {"ssid": "Home"}

    def run(self, action, args):
        self.calls.append((action, args))
        if action == "boom":
            raise ControlError("не вийшло", 409, "x")
        return {"done": action}


class ControlServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = Store()
        cls.store.ingest_line(OPEN)
        cls.control = FakeControl()
        cls.server = make_server(cls.store, "127.0.0.1", 0, control=cls.control, token=TOKEN)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.off = make_server(cls.store, "127.0.0.1", 0)
        cls.off_port = cls.off.server_address[1]
        threading.Thread(target=cls.off.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        for s in (cls.server, cls.off):
            s.shutdown()
            s.server_close()

    def req(self, method, path, body=None, headers=None, port=None):
        conn = http.client.HTTPConnection("127.0.0.1", port or self.port, timeout=5)
        h = {"Host": "127.0.0.1:%d" % (port or self.port)}
        h.update(headers or {})
        conn.request(method, path, body=body, headers=h)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, data, r

    def post(self, action, obj=None, headers=None, raw=None):
        h = {"Content-Type": "application/json", "X-Dash-Token": TOKEN}
        h.update(headers or {})
        body = raw if raw is not None else json.dumps(obj if obj is not None else {})
        return self.req("POST", "/api/control/" + action, body=body, headers=h)

    def test_token_is_embedded_in_index_and_csp_set(self):
        status, data, resp = self.req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(TOKEN.encode(), data)
        self.assertNotIn(b"__DASH_TOKEN__", data)
        self.assertIn("default-src 'self'", resp.getheader("Content-Security-Policy"))
        # без Referer плитки OpenStreetMap відповідають 403 «Access blocked»: заголовок не має бути no-referrer
        self.assertEqual(resp.getheader("Referrer-Policy"), "strict-origin-when-cross-origin")

    def test_state_reports_control_enabled(self):
        self.assertTrue(json.loads(self.req("GET", "/api/state")[1])["control"]["enabled"])
        self.assertFalse(json.loads(self.req("GET", "/api/state", port=self.off_port)[1])["control"]["enabled"])

    def test_post_ok_calls_control(self):
        status, data, _ = self.post("led_auto", {"a": 1})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data), {"ok": True, "done": "led_auto"})
        self.assertIn(("led_auto", {"a": 1}), self.control.calls)

    def test_post_without_or_with_wrong_token_is_forbidden(self):
        n = len(self.control.calls)
        self.assertEqual(self.req("POST", "/api/control/reboot", body="{}", headers={"Content-Type": "application/json"})[0], 403)
        self.assertEqual(self.post("reboot", headers={"X-Dash-Token": "nope"})[0], 403)
        self.assertEqual(len(self.control.calls), n)

    def test_foreign_host_and_origin_are_forbidden(self):
        n = len(self.control.calls)
        self.assertEqual(self.post("reboot", headers={"Host": "evil.example:8765"})[0], 403)   # DNS-rebinding
        self.assertEqual(self.req("GET", "/api/state", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.post("reboot", headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(len(self.control.calls), n)
        self.assertEqual(self.post("led_auto", headers={"Origin": "http://127.0.0.1:%d" % self.port})[0], 200)

    def test_content_type_and_size_and_json_checks(self):
        self.assertEqual(self.post("reboot", headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.post("reboot", raw="x" * 5000)[0], 413)
        self.assertEqual(self.post("reboot", raw="{oops")[0], 400)
        self.assertEqual(self.post("reboot", raw="[1,2]")[0], 400)

    def test_control_error_maps_to_status(self):
        status, data, _ = self.post("boom")
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(data), {"ok": False, "error": "не вийшло", "code": "x"})

    def test_status_endpoint(self):
        status, data, _ = self.req("GET", "/api/control/status")
        self.assertEqual(json.loads(data), {"ok": True, "ssid": "Home"})

    def test_disabled_without_control(self):
        status, data, _ = self.req("GET", "/api/control/status", port=self.off_port)
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(data)["code"], "disabled")
        self.assertEqual(self.req("POST", "/api/control/reboot", body="{}", port=self.off_port,
                                  headers={"Content-Type": "application/json", "X-Dash-Token": ""})[0], 403)

    def test_post_elsewhere_is_405_and_static_whitelist(self):
        self.assertEqual(self.req("POST", "/api/state", body="{}")[0], 405)
        self.assertEqual(self.req("GET", "/static/../server.py")[0], 404)
        self.assertEqual(self.req("GET", "/static/board3d.js")[0], 200)
        self.assertEqual(self.req("GET", "/static/views.js")[0], 200)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.store.ingest_line(OPEN)
        for s in range(40):
            self.store.ingest_line('{"t_ms":%d,"src":"accel","second":%d,"moving":%s,"avg_dev_g":0.1}' % (s * 1000 + 1, s, "true"))
            self.store.ingest_line('{"t_ms":%d,"src":"gyro","x_dps":0,"y_dps":0,"z_dps":10,"temp_c":20}' % (s * 1000 + 500))
            self.store.ingest_line('{"t_ms":%d,"src":"accel2","x_g":0,"y_g":0,"z_g":1}' % (s * 1000 + 100))
        self.server = make_server(self.store, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", path, headers={"Host": "127.0.0.1:%d" % self.port})
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, json.loads(data)

    def test_sessions_and_detail(self):
        status, body = self.get("/api/sessions")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["sessions"]), 1)
        s = body["sessions"][0]
        self.assertAlmostEqual(s["turns"], 400 / 360, delta=0.1)
        status, d = self.get("/api/session?boot=%d&start=%d" % (s["boot"], s["start_ms"]))
        self.assertEqual(status, 200)
        self.assertGreater(len(d["samples"]), 30)
        self.assertEqual(self.get("/api/session?boot=1&start=99")[0], 404)
        self.assertEqual(self.get("/api/session?boot=x&start=1")[0], 400)

    def test_series_tail_and_raw(self):
        status, body = self.get("/api/series?tail=5")
        self.assertEqual([len(body[k]) for k in ("accel", "accel2", "gyro")], [5, 5, 5])
        status, body = self.get("/api/raw?src=gyro&limit=3")
        self.assertEqual(len(body["rows"]), 3)
        self.assertTrue(all(r["src"] == "gyro" for r in body["rows"]))
        self.assertEqual(body["rows"][0]["t_ms"], 39500)          # нові першими

    def test_light_state_has_no_bulk_series(self):
        status, body = self.get("/api/state")
        self.assertNotIn("gps", body)
        self.assertNotIn("accel", body)
        self.assertEqual(body["phase"], "waiting")
        self.assertEqual(len(body["gyro_bias"]), 3)


if __name__ == "__main__":
    unittest.main()
