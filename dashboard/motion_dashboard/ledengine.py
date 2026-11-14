"""Індикація калібрування на світлодіодах плати: рушій патернів на Pi, яким керує дашборд по одному SSH-каналу.

Світлодіоди 1, 2, 3 (GPIO22, 6, 27) тримає програма запису motion_logger, тож на час калібрування рушій її зупиняє (лог мовчить, поки
йде майстер) і сам повертає запис, коли завершується: нормально, при обриві ssh чи аварії (trap) або через сторожовий таймер WATCHDOG_S,
якщо рушій убито без trap. Патерни крокують по 0,25 с (`gpioset -m time` тримає лінії й відпускає); команди приходять рядками зі stdin
(wait, capture, ok, error, done, off, quit).

Патерни (див. і легенду на сторінці):
  wait     усі три блимають разом: «перекладай плату в наступне положення»
  capture  по черзі 1, 2, 3 по 1 с: «тримай нерухомо, йде запис 3 с»
  ok       усі три горять: «положення прийнято»
  error    швидко по черзі LED1 і LED3: «збій: рух під час запису чи не те положення»
  done     бігучий вогник туди й назад, потім усі горять: «калібрування завершено»
  off      усі погашені
"""

import subprocess
import threading

WATCHDOG_S = 900
PATTERNS = ("wait", "capture", "ok", "error", "done", "off")

# Скрипт для BusyBox ash. Читач stdin пише останню команду у файл, головний цикл раз на крок його перечитує.
PI_SCRIPT = r"""
CMD=/tmp/ledcmd; PIDF=/tmp/ledengine.pid
[ -f $PIDF ] && kill $(cat $PIDF) 2>/dev/null   # лише один рушій: старий інакше воював би з новим за лінії
sleep 0.3
kill $(pidof gpioset) 2>/dev/null
[ -f /run/dash_led.dm ] && kill $(cat /run/dash_led.dm) 2>/dev/null; rm -f /run/dash_led.dm
/etc/init.d/S99motion_logger stop >/dev/null 2>&1
echo off > $CMD; echo $$ > $PIDF
setsid sh -c "sleep %(watchdog)d; kill \$(cat $PIDF) 2>/dev/null; sleep 2; /etc/init.d/S99motion_logger start" >/dev/null 2>&1 </dev/null &
WD=$!
cleanup() { kill $WD 2>/dev/null; kill $RD 2>/dev/null; kill $(pidof gpioset) 2>/dev/null; rm -f $CMD $PIDF; /etc/init.d/S99motion_logger start >/dev/null 2>&1; exit 0; }
trap cleanup EXIT HUP INT TERM
exec 3<&0   # фонові завдання в sh отримують stdin=/dev/null, тож читача підключаємо до збереженого дескриптора
( while read c <&3; do echo "$c" | tr -d "\r" > $CMD; done; echo quit > $CMD ) &   # \r: Windows-ноутбук присилає рядки з CRLF
RD=$!
L() { gpioset -m time -u $1 gpiochip0 22=$2 6=$3 27=$4; }
cur=off; ph=0
echo READY
while :; do
  new=$(cat $CMD 2>/dev/null)
  [ "$new" = quit ] && exit 0
  if [ "$new" != "$cur" ]; then cur=$new; ph=0; fi
  case $cur in
    wait) if [ $((ph %% 2)) -eq 0 ]; then L 250000 1 1 1; else L 250000 0 0 0; fi ;;
    capture) k=$((ph / 4)); [ $k -gt 2 ] && k=2
             case $k in 0) L 250000 1 0 0 ;; 1) L 250000 0 1 0 ;; *) L 250000 0 0 1 ;; esac ;;
    ok) L 250000 1 1 1 ;;
    error) if [ $((ph %% 2)) -eq 0 ]; then L 100000 1 0 0; else L 100000 0 0 1; fi ;;
    done) k=$((ph %% 12))
          if [ $ph -ge 12 ]; then L 250000 1 1 1
          else case $k in 0|5) L 120000 1 0 0 ;; 1|4) L 120000 0 1 0 ;; 2|3) L 120000 0 0 1 ;; *) L 120000 0 0 0 ;; esac; fi ;;
    *) L 250000 0 0 0 ;;
  esac
  ph=$((ph + 1))
done
"""


def pi_command():
    """Віддалена команда для ssh: скрипт передається через `sh -c '…'`."""
    script = PI_SCRIPT % {"watchdog": WATCHDOG_S}
    return "sh -c '" + script.replace("'", "'\\''") + "'"


class LedEngine:
    """Керує процесом рушія: start() запускає ssh, set(pattern) надсилає патерн, stop() завершує (плата повертає запис)."""

    def __init__(self, argv, popen=subprocess.Popen):
        self.argv = argv
        self._popen = popen
        self._proc = None
        self._lock = threading.Lock()
        self.pattern = "off"
        self.ready = False

    @property
    def running(self):
        p = self._proc
        return p is not None and p.poll() is None

    def start(self, timeout=15.0):
        with self._lock:
            if self.running:
                return True
            self._proc = self._popen(self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
            self.pattern, self.ready = "off", False
            proc = self._proc

        ready_evt = threading.Event()

        def pump():
            for line in proc.stdout:
                if (line.decode("utf-8", "replace") if isinstance(line, bytes) else line).strip() == "READY":
                    self.ready = True
                    ready_evt.set()      # решту виводу читаємо далі, щоб канал не заблокувався
            ready_evt.set()              # потік закрито без READY: старт не вдався

        threading.Thread(target=pump, daemon=True).start()
        ready_evt.wait(timeout)
        return self.ready

    def set(self, pattern):
        if pattern not in PATTERNS:
            raise ValueError("невідомий патерн %r" % (pattern,))
        with self._lock:
            if not self.running:
                return False
            try:
                # Байтами й лише LF: у текстовому режимі на Windows "\n" стає "\r\n", і плата не впізнавала патерн
                self._proc.stdin.write((pattern + "\n").encode("ascii"))
                self._proc.stdin.flush()
            except (OSError, ValueError):
                return False
            self.pattern = pattern
            return True

    def stop(self):
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.stdin.close()      # EOF -> рушій виходить і повертає запис
        except OSError:
            pass
        try:
            proc.wait(timeout=8)
        except Exception:           # не вийшов: рвемо ssh, trap на платі відпрацює від SIGHUP
            try:
                proc.terminate()
            except OSError:
                pass
        self.pattern, self.ready = "off", False
