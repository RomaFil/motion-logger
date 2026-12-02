"""Веб-сервер дашборда: статична сторінка, JSON зі станом і (лише з SSH) керування платою.

Лише стандартна бібліотека. Захист керування, бо сторінка живе на localhost, але її можуть спробувати
викликати чужі сайти у браузері: (1) заголовок Host має бути localhost/127.0.0.1/[::1] або заданою
адресою (проти DNS-rebinding); (2) POST лише з JSON і з секретним токеном, який сервер вшиває в
index.html при кожному запуску (чужий сайт не може його прочитати: CORS мовчить); (3) Origin, якщо
є, мусить збігатись із Host; (4) дії тільки з Control.ACTIONS, тіло ≤ 4 КБ.
"""

import hmac
import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .calibration import CalibrationError
from . import orientation as ori
from .control import ControlError

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
}
# Лише ці файли віддаємо зі static/ (ніяких шляхів із підкаталогами).
STATIC_FILES = ("index.html", "app.js", "board3d.js", "views.js", "live.js", "calib.js", "style.css", "favicon.svg")
TOKEN_PLACEHOLDER = "__DASH_TOKEN__"
MAX_BODY = 4096
LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]", "::1")
CSP = ("default-src 'self'; script-src 'self' https://unpkg.com; style-src 'self' 'unsafe-inline' https://unpkg.com; "
       "img-src 'self' data: https://unpkg.com https://tile.openstreetmap.org https://*.tile.openstreetmap.org; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def _host_only(value):
    """'127.0.0.1:8765' -> '127.0.0.1'; '[::1]:8765' -> '[::1]'."""
    value = (value or "").strip().lower()
    if value.startswith("["):
        return value.split("]", 1)[0] + "]"
    return value.split(":", 1)[0]


def make_handler(store, control=None, token=None, extra_hosts=(), live=None, wizard=None):
    allowed = set(LOCAL_HOSTS) | {_host_only(h) for h in extra_hosts}

    class Handler(BaseHTTPRequestHandler):
        server_version = "MotionDashboard/2"

        def log_message(self, fmt, *args):  # тихіше: кожну секунду приходить опитування /api/state
            pass

        def _send(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            # Плитки OpenStreetMap без Referer відповідають 403 «Access blocked» (їхня політика), тож referrer не вимикаємо:
            # стороннім сайтам піде лише origin http://127.0.0.1:порт (без шляху й параметрів).
            self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
            if ctype.startswith("text/html"):
                self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, code, obj):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _host_ok(self):
            if _host_only(self.headers.get("Host")) not in allowed:
                self._send(403, b"bad host\n", "text/plain; charset=utf-8")
                return False
            return True

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self._host_ok():
                return
            parts = urlsplit(self.path)
            path, query = parts.path, parse_qs(parts.query)

            def arg(name, default=None):
                return query.get(name, [default])[0]

            try:
                if path == "/api/state":
                    snap = store.snapshot(light=True)
                    snap["control"] = {"enabled": control is not None}
                    snap["live"] = {"enabled": live is not None}
                    snap["wizard"] = {"enabled": wizard is not None}
                    return self._json(200, snap)
                if path == "/api/series":
                    return self._json(200, store.series(int(arg("tail", "0")) or None))
                if path == "/api/sessions":
                    return self._json(200, {"sessions": store.sessions()})
                if path == "/api/session":
                    speed = arg("speed")
                    detail = store.session_detail(int(arg("boot", "-1")), int(arg("start", "-1")),
                                                  float(speed) if speed else None)
                    if detail is None:
                        return self._json(404, {"error": "Такого сеансу руху нема."})
                    return self._json(200, detail)
                if path == "/api/raw":
                    return self._json(200, {"rows": store.raw_rows(arg("src"), int(arg("limit", "100")))})
                if path == "/api/control/status":
                    return self._control("status", {})
                if path == "/api/calibration/wizard":
                    if wizard is None:
                        return self._json(409, {"error": "Майстер недоступний: потрібен живий потік.", "code": "disabled"})
                    if live is not None:
                        live.touch()
                    return self._json(200, wizard.status())
                if path.startswith("/api/live"):
                    return self._live(path, arg)
            except ValueError:
                return self._json(400, {"error": "Некоректний параметр запиту."})
            if path in ("/", "/index.html"):
                name = "index.html"
            elif path.startswith("/static/") and path[len("/static/"):] in STATIC_FILES:
                name = path[len("/static/"):]
            else:
                return self._send(404, b"not found\n", "text/plain; charset=utf-8")
            with open(os.path.join(STATIC_DIR, name), "rb") as f:
                body = f.read()
            if name == "index.html":
                body = body.replace(TOKEN_PLACEHOLDER.encode(), (token or "").encode())
            self._send(200, body, CONTENT_TYPES[os.path.splitext(name)[1]])

        def _live(self, path, arg):
            if live is None:
                return self._json(409, {"error": "Живий потік вимкнений: дашборд запущено без --ssh або з --no-live.", "code": "disabled"})
            live.touch()
            if path == "/api/live/info":
                return self._json(200, dict(live.info(), scales=live.scales))
            if path == "/api/live":
                return self._json(200, {"info": live.info(), "samples": live.since(int(arg("since", "0")))})
            if path == "/api/live/stream":
                return self._live_stream(int(arg("since", "0")))
            return self._send(404, b"not found\n", "text/plain; charset=utf-8")

        def _live_stream(self, seq):
            """Server-Sent Events: пачки нових відліків ≈ 25 разів на секунду, поки сторінка відкрита."""
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            last_info, last_beat = None, time.monotonic()
            try:
                while True:
                    live.touch()
                    samples = live.since(seq)
                    info = live.info()
                    chunk = ""
                    if samples:
                        seq = samples[-1]["n"]
                        chunk += "event: samples\ndata: " + json.dumps(samples, separators=(",", ":")) + "\n\n"
                    key = (info["status"], info["error"])
                    if key != last_info:
                        last_info = key
                        chunk += "event: info\ndata: " + json.dumps(dict(info, scales=live.scales)) + "\n\n"
                    if not chunk and time.monotonic() - last_beat > 10:
                        chunk = ": ping\n\n"
                    if chunk:
                        last_beat = time.monotonic()
                        self.wfile.write(chunk.encode("utf-8"))
                        self.wfile.flush()
                    time.sleep(0.04)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return

        def _control(self, action, args):
            if control is None:
                return self._json(409, {"error": "Керування вимкнене: дашборд запущено без --ssh (з файлу).",
                                        "code": "disabled"})
            try:
                if action == "status":
                    return self._json(200, {"ok": True, **control.status()})
                return self._json(200, {"ok": True, **control.run(action, args)})
            except ControlError as e:
                return self._json(e.status, {"ok": False, "error": e.message, "code": e.code})

        def do_POST(self):
            if not self._host_ok():
                return
            path = urlsplit(self.path).path
            prefix = "/api/control/"
            cal_prefix = "/api/calibration/"
            if not (path.startswith(prefix) or path.startswith(cal_prefix)):
                return self._send(405, b"method not allowed\n", "text/plain; charset=utf-8")
            origin = self.headers.get("Origin")
            if origin and _host_only(urlsplit(origin).netloc) != _host_only(self.headers.get("Host")):
                return self._json(403, {"error": "Чужий Origin."})
            sent = self.headers.get("X-Dash-Token") or ""
            if not token or not hmac.compare_digest(sent.encode(), token.encode()):
                return self._json(403, {"error": "Немає чинного токена: онови сторінку."})
            if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                return self._json(415, {"error": "Потрібен Content-Type: application/json."})
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not 0 <= length <= MAX_BODY:
                return self._json(413, {"error": "Тіло запиту завелике."})
            try:
                args = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._json(400, {"error": "Тіло не є JSON."})
            if not isinstance(args, dict):
                return self._json(400, {"error": "Очікується JSON-об'єкт."})
            if path.startswith(cal_prefix):
                return self._calibration(path[len(cal_prefix):], args)
            self._control(path[len(prefix):], args)

        def _calibration(self, action, args):
            try:
                if action == "run":
                    res = store.calibrate(args.get("window_s", 60), bool(args.get("level")))
                    return self._json(200, {"ok": True, "calibration": res})
                if action == "reset":
                    store.calibration_reset()
                    return self._json(200, {"ok": True})
                if action == "orientation/reset":
                    store.clear_orientation()
                    return self._json(200, {"ok": True})
                if action == "orientation/level":
                    if live is None or (wizard is not None and wizard.running()):
                        return self._json(409, {"ok": False, "error": "Потрібен живий потік без запущеного майстра."})
                    entry = store.get_orientation()
                    if entry is None:
                        return self._json(409, {"ok": False, "error": "Спершу пройди калібрування осей (майстер на 5 положень)."})
                    live.touch()
                    samples = live.window(1.0)
                    if len(samples) < 20:
                        return self._json(409, {"ok": False, "error": "Живий потік ще не дав достатньо відліків: зачекай секунду."})
                    stats = ori.window_stats(samples)
                    if not ori.is_still(stats):
                        return self._json(409, {"ok": False, "error": "Плата рухається: поклади її й не чіпай секунду."})
                    new, tilt = ori.level(entry, ori.vec(stats))
                    store.set_orientation(new)
                    return self._json(200, {"ok": True, "level_deg": round(tilt, 2)})
                if action == "wizard/start":
                    if wizard is None:
                        return self._json(409, {"ok": False, "error": "Майстер потребує живого потоку (дашборд запущено без --ssh або з --no-live)."})
                    if not wizard.start(long_side=args.get("long_side"), mode=args.get("mode", "axes"), turns=args.get("turns", 2)):
                        return self._json(409, {"ok": False, "error": "Майстер уже працює."})
                    return self._json(200, {"ok": True, "status": wizard.status()})
                if action == "wizard/finish":
                    ok = wizard is not None and wizard.finish()
                    return self._json(200, {"ok": bool(ok), "status": wizard.status() if wizard is not None else None})
                if action == "wizard/cancel":
                    if wizard is not None:
                        wizard.cancel()
                    return self._json(200, {"ok": True, "status": wizard.status() if wizard is not None else None})
            except (CalibrationError, ori.OrientationError) as e:
                return self._json(409, {"ok": False, "error": str(e)})
            except (TypeError, ValueError):
                return self._json(400, {"ok": False, "error": "Некоректні параметри."})
            return self._json(404, {"ok": False, "error": "Невідома дія."})

    return Handler


def make_server(store, host="127.0.0.1", port=8765, control=None, token=None, live=None, wizard=None):
    if not token:
        token = secrets.token_urlsafe(24)
    server = ThreadingHTTPServer((host, port), make_handler(store, control, token, extra_hosts=(host,), live=live, wizard=wizard))
    server.dash_token = token
    return server
