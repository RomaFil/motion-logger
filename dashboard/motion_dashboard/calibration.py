"""Калібрування нуля гіроскопа і масштабу акселерометра за даними, що вже йдуть із плати.

Навіщо: нерухомий MPU6050 показує обертання (на нашій платі ≈ −3,6 °/с по X) і довжину вектора ADXL345 не 1,000 g,
а 1,04–1,07 g. Це постійні похибки датчиків, не рух. Калібрування бере хвилину спокою, усереднює й запам'ятовує поправки.

Де діють поправки: лише в дашборді (показ, аналіз руху, повтор). Лог на платі лишається «сирим», а фільтр руху на платі
(MPU6050, avg_dev_g) не змінюється: йому постійна складова не заважає, бо він рахує відхилення від повільного середнього.

Модель поправки акселерометра: корисне = (сире − зміщення) · масштаб.
  * «плата лежить рівно»: зміщення X і Y беруться з вимірювання (на рівній платі там має бути 0), Z зміщується так, щоб
    довжина вектора була 1 g, масштаб 1. Одне положення не розрізняє зміщення і масштаб по Z, тому це припущення.
  * «не знаю, як лежить»: лише масштаб = 1 / довжина вектора (напрям не чіпаємо).
Гіроскоп: зміщення = середнє по хвилині спокою; шум (σ) показується, щоб було видно якість; температура
запам'ятовується, бо зміщення MPU6050 «пливе» з температурою (перекалібруй, якщо різниця > 5 °C).
"""

import json
import math
import os
import time

DEFAULT_WINDOW_S = 60
MIN_WINDOW_S = 20
MAX_GYRO_SD_DPS = 0.3       # більше — плата не стоїть (або тремтить)
MAX_ACCEL_SD_G = 0.05
MAX_DEV_G = 0.01            # avg_dev_g від фільтра руху плати: у спокої ≈ 0,002
MAX_LEVEL_TILT_G = 0.15     # «лежить рівно»: |x|, |y| ≤ 0,15 g (≈ 8,6°)
TEMP_WARN_C = 5.0


class CalibrationError(Exception):
    pass


def default_path():
    return os.path.join(os.path.expanduser("~"), ".motion_dashboard_calibration.json")


def _mean(v):
    return sum(v) / len(v)


def _sd(v):
    m = _mean(v)
    return math.sqrt(sum((x - m) ** 2 for x in v) / len(v))


class Calibration:
    def __init__(self, path=None):
        self.path = path
        self.data = None
        self.orientation = None   # матриця осей з майстра (orientation.py); живе окремо від нуля гіроскопа
        if path:
            self._load()

    # --- збереження ---
    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
            ori = d.pop("orientation", None)
            if isinstance(ori, dict) and isinstance(ori.get("matrix"), list) and len(ori["matrix"]) == 3:
                self.orientation = ori
            if all(k in d for k in ("gyro_bias", "accel_offset", "accel_scale")) and len(d["gyro_bias"]) == 3:
                self.data = d
        except (OSError, ValueError):
            self.data = None

    def _save(self):
        if not self.path:
            return
        if self.data is None and self.orientation is None:
            try:
                os.remove(self.path)
            except OSError:
                pass
            return
        out = dict(self.data or {})
        if self.orientation is not None:
            out["orientation"] = self.orientation
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    def reset(self):
        """Скидає нуль гіроскопа й масштаб акселерометра; осі моделі (майстер) лишаються."""
        self.data = None
        self._save()

    def set_orientation(self, entry):
        self.orientation = entry
        self._save()

    def clear_orientation(self):
        self.orientation = None
        self._save()

    # --- застосування ---
    @property
    def gyro_bias(self):
        return tuple(self.data["gyro_bias"]) if self.data else None

    def correct_accel(self, x, y, z):
        if not self.data:
            return x, y, z
        o, s = self.data["accel_offset"], self.data["accel_scale"]
        return (x - o[0]) * s, (y - o[1]) * s, (z - o[2]) * s

    def summary(self, current_temp=None):
        if not self.data:
            return None
        d = dict(self.data)
        d["temp_warning"] = (current_temp is not None and d.get("temp_c") is not None
                             and abs(current_temp - d["temp_c"]) > TEMP_WARN_C)
        return d

    # --- розрахунок ---
    def compute(self, gyro, accel2, accel, boot, window_s=DEFAULT_WINDOW_S, level=False, now=time.time):
        """gyro/accel2/accel: списки словників із ключем boot (як у Store). Бере останні window_s секунд запуску boot."""
        window_s = max(MIN_WINDOW_S, min(int(window_s), 600))
        g_all = [g for g in gyro if g["boot"] == boot and None not in (g.get("x_dps"), g.get("y_dps"), g.get("z_dps"))]
        if not g_all:
            raise CalibrationError("Даних гіроскопа ще нема.")
        t_end = g_all[-1]["t_ms"]
        t0 = t_end - window_s * 1000
        g = [r for r in g_all if r["t_ms"] >= t0]
        a = [r for r in accel2 if r["boot"] == boot and r["t_ms"] >= t0 and None not in (r.get("x_g"), r.get("y_g"), r.get("z_g"))]
        ac = [r for r in accel if r["boot"] == boot and r["t_ms"] >= t0]
        need = int(window_s * 0.8)
        if len(g) < need or len(a) < need:
            raise CalibrationError("Замало даних: потрібно %d с без обривів, є %d с." % (window_s, min(len(g), len(a))))
        if any(r.get("moving") for r in ac):
            raise CalibrationError("За цей час фільтр руху на платі бачив рух. Не чіпай плату й повтори.")
        dev = max((r["avg_dev_g"] for r in ac if r.get("avg_dev_g") is not None), default=0.0)
        if dev > MAX_DEV_G:
            raise CalibrationError("Плата тремтить (відхилення %.3f g > %.3f g). Постав її на тверду поверхню." % (dev, MAX_DEV_G))
        gs = [_sd([r[k] for r in g]) for k in ("x_dps", "y_dps", "z_dps")]
        if max(gs) > MAX_GYRO_SD_DPS:
            raise CalibrationError("Гіроскоп шумить (σ %.2f °/с > %.1f): плата рухається. Повтори в спокої." % (max(gs), MAX_GYRO_SD_DPS))
        a_sd = [_sd([r[k] for r in a]) for k in ("x_g", "y_g", "z_g")]
        if max(a_sd) > MAX_ACCEL_SD_G:
            raise CalibrationError("Акселерометр нестабільний (σ %.3f g > %.2f). Повтори в спокої." % (max(a_sd), MAX_ACCEL_SD_G))

        bias = [_mean([r[k] for r in g]) for k in ("x_dps", "y_dps", "z_dps")]
        m = [_mean([r[k] for r in a]) for k in ("x_g", "y_g", "z_g")]
        mag = math.sqrt(sum(v * v for v in m))
        if level:
            if abs(m[0]) > MAX_LEVEL_TILT_G or abs(m[1]) > MAX_LEVEL_TILT_G:
                raise CalibrationError("Плата не лежить рівно (X %.2f g, Y %.2f g). Постав її на рівну поверхню або зніми прапорець «лежить рівно»." % (m[0], m[1]))
            offset, scale = [m[0], m[1], m[2] - 1.0], 1.0
        else:
            offset, scale = [0.0, 0.0, 0.0], 1.0 / mag
        temps = [r["temp_c"] for r in g if r.get("temp_c") is not None]
        self.data = {
            "gyro_bias": [round(v, 3) for v in bias], "accel_offset": [round(v, 4) for v in offset],
            "accel_scale": round(scale, 5), "level": bool(level), "window_s": window_s, "samples": len(g),
            "temp_c": round(_mean(temps), 1) if temps else None,
            "gyro_noise_dps": [round(v, 3) for v in gs], "accel_noise_g": [round(v, 4) for v in a_sd],
            "raw_accel_g": [round(v, 4) for v in m], "raw_accel_magnitude_g": round(mag, 4),
            "created_unix": int(now()),
        }
        self._save()
        return self.data
