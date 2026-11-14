"""Запуск: python -m motion_dashboard --file motion.jsonl | --ssh root@<IP плати>"""

import argparse
import sys

from .calibration import Calibration, default_path
from .control import Control, make_ssh_runner
from .ledengine import LedEngine
from .ledengine import pi_command as led_command
from .live import LiveSource, pi_command
from .wizard import Wizard
from .server import make_server
from .sources import CommandSource, DEFAULT_REMOTE_LOG, FileSource, ssh_command
from .store import Store


def parse_region(text):
    parts = [float(x) for x in text.split(",")]
    if len(parts) != 4 or parts[0] >= parts[1] or parts[2] >= parts[3]:
        raise argparse.ArgumentTypeError("формат: lat_min,lat_max,lon_min,lon_max")
    return tuple(parts)


def build_parser():
    ap = argparse.ArgumentParser(
        prog="motion_dashboard",
        description="Дашборд подій Motion Logger на ноутбуці: лог з файлу або наживо з Pi по SSH.")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--file", help="JSON Lines лог (наприклад, скопійований з Pi через scp)")
    src.add_argument("--ssh", metavar="КОРИСТУВАЧ@АДРЕСА",
                     help="читати лог наживо з Pi: ssh ... tail -F (пароль чи ключ запитує сам ssh)")
    ap.add_argument("--no-follow", action="store_true", help="з --file: прочитати один раз і не дочитувати")
    ap.add_argument("--remote-log", default=DEFAULT_REMOTE_LOG, help="шлях до лога на Pi (за замовчуванням %(default)s)")
    ap.add_argument("--remote-cmd", help="повна команда на Pi замість tail -n 1000 -F <remote-log>")
    ap.add_argument("--ssh-arg", action="append", default=[], metavar="АРГ",
                    help="додатковий аргумент для ssh, можна повторювати (наприклад -i, ключ)")
    ap.add_argument("--no-control", action="store_true",
                    help="з --ssh: вимкнути вкладку «Керування» (Wi-Fi, світлодіоди, перезапуск); лише перегляд")
    ap.add_argument("--calibration", metavar="ФАЙЛ", default=default_path(),
                    help="де зберігати калібрування гіроскопа й акселерометра (за замовчуванням %(default)s)")
    ap.add_argument("--no-live", action="store_true",
                    help="з --ssh: вимкнути живий потік акселерометра й гіроскопа (≈ 30 Гц, окремий SSH-канал, лише поки відкрита сторінка)")
    ap.add_argument("--host", default="127.0.0.1", help="адреса, на якій слухає дашборд (%(default)s)")
    ap.add_argument("--port", type=int, default=8765, help="порт дашборда (%(default)s)")
    ap.add_argument("--region", type=parse_region, metavar="LAT_MIN,LAT_MAX,LON_MIN,LON_MAX",
                    help="де позиція вважається достовірною (за замовчуванням Україна)")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)

    store = Store(region=args.region, calibration=Calibration(args.calibration))
    if args.file:
        source = FileSource(args.file, store, follow=not args.no_follow)
    else:
        remote_cmd = args.remote_cmd or ("tail -n 1000 -F " + args.remote_log)
        source = CommandSource(ssh_command(args.ssh, remote_cmd, args.ssh_arg), store,
                               kind="ssh", detail=args.ssh + ":" + args.remote_log)
    source.start()

    control = None
    if args.ssh and not args.no_control:
        control = Control(make_ssh_runner(args.ssh, args.ssh_arg))
    live = None
    if args.ssh and not args.no_live:
        live = LiveSource(ssh_command(args.ssh, pi_command(), args.ssh_arg))
    led = wizard = None
    if live is not None:
        # Світлодіоди під час калібрування осей: лише з керуванням (воно ж SSH); без нього майстер працює без індикації на платі.
        led = LedEngine(ssh_command(args.ssh, led_command(), args.ssh_arg)) if control is not None else None
        wizard = Wizard(live, led, store)
    server = make_server(store, args.host, args.port, control=control, live=live, wizard=wizard)
    print("Дашборд: http://%s:%d/  (Ctrl+C щоб зупинити)" % (args.host, args.port), flush=True)
    print("Керування платою: %s" % ("увімкнено (через SSH)" if control else "вимкнено"), flush=True)
    print("Живий потік датчиків: %s" % ("увімкнено (≈ 30 Гц, лише поки відкрита сторінка)" if live else "вимкнено"), flush=True)
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("Увага: сторінка без пароля, слухає не лише цей комп'ютер.", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if wizard is not None:
            wizard.cancel()
        if live:
            live.stop()
        source.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
