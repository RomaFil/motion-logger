"""Осі плати: 6-позиційне калібрування акселерометра MPU6050 (осі, зміщення, масштаб) і нуль гіроскопа.

Одна домовленість про осі плати (вона ж осі 3D-моделі): плата лежить на столі верхом угору, РОЗ'ЄМАМИ ДО ТЕБЕ.
  x вправо, y від тебе (вперед), z від плати вгору. «Перед» = ребро з роз'ємами (найближче до тебе), «зад» = далеке ребро.
Плату ставлять у шість нерухомих положень; кожне дає вектор «вгору» у системі датчика, спрямований рівно вздовж однієї осі плати:
  top     верхом угору (на столі)                    up_B = ( 0,  0,  1)
  front   на передньому ребрі (роз'єми внизу)         up_B = ( 0,  1,  0)
  bottom  верхом донизу (на столі)                    up_B = ( 0,  0, −1)
  back    на задньому ребрі                           up_B = ( 0, −1,  0)
  right   на правому ребрі                            up_B = (−1,  0,  0)
  left    на лівому ребрі                             up_B = ( 1,  0,  0)
Тоді з виміряних a_top … a_left (вектори в системі датчика, одиниці g):
  вісь z датчика-в-плату: z_s = (a_top − a_bottom)/2, y_s = (a_front − a_back)/2, x_s = (a_left − a_right)/2;
  зміщення (однакове для всіх осей, бо це вектор у системі датчика): b = півсума кожної пари, усереднена по трьох парах;
  масштаб: s = середня довжина z_s, y_s, x_s (датчик у MPU6050 дає ≈ 0,95 g замість 1);
  матриця M (рядки = осі плати в системі датчика, ортонормовані): v_B = M · (a − b)/s.
Гіроскоп: нуль = середнє по всіх нерухомих вікнах запису.
"""

import math
import time

STILL_SD_G = 0.012         # плата «заспокоїлась»: розкид кожної осі акселерометра за вікно
STILL_SD_DPS = 2.0         # і гіроскопа
CAPTURE_SD_G = 0.02        # під час запису розкид трохи більший за тремор руки, більше = рух
CAPTURE_SD_DPS = 3.0
COS_TOLERANCE = 0.35       # допуск між очікуваним і виміряним косинусом кута до попередніх положень (≈ ±20° біля 90°)
MIN_G, MAX_G = 0.7, 1.3

POSITIONS = [
    {"id": "top", "short": "верхом угору", "up_b": (0, 0, 1),
     "title": "Поклади плату на стіл верхом угору, роз'ємами до себе"},
    {"id": "front", "short": "на передньому ребрі", "up_b": (0, 1, 0),
     "title": "Постав плату на ПЕРЕДНЄ ребро (з роз'ємами, найближче до тебе): вона стоїть вертикально, притримай"},
    {"id": "bottom", "short": "верхом донизу", "up_b": (0, 0, -1),
     "title": "Переверни плату верхом донизу й поклади на стіл"},
    {"id": "back", "short": "на задньому ребрі", "up_b": (0, -1, 0),
     "title": "Постав плату на ЗАДНЄ ребро (далеке від тебе), притримай"},
    {"id": "right", "short": "на правому ребрі", "up_b": (-1, 0, 0),
     "title": "Постав плату на ПРАВЕ ребро (праворуч від тебе), притримай"},
    {"id": "left", "short": "на лівому ребрі", "up_b": (1, 0, 0),
     "title": "Постав плату на ЛІВЕ ребро (ліворуч від тебе), притримай"},
]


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


def _sd(values):
    m = sum(values) / len(values)
    return math.sqrt(sum((v - m) ** 2 for v in values) / len(values))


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
        if abs(got - expected) > COS_TOLERANCE:
            angle = math.degrees(math.acos(max(-1.0, min(1.0, got))))
            exp_angle = math.degrees(math.acos(max(-1.0, min(1.0, expected))))
            return False, ("кут до положення «%s» %.0f°, а має бути ≈ %.0f°: це не те положення" % (POSITIONS[j]["short"], angle, exp_angle))
    return True, ""


# --- розв'язання -----------------------------------------------------------------------------------------

def solve(vectors, gyros=None):
    """vectors: {id положення: [ax, ay, az]}, усі шість. gyros: список середніх [gx, gy, gz] по вікнах (необов'язково).

    Повертає запис для збереження: matrix, accel_bias, accel_scale, gyro_bias та показники якості."""
    ids = [p["id"] for p in POSITIONS]
    missing = [i for i in ids if i not in vectors]
    if missing:
        raise OrientationError("Не вистачає положень: %s." % ", ".join(missing))
    a = {k: list(map(float, v)) for k, v in vectors.items()}
    z_s = _scale(_sub(a["top"], a["bottom"]), 0.5)
    y_s = _scale(_sub(a["front"], a["back"]), 0.5)
    x_s = _scale(_sub(a["left"], a["right"]), 0.5)
    gains = [_norm(x_s), _norm(y_s), _norm(z_s)]
    if min(gains) < 0.5:
        raise OrientationError("Різниця протилежних положень замала (%.2f g): плата, схоже, не змінювала положення." % min(gains))
    b_est = [_scale(_add(a["left"], a["right"]), 0.5), _scale(_add(a["front"], a["back"]), 0.5), _scale(_add(a["top"], a["bottom"]), 0.5)]
    bias = _scale(_add(_add(b_est[0], b_est[1]), b_est[2]), 1.0 / 3.0)
    bias_spread = max(_norm(_sub(b, bias)) for b in b_est)
    s = sum(gains) / 3.0
    ex_m, ey_m, ez_m = _unit(x_s), _unit(y_s), _unit(z_s)
    ortho = max(abs(90.0 - math.degrees(math.acos(max(-1.0, min(1.0, _dot(p, q)))))) for p, q in ((ex_m, ey_m), (ex_m, ez_m), (ey_m, ez_m)))
    # Ортонормування за Грамом–Шмідтом від z (найточніша вісь: плата на столі), далі y, x = y × z
    ez = ez_m
    ey = _sub(ey_m, _scale(ez, _dot(ey_m, ez)))
    ey = _unit(ey)
    ex = _cross(ey, ez)
    if _dot(ex, ex_m) < 0.5:
        raise OrientationError("Осі виходять дзеркальними: схоже, переплутано ліве й праве ребро (або перед і зад). Повтори, дивлячись на положення.")
    m = [ex, ey, ez]
    resid = 0.0
    for p in POSITIONS:
        corrected = _scale(_sub(a[p["id"]], bias), 1.0 / s)
        got = [_dot(m[0], corrected), _dot(m[1], corrected), _dot(m[2], corrected)]
        resid = max(resid, _norm(_sub(got, list(p["up_b"]))))
    gyro_bias = None
    if gyros:
        gyro_bias = [sum(g[i] for g in gyros) / len(gyros) for i in range(3)]
    quality = "добра" if (resid < 0.05 and ortho < 3.0 and bias_spread < 0.03) else ("прийнятна" if (resid < 0.1 and ortho < 6.0 and bias_spread < 0.06) else "погана")
    return {
        "matrix": [[round(v, 5) for v in row] for row in m],
        "accel_bias": [round(v, 5) for v in bias], "accel_scale": round(s, 5),
        "gyro_bias": [round(v, 3) for v in gyro_bias] if gyro_bias else None,
        "axis_gains": [round(g, 4) for g in gains], "orthogonality_deg": round(ortho, 2),
        "residual_g": round(resid, 4), "bias_spread_g": round(bias_spread, 4), "quality": quality,
        "positions": {k: [round(x, 4) for x in v] for k, v in a.items()},
    }


def entry(result, now=time.time):
    out = dict(result)
    out["created_unix"] = int(now())
    out["mode"] = "six"
    return out


def apply(result, v):
    """Вектор v датчика (g) -> у осях плати з урахуванням зміщення й масштабу."""
    m, b, s = result["matrix"], result["accel_bias"], result["accel_scale"]
    c = _scale(_sub(v, b), 1.0 / s)
    return [_dot(m[0], c), _dot(m[1], c), _dot(m[2], c)]
