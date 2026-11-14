"""Незалежна перевірка «плата стоїть?» за двома датчиками: другий висновок поруч із фільтром руху на платі.

Фільтр на платі дивиться лише на акселерометр MPU6050 (відхилення від повільного середнього, пороги 0,03 / 0,015 g).
Тут ту саму секунду оцінюємо за трьома ознаками (ідея з літератури про zero-velocity detection: спокій це коли
і прискорення, і кутова швидкість малі протягом вікна, а не в одну мить):
  1. середнє відхилення avg_dev_g за вікно < DEV_MAX_G;
  2. кутова швидкість з поправкою на зміщення нуля: середня < GYRO_MEAN_MAX_DPS і жодний відлік не > GYRO_PEAK_MAX_DPS
     (ловить повільне обертання, яке акселерометр не бачить);
  3. довжина вектора ADXL345 майже стала: σ < ACCEL_SD_MAX_G (ловить поштовхи між відліками фільтра).
Це лише діагностика й перевірка калібрування, на запис у лозі й події вона не впливає.
"""

import itertools
import math

WINDOW = 5                 # відліків (≈ секунд) у вікні
DEV_MAX_G = 0.012
GYRO_MEAN_MAX_DPS = 1.5
GYRO_PEAK_MAX_DPS = 4.0
ACCEL_SD_MAX_G = 0.05


def assess(accel, accel2, gyro, bias, boot, window=WINDOW):
    """accel/accel2/gyro: deque-и словників зі Store (нові в кінці). Повертає словник або None, якщо даних замало."""
    def last(rows):
        out = [r for r in itertools.islice(reversed(rows), window) if r["boot"] == boot]
        out.reverse()
        return out

    ac, a2, gy = last(accel), last(accel2), last(gyro)
    if len(ac) < 3 or len(a2) < 3 or len(gy) < 3:
        return None
    devs = [r["avg_dev_g"] for r in ac if r.get("avg_dev_g") is not None]
    dev = sum(devs) / len(devs) if devs else 0.0
    rates = [math.sqrt((r["x_dps"] - bias[0]) ** 2 + (r["y_dps"] - bias[1]) ** 2 + (r["z_dps"] - bias[2]) ** 2)
             for r in gy if None not in (r.get("x_dps"), r.get("y_dps"), r.get("z_dps"))]
    mags = [math.sqrt(r["x_g"] ** 2 + r["y_g"] ** 2 + r["z_g"] ** 2) for r in a2 if None not in (r.get("x_g"), r.get("y_g"), r.get("z_g"))]
    if not rates or not mags:
        return None
    mean_rate = sum(rates) / len(rates)
    m = sum(mags) / len(mags)
    sd = math.sqrt(sum((v - m) ** 2 for v in mags) / len(mags))
    reasons = []
    if dev >= DEV_MAX_G:
        reasons.append("відхилення прискорення %.3f g" % dev)
    if mean_rate >= GYRO_MEAN_MAX_DPS or max(rates) >= GYRO_PEAK_MAX_DPS:
        reasons.append("обертання %.1f °/с" % max(mean_rate, max(rates)))
    if sd >= ACCEL_SD_MAX_G:
        reasons.append("вектор прискорення коливається (σ %.2f g)" % sd)
    return {"still": not reasons, "window": len(gy), "dev_g": round(dev, 4), "gyro_mean_dps": round(mean_rate, 2),
            "gyro_peak_dps": round(max(rates), 2), "accel_sd_g": round(sd, 4), "reasons": reasons}
