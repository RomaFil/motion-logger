"""Майстер осей: з'ясовує, як осі датчика MPU6050 лежать відносно моделі плати на екрані.

Проблема: модель малює плату в осях «x вправо, y вперед, z вгору», а датчик має свої осі, повернуті відносно цього як завгодно
(у Романа нахил вправо давав нахил моделі вперед: поворот на 90°). Два нерухомі положення, які користувач показує сам, цього досить:
  1. «стійка»: плата в положенні, яке користувач вважає початковим (лежить на столі або тримає її лицем до себе); у спокої акселерометр
     показує напрям «вгору» a0 у системі датчика;
  2. «вправо»: плату нахилено вправо (праве ребро вниз) приблизно на 30°; напрям «вгору» став aR.
Нахил вправо повертає плату навколо її осі «вперед», а вектор «вгору» в системі плати зсувається в бік «вліво»: Δ = aR − a0 ≈ −(вісь «вправо»).
Звідси в системі датчика: z' = a0 (вгору), x' = −Δ⊥ (вправо), y' = z' × x' (вперед). Рядки (x', y', z') — матриця з осей датчика в осі «плоскої» моделі.
Режим «held» (плату тримають лицем до себе, у площині екрана): модель у цій стійці стоїть, а не лежить: x_B = x', y_B = z', z_B = −y'.
Акселерометр і гіроскоп MPU6050 мають одні осі, тож ця матриця діє й на нього, й на обертання.
"""

import math
import time

MIN_TILT = 0.15          # |Δ⊥| (на одиничних векторах) не менше: ≈ 8,6°; нижче шум не дає надійного напряму
MAX_SD_G = 0.03          # у вікні запису акселерометр має бути стабільним (тремор руки дає 0,01–0.02)
MAX_GYRO_DPS = 6.0       # і плата не обертається (середнє |ω − середнє| за вікно, сирі дані з нулем ≈ 4 °/с, тому лише розкид)
MODES = ("flat", "held")


class OrientationError(Exception):
    pass


def _sub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _norm(a):
    return math.sqrt(_dot(a, a))


def _unit(a):
    n = _norm(a)
    return [a[0] / n, a[1] / n, a[2] / n]


def summarize(samples, min_count=20):
    """Середні ax, ay, az (g) і gx, gy, gz по відліках живого потоку; відмовляє, якщо плата не стояла."""
    if len(samples) < min_count:
        raise OrientationError("Замало відліків живого потоку (%d): перевір, що потік працює." % len(samples))
    n = len(samples)
    mean = {k: sum(s[k] for s in samples) / n for k in ("ax", "ay", "az", "gx", "gy", "gz")}
    for k in ("ax", "ay", "az"):
        sd = math.sqrt(sum((s[k] - mean[k]) ** 2 for s in samples) / n)
        if sd > MAX_SD_G:
            raise OrientationError("Плата не стояла нерухомо (розкид %.3f g > %.2f). Притримай її й повтори." % (sd, MAX_SD_G))
    for k in ("gx", "gy", "gz"):
        sd = math.sqrt(sum((s[k] - mean[k]) ** 2 for s in samples) / n)
        if sd > MAX_GYRO_DPS:
            raise OrientationError("Плата обертається (розкид гіроскопа %.1f °/с). Притримай її й повтори." % sd)
    mean["n"] = n
    return mean


def compute_matrix(a0, aR, mode="flat"):
    """a0, aR: [ax, ay, az] у g (нерухомі вектори «вгору» в системі датчика). Повертає матрицю 3×3 (список рядків)."""
    if mode not in MODES:
        raise OrientationError("Невідомий режим: %r." % (mode,))
    for name, v in (("стійки", a0), ("нахилу", aR)):
        n = _norm(v)
        if not 0.7 <= n <= 1.3:
            raise OrientationError("Довжина вектора прискорення в положенні %s %.2f g: плата рухалась чи акселерометр не той." % (name, n))
    u0, uR = _unit(a0), _unit(aR)
    d = _sub(uR, u0)
    along = _dot(d, u0)
    dperp = [d[i] - along * u0[i] for i in range(3)]
    if _norm(dperp) < MIN_TILT:
        raise OrientationError("Нахил замалий (%.0f°): нахили плату вправо сильніше, приблизно на 30°." % (math.degrees(math.asin(min(1.0, _norm(dperp))))))
    zp = u0
    xp = _unit([-dperp[0], -dperp[1], -dperp[2]])
    yp = _cross(zp, xp)
    if mode == "flat":
        m = [xp, yp, zp]
    else:
        m = [xp, zp, [-yp[0], -yp[1], -yp[2]]]
    return [[round(v, 5) for v in row] for row in m]


def apply(m, v):
    return [_dot(m[0], v), _dot(m[1], v), _dot(m[2], v)]


def entry(matrix, mode, a0, aR, now=time.time):
    return {"matrix": matrix, "mode": mode, "a0": [round(x, 4) for x in a0], "aR": [round(x, 4) for x in aR],
            "created_unix": int(now())}


def capture(live, seconds=3.0, timeout=12.0, sleep=time.sleep, clock=time.monotonic):
    """Збирає seconds секунд НОВИХ відліків живого потоку й повертає їх середнє (див. summarize). Чекає, поки потік запрацює."""
    deadline = clock() + timeout
    live.touch()
    while live.info()["status"] != "streaming":
        if clock() > deadline:
            raise OrientationError("Живий потік не працює (%s). Відкрий розділ «Зараз» і перевір бейдж потоку." % (live.info().get("error") or live.info()["status"]))
        sleep(0.1)
        live.touch()
    n0 = live.info()["last_n"]
    t_end = clock() + seconds
    while clock() < t_end:
        live.touch()
        sleep(0.05)
    return summarize(live.since(n0), min_count=max(10, int(seconds * 15)))
