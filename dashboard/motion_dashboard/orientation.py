"""Осі плати: калібрування акселерометра MPU6050 (осі, зміщення, масштаб) і нуль гіроскопа за п'ятьма положеннями.

Усе задається відносно ТЕБЕ, а не роз'ємів: плата лежить перед тобою на столі верхом (де деталі) угору, у «домашньому» положенні,
яке ти обираєш сам. Осі плати (вони ж осі 3D-моделі):
  x вправо (від тебе дивлячись), y від тебе (вперед), z від плати вгору.
Плату ставлять у п'ять нерухомих положень; кожне дає вектор «вгору» у системі датчика, спрямований рівно вздовж однієї осі плати:
  top     верхом угору (на столі, домашнє)                     up_B = ( 0,  0,  1)
  front   на БЛИЖНЬОМУ до тебе ребрі (притримуй)               up_B = ( 0,  1,  0)
  back    на ДАЛЕКОМУ від тебе ребрі (притримуй)               up_B = ( 0, −1,  0)
  right   на ПРАВОМУ ребрі                                     up_B = (−1,  0,  0)
  home    знову верхом угору, у те саме домашнє положення      up_B = ( 0,  0,  1)  (кінець: напрям моделі вирівнюється за цим положенням)
Вгору-догори-дриґом і ліве ребро не потрібні: x = y × z, а праве ребро лише перевіряє, що осі не дзеркальні.

Зміщення й масштаб: усі показання нерухомого датчика лежать на сфері з центром у зміщенні b й радіусом s (масштаб). Сфера однозначно
визначається чотирма точками top, front, back, right (центр кола-описаної сфери тетраедра), тож похибки в тому, на скільки градусів
плату нахилили в кожному положенні, зміщення й масштаб не псують: показання лише ковзають по сфері.
Осі: ez = напрям (top − b); ey = півсума напрямів (front − b) і −(back − b), очищена від ez; ex = ey × ez; праве ребро дає ще один
незалежний напрям, за яким рахуємо похибку перпендикулярності й залишок. Гіроскоп: нуль = середнє по всіх нерухомих вікнах запису.
"""

import math
import time

STILL_SD_G = 0.012         # плата «заспокоїлась»: розкид кожної осі акселерометра за вікно
STILL_SD_DPS = 2.0         # і гіроскопа
CAPTURE_SD_G = 0.02        # під час запису розкид трохи більший за тремор руки, більше = рух
CAPTURE_SD_DPS = 3.0
COS_TOLERANCE = 0.35       # допуск між очікуваним і виміряним косинусом кута до попередніх положень (≈ ±20° біля 90°)
COS_SAME = 0.03            # положення, що має збігатися з попереднім (home = top): косинус ≥ 0,97 (≈ 14°)
MIN_G, MAX_G = 0.7, 1.3
MIN_DET = 1.0              # менший визначник системи для сфери: положення майже збігаються

POSITIONS = [
    {"id": "top", "short": "верхом угору", "up_b": (0, 0, 1),
     "title": "Поклади плату на стіл перед собою верхом угору (де деталі), так, як вона лежатиме в тебе зазвичай: це домашнє положення"},
    {"id": "front", "short": "на ближньому ребрі", "up_b": (0, 1, 0),
     "title": "Постав плату на БЛИЖНЄ до тебе ребро: вона стоїть вертикально, притримай"},
    {"id": "back", "short": "на далекому ребрі", "up_b": (0, -1, 0),
     "title": "Постав плату на ДАЛЕКЕ від тебе ребро (протилежне ближньому), притримай"},
    {"id": "right", "short": "на правому ребрі", "up_b": (-1, 0, 0),
     "title": "Постав плату на ПРАВЕ ребро (праворуч від тебе), притримай"},
    {"id": "home", "short": "знову верхом угору", "up_b": (0, 0, 1),
     "title": "Поклади плату назад у те саме домашнє положення, як на початку, і не рухай: тут напрям моделі вирівняється за тобою"},
]
SOLVE_IDS = [p["id"] for p in POSITIONS]


class OrientationError(Exception):
    pass


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _norm(a):
    return math.sqrt(_dot(a, a))


def _unit(a):
    n = _norm(a)
    return [a[0] / n, a[1] / n, a[2] / n]


def _sub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def _add(a, b):
    return [a[0] + b[0], a[1] + b[1], a[2] + b[2]]


def _scale(a, k):
    return [a[0] * k, a[1] * k, a[2] * k]


def _angle(a, b):
    c = _dot(a, b) / (_norm(a) * _norm(b))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def _sd(values):
    m = sum(values) / len(values)
    return math.sqrt(sum((v - m) ** 2 for v in values) / len(values))


def _det3(r0, r1, r2):
    return _dot(r0, _cross(r1, r2))


# --- оцінка вікон відліків ------------------------------------------------------------------------------

def window_stats(samples):
    """Середнє й розкид по відліках потоку: {mean: {ax…gz}, sd_g, sd_dps, n}."""
    n = len(samples)
    keys = ("ax", "ay", "az", "gx", "gy", "gz")
    mean = {k: sum(s[k] for s in samples) / n for k in keys}
    sd_g = max(_sd([s[k] for s in samples]) for k in ("ax", "ay", "az"))
    sd_dps = max(_sd([s[k] for s in samples]) for k in ("gx", "gy", "gz"))
    return {"mean": mean, "sd_g": sd_g, "sd_dps": sd_dps, "n": n}


def is_still(stats, sd_g=STILL_SD_G, sd_dps=STILL_SD_DPS):
    return stats["sd_g"] <= sd_g and stats["sd_dps"] <= sd_dps


def vec(stats):
    m = stats["mean"]
    return [m["ax"], m["ay"], m["az"]]


def check_position(index, v, captured):
    """Чи вектор v схожий на положення POSITIONS[index] щодо вже записаних. Повертає (True, "") або (False, пояснення)."""
    n = _norm(v)
    if not MIN_G <= n <= MAX_G:
        return False, "довжина вектора прискорення %.2f g: плата рухається чи датчик не той" % n
    u = _unit(v)
    want = POSITIONS[index]
    for j, prev in enumerate(captured):
        if prev is None:
            continue
        expected = _dot(want["up_b"], POSITIONS[j]["up_b"])
        got = _dot(u, _unit(prev))
        tol = COS_SAME if expected > 0.99 else COS_TOLERANCE      # «те саме положення» (+1) тримаємо суворо; протилежні (−1) відхиляє зміщення датчика
        if abs(got - expected) > tol:
            angle = math.degrees(math.acos(max(-1.0, min(1.0, got))))
            exp_angle = math.degrees(math.acos(max(-1.0, min(1.0, expected))))
            return False, ("кут до положення «%s» %.0f°, а має бути ≈ %.0f°: це не те положення" % (POSITIONS[j]["short"], angle, exp_angle))
    return True, ""


# --- розв'язання -----------------------------------------------------------------------------------------

def _sphere(points):
    """Центр і радіус сфери через чотири точки (лінійна система з різниць рівнянь)."""
    p1 = points[0]
    rows = [_scale(_sub(p, p1), 2.0) for p in points[1:]]
    rhs = [_dot(p, p) - _dot(p1, p1) for p in points[1:]]
    d = _det3(*rows)
    if abs(d) < MIN_DET:
        raise OrientationError("Положення майже збігаються: плата, схоже, не змінювала положення між кроками. Повтори, кожного разу справді перекладаючи плату.")
    center = []
    for k in range(3):       # правило Крамера
        m = [list(r) for r in rows]
        for i in range(3):
            m[i][k] = rhs[i]
        center.append(_det3(*m) / d)
    radius = sum(_norm(_sub(p, center)) for p in points) / 4.0
    return center, radius


def solve(vectors, gyros=None):
    """vectors: {id положення: [ax, ay, az]}: top, front, back, right (обов'язково), home (для перевірки повернення).
    gyros: список середніх [gx, gy, gz] по вікнах (необов'язково).

    Повертає запис для збереження: matrix, accel_bias, accel_scale, gyro_bias та показники якості."""
    missing = [i for i in ("top", "front", "back", "right") if i not in vectors]
    if missing:
        raise OrientationError("Не вистачає положень: %s." % ", ".join(missing))
    a = {k: list(map(float, v)) for k, v in vectors.items()}
    bias, s = _sphere([a["top"], a["front"], a["back"], a["right"]])
    if not 0.5 < s < 1.5:
        raise OrientationError("Масштаб акселерометра %.2f g вийшов неправдоподібним: схоже, положення задано не так, як треба." % s)
    d_top = _unit(_sub(a["top"], bias))
    d_front = _unit(_sub(a["front"], bias))
    d_back = _unit(_scale(_sub(a["back"], bias), -1.0))       # напрям +y, виміряний із заднього ребра
    d_right = _unit(_scale(_sub(a["right"], bias), -1.0))     # напрям +x
    opposite = _angle(d_front, d_back)                         # передній і задній мають вказувати в той самий бік +y
    ez = d_top
    ey = _unit(_sub(_add(d_front, d_back), _scale(ez, _dot(_add(d_front, d_back), ez))))
    ex = _cross(ey, ez)
    if _dot(ex, d_right) < 0.5:
        raise OrientationError("Осі виходять дзеркальними: схоже, замість правого ребра поставлено ліве (або ближнє й далеке переплутано). Повтори, дивлячись на положення.")
    ortho = max(abs(90.0 - _angle(p, q)) for p, q in ((d_right, ey), (d_right, ez), (_unit(_add(d_front, d_back)), ez)))
    m = [ex, ey, ez]
    resid = 0.0
    for pid in ("top", "front", "back", "right"):
        up = next(p["up_b"] for p in POSITIONS if p["id"] == pid)
        corrected = _scale(_sub(a[pid], bias), 1.0 / s)
        got = [_dot(m[0], corrected), _dot(m[1], corrected), _dot(m[2], corrected)]
        resid = max(resid, _norm(_sub(got, list(up))))
    home_offset = _angle(a["home"], a["top"]) if "home" in a else None
    gyro_bias = None
    if gyros:
        gyro_bias = [sum(g[i] for g in gyros) / len(gyros) for i in range(3)]
    worst = max(resid * 100.0 / 3.0, ortho, opposite / 2.0, home_offset or 0.0)    # усе в градусах: залишок 0,05 g ≈ 3°
    quality = "добра" if worst < 3.0 else ("прийнятна" if worst < 6.0 else "погана")
    return {
        "matrix": [[round(v, 5) for v in row] for row in m],
        "accel_bias": [round(v, 5) for v in bias], "accel_scale": round(s, 5),
        "gyro_bias": [round(v, 3) for v in gyro_bias] if gyro_bias else None,
        "orthogonality_deg": round(ortho, 2), "opposite_deg": round(opposite, 2),
        "home_offset_deg": round(home_offset, 2) if home_offset is not None else None,
        "residual_g": round(resid, 4), "quality": quality,
        "positions": {k: [round(x, 4) for x in v] for k, v in a.items()},
    }


def entry(result, now=time.time, long_side="across"):
    out = dict(result)
    out["created_unix"] = int(now())
    out["mode"] = "five"
    out["long_side"] = "away" if long_side == "away" else "across"     # як лежить довгий бік плати у домашньому положенні
    return out


def _rotation_to_z(u):
    """Матриця повороту, що переводить одиничний вектор u у (0, 0, 1) (формула Родрігеса)."""
    axis = _cross(u, [0.0, 0.0, 1.0])
    sin_a = _norm(axis)
    cos_a = max(-1.0, min(1.0, u[2]))
    if sin_a < 1e-9:
        return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    k = _scale(axis, 1.0 / sin_a)
    t = 1.0 - cos_a
    return [[t * k[0] * k[0] + cos_a, t * k[0] * k[1] - sin_a * k[2], t * k[0] * k[2] + sin_a * k[1]],
            [t * k[0] * k[1] + sin_a * k[2], t * k[1] * k[1] + cos_a, t * k[1] * k[2] - sin_a * k[0]],
            [t * k[0] * k[2] - sin_a * k[1], t * k[1] * k[2] + sin_a * k[0], t * k[2] * k[2] + cos_a]]


MAX_LEVEL_DEG = 20.0


def level(entry, v, now=time.time):
    """Базова площина: плата зараз лежить так, як ти вважаєш «рівно» (вектор v датчика, g). Повертає копію запису, у якій це положення
    дає нахил 0, і кут, на який довелось виправити. Осі в площині (x, y) не змінюються з точністю до цього повороту."""
    n = _norm(v)
    if not MIN_G <= n <= MAX_G:
        raise OrientationError("Довжина вектора прискорення %.2f g: плата рухається чи датчик не той." % n)
    u = _unit(apply(entry, v))
    tilt = math.degrees(math.acos(max(-1.0, min(1.0, u[2]))))
    if tilt > MAX_LEVEL_DEG:
        raise OrientationError("Плата нахилена на %.0f°: це не схоже на базову площину (допуск %.0f°). Поклади її в домашнє положення." % (tilt, MAX_LEVEL_DEG))
    r = _rotation_to_z(u)
    m = entry["matrix"]
    new_m = [[sum(r[i][k] * m[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
    out = dict(entry)
    out["matrix"] = [[round(x, 5) for x in row] for row in new_m]
    out["level_deg"] = round(tilt, 2)
    out["updated_unix"] = int(now())
    return out, tilt


def apply(result, v):
    """Вектор v датчика (g) -> у осях плати з урахуванням зміщення й масштабу."""
    m, b, s = result["matrix"], result["accel_bias"], result["accel_scale"]
    c = _scale(_sub(v, b), 1.0 / s)
    return [_dot(m[0], c), _dot(m[1], c), _dot(m[2], c)]
