#!/usr/bin/env python3
"""Складає демо-лог для дашборда без плати.

Основа: РЕАЛЬНИЙ вивід застосунку `motion_logger --replay app/tests/data/accel_sample.csv`
(справжній запис з плати від 01.11.2026: 60 с спокою, 60 с ходьби): рядки open, accel,
MOVE_START. Усе інше СИНТЕТИЧНЕ, за форматом з README репозиторію:
  * accel2 і gyro раз на 5 с;
  * gps: 0-60 с без фіксації; 62-80 с «справжня» прогулянка біля Києва; 84-118 с підмінений
    сигнал (Ліма, дата 2028), як це бачила плата під час тривоги;
  * FREE_FALL і IMPACT на 95-й секунді.
Лічильники, мапа й підозрілі точки на дашборді тому демонструються, але ці рядки не є вимірюваннями.

Використання:
  ./build/motion_logger --replay tests/data/accel_sample.csv --speed 200 --log /tmp/replay.jsonl
  python3 dashboard/tools/make_demo.py /tmp/replay.jsonl dashboard/demo/demo.jsonl
"""

import datetime as dt
import json
import math
import sys


def utc_text(unix_ms, t_ms):
    when = dt.datetime.fromtimestamp(unix_ms / 1000.0 + t_ms / 1000.0, dt.timezone.utc)
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def dumps(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def main(src, dst):
    rows = [json.loads(x) for x in open(src, encoding="utf-8") if x.strip()]
    open_row = next(r for r in rows if r.get("src") == "log" and r.get("event") == "open")
    unix_ms = open_row["unix_ms"]
    last_t = max(r["t_ms"] for r in rows if r is not open_row)

    extra = []
    for t in range(5000, last_t + 1, 5000):
        s = t / 1000.0
        extra.append({"t_ms": t, "src": "accel2", "x_g": round(0.01 * math.sin(s), 4),
                      "y_g": round(-0.02 * math.cos(s), 4), "z_g": round(0.9987 + 0.001 * math.sin(s / 3), 4)})
        extra.append({"t_ms": t, "src": "gyro", "x_dps": round(0.3 * math.sin(s), 2), "y_dps": round(-0.2 * math.cos(s), 2),
                      "z_dps": 0.05, "temp_c": round(31.0 + s / 60.0, 1)})
    for t in range(1000, 60000, 3000):
        extra.append({"t_ms": t, "src": "gps", "fix": False, "sats": 0})
    for i, t in enumerate(range(62000, 80001, 2000)):  # ходьба ~1,4 м/с на північний схід від Софійського майдану
        extra.append({"t_ms": t, "src": "gps", "fix": True,
                      "lat": round(50.452000 + i * 0.000020, 6), "lon": round(30.514000 + i * 0.000028, 6),
                      "speed_knots": 2.7, "sats": 8, "utc": utc_text(unix_ms, t), "alt_m": 180.0,
                      "course_deg": 45.0, "hdop": 1.2})
    for i, t in enumerate(range(84000, 118001, 2000)):  # підмінений сигнал
        extra.append({"t_ms": t, "src": "gps", "fix": True, "lat": round(-12.046400 + i * 0.000010, 6),
                      "lon": round(-77.042800 + i * 0.000010, 6), "speed_knots": 109.0, "sats": 6,
                      "utc": "2028-03-02T10:%02d:%02dZ" % (11 + i // 30, (12 + 2 * i) % 60),
                      "alt_m": 154.0, "course_deg": 270.0, "hdop": 0.9})
    extra.append({"t_ms": 95000, "src": "accel", "event": "FREE_FALL", "duration_ms": 100})
    extra.append({"t_ms": 95300, "src": "accel", "event": "IMPACT", "magnitude_g": 3.2})

    body = [r for r in rows if r is not open_row]
    merged = sorted(body + extra, key=lambda r: r["t_ms"])  # стабільне сортування: порядок одного t_ms збережено
    with open(dst, "w", encoding="utf-8", newline="\n") as f:
        f.write(dumps(open_row) + "\n")
        for r in merged:
            f.write(dumps(r) + "\n")
    print("rows: real=%d synthetic=%d -> %s" % (len(rows), len(extra), dst))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
