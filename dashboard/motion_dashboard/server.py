"""Веб-сервер дашборда: статична сторінка і JSON зі станом. Лише стандартна бібліотека."""

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
}
# Лише ці файли віддаємо зі static/ (ніяких шляхів із підкаталогами).
STATIC_FILES = ("index.html", "app.js", "style.css")


def make_handler(store):
    class Handler(BaseHTTPRequestHandler):
        server_version = "MotionDashboard/1"

        def log_message(self, fmt, *args):  # тихіше: кожну секунду приходить опитування /api/state
            pass

        def _send(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/api/state":
                body = json.dumps(store.snapshot(), ensure_ascii=False).encode("utf-8")
                return self._send(200, body, "application/json; charset=utf-8")
            if path in ("/", "/index.html"):
                name = "index.html"
            elif path.startswith("/static/") and path[len("/static/"):] in STATIC_FILES:
                name = path[len("/static/"):]
            else:
                return self._send(404, b"not found\n", "text/plain; charset=utf-8")
            with open(os.path.join(STATIC_DIR, name), "rb") as f:
                body = f.read()
            self._send(200, body, CONTENT_TYPES[os.path.splitext(name)[1]])

        def do_POST(self):
            self._send(405, b"method not allowed\n", "text/plain; charset=utf-8")

    return Handler


def make_server(store, host="127.0.0.1", port=8765):
    return ThreadingHTTPServer((host, port), make_handler(store))
