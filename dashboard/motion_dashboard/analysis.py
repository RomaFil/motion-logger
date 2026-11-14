"""Аналіз руху лише за акселерометром і гіроскопом (без GPS): сеанси руху, оберти, шлях за датчиками.

Вхідні дані: рядки лога раз на секунду (1 Гц):
  accel   {t_ms, moving, avg_dev_g}      фільтр руху (MPU6050), середнє відхилення за секунду
  accel2  {t_ms, x_g, y_g, z_g}          ADXL345: одна миттєва проба; у спокої це вектор сили тяжіння
  gyro    {t_ms, x_dps, y_dps, z_dps}    MPU6050: миттєва кутова швидкість (має постійне зміщення нуля)

Що з цього можна й не можна знати (1 відлік на секунду, це не 100 Гц):
  * Повороти навколо вертикалі (оберти) рахуються добре: це середнє багатьох відліків, шум скорочується.
  * Кроки й різкі удари між відліками не видно (їх видно в avg_dev_g, який усереднює за секунду).
  * Шлях за датчиками це «мертве рахування»: напрям із гіроскопа, швидкість ПРИПУЩЕНА сталою. Це форма
    маршруту, не вимірювання відстані; без поправки з боку GPS похибка напряму росте з часом.
"""

import math

GAP_MERGE_S = 5.0        # паузи в русі коротші за це не розривають сеанс
MIN_SESSION_S = 10.0     # коротші спалахи руху сеансом не вважаємо
REST_GUARD_S = 3.0       # відліки ближче за стільки до руху не беремо для зміщення нуля
MATCH_MS = 700           # дві проби вважаємо одним моментом, якщо між ними не далі за стільки
DEFAULT_SPEED_MS = 1.0   # швидкість ходьби, якщо GPS не дає іншого
MAX_WALK_SPEED_MS = 3.0  # середню швидкість з GPS вище цієї до уваги не беремо
GRAVITY_ALPHA = 0.35     # згладжування напрямку сили тяжіння (експоненційне)


def _unit(v):
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if n < 1e-6:
        return None
    return (v[0] / n, v[1] / n, v[2] / n)


def find_sessions(accel, gap_s=GAP_MERGE_S, min_s=MIN_SESSION_S):
    """Сеанси руху: послідовності секунд із moving=True, склеєні, якщо пауза не довша за gap_s.

    accel: список словників з boot, t_ms, moving. Повертає список {boot, start_ms, end_ms, duration_s}.
    """
    out = []
    by_boot = {}
    for a in accel:
        by_boot.setdefault(a["boot"], []).append(a)
    for boot, rows in by_boot.items():
        rows = sorted(rows, key=lambda r: r["t_ms"])
        cur = None
        for r in rows:
            if not r.get("moving"):
                continue
            if cur is not None and (r["t_ms"] - cur["end_ms"]) <= gap_s * 1000:
                cur["end_ms"] = r["t_ms"]
            else:
                if cur is not None:
                    out.append(cur)
                cur = {"boot": boot, "start_ms": r["t_ms"], "end_ms": r["t_ms"]}
        if cur is not None:
            out.append(cur)
    result = []
    for s in out:
        dur = (s["end_ms"] - s["start_ms"]) / 1000.0 + 1.0   # кожен відлік accel це підсумок цілої секунди
        if dur >= min_s:
            s["duration_s"] = round(dur, 1)
            result.append(s)
    result.sort(key=lambda s: (s["boot"], s["start_ms"]))
    return result


def estimate_gyro_bias(gyro, accel, boot):
    """Зміщення нуля гіроскопа: медіана відліків, коли плата стояла (±REST_GUARD_S від будь-якого руху).

    Повертає (bias_xyz, кількість відліків). Якщо спокійних відліків нема, (0,0,0) і 0.
    """
    moving_t = [a["t_ms"] for a in accel if a["boot"] == boot and a.get("moving")]
    moving_t.sort()
    guard = REST_GUARD_S * 1000
    still = []
    j = 0
    for g in gyro:
        if g["boot"] != boot or None in (g.get("x_dps"), g.get("y_dps"), g.get("z_dps")):
            continue
        while j < len(moving_t) and moving_t[j] < g["t_ms"] - guard:
            j += 1
        if j < len(moving_t) and moving_t[j] <= g["t_ms"] + guard:
            continue
        still.append(g)
    if not still:
        return (0.0, 0.0, 0.0), 0

    def med(key):
        vals = sorted(g[key] for g in still)
        return vals[len(vals) // 2]

    return (med("x_dps"), med("y_dps"), med("z_dps")), len(still)


def _nearest(rows, times, t_ms):
    """Найближчий за часом рядок із відсортованого списку (times — його t_ms) або None, якщо далі за MATCH_MS."""
    import bisect
    if not rows:
        return None
    i = bisect.bisect_left(times, t_ms)
    best = None
    for j in (i - 1, i):
        if 0 <= j < len(rows) and (best is None or abs(times[j] - t_ms) < abs(times[best] - t_ms)):
            best = j
    if best is None or abs(times[best] - t_ms) > MATCH_MS:
        return None
    return rows[best]


def gps_turning_deg(points, step=4):
    """Сумарний поворот напряму за треком GPS (градуси, проти годинникової додатні) або None, якщо точок мало."""
    pts = [p for p in points if not p.get("suspicious")]
    if len(pts) < 3 * step:
        return None
    lat0 = pts[0]["lat"]
    kx = 111320.0 * math.cos(math.radians(lat0))
    ky = 110574.0
    xy = [((p["lon"] - pts[0]["lon"]) * kx, (p["lat"] - lat0) * ky) for p in pts[::step]]
    heads = []
    for i in range(len(xy) - 1):
        dx, dy = xy[i + 1][0] - xy[i][0], xy[i + 1][1] - xy[i][1]
        if math.hypot(dx, dy) < 0.5:   # стоїть: напрям шумить, пропускаємо
            continue
        heads.append(math.atan2(dy, dx))
    if len(heads) < 3:
        return None
    total = 0.0
    for a, b in zip(heads, heads[1:]):
        d = b - a
        while d > math.pi:
            d -= 2 * math.pi
        while d < -math.pi:
            d += 2 * math.pi
        total += d
    return math.degrees(total)


def gps_path_length_m(points):
    pts = [p for p in points if not p.get("suspicious")]
    if len(pts) < 2:
        return None
    lat0 = pts[0]["lat"]
    kx = 111320.0 * math.cos(math.radians(lat0))
    ky = 110574.0
    total = 0.0
    for a, b in zip(pts, pts[1:]):
        total += math.hypot((b["lon"] - a["lon"]) * kx, (b["lat"] - a["lat"]) * ky)
    return total


def analyze_session(session, accel, accel2, gyro, gps, speed_ms=None, bias=None, accel_fix=None):
    """Підсумок сеансу руху лише за датчиками. Повертає словник або None, якщо гіроскопа нема.

    Напрям: yaw_rate = (ω − зміщення) · ĝ, де ĝ — одиничний вектор «вгору» з ADXL345 (згладжений). Припущення:
    осі ADXL345 і MPU6050 на платі збігаються; для нашої плати це перевірено на записі 14.11.2026
    (вісь, навколо якої гіроскоп обертався під час ходьби по колу, збіглась із Z акселерометра в межах 10°).
    """
    boot, t0, t1 = session["boot"], session["start_ms"] - 500, session["end_ms"] + 500
    if bias is None:
        bias, bias_n = estimate_gyro_bias(gyro, accel, boot)
        bias_source = "оцінка за спокоєм"
    else:
        bias_n, bias_source = 0, "калібрування"

    g_rows = sorted((g for g in gyro if g["boot"] == boot and t0 <= g["t_ms"] <= t1
                     and None not in (g.get("x_dps"), g.get("y_dps"), g.get("z_dps"))),
                    key=lambda r: r["t_ms"])
    if not g_rows:
        return None
    a2 = sorted((a for a in accel2 if a["boot"] == boot and t0 - 2000 <= a["t_ms"] <= t1 + 2000
                 and None not in (a.get("x_g"), a.get("y_g"), a.get("z_g"))), key=lambda r: r["t_ms"])
    a2_t = [a["t_ms"] for a in a2]
    ac = sorted((a for a in accel if a["boot"] == boot and t0 <= a["t_ms"] <= t1), key=lambda r: r["t_ms"])
    ac_t = [a["t_ms"] for a in ac]
    pts = sorted((p for p in gps if p["boot"] == boot and session["start_ms"] <= p["t_ms"] <= session["end_ms"]),
                 key=lambda r: r["t_ms"])

    speed, speed_source = DEFAULT_SPEED_MS, "припущення"
    gps_len = gps_path_length_m(pts)
    if speed_ms:
        speed, speed_source = float(speed_ms), "задано"
    elif gps_len and len(pts) >= 10 and (pts[-1]["t_ms"] - pts[0]["t_ms"]) > 5000:
        gps_speed = gps_len / ((pts[-1]["t_ms"] - pts[0]["t_ms"]) / 1000.0)
        if gps_speed <= MAX_WALK_SPEED_MS:   # швидше це вже не ходьба: скоріше стрибки GPS, не віримо йому
            speed, speed_source = gps_speed, "GPS"

    samples, path = [], [[0.0, 0.0]]
    up = None
    cum = x = y = 0.0
    prev_t = None
    for g in g_rows:
        a = _nearest(a2, a2_t, g["t_ms"])
        amag = None
        if a is not None:
            raw = accel_fix(a["x_g"], a["y_g"], a["z_g"]) if accel_fix else (a["x_g"], a["y_g"], a["z_g"])
            amag = math.sqrt(raw[0] ** 2 + raw[1] ** 2 + raw[2] ** 2)
            gu = _unit(raw)
            if gu is not None:
                if up is None:
                    up = gu
                else:
                    up = _unit(tuple(GRAVITY_ALPHA * gu[i] + (1 - GRAVITY_ALPHA) * up[i] for i in range(3))) or up
        if up is None:
            up = (0.0, 0.0, 1.0)
        w = (g["x_dps"] - bias[0], g["y_dps"] - bias[1], g["z_dps"] - bias[2])
        rate = w[0] * up[0] + w[1] * up[1] + w[2] * up[2]
        dt = 1.0 if prev_t is None else min(3.0, max(0.2, (g["t_ms"] - prev_t) / 1000.0))
        prev_t = g["t_ms"]
        heading_mid = math.radians(cum + rate * dt / 2.0)
        cum += rate * dt
        x += speed * dt * math.cos(heading_mid)
        y += speed * dt * math.sin(heading_mid)
        path.append([round(x, 2), round(y, 2)])
        ac_row = _nearest(ac, ac_t, g["t_ms"])
        samples.append({
            "t": round((g["t_ms"] - session["start_ms"]) / 1000.0, 1), "t_ms": g["t_ms"],
            "up": [round(v, 3) for v in up], "w": [round(v, 2) for v in w], "rate": round(rate, 2),
            "yaw": round(cum, 1), "temp_c": g.get("temp_c"),
            "dev": ac_row.get("avg_dev_g") if ac_row else None,
            "moving": bool(ac_row.get("moving")) if ac_row else None,
            "amag": round(amag, 3) if amag is not None else None,
        })

    devs = [s["dev"] for s in samples if s["dev"] is not None]
    gps_turn = gps_turning_deg(pts)
    agreement = None
    same_dir = None
    if gps_turn is not None and abs(gps_turn) >= 90 and abs(cum) >= 1:
        same_dir = (gps_turn > 0) == (cum > 0)
        agreement = round(100.0 * max(0.0, 1.0 - abs(abs(cum) - abs(gps_turn)) / abs(gps_turn)), 1)
    return {
        "boot": boot, "start_ms": session["start_ms"], "end_ms": session["end_ms"],
        "duration_s": session["duration_s"],
        "samples": samples, "path": path,
        "yaw_total_deg": round(cum, 1), "turns": round(cum / 360.0, 2),
        "direction": "проти годинникової" if cum > 0 else "за годинниковою",
        "gyro_bias": [round(v, 2) for v in bias], "bias_samples": bias_n, "bias_source": bias_source,
        "speed_ms": round(speed, 2), "speed_source": speed_source,
        "dev_mean_g": round(sum(devs) / len(devs), 3) if devs else None,
        "dev_max_g": round(max(devs), 3) if devs else None,
        "rate_rms_dps": round(math.sqrt(sum(s["rate"] ** 2 for s in samples) / len(samples)), 1),
        "gps_turning_deg": None if gps_turn is None else round(gps_turn, 1),
        "gps_path_m": None if gps_len is None else round(gps_len, 1),
        "gps_agreement_pct": agreement, "gps_same_direction": same_dir,
    }


def session_summary(sess):
    """Короткий опис сеансу для списку (без відліків і шляху)."""
    return {k: sess[k] for k in sess if k not in ("samples", "path")}
