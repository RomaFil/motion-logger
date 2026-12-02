"""Розбір рядків лога motion_logger (JSON Lines) і перевірка GPS-позицій на підозрілість.

Формат рядків описано в README репозиторію (розділи про лог) і в app/tests/data/README.md;
тут нічого нового не вигадується: розбираємо лише поля, які пише застосунок.

Лише стандартна бібліотека Python.
"""

import datetime as dt
import json
import math

# Діапазон «звідки очікуємо позицію»: Україна (приблизний прямокутник). Підроблена позиція
# (під час тривог модуль показує Ліму) потрапляє поза ним. Змінюється параметром --region.
REGION_UA = (44.0, 52.6, 22.0, 40.4)  # lat_min, lat_max, lon_min, lon_max

# Швидше за 100 м/с (360 км/год) між двома сусідніми фіксаціями людина чи плата їхати не можуть.
MAX_SPEED_MS = 100.0

# Годинник Pi (unix_ms у рядку open) і час UTC з GPS мають збігатись; більша різниця означає,
# що одному з них вірити не можна (приклад: підроблена дата 2028 року).
MAX_CLOCK_DIFF_S = 86400.0

# unix_ms з рядка open до першої синхронізації NTP може бути безглуздим (Pi без годинника з
# батарейкою); такому еталону не віримо й перевірку часу пропускаємо.
PLAUSIBLE_UNIX_MS_MIN = 1735689600000  # 2025-01-01T00:00:00Z

KNOWN_EVENTS = ("MOVE_START", "MOVE_STOP", "FREE_FALL", "IMPACT", "MARK", "SHUTDOWN")   # MARK і SHUTDOWN: кнопка SW2 (src "ui")


def parse_line(raw):
    """Один рядок лога -> dict або None.

    None для порожнього рядка, для обірваного/пошкодженого JSON і для JSON без `t_ms` та `src`
    (так виглядає рядок, недописаний під час вимкнення живлення, або сміття).
    """
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    text = raw.strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    t_ms = obj.get("t_ms")
    if isinstance(t_ms, bool) or not isinstance(t_ms, (int, float)):
        return None
    if not isinstance(obj.get("src"), str):
        return None
    return obj


def parse_utc(text):
    """'2026-10-28T12:00:08Z' -> datetime (UTC) або None."""
    if not isinstance(text, str):
        return None
    try:
        return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def haversine_m(lat1, lon1, lat2, lon2):
    """Відстань між двома точками на сфері, метри."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


class GpsChecker:
    """Позначає GPS-фіксації як підозрілі. Причини (рядки, їх показує сторінка):

    utc_far_from_clock  час UTC з GPS далі ніж на добу від годинника Pi (дата 2028 при 2026);
    outside_region      позиція поза очікуваним регіоном (Ліма);
    jump                швидкість між сусідніми фіксаціями понад MAX_SPEED_MS.
    """

    def __init__(self, region=REGION_UA):
        self.region = region
        self.ref_unix_ms = None
        self.ref_t_ms = 0
        self.prev = None  # (t_ms, lat, lon)

    def new_boot(self, open_row):
        unix_ms = open_row.get("unix_ms")
        ok = isinstance(unix_ms, (int, float)) and unix_ms >= PLAUSIBLE_UNIX_MS_MIN
        self.ref_unix_ms = unix_ms if ok else None
        t_ms = open_row.get("t_ms")
        self.ref_t_ms = t_ms if isinstance(t_ms, (int, float)) else 0
        self.prev = None

    def check(self, row):
        """row з fix=true та координатами -> список причин (порожній = достовірна)."""
        reasons = []
        lat, lon = row.get("lat"), row.get("lon")
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            return reasons
        t_ms = row.get("t_ms", 0)

        utc = parse_utc(row.get("utc"))
        if utc is not None and self.ref_unix_ms is not None:
            elapsed_s = max(0.0, (t_ms - self.ref_t_ms) / 1000.0)
            ref_s = self.ref_unix_ms / 1000.0 + elapsed_s
            if abs(utc.timestamp() - ref_s) > MAX_CLOCK_DIFF_S:
                reasons.append("utc_far_from_clock")

        lat_min, lat_max, lon_min, lon_max = self.region
        if not (lat_min <= lat <= lat_max and lon_min <= lon <= lon_max):
            reasons.append("outside_region")

        if self.prev is not None:
            p_t, p_lat, p_lon = self.prev
            dt_s = (t_ms - p_t) / 1000.0
            if dt_s > 0 and haversine_m(p_lat, p_lon, lat, lon) / dt_s > MAX_SPEED_MS:
                reasons.append("jump")
        self.prev = (t_ms, lat, lon)
        return reasons
