"""Керування платою з дашборда: Wi-Fi, світлодіоди, перезапуск запису, перезавантаження.

Усе йде по SSH і лише з фіксованого переліку дій (див. Control.ACTIONS): браузер не може передати
довільну команду. Пароль Wi-Fi передається тільки через stdin ssh (не в командному рядку, не в логах)
і лежить лише у /boot/wifi.txt на платі, як і раніше (його читає S41wifi). Нічого, крім цього файлу,
на карті не змінюється: образ, ядро, застосунок і init-скрипти не чіпаються.

Що відбувається на платі:
  * Wi-Fi: /boot/wifi.txt до 4 мереж (SSID, SSID2.., PSK, PSK2..). Перед записом копія в /data/wifi.txt.bak.
    «Застосувати» = /etc/init.d/S41wifi restart у фоні (з'єднання на кілька секунд пропаде).
  * Світлодіоди: їх тримає motion_logger, тому ручний режим зупиняє запис (лог мовчить), тримає лінії
    через gpioset і САМ повертає автоматичний режим не пізніше ніж через LED_MANUAL_MAX_S секунд.
  * «Перезапустити запис і датчики»: /etc/init.d/S99motion_logger restart (датчики знаходяться заново).
"""

import re
import subprocess
import threading

from .sources import ssh_command

WIFI_FILE = "/boot/wifi.txt"
WIFI_BACKUP = "/data/wifi.txt.bak"
MAX_NETWORKS = 4
LED_PINS = {1: 22, 2: 6, 3: 27}      # GPIO світлодіодів етапів (докладніше в /etc/default/motion_logger)
LED_MANUAL_MAX_S = 600
SSH_FAIL = 255


class ControlError(Exception):
    """Помилка дії; message показуємо користувачу, status — HTTP-код."""

    def __init__(self, message, status=400, code=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


# --- Wi-Fi: розбір і запис wifi.txt ------------------------------------------------------------

_KEY_RE = re.compile(r"^(SSID|PSK)([234]?)=(.*)$")


def parse_wifi_conf(text):
    """wifi.txt -> ([{slot, ssid, psk}], інші рядки). Слот 1 це SSID/PSK без цифри."""
    nets = {}
    other = []
    for raw in text.replace("\r", "").split("\n"):
        m = _KEY_RE.match(raw)
        if not m:
            other.append(raw)
            continue
        slot = int(m.group(2) or 1)
        nets.setdefault(slot, {"slot": slot, "ssid": "", "psk": ""})
        nets[slot]["ssid" if m.group(1) == "SSID" else "psk"] = m.group(3)
    while other and other[-1] == "":
        other.pop()
    return [nets[k] for k in sorted(nets) if nets[k]["ssid"]], other


def render_wifi_conf(networks, other):
    """Мережі (щільно перенумеровані 1..N) і чужі рядки (COUNTRY, DEBUG, коментарі) -> текст wifi.txt."""
    lines = list(other)
    for i, n in enumerate(networks[:MAX_NETWORKS], start=1):
        suffix = "" if i == 1 else str(i)
        lines.append("SSID%s=%s" % (suffix, n["ssid"]))
        lines.append("PSK%s=%s" % (suffix, n["psk"]))
    return "\n".join(lines) + "\n"


def validate_ssid(ssid):
    if not isinstance(ssid, str) or not ssid.strip() or ssid != ssid.strip():
        raise ControlError("Назва мережі порожня або з пробілами на краях.")
    if len(ssid.encode("utf-8")) > 32:
        raise ControlError("Назва мережі довша за 32 байти.")
    if any(ord(c) < 32 or ord(c) == 127 or c in '"\\' for c in ssid):
        raise ControlError("У назві мережі не можна лапки, зворотний слеш і службові символи.")
    return ssid


def validate_psk(psk):
    if psk is None:
        psk = ""
    if not isinstance(psk, str):
        raise ControlError("Пароль має бути текстом.")
    if psk == "":
        return psk   # відкрита мережа
    if not 8 <= len(psk) <= 63:
        raise ControlError("Пароль WPA2 має бути від 8 до 63 символів (порожній = відкрита мережа).")
    if any(not 32 <= ord(c) < 127 or c in '"\\' for c in psk):
        raise ControlError("У паролі лише звичайні символи ASCII, без лапок і зворотного слеша.")
    return psk


def parse_scan(text):
    """Вивід wpa_cli scan_results -> [{ssid, signal_dbm, freq_mhz, secured}] найсильніші першими, без дублів."""
    best = {}
    for line in text.replace("\r", "").split("\n")[1:]:
        parts = line.split("\t")
        if len(parts) < 5:
            continue
        _bssid, freq, signal, flags, ssid = parts[0], parts[1], parts[2], parts[3], "\t".join(parts[4:])
        ssid = _unescape_ssid(ssid)
        if not ssid or ssid.startswith("\x00"):
            continue   # прихована мережа
        try:
            sig, fr = int(signal), int(freq)
        except ValueError:
            continue
        item = {"ssid": ssid, "signal_dbm": sig, "freq_mhz": fr,
                "secured": any(k in flags for k in ("WPA", "WEP", "RSN"))}
        if ssid not in best or sig > best[ssid]["signal_dbm"]:
            best[ssid] = item
    return sorted(best.values(), key=lambda n: -n["signal_dbm"])


def _unescape_ssid(s):
    """wpa_cli пише не-ASCII байти як \\xNN: збираємо назад і читаємо як UTF-8."""
    if "\\x" not in s:
        return s
    out = bytearray()
    i = 0
    while i < len(s):
        if s[i] == "\\" and s[i + 1:i + 2] == "x" and re.fullmatch(r"[0-9a-fA-F]{2}", s[i + 2:i + 4]):
            out.append(int(s[i + 2:i + 4], 16))
            i += 4
        else:
            out.extend(s[i].encode("utf-8"))
            i += 1
    return out.decode("utf-8", errors="replace")


def parse_kv(text):
    """Рядки key=value -> словник (перший = виграє)."""
    out = {}
    for line in text.replace("\r", "").split("\n"):
        if "=" in line:
            k, v = line.split("=", 1)
            out.setdefault(k.strip(), v.strip())
    return out


# --- Скрипти для Pi (фіксовані, без підстановки даних користувача, крім чисел) ----------------------

STATUS_CMD = r"""
echo "uptime_s=$(cut -d' ' -f1 /proc/uptime)"
echo "temp_c=$(awk '{printf "%.1f", $1/1000}' /sys/class/thermal/thermal_zone0/temp 2>/dev/null)"
L=$(iw dev wlan0 link 2>/dev/null)
echo "ssid=$(echo "$L" | sed -n 's/^[[:space:]]*SSID: //p')"
echo "signal_dbm=$(echo "$L" | sed -n 's/^[[:space:]]*signal: \(-\{0,1\}[0-9]*\).*/\1/p')"
echo "ip_wlan=$(ip -4 addr show wlan0 2>/dev/null | sed -n 's/^ *inet \([0-9.]*\).*/\1/p' | head -n 1)"
echo "ip_eth=$(ip -4 addr show eth0 2>/dev/null | sed -n 's/^ *inet \([0-9.]*\).*/\1/p' | head -n 1)"
if /etc/init.d/S99motion_logger status >/dev/null 2>&1; then echo "logger=running"; else echo "logger=stopped"; fi
if [ -n "$(pidof gpioset)" ]; then echo "leds=manual"; else echo "leds=auto"; fi
echo "data_used_pct=$(df -k /data 2>/dev/null | awk 'NR==2{print $5}')"
echo "log_bytes=$(ls -l /data/motion.jsonl 2>/dev/null | awk '{print $5}')"
echo "kernel=$(uname -r)"
echo "pi_unix=$(date +%s)"
if ip link show wg0 >/dev/null 2>&1; then
  echo "wg=up"
  echo "wg_ip=$(ip -4 addr show wg0 2>/dev/null | sed -n 's/^ *inet \([0-9.\/]*\).*/\1/p' | head -n 1)"
  echo "wg_handshake=$(wg show wg0 latest-handshakes 2>/dev/null | awk '{print $2; exit}')"
  echo "wg_transfer=$(wg show wg0 transfer 2>/dev/null | awk '{print $2 " " $3; exit}')"
elif [ -x /etc/init.d/S42wireguard ]; then echo "wg=down"; else echo "wg=absent"; fi
echo "wg_pubkey=$(sed -n 's/^PUBLIC_KEY=//p' /boot/wireguard-public.txt 2>/dev/null | head -n 1)"
echo "opts=$(sed -n 's/^MOTION_LOGGER_OPTS="\(.*\)"/\1/p' /etc/default/motion_logger 2>/dev/null | head -n 1)"
echo "log_total_bytes=$(ls -l /data/motion.jsonl* 2>/dev/null | awk '{s+=$5} END{print s+0}')"
"""

SCAN_CMD = "wpa_cli -i wlan0 scan >/dev/null 2>&1; sleep 4; wpa_cli -i wlan0 scan_results"

WIFI_WRITE_CMD = ("cat > {f}.new && sync && cp {f} {b} && mv {f}.new {f} && sync && echo written"
                  .format(f=WIFI_FILE, b=WIFI_BACKUP))

# Фоновий запуск: ssh повертається одразу, команда доживає без нього (потік закрито).
DETACH = "setsid sh -c '{}' >/dev/null 2>&1 </dev/null &"

WIFI_APPLY_CMD = DETACH.format("sleep 2; /etc/init.d/S41wifi restart") + " echo started"
LOGGER_RESTART_CMD = DETACH.format(
    "kill $(pidof gpioset) 2>/dev/null; sleep 1; /etc/init.d/S99motion_logger restart") + " echo started"
WG_RESTART_CMD = DETACH.format("/etc/init.d/S42wireguard restart") + " echo started"
REBOOT_CMD = DETACH.format("sleep 1; reboot") + " echo started"

LOG_MAX_MB_LIMIT = 50      # застосунок приймає й більше, але розділ /data має лише 1 ГБ
LOG_KEEP_LIMIT = 20
LOG_BYTES_PER_DAY_MB = (24, 34)   # виміряно 14.11.2026: ≈ 280 Б/с без фіксації GPS, ≈ 390 Б/с з фіксацією


def log_limit_cmd(max_mb, keep):
    """Правимо лише два числа в рядку MOTION_LOGGER_OPTS; підставляються тільки перевірені цілі."""
    return (
        "F=/etc/default/motion_logger; "
        "grep -q -e '--log-max-mb [0-9]' $F && grep -q -e '--log-keep [0-9]' $F || {{ echo missing; exit 1; }}; "
        "[ -f $F.bak-dashboard ] || cp $F $F.bak-dashboard; "
        "sed -i -e 's/--log-max-mb [0-9][0-9]*/--log-max-mb {m}/' -e 's/--log-keep [0-9][0-9]*/--log-keep {k}/' $F && sync && echo changed"
    ).format(m=int(max_mb), k=int(keep))


def window_days(max_mb, keep):
    """Скільки діб лога лишається: (від, до) за найшвидшого й найповільнішого росту; найменше після ротації keep×max, найбільше (keep+1)×max."""
    lo = keep * max_mb / LOG_BYTES_PER_DAY_MB[1]
    hi = (keep + 1) * max_mb / LOG_BYTES_PER_DAY_MB[0]
    return round(lo, 1), round(hi, 1)


LED_AUTO_CMD = ("kill $(pidof gpioset) 2>/dev/null; [ -f /run/dash_led.dm ] && kill $(cat /run/dash_led.dm) 2>/dev/null;"
                " rm -f /run/dash_led.dm; sleep 1; /etc/init.d/S99motion_logger start; echo auto")


def led_manual_cmd(levels):
    """levels: {1: bool, 2: bool, 3: bool}. Підставляються лише цифри 0/1 і числа з LED_PINS."""
    args = " ".join("%d=%d" % (LED_PINS[n], 1 if levels[n] else 0) for n in (1, 2, 3))
    return (
        "kill $(pidof gpioset) 2>/dev/null; [ -f /run/dash_led.dm ] && kill $(cat /run/dash_led.dm) 2>/dev/null;"
        " /etc/init.d/S99motion_logger stop >/dev/null 2>&1;"
        " gpioset -m signal -b gpiochip0 {args} || {{ /etc/init.d/S99motion_logger start; echo failed; exit 1; }};"
        " setsid sh -c 'echo $$ > /run/dash_led.dm; sleep {sec}; kill $(pidof gpioset) 2>/dev/null;"
        " rm -f /run/dash_led.dm; /etc/init.d/S99motion_logger start' >/dev/null 2>&1 </dev/null &"
        " echo manual"
    ).format(args=args, sec=LED_MANUAL_MAX_S)


# --- Виконання --------------------------------------------------------------------------------------

def make_ssh_runner(target, extra_args=(), timeout=30):
    """runner(cmd, stdin_bytes=None) -> (код, stdout, stderr) через реальний ssh."""

    def run(cmd, stdin=None):
        argv = ssh_command(target, cmd, extra_args)
        try:
            p = subprocess.run(argv, input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL,
                               capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ControlError("Плата не відповіла вчасно.", 504)
        except OSError as e:
            raise ControlError("Не вдалося запустити ssh: %s" % e, 500)
        return (p.returncode, p.stdout.decode("utf-8", errors="replace"),
                p.stderr.decode("utf-8", errors="replace"))

    return run


class Control:
    """Дії над платою. runner(cmd, stdin) повертає (код, stdout, stderr); у тестах його підміняють."""

    ACTIONS = ("wifi_list", "wifi_scan", "wifi_add", "wifi_remove", "wifi_apply",
               "logger_restart", "led_set", "led_auto", "reboot", "log_limit", "wg_restart")

    def __init__(self, runner):
        self._runner = runner
        self._lock = threading.Lock()   # одна ssh-команда за раз: плата дрімає, dropbear не любить шквал

    def _run(self, cmd, stdin=None):
        with self._lock:
            code, out, err = self._runner(cmd, stdin)
        if code == SSH_FAIL:
            raise ControlError("Немає зв'язку з платою по SSH: %s" % err.strip().splitlines()[-1:][0]
                               if err.strip() else "Немає зв'язку з платою по SSH.", 502)
        return code, out, err

    def _ok(self, cmd, stdin=None, fail="Команда на платі завершилась помилкою."):
        code, out, err = self._run(cmd, stdin)
        if code != 0:
            raise ControlError("%s %s" % (fail, err.strip()[:200]), 500)
        return out

    # --- стан ---
    def status(self):
        kv = parse_kv(self._ok(STATUS_CMD, fail="Не вдалося прочитати стан плати."))

        def num(key, cast):
            try:
                return cast(kv[key])
            except (KeyError, ValueError):
                return None

        opts = kv.get("opts", "")
        mm, kk = re.search(r"--log-max-mb\s+(\d+)", opts), re.search(r"--log-keep\s+(\d+)", opts)
        log_max, log_keep = (int(mm.group(1)) if mm else None), (int(kk.group(1)) if kk else None)
        pi_unix, hs = num("pi_unix", int), num("wg_handshake", int)
        tr = kv.get("wg_transfer", "").split()
        return {
            "wg_state": kv.get("wg") or None, "wg_ip": kv.get("wg_ip") or None, "wg_pubkey": kv.get("wg_pubkey") or None,
            "wg_handshake_age_s": (pi_unix - hs) if (pi_unix and hs and hs > 0 and pi_unix >= hs) else None,
            "wg_rx": int(tr[0]) if len(tr) == 2 and tr[0].isdigit() else None,
            "wg_tx": int(tr[1]) if len(tr) == 2 and tr[1].isdigit() else None,
            "log_max_mb": log_max, "log_keep": log_keep, "log_total_bytes": num("log_total_bytes", int),
            "log_window_days": window_days(log_max, log_keep) if log_max and log_keep else None,
            "uptime_s": num("uptime_s", float), "temp_c": num("temp_c", float), "ssid": kv.get("ssid") or None,
            "signal_dbm": num("signal_dbm", int), "ip_wlan": kv.get("ip_wlan") or None,
            "ip_eth": kv.get("ip_eth") or None, "logger": kv.get("logger"), "leds": kv.get("leds"),
            "data_used_pct": kv.get("data_used_pct") or None, "log_bytes": num("log_bytes", int),
            "kernel": kv.get("kernel"),
        }

    # --- Wi-Fi ---
    def _read_wifi(self):
        code, out, _ = self._run("cat %s" % WIFI_FILE)
        if code != 0:
            raise ControlError("Не вдалося прочитати %s на платі." % WIFI_FILE, 500)
        return parse_wifi_conf(out)

    def _write_wifi(self, networks, other):
        out = self._ok(WIFI_WRITE_CMD, stdin=render_wifi_conf(networks, other).encode("utf-8"),
                       fail="Не вдалося записати wifi.txt.")
        if "written" not in out:
            raise ControlError("Запис wifi.txt не підтверджено.", 500)

    def _current_ssid(self):
        try:
            return self.status().get("ssid")
        except ControlError:
            return None

    def wifi_list(self):
        networks, _ = self._read_wifi()
        current = self._current_ssid()
        return {"networks": [{"slot": i, "ssid": n["ssid"], "secured": bool(n["psk"]),
                              "current": n["ssid"] == current} for i, n in enumerate(networks, start=1)],
                "current": current, "max": MAX_NETWORKS}

    def wifi_scan(self):
        out = self._ok(SCAN_CMD, fail="Не вдалося просканувати ефір.")
        return {"found": parse_scan(out)}

    def wifi_add(self, ssid, psk, force_current=False):
        ssid, psk = validate_ssid(ssid), validate_psk(psk)
        networks, other = self._read_wifi()
        current = self._current_ssid()
        existing = next((n for n in networks if n["ssid"] == ssid), None)
        if existing is not None:
            if ssid == current and not force_current:
                raise ControlError("Це мережа, до якої плата підключена зараз. Зміна пароля з помилкою "
                                   "відрізає плату від мережі. Підтвердь зміну.", 409, "current")
            existing["psk"] = psk
            updated = True
        else:
            if len(networks) >= MAX_NETWORKS:
                raise ControlError("Усі %d місця для мереж зайняті: видали одну." % MAX_NETWORKS, 409, "full")
            networks.append({"slot": len(networks) + 1, "ssid": ssid, "psk": psk})
            updated = False
        self._write_wifi(networks, other)
        return {"saved": True, "updated": updated, "count": len(networks)}

    def wifi_remove(self, ssid, force_current=False):
        networks, other = self._read_wifi()
        rest = [n for n in networks if n["ssid"] != ssid]
        if len(rest) == len(networks):
            raise ControlError("Такої мережі в списку нема.", 404)
        if not rest:
            raise ControlError("Це остання мережа: без неї плата не підключиться до Wi-Fi взагалі.", 409, "last")
        if ssid == self._current_ssid() and not force_current:
            raise ControlError("Це мережа, до якої плата підключена зараз. Підтвердь видалення.", 409, "current")
        self._write_wifi(rest, other)
        return {"saved": True, "count": len(rest)}

    def wifi_apply(self):
        self._ok(WIFI_APPLY_CMD, fail="Не вдалося перезапустити Wi-Fi.")
        return {"started": True, "note": "Wi-Fi на платі перезапускається, зв'язок зникне на 10–30 с."}

    # --- запис і датчики ---
    def logger_restart(self):
        self._ok(LOGGER_RESTART_CMD, fail="Не вдалося перезапустити запис.")
        return {"started": True, "note": "Запис і датчики перезапускаються (≈ 5–10 с). У логу з'явиться новий запуск."}

    # --- тунель WireGuard ---
    def wg_restart(self):
        state = self.status().get("wg_state")
        if state == "absent":
            raise ControlError("У цьому образі нема WireGuard (немає /etc/init.d/S42wireguard).", 409, "absent")
        self._ok(WG_RESTART_CMD, fail="Не вдалося перезапустити тунель.")
        return {"started": True, "note": "Тунель перезапускається; handshake з'явиться за кілька секунд, якщо є інтернет."}

    # --- обмеження розміру лога ---
    def log_limit(self, max_mb, keep):
        if isinstance(max_mb, bool) or isinstance(keep, bool) or not isinstance(max_mb, int) or not isinstance(keep, int):
            raise ControlError("Розмір файла й кількість файлів мають бути цілими числами.")
        if not 1 <= max_mb <= LOG_MAX_MB_LIMIT or not 1 <= keep <= LOG_KEEP_LIMIT:
            raise ControlError("Розмір файла: 1–%d МБ, кількість старих файлів: 1–%d." % (LOG_MAX_MB_LIMIT, LOG_KEEP_LIMIT))
        out = self._ok(log_limit_cmd(max_mb, keep), fail="Не вдалося змінити налаштування лога.")
        if "changed" not in out:
            raise ControlError("У /etc/default/motion_logger нема параметрів --log-max-mb і --log-keep, змінювати нічого.", 409)
        self._ok(LOGGER_RESTART_CMD, fail="Налаштування записано, але запис не перезапустився.")
        lo, hi = window_days(max_mb, keep)
        return {"max_mb": max_mb, "keep": keep, "window_days": [lo, hi], "total_mb_max": max_mb * (keep + 1),
                "note": "Записано. Запис перезапускається (≈ 5–10 с). Лог тримає від %s до %s діб, не більше %d МБ." % (lo, hi, max_mb * (keep + 1))}

    # --- світлодіоди ---
    def led_set(self, levels):
        if not isinstance(levels, dict):
            raise ControlError("Очікується {1: true/false, 2: ..., 3: ...}.")
        norm = {}
        for n in (1, 2, 3):
            v = levels.get(n, levels.get(str(n)))
            if not isinstance(v, bool):
                raise ControlError("Світлодіод %d: потрібне true або false." % n)
            norm[n] = v
        out = self._ok(led_manual_cmd(norm), fail="Не вдалося взяти світлодіоди під керування.")
        if "manual" not in out:
            raise ControlError("Світлодіоди не перейшли в ручний режим.", 500)
        return {"mode": "manual", "levels": {str(k): v for k, v in norm.items()},
                "note": "Запис зупинено. Автоматичний режим повернеться сам не пізніше ніж за %d хв."
                        % (LED_MANUAL_MAX_S // 60)}

    def led_auto(self):
        out = self._ok(LED_AUTO_CMD, fail="Не вдалося повернути автоматичний режим.")
        if "auto" not in out:
            raise ControlError("Автоматичний режим не підтверджено.", 500)
        return {"mode": "auto"}

    def reboot(self):
        self._ok(REBOOT_CMD, fail="Не вдалося перезавантажити плату.")
        return {"started": True, "note": "Плата перезавантажується, повернеться за ≈ 40–60 с."}

    def run(self, action, args):
        """Єдина точка входу з сервера: action із ACTIONS, args — словник із JSON тіла."""
        if action not in self.ACTIONS:
            raise ControlError("Невідома дія.", 404)
        if action == "wifi_add":
            return self.wifi_add(args.get("ssid"), args.get("psk"), bool(args.get("force_current")))
        if action == "wifi_remove":
            return self.wifi_remove(args.get("ssid"), bool(args.get("force_current")))
        if action == "led_set":
            return self.led_set(args.get("levels"))
        if action == "wg_restart":
            return self.wg_restart()
        if action == "log_limit":
            return self.log_limit(args.get("max_mb"), args.get("keep"))
        return getattr(self, action)()
