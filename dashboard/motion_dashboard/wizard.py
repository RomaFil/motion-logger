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
SPIN_START_DPS = 15.0      # обертання навколо вертикалі вважається початим, коли швидкість більша за це
SPIN_MIN_FRACTION = 0.3    # сигнал «оберт закінчено» раніше за цю частку оберту ігнорується; решту відсікає перевірка діапазону поправки
SPIN_START_TIMEOUT_S = 30.0
SPIN_TIMEOUT_S = 150.0     # від початку обертання до сигналу «оберт закінчено»: людина крутить рукою, може перехоплювати плату
SPIN_TILT_DEG = 25.0       # плату не нахиляти й не відривати від столу
SPIN_POSITION_COS = 0.96   # ≈ 16°: положення перевіряється за вже відкаліброваними осями
MAX_DRIFT_DEG = 8.0        # під час запису напрям «вгору» не має відхилятись від початкового більше ніж на це
STREAM_TIMEOUT_S = 12.0
TICK_S = 0.05


class Abort(Exception):
    pass


# Калібрування повороту: масштаб гіроскопа по осях плати. Плату ставлять так, щоб потрібна вісь була вертикальною (на столі), і крутять по
# столу на N повних обертів, зупиняючись у тому ж положенні. Виміряний кут (інтеграл швидкості навколо вертикалі) порівнюється з N·360°.
SPIN_STEPS = [
    {"id": "front", "axis": 1, "up_b": (0, 1, 0), "short": "на ближньому ребрі",
     "title": "Постав плату на БЛИЖНЄ до тебе ребро й притримай її рукою; крути її по столу на %(n)s, не відриваючи й не нахиляючи, і зупини в тому ж положенні"},
    {"id": "right", "axis": 0, "up_b": (-1, 0, 0), "short": "на правому ребрі",
     "title": "Постав плату на ПРАВЕ ребро й притримай; крути її по столу на %(n)s, не відриваючи й не нахиляючи, і зупини в тому ж положенні"},
    {"id": "top", "axis": 2, "up_b": (0, 0, 1), "short": "верхом угору",
     "title": "Поклади плату на стіл верхом угору (домашнє положення); крути її по столу на %(n)s і зупини в тому ж положенні"},
]


def _turns_word(n):
    return "1 повний оберт" if n == 1 else "%d повні оберти" % n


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
        self._finish = threading.Event()   # людина каже, що оберт закінчено (кнопка на сторінці)
        self._reset_state()

    def _reset_state(self):
        self.state = "idle"       # idle, running, done, failed, cancelled
        self.phase = "idle"       # wait, capture, ok, error, solve
        self.step = 0
        self.mode = getattr(self, "mode", "axes")
        self.turns = getattr(self, "turns", 2)
        if self.mode == "spin":
            src = [dict(p, title=p["title"] % {"n": _turns_word(self.turns)}) for p in SPIN_STEPS]
        else:
            src = ori.POSITIONS
        self.steps = [{"id": p["id"], "title": p["title"], "short": p["short"], "status": "pending", "attempts": 0} for p in src]
        self.bar_max = CAPTURE_S
        self.message = ""
        self.progress = 0.0       # секунди запису поточного положення (у калібруванні повороту: накручені градуси)
        self.notice = ""          # підказка під час оберту (наприклад, сигнал «закінчено» прийшов зарано)
        self.can_finish = False   # тепер можна натискати «Оберт закінчено»
        self.result = None
        self.error = ""
        self.led_ok = False
        self.started = 0.0
        self.long_side = getattr(self, "long_side", "across")

    # --- керування ---
    def running(self):
        t = self._thread
        return t is not None and t.is_alive()

    def start(self, long_side="across", mode="axes", turns=2):
        """long_side: як лежить довгий бік плати в домашньому положенні: across (ліворуч-праворуч) чи away (від тебе-до тебе).
        mode: axes (осі, 5 положень) чи spin (масштаб гіроскопа по осях: оберти по столу); turns: 1 чи 2 оберти для spin."""
        with self._lock:
            if self.running():
                return False
            self._cancel.clear()
            self.mode = "spin" if mode == "spin" else "axes"
            self.turns = 1 if turns == 1 else 2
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

    def finish(self):
        """Людина закінчила оберт (повернулась у точку старту): вимірювання кута зупиняється. Приймається лише під час оберту
        у калібруванні повороту. Сигнал, що прийшов зарано (менше SPIN_MIN_FRACTION оберту), ігнорується з підказкою."""
        if self.state == "running" and self.mode == "spin" and self.can_finish:
            self._finish.set()
            return True
        return False

    def status(self):
        return {"state": self.state, "phase": self.phase, "step": self.step, "steps": [dict(s) for s in self.steps],
                "message": self.message, "progress": round(self.progress, 1), "capture_s": CAPTURE_S, "result": self.result,
                "error": self.error, "led": self.led_ok, "started": self.started, "long_side": self.long_side,
                "mode": self.mode, "turns": self.turns, "bar_max": self.bar_max, "notice": self.notice, "can_finish": self.can_finish}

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
            if self.mode == "spin":
                self._run_spin()
                return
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

    # --- калібрування повороту (масштаб гіроскопа по осях плати) ---
    def _run_spin(self):
        entry = self.store.get_orientation() if hasattr(self.store, "get_orientation") else None
        if not entry:
            raise Abort("Спершу пройди калібрування осей (майстер на 5 положень): положення перевіряються за ними.")
        target = 360.0 * self.turns
        scales, measured_all = [None, None, None], [None, None, None]
        for i, pos in enumerate(SPIN_STEPS):
            self.step = i
            self.steps[i]["status"] = "current"
            while True:
                v, g0 = self._wait_spin(i, entry, pos)
                measured = self._spin(i, v, g0, target, pos, entry)
                if measured is None:
                    self.steps[i]["attempts"] += 1
                    if self.steps[i]["attempts"] >= MAX_ATTEMPTS:
                        raise Abort("Три невдалі спроби в положенні «%s». Крути плату рівно по столу, не відриваючи й не нахиляючи." % pos["short"])
                    continue
                k = target / measured
                if not 0.6 <= k <= 1.6:
                    raise Abort("Виміряно %.0f° замість %.0f°: це не схоже на %s. Повтори, зупиняючись точно там, звідки почав." % (measured, target, _turns_word(self.turns)))
                scales[pos["axis"]], measured_all[pos["axis"]] = k, measured
                self.steps[i]["status"] = "done"
                self.phase = "ok"
                self._led("ok")
                self.bar_max = CAPTURE_S
                self.message = "Положення «%s»: виміряно %.0f° замість %.0f° (поправка %.3f)." % (pos["short"], measured, target, k)
                self._pause(1.2)
                break
        self.phase = "solve"
        new = dict(entry)
        new["gyro_scale"] = [round(k, 4) for k in scales]
        new["gyro_scale_measured_deg"] = [round(m, 1) for m in measured_all]
        new["gyro_scale_turns"] = self.turns
        new["updated_unix"] = int(self._now())
        self.store.set_orientation(new)
        self.result = new
        self.state, self.phase = "done", "done"
        self.message = "Готово: масштаб гіроскопа X / Y / Z = %s. Не рухай плату, поки горять усі три світлодіоди." % " / ".join("%.3f" % k for k in scales)
        self._led("done")
        self._pause(3.2)

    def _wait_spin(self, i, entry, pos):
        """Чекає, поки плата стоїть у положенні pos (за вже відкаліброваними осями). Повертає вектор акселерометра й середній гіроскоп."""
        self.phase = "wait"
        self._led("wait")
        title = self.steps[i]["title"] + "."
        self.message = title
        t_enter = self._clock()
        stable_since = None
        while True:
            self._tick()
            self._stream_alive(t_enter)
            if self._clock() - t_enter > POSITION_TIMEOUT_S:
                raise Abort("Не дочекався положення «%s» за %d с. Калібрування зупинено." % (pos["short"], POSITION_TIMEOUT_S))
            samples = self.live.window(1.0)
            if len(samples) < 20:
                stable_since = None
                continue
            stats = ori.window_stats(samples)
            if not ori.is_still(stats):
                stable_since = None
                self.message = title + " Заспокой плату: вона ще рухається."
                continue
            v = ori.vec(stats)
            up_b = ori.apply(entry, v)
            n = ori._norm(up_b)
            if n < 0.7 or ori._dot([c / n for c in up_b], pos["up_b"]) < SPIN_POSITION_COS:
                stable_since = None
                self.message = "Плата стоїть, але не в положенні «%s». %s" % (pos["short"], title)
                continue
            self.message = title + " Тримай нерухомо…"
            if stable_since is None:
                stable_since = self._clock()
            if self._clock() - stable_since >= SETTLE_S:
                m = stats["mean"]
                return v, [m["gx"], m["gy"], m["gz"]]

    def _spin(self, i, v0, g0, target, pos, entry):
        """Інтегрує швидкість обертання навколо вертикалі, поки плату крутять. Повертає виміряний кут (°) або None (повтор)."""
        bias = entry.get("accel_bias") or [0.0, 0.0, 0.0]
        up = ori._unit(ori._sub(v0, bias))    # вертикаль у системі датчика: плата стоїть нерухомо, тож напрям акселерометра (без зміщення) = вгору
        self.phase = "capture"
        self._led("capture")
        self.bar_max = target
        self.progress = 0.0
        self.message = "Крути плату по столу на %s, повернись у точку старту, не рухай і натисни «Оберт закінчено»." % _turns_word(self.turns)
        n_last = self.live.info()["last_n"]
        t_start = self._clock()
        angle, started, prev_t = 0.0, False, None
        self._finish.clear()
        self.notice, self.can_finish = "", True
        try:
            while True:
                self._tick()
                self._stream_alive(t_start)
                if not started and self._clock() - t_start > SPIN_START_TIMEOUT_S:
                    raise Abort("Не дочекався обертання плати в положенні «%s». Калібрування зупинено." % pos["short"])
                if self._clock() - t_start > SPIN_TIMEOUT_S:
                    raise Abort("Не натиснув «Оберт закінчено» за %d с. Калібрування зупинено." % SPIN_TIMEOUT_S)
                for s in self.live.since(n_last):
                    n_last = s["n"]
                    a = [s["ax"], s["ay"], s["az"]]
                    w = [s["gx"] - g0[0], s["gy"] - g0[1], s["gz"] - g0[2]]
                    rate = ori._dot(w, up)
                    if abs(rate) > SPIN_START_DPS:
                        started = True
                    if started and prev_t is not None:
                        angle += rate * max(0.005, min(0.2, s["t"] - prev_t))
                    prev_t = s["t"]
                    if started and _angle(ori._sub(a, bias), up) > SPIN_TILT_DEG:
                        return self._spin_shaky(pos, "Плату нахилили чи відірвали від столу.")
                self.progress = abs(angle)      # без обмеження: сторінка бачить і перекрут
                if self.notice and abs(angle) >= SPIN_MIN_FRACTION * target:
                    self.notice = ""            # підказка про дострокове натискання вже не актуальна
                if self._finish.is_set():
                    # Кінець оберту визначає лише людина: за паузою його не вгадати (вона може перехоплювати плату посеред оберту).
                    self._finish.clear()
                    if started and abs(angle) >= SPIN_MIN_FRACTION * target:
                        self.notice = ""
                        return abs(angle)
                    self.notice = "Оберт ще не зроблено (накручено лише %.0f°). Крути далі, а кнопку натисни, коли повернешся в точку старту." % abs(angle)
        finally:
            self.can_finish = False

    def _spin_shaky(self, pos, text):
        self.phase = "error"
        self.message = text + " Повторюю положення «%s»." % pos["short"]
        self._led("error")
        self._pause(1.5)
        self.bar_max = CAPTURE_S
        return None
