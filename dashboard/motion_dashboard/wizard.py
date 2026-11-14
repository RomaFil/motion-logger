"""Автоматичний майстер калібрування осей: веде плату через п'ять положень (верхом угору, ближнє ребро, далеке, праве, знову верхом
угору) без жодного натискання кнопок. Положення задано відносно користувача, без роз'ємів; останнє (домашнє) вирівнює напрям моделі.

Руки зайняті платою, тож майстер сам бачить за живим потоком (≈ 33 Гц), коли плата заспокоїлась у ПОТРІБНОМУ положенні (кут до
попередніх положень перевіряється), через 1 с стабільності записує 3 с, потім просить наступне положення. Хід показують світлодіоди
(ledengine.py) і сторінка. Збій у записі (плату рухали) повторює те саме положення (до MAX_ATTEMPTS), невірне положення лише підказується,
через POSITION_TIMEOUT_S без правильного положення майстер зупиняється; «Скасувати» зупиняє його будь-коли.
Стан для сторінки: status().
"""

import math
import threading
import time

from . import orientation as ori

SETTLE_S = 1.0             # стільки секунд плата має стояти в правильному положенні, перш ніж почнеться запис
CAPTURE_S = 3.0
POSITION_TIMEOUT_S = 90.0
MAX_ATTEMPTS = 3
MAX_DRIFT_DEG = 8.0        # під час запису напрям «вгору» не має відхилятись від початкового більше ніж на це
STREAM_TIMEOUT_S = 12.0
TICK_S = 0.05


class Abort(Exception):
    pass


def _angle(a, b):
    na, nb = ori._norm(a), ori._norm(b)
    c = ori._dot(a, b) / (na * nb) if na and nb else 1.0
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


class Wizard:
    def __init__(self, live, led, store, clock=time.monotonic, sleep=time.sleep, now=time.time):
        self.live, self.led, self.store = live, led, store
        self._clock, self._sleep, self._now = clock, sleep, now
        self._lock = threading.Lock()
        self._thread = None
        self._cancel = threading.Event()
        self._reset_state()

    def _reset_state(self):
        self.state = "idle"       # idle, running, done, failed, cancelled
        self.phase = "idle"       # wait, capture, ok, error, solve
        self.step = 0
        self.steps = [{"id": p["id"], "title": p["title"], "short": p["short"], "status": "pending", "attempts": 0} for p in ori.POSITIONS]
        self.message = ""
        self.progress = 0.0       # секунди запису поточного положення
        self.result = None
        self.error = ""
        self.led_ok = False
        self.started = 0.0
        self.long_side = getattr(self, "long_side", "across")

    # --- керування ---
    def running(self):
        t = self._thread
        return t is not None and t.is_alive()

    def start(self, long_side="across"):
        """long_side: як лежить довгий бік плати в домашньому положенні: across (ліворуч-праворуч) чи away (від тебе-до тебе)."""
        with self._lock:
            if self.running():
                return False
            self._cancel.clear()
            self._reset_state()
            self.long_side = "away" if long_side == "away" else "across"
            self.state = "running"
            self.started = self._now()
            self._thread = threading.Thread(target=self._run, daemon=True, name="orientation-wizard")
            self._thread.start()
            return True

    def cancel(self):
        self._cancel.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=10)
        return True

    def status(self):
        return {"state": self.state, "phase": self.phase, "step": self.step, "steps": [dict(s) for s in self.steps],
                "message": self.message, "progress": round(self.progress, 1), "capture_s": CAPTURE_S, "result": self.result,
                "error": self.error, "led": self.led_ok, "started": self.started, "long_side": self.long_side}

    # --- хід ---
    def _led(self, pattern):
        if self.led_ok:
            try:
                self.led.set(pattern)
            except Exception:       # індикація не повинна ламати калібрування
                self.led_ok = False

    def _tick(self):
        if self._cancel.is_set():
            raise Abort("cancelled")
        self.live.touch()
        self._sleep(TICK_S)

    def _stream_alive(self, since):
        if self.live.info()["status"] != "streaming" and self._clock() - since > STREAM_TIMEOUT_S:
            raise Abort("Живий потік не працює (%s). Відкрий «Зараз» і перевір бейдж потоку." % (self.live.info().get("error") or self.live.info()["status"]))

    def _run(self):
        try:
            try:
                self.led_ok = bool(self.led) and bool(self.led.start())
            except Exception:
                self.led_ok = False
            if not self.led_ok:
                self.message = "Світлодіоди плати недоступні: хід видно лише тут."
            captured = [None] * len(ori.POSITIONS)
            gyros = []
            for i in range(len(ori.POSITIONS)):
                self.step = i
                self.steps[i]["status"] = "current"
                while True:
                    v = self._wait(i, captured)
                    stats = self._capture(i, v, captured)
                    if stats is None:
                        self.steps[i]["attempts"] += 1
                        if self.steps[i]["attempts"] >= MAX_ATTEMPTS:
                            raise Abort("Три невдалі спроби в положенні «%s»: плату щоразу рухали під час запису. Спробуй ще раз, притримуючи її міцніше." % ori.POSITIONS[i]["short"])
                        continue
                    m = stats["mean"]
                    captured[i] = ori.vec(stats)
                    gyros.append([m["gx"], m["gy"], m["gz"]])
                    self.steps[i]["status"] = "done"
                    self.phase = "ok"
                    self._led("ok")
                    self.message = "Положення «%s» прийнято." % ori.POSITIONS[i]["short"]
                    self._pause(0.7)
                    break
            self.phase = "solve"
            self.message = "Рахую осі…"
            vectors = {p["id"]: captured[k] for k, p in enumerate(ori.POSITIONS)}
            result = ori.solve(vectors, gyros)
            entry = ori.entry(result, now=self._now, long_side=self.long_side)
            self.store.set_orientation(entry)
            self.result = entry
            self.state, self.phase = "done", "done"
            self.message = "Готово: осі збережено (якість: %s), напрям моделі вирівняно за домашнім положенням. Не рухай плату, поки горять усі три світлодіоди." % result["quality"]
            self._led("done")
            self._pause(3.2)
        except Abort as e:
            if str(e) == "cancelled":
                self.state, self.phase, self.message = "cancelled", "idle", "Калібрування скасовано."
            else:
                self._fail(str(e))
        except ori.OrientationError as e:
            self._fail(str(e))
        except Exception as e:    # будь-яка несподіванка: показуємо, не ховаємо
            self._fail("Внутрішня помилка майстра: %s" % e)
        finally:
            if self.led:
                try:
                    self.led.stop()      # плата повертає запис і автоматичну індикацію
                except Exception:
                    pass
            self.led_ok = False

    def _fail(self, text):
        self.state, self.phase, self.error, self.message = "failed", "error", text, text
        for s in self.steps:
            if s["status"] == "current":
                s["status"] = "failed"
        self._led("error")
        self._pause(2.0)

    def _pause(self, seconds):
        t_end = self._clock() + seconds
        while self._clock() < t_end:
            if self._cancel.is_set():
                return
            self.live.touch()
            self._sleep(TICK_S)

    def _wait(self, i, captured):
        """Чекає, поки плата стоїть у положенні i (SETTLE_S). Повертає вектор «вгору»."""
        self.phase = "wait"
        self._led("wait")
        want = ori.POSITIONS[i]
        self.message = want["title"] + "."
        t_enter = self._clock()
        stable_since = None
        while True:
            self._tick()
            self._stream_alive(t_enter)
            if self._clock() - t_enter > POSITION_TIMEOUT_S:
                raise Abort("Не дочекався положення «%s» за %d с. Калібрування зупинено." % (want["short"], POSITION_TIMEOUT_S))
            samples = self.live.window(1.0)
            if len(samples) < 20:
                stable_since = None
                continue
            stats = ori.window_stats(samples)
            if not ori.is_still(stats):
                stable_since = None
                self.message = want["title"] + ". Заспокой плату: вона ще рухається."
                continue
            v = ori.vec(stats)
            ok, why = ori.check_position(i, v, [c for c in captured[:i]])
            if not ok:
                stable_since = None
                self.message = "Плата стоїть, але %s. Потрібно: %s." % (why, want["title"][0].lower() + want["title"][1:])
                continue
            self.message = want["title"] + ". Тримай нерухомо…"
            if stable_since is None:
                stable_since = self._clock()
            if self._clock() - stable_since >= SETTLE_S:
                return v

    def _capture(self, i, v0, captured):
        """Записує CAPTURE_S секунд. Повертає статистику або None, якщо плату рухали (повтор)."""
        self.phase = "capture"
        self._led("capture")
        self.progress = 0.0
        self.message = "Тримай нерухомо, йде запис…"
        n0 = self.live.info()["last_n"]
        t0 = self._clock()
        while self._clock() - t0 < CAPTURE_S:
            self._tick()
            self.progress = min(CAPTURE_S, self._clock() - t0)
            recent = self.live.since(n0)
            if len(recent) >= 12:
                st = ori.window_stats(recent[-20:])
                if not ori.is_still(st, ori.CAPTURE_SD_G, ori.CAPTURE_SD_DPS) or _angle(ori.vec(st), v0) > MAX_DRIFT_DEG:
                    return self._shaky(i)
        samples = self.live.since(n0)
        if len(samples) < int(CAPTURE_S * 15):
            raise Abort("Живий потік дав замало відліків під час запису (%d)." % len(samples))
        stats = ori.window_stats(samples)
        if not ori.is_still(stats, ori.CAPTURE_SD_G, ori.CAPTURE_SD_DPS):
            return self._shaky(i)
        ok, why = ori.check_position(i, ori.vec(stats), [c for c in captured[:i]])
        if not ok:
            return self._shaky(i, "Положення змінилось під час запису: " + why)
        return stats

    def _shaky(self, i, text=None):
        self.phase = "error"
        self.message = (text or "Плата рухалась під час запису.") + " Повторюю положення «%s»: не рухай плату." % ori.POSITIONS[i]["short"]
        self._led("error")
        self._pause(1.5)
        return None
