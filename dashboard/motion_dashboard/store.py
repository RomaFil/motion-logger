"""Сховище в пам'яті: приймає рядки лога, рахує лічильники, тримає події, трек GPS і ряд прискорення."""

import bisect
import collections
import datetime
import itertools
import threading
import time

from . import analysis, stillness
from .calibration import Calibration
from .parse import GpsChecker, PLAUSIBLE_UNIX_MS_MIN, parse_line

MOVING_MATCH_MS = 1500   # GPS-точці ставимо «рух» з останньої секунди accel, якщо вона не далі за стільки
EVENT_GPS_MS = 3000      # подію кладемо на карту за найближчою GPS-точкою не далі за стільки
MAX_EVENTS = 500
MAX_GPS = 14400
MAX_ACCEL = 14400  # відліків «accel» (по одному на секунду) ≈ 4 години
MAX_SENSOR = 14400  # відліків accel2 і gyro (по одному на секунду) ≈ 4 години
MAX_RAW = 400      # останніх «сирих» рядків для вкладки «Сирі дані»
RATE_WINDOW_S = 10.0
LOG_RATE_WINDOW_MS = 10000  # частоту рядків рахуємо за останні 10 с часу лога
BIAS_REFRESH_S = 30.0  # зміщення нуля гіроскопа перерахунок не частіше
SEEN_LIMIT = 50000


class Store:
    def __init__(self, region=None, clock=time.monotonic, calibration=None, wall_clock=time.time):
        self._lock = threading.Lock()
        self.calibration = calibration if calibration is not None else Calibration(None)
        self._log_times = collections.deque()   # t_ms рядків поточного запуску: частота за часом лога, а не за прибуттям
        self._clock = clock
        self._wall_clock = wall_clock
        self._wall = {}   # boot -> (зсув мс: unix_ms = t_ms + зсув, ранг джерела 1..3, назва джерела)
        self._checker = GpsChecker(region) if region else GpsChecker()
        self._events = collections.deque(maxlen=MAX_EVENTS)
        self._gps = collections.deque(maxlen=MAX_GPS)
        self._accel = collections.deque(maxlen=MAX_ACCEL)
        self._accel2 = collections.deque(maxlen=MAX_SENSOR)
        self._gyro = collections.deque(maxlen=MAX_SENSOR)
        self._raw = collections.deque(maxlen=MAX_RAW)
        self.phase = "waiting"   # waiting до першого руху, moving, stopped після зупинки (як три світлодіоди)
        self._arrivals = collections.deque()  # (час, байти) прийнятих рядків
        self._seen = set()
        self._seen_order = collections.deque()
        self.source = {"kind": "none", "status": "idle", "detail": ""}
        self.lines = 0
        self.bad_lines = 0
        self.duplicates = 0
        self.partial_dropped = 0
        self.bytes = 0
        self.event_counts = {}
        self.gps_fix = 0
        self.gps_nofix = 0
        self.gps_suspicious = 0
        self.boot_index = 0
        self.boot_id = None
        self.boot_unix_ms = None
        self.accel2_last = None
        self.gyro_last = None
        self.gps_row_last = None
        self._bias_cache = (None, None)   # (час розрахунку, (зміщення, відліків))

    # --- керування джерелом -------------------------------------------------
    def set_source(self, kind, status, detail=""):
        with self._lock:
            self.source = {"kind": kind, "status": status, "detail": detail}

    def count_partial_dropped(self):
        with self._lock:
            self.partial_dropped += 1

    # --- прийом рядків ------------------------------------------------------
    def ingest_line(self, raw, dedupe=False):
        """Приймає один рядок. Повертає 'ok', 'empty', 'bad' або 'dup'."""
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        text = raw.strip()
        if not text:
            return "empty"
        with self._lock:
            if dedupe and text in self._seen:
                self.duplicates += 1
                return "dup"
            obj = parse_line(text)
            if obj is None:
                self.bad_lines += 1
                return "bad"
            self._apply(obj, len(raw.encode("utf-8")))
            if dedupe:  # після _apply: новий запуск (рядок open) очищає набір, і цей рядок лишається в ньому
                self._remember(text)
            return "ok"

    def _remember(self, text):
        self._seen.add(text)
        self._seen_order.append(text)
        while len(self._seen_order) > SEEN_LIMIT:
            self._seen.discard(self._seen_order.popleft())

    def _apply(self, obj, nbytes):
        self.lines += 1
        self.bytes += nbytes
        now = self._clock()
        self._arrivals.append((now, nbytes))
        while self._arrivals and now - self._arrivals[0][0] > RATE_WINDOW_S:
            self._arrivals.popleft()

        src = obj["src"]
        self._raw.append(obj)
        if src != "log" and isinstance(obj.get("t_ms"), (int, float)) and len(self._arrivals) <= 80:   # не наздоганяємо історію
            self._set_wall(self._wall_clock() * 1000 - obj["t_ms"], 1, "час прибуття (приблизно)")
        if src != "log" and isinstance(obj.get("t_ms"), (int, float)):
            self._log_times.append(obj["t_ms"])
            while self._log_times and self._log_times[0] <= obj["t_ms"] - LOG_RATE_WINDOW_MS:   # півінтервал (t−10 с, t]: рівно 10 с
                self._log_times.popleft()
        if src == "log" and obj.get("event") == "open":
            self._new_boot(obj)
            u = obj.get("unix_ms")
            if isinstance(u, (int, float)) and u >= PLAUSIBLE_UNIX_MS_MIN and isinstance(obj.get("t_ms"), (int, float)):
                self._set_wall(u - obj["t_ms"], 3, "годинник плати")
        elif src in ("accel", "ui") and isinstance(obj.get("event"), str):   # ui: позначка й вимкнення кнопкою SW2
            self._add_event(obj)
        elif src == "accel" and "second" in obj:
            self._accel.append({
                "boot": self.boot_index, "t_ms": obj["t_ms"], "second": obj.get("second"),
                "moving": bool(obj.get("moving")), "avg_dev_g": obj.get("avg_dev_g"),
            })
        elif src == "accel2":
            self.accel2_last = {k: obj.get(k) for k in ("t_ms", "x_g", "y_g", "z_g")}
            self._accel2.append(dict(self.accel2_last, boot=self.boot_index))
        elif src == "gyro":
            self.gyro_last = {k: obj.get(k) for k in ("t_ms", "x_dps", "y_dps", "z_dps", "temp_c")}
            self._gyro.append(dict(self.gyro_last, boot=self.boot_index))
        elif src == "gps":
            self._add_gps(obj)

    def _new_boot(self, obj):
        if obj.get("boot_id") != self.boot_id or self.boot_id is None:
            self.boot_index += 1
            self.boot_id = obj.get("boot_id")
            self.boot_unix_ms = obj.get("unix_ms")
            self._checker.new_boot(obj)
            self.phase = "waiting"
            self._log_times.clear()
            self._seen.clear()
            self._seen_order.clear()

    def _add_event(self, obj):
        name = obj["event"]
        self.event_counts[name] = self.event_counts.get(name, 0) + 1
        if name == "MOVE_START":
            self.phase = "moving"
        elif name == "MOVE_STOP":
            self.phase = "stopped"
        item = {"boot": self.boot_index, "t_ms": obj["t_ms"], "event": name}
        for key in ("duration_ms", "magnitude_g", "n"):
            if key in obj:
                item[key] = obj[key]
        self._events.append(item)

    def _moving_now(self, t_ms):
        """Що каже фільтр руху в момент t_ms: True/False за останньою секундою accel або None, якщо даних нема."""
        if not self._accel:
            return None
        last = self._accel[-1]
        if last["boot"] != self.boot_index or abs(last["t_ms"] - t_ms) > MOVING_MATCH_MS:
            return None
        return last["moving"]

    # --- реальний час подій -------------------------------------------------
    # t_ms у лозі це мілісекунди від старту плати. Щоб показати «20:43:15», шукаємо зсув до справжнього часу, у порядку довіри:
    # 3 годинник плати в рядку open (лише якщо він уже був синхронізований, на старті часто ще 1970 р.), 2 час UTC із GPS
    # (точність ≈ 1 с), 1 час прибуття рядка на ноутбук (лише для «живих» рядків, не для історії при підключенні; ± кілька с).
    def _set_wall(self, offset, rank, source):
        cur = self._wall.get(self.boot_index)
        if cur is None or rank >= cur[1]:
            self._wall[self.boot_index] = (offset, rank, source)

    def wall_ms(self, boot, t_ms):
        w = self._wall.get(boot)
        return (int(t_ms + w[0]), w[2]) if w else (None, None)

    def _add_gps(self, obj):
        utc = obj.get("utc")
        if obj.get("fix") is True and isinstance(utc, str) and (obj.get("sats") or 0) >= 4 and isinstance(obj.get("t_ms"), (int, float)):
            try:
                ms = datetime.datetime.fromisoformat(utc.replace("Z", "+00:00")).timestamp() * 1000
            except ValueError:
                ms = None
            if ms is not None and ms >= PLAUSIBLE_UNIX_MS_MIN:
                self._set_wall(ms - obj["t_ms"], 2, "час GPS")
        self.gps_row_last = {"t_ms": obj["t_ms"], "fix": obj.get("fix") is True, "sats": obj.get("sats")}
        if obj.get("fix") is True and isinstance(obj.get("lat"), (int, float)) \
                and isinstance(obj.get("lon"), (int, float)):
            reasons = self._checker.check(obj)
            self.gps_fix += 1
            if reasons:
                self.gps_suspicious += 1
            self._gps.append({
                "boot": self.boot_index, "t_ms": obj["t_ms"], "lat": obj["lat"], "lon": obj["lon"],
                "moving": self._moving_now(obj["t_ms"]),
                "utc": obj.get("utc"), "sats": obj.get("sats"), "hdop": obj.get("hdop"),
                "alt_m": obj.get("alt_m"), "speed_knots": obj.get("speed_knots"),
                "suspicious": bool(reasons), "reasons": reasons,
            })
        else:
            self.gps_nofix += 1

    def _accel2_mean(self, n=30):
        """Середнє останніх n відліків ADXL345 (≈ n с). Один відлік шумить на ±1° нахилу, середнє за 30 с — на ±0,2°."""
        rows = [r for r in itertools.islice(reversed(self._accel2), n) if r["boot"] == self.boot_index
                and None not in (r.get("x_g"), r.get("y_g"), r.get("z_g"))]
        if len(rows) < 3:
            return None
        return {"x_g": sum(r["x_g"] for r in rows) / len(rows), "y_g": sum(r["y_g"] for r in rows) / len(rows),
                "z_g": sum(r["z_g"] for r in rows) / len(rows), "n": len(rows)}

    def _with_durations(self, events):
        """Пари MOVE_START/MOVE_STOP одного запуску: тривалість і пік відхилення прискорення за цей час."""
        by_boot = {}
        for a in self._accel:
            by_boot.setdefault(a["boot"], []).append(a)
        out, open_start = [], {}
        for e in events:
            item = dict(e)
            item["wall_ms"], item["wall_src"] = self.wall_ms(e["boot"], e["t_ms"])
            if e["event"] == "MOVE_START":
                open_start[e["boot"]] = e["t_ms"]
            elif e["event"] == "MOVE_STOP" and e["boot"] in open_start:
                t0 = open_start.pop(e["boot"])
                item["duration_ms"] = e["t_ms"] - t0
                devs = [a["avg_dev_g"] for a in by_boot.get(e["boot"], [])
                        if t0 - 1000 <= a["t_ms"] <= e["t_ms"] + 1500 and a.get("avg_dev_g") is not None]
                if devs:
                    item["peak_dev_g"] = round(max(devs), 4)
            out.append(item)
        return out

    def _events_with_position(self, events):
        """Додає до події lat/lon найближчої достовірної GPS-точки (той самий запуск, не далі EVENT_GPS_MS)."""
        by_boot = {}
        for p in self._gps:
            if not p["suspicious"]:
                by_boot.setdefault(p["boot"], ([], []))
                by_boot[p["boot"]][0].append(p["t_ms"])
                by_boot[p["boot"]][1].append(p)
        out = []
        for e in events:
            item = dict(e)
            times, pts = by_boot.get(e["boot"], ([], []))
            if times:
                i = bisect.bisect_left(times, e["t_ms"])
                near = [j for j in (i - 1, i) if 0 <= j < len(times)]
                j = min(near, key=lambda k: abs(times[k] - e["t_ms"]))
                if abs(times[j] - e["t_ms"]) <= EVENT_GPS_MS:
                    item["lat"], item["lon"] = pts[j]["lat"], pts[j]["lon"]
                    item["gps_dt_ms"] = pts[j]["t_ms"] - e["t_ms"]
            out.append(item)
        return out

    # --- ряди й аналіз для вкладок ------------------------------------------
    def series(self, tail=None):
        """Ряди поточного запуску для графіків і карти (важкий запит, сторінка просить його рідко).

        tail: лишити лише останні tail точок кожного ряду (для невеликих графіків)."""
        with self._lock:
            b = self.boot_index
            out = {"boot": b}
            for name, rows in (("gps", self._gps), ("accel", self._accel), ("accel2", self._accel2), ("gyro", self._gyro)):
                items = [r for r in rows if r["boot"] == b]
                out[name] = items[-tail:] if tail else items
            return out

    def raw_rows(self, src=None, limit=100):
        """Останні рядки лога (розібрані), нові першими; src — фільтр за полем src (accel, gps, ...)."""
        limit = max(1, min(int(limit), MAX_RAW))
        with self._lock:
            rows = [r for r in self._raw if src in (None, "", "all") or r.get("src") == src]
            return list(reversed(rows[-limit:]))

    def _bias_and_fix(self):
        """Поправки для аналізу: з калібрування, якщо воно є, інакше None (аналіз сам оцінить зміщення за спокоєм)."""
        cal = self.calibration
        return (cal.gyro_bias, cal.correct_accel) if cal.gyro_bias else (None, None)

    def calibrate(self, window_s=60, level=False):
        with self._lock:
            gyro, accel2, accel, boot = list(self._gyro), list(self._accel2), list(self._accel), self.boot_index
            return self.calibration.compute(gyro, accel2, accel, boot, window_s, level)

    def get_orientation(self):
        with self._lock:
            return self.calibration.orientation

    def set_orientation(self, entry):
        with self._lock:
            self.calibration.set_orientation(entry)

    def clear_orientation(self):
        with self._lock:
            self.calibration.clear_orientation()

    def calibration_reset(self):
        with self._lock:
            self.calibration.reset()

    def sessions(self):
        """Сеанси руху всіх запусків, нові першими (лише підсумки, без відліків)."""
        with self._lock:
            accel, accel2, gyro, gps = list(self._accel), list(self._accel2), list(self._gyro), list(self._gps)
        out = []
        bias, fix = self._bias_and_fix()
        for sess in analysis.find_sessions(accel):
            res = analysis.analyze_session(sess, accel, accel2, gyro, gps, bias=bias, accel_fix=fix)
            if res is not None:
                out.append(analysis.session_summary(res))
        out.reverse()
        return out

    def session_detail(self, boot, start_ms, speed_ms=None):
        with self._lock:
            accel, accel2, gyro, gps = list(self._accel), list(self._accel2), list(self._gyro), list(self._gps)
        for sess in analysis.find_sessions(accel):
            if sess["boot"] == boot and sess["start_ms"] == start_ms:
                bias, fix = self._bias_and_fix()
                res = analysis.analyze_session(sess, accel, accel2, gyro, gps, speed_ms=speed_ms, bias=bias, accel_fix=fix)
                if res is not None:
                    pts = [p for p in gps if p["boot"] == boot and start_ms <= p["t_ms"] <= sess["end_ms"]]
                    res["gps"] = [{"t_ms": p["t_ms"], "lat": p["lat"], "lon": p["lon"], "suspicious": p["suspicious"]}
                                  for p in pts]
                return res
        return None

    # --- знімок для сторінки ------------------------------------------------
    def snapshot(self, light=False):
        """light=True: без повних рядів gps/accel (їх віддає series), лише останні значення — для частого опитування."""
        with self._lock:
            now = self._clock()
            recent = [(t, b) for (t, b) in self._arrivals if now - t <= RATE_WINDOW_S]
            span = RATE_WINDOW_S
            if recent:
                span = max(1.0, min(RATE_WINDOW_S, now - recent[0][0]))
            rate_lines = len(recent) / span if recent else 0.0
            rate_bytes = sum(b for _, b in recent) / span if recent else 0.0
            accel = [a for a in self._accel if a["boot"] == self.boot_index]
            events = self._events_with_position(self._with_durations(list(self._events)[-200:]))
            last_gps = self._gps[-1] if self._gps else None
            last_good = next((p for p in reversed(self._gps) if not p["suspicious"]), None)
            last_accel = self._accel[-1] if self._accel and self._accel[-1]["boot"] == self.boot_index else None
            if self._bias_cache[0] is None or self._bias_cache[1][1] == 0 or now - self._bias_cache[0] > BIAS_REFRESH_S:
                self._bias_cache = (now, analysis.estimate_gyro_bias(list(self._gyro), list(self._accel), self.boot_index))
            est_bias = list(self._bias_cache[1][0])
            cal_bias = self.calibration.gyro_bias
            bias_now = list(cal_bias) if cal_bias else est_bias
            temp_now = self.gyro_last.get("temp_c") if self.gyro_last else None
            log_n = len(self._log_times)
            log_span = (self._log_times[-1] - self._log_times[0]) / 1000.0 if log_n > 1 else 0.0
            snap = {
                "gyro_bias": bias_now, "gyro_bias_source": "калібрування" if cal_bias else "оцінка за спокоєм",
                "calibration": self.calibration.summary(temp_now),
                "orientation": self.calibration.orientation,
                "rate_log_lines_s": round(log_n / max(1.0, min(LOG_RATE_WINDOW_MS / 1000.0, log_span + 1.0)), 2),
                "stillness": stillness.assess(self._accel, self._accel2, self._gyro, bias_now, self.boot_index),
                "phase": self.phase, "gps_row_last": self.gps_row_last,
                "now_t_ms": self._log_times[-1] if self._log_times else None,
                "accel2_avg": self._accel2_mean(),
                "gps_last": last_gps, "gps_last_good": last_good, "accel_last": last_accel,
                "source": dict(self.source),
                "counters": {
                    "lines": self.lines, "bad_lines": self.bad_lines, "duplicates": self.duplicates,
                    "partial_dropped": self.partial_dropped, "bytes": self.bytes,
                    "rate_lines_s": round(rate_lines, 2), "rate_bytes_s": round(rate_bytes, 1),
                    "events": dict(self.event_counts), "events_total": sum(self.event_counts.values()),
                    "gps_fix": self.gps_fix, "gps_nofix": self.gps_nofix,
                    "gps_suspicious": self.gps_suspicious, "boots": self.boot_index,
                },
                "boot": {"index": self.boot_index, "boot_id": self.boot_id, "unix_ms": self.boot_unix_ms},
                "events": events,
                "accel2_last": self.accel2_last,
                "gyro_last": self.gyro_last,
            }
            if not light:
                snap["gps"] = list(self._gps)
                snap["accel"] = accel
            return snap
