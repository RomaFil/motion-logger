"""Сховище в пам'яті: приймає рядки лога, рахує лічильники, тримає події, трек GPS і ряд прискорення."""

import bisect
import collections
import threading
import time

from .parse import GpsChecker, parse_line

MOVING_MATCH_MS = 1500   # GPS-точці ставимо «рух» з останньої секунди accel, якщо вона не далі за стільки
EVENT_GPS_MS = 3000      # подію кладемо на карту за найближчою GPS-точкою не далі за стільки
MAX_EVENTS = 500
MAX_GPS = 5000
MAX_ACCEL = 3600  # відліків «accel» (по одному на секунду) ≈ година
RATE_WINDOW_S = 10.0
SEEN_LIMIT = 50000


class Store:
    def __init__(self, region=None, clock=time.monotonic):
        self._lock = threading.Lock()
        self._clock = clock
        self._checker = GpsChecker(region) if region else GpsChecker()
        self._events = collections.deque(maxlen=MAX_EVENTS)
        self._gps = collections.deque(maxlen=MAX_GPS)
        self._accel = collections.deque(maxlen=MAX_ACCEL)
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
        if src == "log" and obj.get("event") == "open":
            self._new_boot(obj)
        elif src == "accel" and isinstance(obj.get("event"), str):
            self._add_event(obj)
        elif src == "accel" and "second" in obj:
            self._accel.append({
                "boot": self.boot_index, "t_ms": obj["t_ms"], "second": obj.get("second"),
                "moving": bool(obj.get("moving")), "avg_dev_g": obj.get("avg_dev_g"),
            })
        elif src == "accel2":
            self.accel2_last = {k: obj.get(k) for k in ("t_ms", "x_g", "y_g", "z_g")}
        elif src == "gyro":
            self.gyro_last = {k: obj.get(k) for k in ("t_ms", "x_dps", "y_dps", "z_dps", "temp_c")}
        elif src == "gps":
            self._add_gps(obj)

    def _new_boot(self, obj):
        if obj.get("boot_id") != self.boot_id or self.boot_id is None:
            self.boot_index += 1
            self.boot_id = obj.get("boot_id")
            self.boot_unix_ms = obj.get("unix_ms")
            self._checker.new_boot(obj)
            self._seen.clear()
            self._seen_order.clear()

    def _add_event(self, obj):
        name = obj["event"]
        self.event_counts[name] = self.event_counts.get(name, 0) + 1
        item = {"boot": self.boot_index, "t_ms": obj["t_ms"], "event": name}
        for key in ("duration_ms", "magnitude_g"):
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

    def _add_gps(self, obj):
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

    # --- знімок для сторінки ------------------------------------------------
    def snapshot(self):
        with self._lock:
            now = self._clock()
            recent = [(t, b) for (t, b) in self._arrivals if now - t <= RATE_WINDOW_S]
            span = RATE_WINDOW_S
            if recent:
                span = max(1.0, min(RATE_WINDOW_S, now - recent[0][0]))
            rate_lines = len(recent) / span if recent else 0.0
            rate_bytes = sum(b for _, b in recent) / span if recent else 0.0
            accel = [a for a in self._accel if a["boot"] == self.boot_index]
            events = self._events_with_position(list(self._events)[-200:])
            return {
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
                "gps": list(self._gps),
                "accel": accel,
                "accel2_last": self.accel2_last,
                "gyro_last": self.gyro_last,
            }
