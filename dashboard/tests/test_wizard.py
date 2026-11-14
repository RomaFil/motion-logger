import random
import threading
import unittest

from motion_dashboard import orientation as ori
from motion_dashboard import wizard as wz
from motion_dashboard.wizard import Wizard

HZ = 30
M_TRUE = [[0, -1, 0], [1, 0, 0], [0, 0, 1]]      # датчик повернуто на 90° відносно плати (як у Романа)


def sensor_vec(up_b, bias=(0.14, -0.06, 0.0), scale=0.95):
    return [sum(M_TRUE[r][c] * up_b[r] for r in range(3)) * scale + bias[c] for c in range(3)]


POS = {p["id"]: sensor_vec(p["up_b"]) for p in ori.POSITIONS}


class Sim:
    """Підміна живого потоку з віртуальним часом: script(t) -> (вектор «вгору» в системі датчика, тремтіння?)."""

    def __init__(self, script):
        self.t = 0.0
        self.script = script
        self.touches = 0

    def advance(self, dt):
        self.t += dt

    def clock(self):
        return self.t

    def _last(self):
        return int(self.t * HZ)

    def _sample(self, k):
        vec, shaky = self.script(k / HZ)
        rng = random.Random(k)
        amp = 0.15 if shaky else 0.002
        gyro = 25 if shaky else 0.05
        return {"n": k, "t": k / HZ, "ax": vec[0] + rng.gauss(0, amp), "ay": vec[1] + rng.gauss(0, amp), "az": vec[2] + rng.gauss(0, amp),
                "gx": -3.6 + rng.gauss(0, gyro), "gy": 0.4 + rng.gauss(0, gyro), "gz": -1.1 + rng.gauss(0, gyro)}

    def touch(self):
        self.touches += 1

    def info(self):
        return {"status": "streaming", "error": "", "rate_hz": 30.0, "last_n": self._last()}

    def since(self, n):
        return [self._sample(k) for k in range(n + 1, self._last() + 1)]

    def window(self, seconds):
        last = self._last()
        return [self._sample(k) for k in range(max(1, last - int(seconds * HZ) + 1), last + 1)]


class FakeLed:
    def __init__(self, start_ok=True):
        self.patterns, self.started, self.stopped, self.start_ok = [], 0, 0, start_ok

    def start(self):
        self.started += 1
        return self.start_ok

    def set(self, p):
        if not self.patterns or self.patterns[-1] != p:
            self.patterns.append(p)

    def stop(self):
        self.stopped += 1


class FakeStore:
    def __init__(self):
        self.entry = None

    def set_orientation(self, e):
        self.entry = e


def timeline(order, dwell=8.0, move=4.0, extra=None):
    """Положення за порядком; між ними «перекладання» (тремтіння). extra(t) може підмінити (vec, shaky)."""
    def script(t):
        if extra is not None:
            r = extra(t)
            if r is not None:
                return r
        slot = dwell + move
        k = int(t // slot)
        if k >= len(order):
            k = len(order) - 1
            return POS[order[k]], False
        within = t - k * slot
        if within < dwell:
            return POS[order[k]], False
        return POS[order[k]], True        # перекладає: тремтить
    return script


def run_wizard(script, led=None, store=None, limit=2000.0):
    sim = Sim(script)
    led = led if led is not None else FakeLed()
    store = store or FakeStore()
    w = Wizard(sim, led, store, clock=sim.clock, sleep=sim.advance, now=lambda: 1790000000)
    done = threading.Event()
    orig = w._run

    def run():
        orig()
        done.set()

    w._run = run
    w.start()
    assert done.wait(30), "майстер завис"
    return w, sim, led, store


ORDER = [p["id"] for p in ori.POSITIONS]


class HappyPathTests(unittest.TestCase):
    def test_five_positions_solved_and_saved(self):
        w, sim, led, store = run_wizard(timeline(ORDER))
        self.assertEqual(w.state, "done", w.message)
        self.assertEqual([s["status"] for s in w.steps], ["done"] * 5)
        e = store.entry
        self.assertEqual(e["mode"], "five")
        self.assertEqual(e["long_side"], "across")
        for i in range(3):
            for j in range(3):
                self.assertAlmostEqual(e["matrix"][i][j], M_TRUE[i][j], delta=0.02)
        self.assertAlmostEqual(e["accel_scale"], 0.95, delta=0.01)
        self.assertAlmostEqual(e["accel_bias"][0], 0.14, delta=0.01)
        self.assertAlmostEqual(e["gyro_bias"][0], -3.6, delta=0.1)
        self.assertEqual(e["quality"], "добра")

    def test_led_sequence_wait_capture_ok_for_every_position_then_done(self):
        w, sim, led, store = run_wizard(timeline(ORDER))
        self.assertEqual(led.started, 1)
        self.assertEqual(led.stopped, 1)                           # плата повертає запис і автоматичну індикацію
        p = led.patterns
        self.assertEqual(p[:3], ["wait", "capture", "ok"])
        self.assertEqual(p.count("capture"), 5)
        self.assertEqual(p.count("ok"), 5)
        self.assertEqual(p[-1], "done")
        self.assertNotIn("error", p)

    def test_status_is_informative_during_run(self):
        w, *_ = run_wizard(timeline(ORDER))
        st = w.status()
        self.assertEqual(st["state"], "done")
        self.assertEqual(len(st["steps"]), 5)
        self.assertIn("Готово", st["message"])
        self.assertEqual(st["result"]["matrix"], w.result["matrix"])


class GeometryAndHomeTests(unittest.TestCase):
    def test_long_side_choice_is_saved_with_the_axes(self):
        sim = Sim(timeline(ORDER))
        store = FakeStore()
        w = Wizard(sim, FakeLed(), store, clock=sim.clock, sleep=sim.advance, now=lambda: 1790000000)
        done = threading.Event()
        orig = w._run
        w._run = lambda: (orig(), done.set())
        w.start(long_side="away")
        self.assertTrue(done.wait(30))
        self.assertEqual(store.entry["long_side"], "away")
        self.assertEqual(w.status()["long_side"], "away")

    def test_unknown_long_side_falls_back_to_across(self):
        sim = Sim(timeline(ORDER))
        store = FakeStore()
        w = Wizard(sim, FakeLed(), store, clock=sim.clock, sleep=sim.advance, now=lambda: 1790000000)
        done = threading.Event()
        orig = w._run
        w._run = lambda: (orig(), done.set())
        w.start(long_side="щось")
        self.assertTrue(done.wait(30))
        self.assertEqual(store.entry["long_side"], "across")

    def test_home_not_back_where_it_started_is_not_accepted(self):
        # останній крок: плату лишили на правому ребрі замість повернення в домашнє положення верхом угору
        order = ["top", "front", "back", "right", "right"]
        w, sim, led, store = run_wizard(timeline(order))
        self.assertEqual(w.state, "failed")
        self.assertIsNone(store.entry)
        self.assertEqual([s["status"] for s in w.steps], ["done", "done", "done", "done", "failed"])


class FailureTests(unittest.TestCase):
    def test_shake_during_capture_repeats_position_with_error_led(self):
        # положення 2 («front», ближнє ребро): посеред запису хтось штовхає плату один раз (слот 20 с на положення: dwell 16 + перекладання 4)
        w, sim, led, store = run_wizard(timeline(ORDER, dwell=16.0, move=4.0, extra=lambda t: (POS["front"], True) if 20.0 + 2.2 <= t < 20.0 + 2.8 else None))
        self.assertEqual(w.state, "done", w.message)
        self.assertIn("error", led.patterns)
        self.assertEqual(led.patterns.count("capture"), 6)         # п'ять положень + одна повторна спроба
        self.assertEqual(w.steps[1]["attempts"], 1)

    def test_wrong_position_is_explained_and_times_out(self):
        # після «верхом угору» плату лишають лежати: потрібне «на передньому ребрі» ніколи не настає
        w, sim, led, store = run_wizard(lambda t: (POS["top"], False))
        self.assertEqual(w.state, "failed")
        self.assertIn("Не дочекався", w.error)
        self.assertIsNone(store.entry)
        self.assertEqual(led.patterns[-1], "error")
        self.assertEqual(led.stopped, 1)
        self.assertEqual([s["status"] for s in w.steps][:2], ["done", "failed"])

    def test_three_failed_attempts_abort(self):
        # плата стоїть, вистачає на SETTLE (1 с), а посеред запису щоразу тремтить 0,8 с: кожна спроба провалюється
        w, sim, led, store = run_wizard(lambda t: (POS["top"], 2.6 <= (t % 4.0) < 3.4))
        self.assertEqual(w.state, "failed")
        self.assertIn("Три невдалі спроби", w.error)
        self.assertEqual(led.patterns.count("error") >= 1, True)
        self.assertIsNone(store.entry)

    def test_cancel_stops_and_restores_led(self):
        sim = Sim(lambda t: (POS["top"], False))
        led, store = FakeLed(), FakeStore()
        evt = threading.Event()

        def slow_sleep(dt):
            sim.advance(dt)
            if sim.t > 5.0:
                evt.set()
                threading.Event().wait(0.002)       # даємо час викликати cancel з основного потоку

        w = Wizard(sim, led, store, clock=sim.clock, sleep=slow_sleep, now=lambda: 0)
        w.start()
        self.assertTrue(evt.wait(10))
        w.cancel()
        self.assertEqual(w.state, "cancelled")
        self.assertEqual(led.stopped, 1)
        self.assertIsNone(store.entry)
        self.assertIn("скасовано", w.message)

    def test_works_without_leds_and_says_so(self):
        w, sim, led, store = run_wizard(timeline(ORDER), led=FakeLed(start_ok=False))
        self.assertEqual(w.state, "done")
        self.assertEqual(led.patterns, [])
        self.assertIsNotNone(store.entry)

    def test_dead_stream_aborts_with_explanation(self):
        class Dead(Sim):
            def info(self):
                return {"status": "connecting", "error": "", "rate_hz": 0.0, "last_n": 0}

            def window(self, seconds):
                return []

        sim = Dead(lambda t: (POS["top"], False))
        led = FakeLed()
        w = Wizard(sim, led, FakeStore(), clock=sim.clock, sleep=sim.advance, now=lambda: 0)
        done = threading.Event()
        orig = w._run
        w._run = lambda: (orig(), done.set())
        w.start()
        self.assertTrue(done.wait(20))
        self.assertEqual(w.state, "failed")
        self.assertIn("потік", w.error)

    def test_only_one_run_at_a_time(self):
        sim = Sim(lambda t: (POS["top"], False))
        gate = threading.Event()

        def slow(dt):
            gate.wait(0.5)
            sim.advance(dt)

        w = Wizard(sim, FakeLed(), FakeStore(), clock=sim.clock, sleep=slow, now=lambda: 0)
        self.assertTrue(w.start())
        self.assertFalse(w.start())
        gate.set()
        w.cancel()



class ServerEndpointTests(unittest.TestCase):
    def setUp(self):
        import http.client, json
        from motion_dashboard.server import make_server
        from motion_dashboard.store import Store
        self.http, self.json = http.client, json

        class FakeWizard:
            def __init__(self):
                self.started = 0
                self.cancelled = 0
                self.busy = False

            def start(self, long_side=None):
                if self.busy:
                    return False
                self.busy = True
                self.long_side = long_side
                self.started += 1
                return True

            def cancel(self):
                self.cancelled += 1
                self.busy = False

            def status(self):
                return {"state": "running" if self.busy else "idle", "steps": []}

        class FakeLive:
            def touch(self):
                pass

        self.wiz = FakeWizard()
        self.server = make_server(Store(), "127.0.0.1", 0, live=FakeLive(), wizard=self.wiz, token="tok")
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def req(self, method, path, body=None, token="tok"):
        c = self.http.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Host": "127.0.0.1:%d" % self.port}
        if method == "POST":
            h.update({"Content-Type": "application/json", "X-Dash-Token": token})
        c.request(method, path, body=self.json.dumps(body or {}) if method == "POST" else None, headers=h)
        r = c.getresponse()
        return r.status, self.json.loads(r.read())

    def test_start_status_cancel_and_guards(self):
        self.assertTrue(self.req("GET", "/api/state")[1]["wizard"]["enabled"])
        self.assertEqual(self.req("POST", "/api/calibration/wizard/start", token="bad")[0], 403)
        s, r = self.req("POST", "/api/calibration/wizard/start", {"long_side": "away"})
        self.assertEqual((s, r["ok"], r["status"]["state"]), (200, True, "running"))
        self.assertEqual(self.wiz.long_side, "away")                # вибір геометрії доходить до майстра
        s, r = self.req("POST", "/api/calibration/wizard/start")
        self.assertEqual(s, 409)                                  # уже працює
        self.assertEqual(self.req("GET", "/api/calibration/wizard")[1]["state"], "running")
        s, r = self.req("POST", "/api/calibration/wizard/cancel")
        self.assertEqual(s, 200)
        self.assertEqual(self.wiz.cancelled, 1)
        self.assertEqual(self.req("GET", "/api/calibration/wizard")[1]["state"], "idle")

    def test_disabled_without_wizard(self):
        from motion_dashboard.server import make_server
        from motion_dashboard.store import Store
        server = make_server(Store(), "127.0.0.1", 0, token="tok")
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            c = self.http.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("POST", "/api/calibration/wizard/start", body="{}", headers={"Host": "127.0.0.1:%d" % port, "Content-Type": "application/json", "X-Dash-Token": "tok"})
            r = c.getresponse()
            self.assertEqual(r.status, 409)
            c.request("GET", "/api/calibration/wizard", headers={"Host": "127.0.0.1:%d" % port})
            self.assertEqual(c.getresponse().status, 409)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
