"""Живий потік акселерометра й гіроскопа MPU6050 ≈ 30 Гц окремим SSH-каналом (не пишеться в лог, образ не змінюється).

Навіщо: в лозі акселерометр і гіроскоп лише раз на секунду, цього замало, щоб модель плати рухалась за рукою й крутилась навколо
вертикалі. Тут на платі короткий скрипт у BusyBox sh читає шість файлів sysfs (builtin `read`, ≈ 5 мс на цикл) і друкує рядок на кожні
≈ 25–35 мс. Акселерометр і гіроскоп з одного чипа (MPU6050), тому мають одну систему осей. Потік вмикається, лише поки відкрита сторінка
(є передплатники SSE): останній закрито, через IDLE_STOP_S секунд ssh зупиняється, навантаження на I2C зникає.
"""

import math
import subprocess
import threading
import time
import collections

G = 9.80665
DEFAULT_PERIOD_US = 25000   # usleep між циклами; разом із читанням виходить ≈ 30 Гц
IDLE_STOP_S = 12.0
BUFFER = 900                # ≈ 30 с

# Скрипт на платі (BusyBox ash). Шукає чип за іменем, друкує заголовок із масштабами, далі рядки "<uptime> ax ay az gx gy gz" (сирі відліки).
PI_SCRIPT = (
    'for d in /sys/bus/iio/devices/iio:device*; do read n < $d/name; [ "$n" = mpu6050 ] && D=$d; done; '
    '[ -n "$D" ] || { echo "ERR no mpu6050"; exit 1; }; '
    'read sa < $D/in_accel_scale; read sg < $D/in_anglvel_scale; echo "H $sa $sg"; '
    'while :; do read ax < $D/in_accel_x_raw; read ay < $D/in_accel_y_raw; read az < $D/in_accel_z_raw; '
    'read gx < $D/in_anglvel_x_raw; read gy < $D/in_anglvel_y_raw; read gz < $D/in_anglvel_z_raw; '
    'read up rest < /proc/uptime; echo "$up $ax $ay $az $gx $gy $gz"; usleep %d; done'
)


def parse_header(line):
    """'H 0.000598 0.001064724' -> (scale_accel м/с²/відлік, scale_gyro рад/с/відлік) або None."""
    parts = line.split()
    if len(parts) != 3 or parts[0] != "H":
        return None
    try:
        sa, sg = float(parts[1]), float(parts[2])
    except ValueError:
        return None
    return (sa, sg) if sa > 0 and sg > 0 else None


def parse_sample(line, scales):
    """Рядок потоку -> {t, ax, ay, az (g), gx, gy, gz (°/с)} або None для сміття."""
    parts = line.split()
    if len(parts) != 7 or scales is None:
        return None
    try:
        t = float(parts[0])
        raw = [int(x) for x in parts[1:]]
    except ValueError:
        return None
    sa, sg = scales
    k_a, k_g = sa / G, sg * 180.0 / math.pi
    return {"t": t, "ax": raw[0] * k_a, "ay": raw[1] * k_a, "az": raw[2] * k_a,
            "gx": raw[3] * k_g, "gy": raw[4] * k_g, "gz": raw[5] * k_g}


class LiveSource:
    """Керує SSH-процесом потоку: запускає на вимогу, зупиняє, коли нікому слухати."""

    def __init__(self, argv, popen=subprocess.Popen, clock=time.monotonic):
        self.argv = argv
        self._popen = popen
        self._clock = clock
        self._lock = threading.Lock()
        self._buf = collections.deque(maxlen=BUFFER)
        self._seq = 0
        self._last_touch = 0.0
        self._proc = None
        self._thread = None
        self.status = "idle"      # idle, starting, streaming, error
        self.error = ""
        self.scales = None
        self.rate_hz = 0.0
        self._rate_marks = collections.deque(maxlen=60)
        self._stop = threading.Event()

    # --- життєвий цикл ---
    def touch(self):
        """Хтось дивиться потік (сторінка відкрита). Запускає ssh, якщо він не працює."""
        with self._lock:
            self._last_touch = self._clock()
            running = self._thread is not None and self._thread.is_alive()
            if running:
                return
            self._stop.clear()
            self.status, self.error = "starting", ""
            self._thread = threading.Thread(target=self._run, daemon=True, name="live-source")
            self._thread.start()

    def stop(self):
        self._stop.set()
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass

    def _run(self):
        try:
            proc = self._popen(self.argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True, bufsize=1)
        except OSError as e:
            with self._lock:
                self.status, self.error = "error", "не запустилась команда: %s" % e
            return
        self._proc = proc
        scales = None
        try:
            for line in proc.stdout:
                if self._stop.is_set():
                    break
                line = line.strip()
                if line.startswith("ERR"):
                    with self._lock:
                        self.status, self.error = "error", line
                    break
                hdr = parse_header(line)
                if hdr:
                    scales = hdr
                    with self._lock:
                        self.scales = scales
                    continue
                s = parse_sample(line, scales)
                if s is None:
                    continue
                with self._lock:
                    self._seq += 1
                    s["n"] = self._seq
                    self._buf.append(s)
                    self.status = "streaming"
                    self._rate_marks.append(self._clock())
                    if len(self._rate_marks) >= 10:
                        span = self._rate_marks[-1] - self._rate_marks[0]
                        self.rate_hz = round((len(self._rate_marks) - 1) / span, 1) if span > 0 else 0.0
                    idle = self._clock() - self._last_touch > IDLE_STOP_S
                if idle:
                    break
        finally:
            try:
                proc.terminate()
            except OSError:
                pass
            with self._lock:
                if self.status != "error":
                    self.status = "idle"
                self.rate_hz = 0.0
                self._rate_marks.clear()
            self._proc = None

    # --- читання ---
    def since(self, seq):
        """Відліки з номером > seq (нові в кінці)."""
        with self._lock:
            return [dict(s) for s in self._buf if s["n"] > seq]

    def window(self, seconds):
        """Відліки останніх seconds секунд за часом плати."""
        with self._lock:
            if not self._buf:
                return []
            t1 = self._buf[-1]["t"]
            return [dict(s) for s in self._buf if s["t"] >= t1 - seconds]

    def info(self):
        with self._lock:
            return {"status": self.status, "error": self.error, "rate_hz": self.rate_hz, "last_n": self._seq}


def pi_command(period_us=DEFAULT_PERIOD_US):
    """Віддалена команда: sh -c '<скрипт>' (ssh передає її як рядок)."""
    script = PI_SCRIPT % int(period_us)
    return "sh -c '" + script.replace("'", "'\\''") + "'"
