import http.client
import io
import json
import threading
import time
import unittest

from motion_dashboard import live
from motion_dashboard.live import LiveSource, parse_header, parse_sample, pi_command
from motion_dashboard.server import make_server
from motion_dashboard.store import Store

SCALES = (0.000598, 0.001064724)


class FakeProc:
    def __init__(self, lines, delay=0.0):
        self.stdout = self._gen(lines, delay)
        self.terminated = False

    @staticmethod
    def _gen(lines, delay):
        for l in lines:
            if delay:
                time.sleep(delay)
            yield l + "\n"

    def terminate(self):
        self.terminated = True


class ParseTests(unittest.TestCase):
    def test_header(self):
        self.assertEqual(parse_header("H 0.000598 0.001064724"), SCALES)
        for bad in ("H 0 0.1", "H x y", "H 1", "1.0 2 3 4 5 6 7", ""):
            self.assertIsNone(parse_header(bad), bad)

    def test_sample_scaling(self):
        s = parse_sample("1610.17 2472 -1054 15302 -60 7 -18", SCALES)
        self.assertAlmostEqual(s["t"], 1610.17)
        self.assertAlmostEqual(s["az"], 15302 * 0.000598 / 9.80665, places=6)   # ≈ 0,933 g
        self.assertAlmostEqual(s["gx"], -60 * 0.001064724 * 180 / 3.141592653589793, places=4)   # ≈ −3,66 °/с
        self.assertAlmostEqual(s["gx"], -3.66, delta=0.01)

    def test_garbage_lines_are_ignored(self):
        for bad in ("", "abc", "1 2 3", "1.0 a b c d e f", "1 2 3 4 5 6 7 8"):
            self.assertIsNone(parse_sample(bad, SCALES), bad)
        self.assertIsNone(parse_sample("1.0 1 2 3 4 5 6", None))     # без заголовка масштабів

    def test_remote_command_shape(self):
        cmd = pi_command(30000)
        self.assertTrue(cmd.startswith("sh -c '") and cmd.endswith("'"))
        self.assertIn("usleep 30000", cmd)
        self.assertIn("mpu6050", cmd)
        self.assertNotIn("\n", cmd)
        inner = cmd[len("sh -c '"):-1]
        self.assertNotIn("'", inner)           # усередині одинарних лапок жодної одинарної


class SourceTests(unittest.TestCase):
    def make(self, lines, **kw):
        procs = []

        def popen(argv, **kwargs):
            p = FakeProc(lines, kw.get("delay", 0.0))
            procs.append(p)
            return p

        return LiveSource(["ssh"], popen=popen), procs

    def wait(self, cond, timeout=3.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if cond():
                return True
            time.sleep(0.02)
        return False

    def test_collects_samples_and_numbers_them(self):
        lines = ["H 0.000598 0.001064724"] + ["%.2f %d 0 16384 0 0 0" % (100 + i * 0.03, i) for i in range(20)]
        src, _ = self.make(lines)
        src.touch()
        self.assertTrue(self.wait(lambda: len(src.since(0)) == 20))
        got = src.since(0)
        self.assertEqual([s["n"] for s in got], list(range(1, 21)))
        self.assertEqual(len(src.since(15)), 5)
        self.assertAlmostEqual(got[0]["az"], 16384 * 0.000598 / 9.80665, places=6)
        self.assertEqual(src.scales, SCALES)
        self.assertEqual(len(src.window(0.1)), 4)                  # останні 0,1 с за часом плати: відліки через 0,03 с

    def test_skips_garbage_and_reports_pi_error(self):
        src, _ = self.make(["H 0.000598 0.001064724", "junk", "100.0 1 2 3 4 5 6", "", "100.03 1 2 3 4 5 6"])
        src.touch()
        self.assertTrue(self.wait(lambda: len(src.since(0)) == 2))
        src2, _ = self.make(["ERR no mpu6050"])
        src2.touch()
        self.assertTrue(self.wait(lambda: src2.info()["status"] == "error"))
        self.assertIn("mpu6050", src2.info()["error"])

    def test_popen_failure_is_reported(self):
        def boom(*a, **k):
            raise OSError("нема ssh")

        src = LiveSource(["ssh"], popen=boom)
        src.touch()
        self.assertTrue(self.wait(lambda: src.info()["status"] == "error"))

    def test_stops_when_nobody_watches(self):
        lines = ["H 0.000598 0.001064724"] + ["%.2f 1 2 3 4 5 6" % (100 + i * 0.03) for i in range(2000)]
        now = [0.0]
        procs = []

        def popen(argv, **kw):
            p = FakeProc(lines, 0.002)
            procs.append(p)
            return p

        src = LiveSource(["ssh"], popen=popen, clock=lambda: now[0])
        src.touch()
        self.assertTrue(self.wait(lambda: len(src.since(0)) > 5))
        now[0] += live.IDLE_STOP_S + 1                    # «ніхто не дивиться»
        self.assertTrue(self.wait(lambda: src.info()["status"] == "idle"))
        self.assertTrue(procs[0].terminated)               # ssh зупинено: навантаження на I2C платі зникло

    def test_restarts_on_new_touch(self):
        src, procs = self.make(["H 0.000598 0.001064724", "100.0 1 2 3 4 5 6"])
        src.touch()
        self.assertTrue(self.wait(lambda: src.info()["status"] in ("idle", "streaming") and len(procs) == 1 and src.info()["last_n"] == 1))
        self.assertTrue(self.wait(lambda: src._thread is None or not src._thread.is_alive()))
        src.touch()
        self.assertTrue(self.wait(lambda: len(procs) == 2))


class ServerTests(unittest.TestCase):
    def setUp(self):
        lines = ["H 0.000598 0.001064724"] + ["%.2f %d 0 16384 0 0 0" % (100 + i * 0.03, i) for i in range(30)]
        self.src = LiveSource(["ssh"], popen=lambda a, **k: FakeProc(lines, 0.01))
        self.server = make_server(Store(), "127.0.0.1", 0, live=self.src)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.src.stop()
        self.server.shutdown()
        self.server.server_close()

    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("GET", path, headers={"Host": "127.0.0.1:%d" % self.port})
        r = c.getresponse()
        return r.status, r.read()

    def test_poll_endpoint_and_state_flag(self):
        self.assertTrue(json.loads(self.get("/api/state")[1])["live"]["enabled"])
        deadline = time.time() + 3
        samples = []
        while time.time() < deadline and len(samples) < 10:
            status, body = self.get("/api/live?since=0")
            self.assertEqual(status, 200)
            samples = json.loads(body)["samples"]
            time.sleep(0.05)
        self.assertGreaterEqual(len(samples), 10)
        status, body = self.get("/api/live?since=%d" % samples[-1]["n"])
        self.assertTrue(all(s["n"] > samples[-1]["n"] for s in json.loads(body)["samples"]))
        self.assertEqual(self.get("/api/live?since=x")[0], 400)
        info = json.loads(self.get("/api/live/info")[1])
        self.assertEqual(info["scales"], list(SCALES))

    def test_sse_stream_delivers_samples_and_info(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("GET", "/api/live/stream", headers={"Host": "127.0.0.1:%d" % self.port})
        r = c.getresponse()
        self.assertEqual(r.status, 200)
        self.assertIn("text/event-stream", r.getheader("Content-Type"))
        events, data_n = [], 0
        deadline = time.time() + 4
        while time.time() < deadline and data_n < 20:
            line = r.fp.readline().decode("utf8")
            if line.startswith("event:"):
                events.append(line.split(":", 1)[1].strip())
            if line.startswith("data:") and events and events[-1] == "samples":
                data_n += len(json.loads(line.split(":", 1)[1]))
        c.close()
        self.assertIn("samples", events)
        self.assertGreaterEqual(data_n, 20)

    def test_disabled_without_live(self):
        server = make_server(Store(), "127.0.0.1", 0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("GET", "/api/live?since=0", headers={"Host": "127.0.0.1:%d" % port})
            r = c.getresponse()
            self.assertEqual(r.status, 409)
            self.assertEqual(json.loads(r.read())["code"], "disabled")
            c.request("GET", "/api/state", headers={"Host": "127.0.0.1:%d" % port})
            self.assertFalse(json.loads(c.getresponse().read())["live"]["enabled"])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
