"""Джерела рядків для сховища: файл (з «дочитуванням» наживо) і SSH-потік з Pi.

Pi не змінюємо: використовуються лише те, що в образі вже є (dropbear і файл /data/motion.jsonl).
Мережі на платі дашборд не потребує: файл можна скопіювати вручну й відкрити без SSH.
"""

import os
import shlex
import subprocess
import threading
import time

DEFAULT_REMOTE_LOG = "/data/motion.jsonl"


class FileSource(threading.Thread):
    """Читає JSON Lines файл від початку й дочитує те, що дописується.

    Недописаний останній рядок (без \\n) не обробляється, доки не дійде кінець рядка: так
    застосунок, який пише лог, не дає сторінці напівзаписаного JSON. Якщо файл став меншим
    (ротація, новий файл), читання починається з нуля.
    """

    def __init__(self, path, store, follow=True, poll_s=0.5):
        super().__init__(daemon=True, name="file-source")
        self.path = path
        self.store = store
        self.follow = follow
        self.poll_s = poll_s
        self.stop_event = threading.Event()
        self.done = threading.Event()

    def stop(self):
        self.stop_event.set()

    def run(self):
        self.store.set_source("file", "reading", self.path)
        offset = 0
        pending = b""
        inode = None
        try:
            while not self.stop_event.is_set():
                try:
                    st = os.stat(self.path)
                except OSError:
                    self.store.set_source("file", "waiting", "файл ще не існує: " + self.path)
                    if not self.follow:
                        return
                    self.stop_event.wait(self.poll_s)
                    continue
                if (inode is not None and st.st_ino != inode) or st.st_size < offset:
                    offset, pending = 0, b""  # файл замінили або обрізали
                inode = st.st_ino
                if st.st_size > offset:
                    with open(self.path, "rb") as f:
                        f.seek(offset)
                        chunk = f.read(st.st_size - offset)
                    offset += len(chunk)
                    pending += chunk
                    *lines, pending = pending.split(b"\n")
                    for raw in lines:
                        self.store.ingest_line(raw)
                    continue  # одразу дивимось, чи не дописали ще
                if not self.follow:
                    break
                self.stop_event.wait(self.poll_s)
            if not self.follow and pending.strip():
                # кінець файлу без \n: приймаємо, якщо це цілий JSON; обірваний рядок рахується як пошкоджений
                self.store.ingest_line(pending)
        finally:
            self.store.set_source("file", "finished" if not self.follow else "stopped", self.path)
            self.done.set()


def ssh_command(target, remote_cmd=None, extra_args=()):
    """Команда ssh, що віддає лог з Pi потоком. Пароль чи ключ запитує сам ssh у вашому терміналі."""
    if remote_cmd is None:
        remote_cmd = "tail -n 1000 -F " + shlex.quote(DEFAULT_REMOTE_LOG)
    return ["ssh", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3",
            "-o", "ConnectTimeout=10", *extra_args, target, remote_cmd]


class CommandSource(threading.Thread):
    """Запускає команду (зазвичай ssh ... tail -F), читає її stdout рядками, перепідключається при обриві.

    Рядок без \\n наприкінці (обрив посеред рядка) відкидається: після перепідключення tail
    пришле його повністю, а дублі сховище відкидає.
    """

    def __init__(self, command, store, kind="ssh", detail="", retry_s=3.0, max_runs=None):
        super().__init__(daemon=True, name="command-source")
        self.command = command
        self.store = store
        self.kind = kind
        self.detail = detail
        self.retry_s = retry_s
        self.max_runs = max_runs
        self.stop_event = threading.Event()
        self.proc = None
        self.runs = 0

    def stop(self):
        self.stop_event.set()
        proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()

    def run(self):
        while not self.stop_event.is_set():
            self.runs += 1
            self.store.set_source(self.kind, "connecting", self.detail)
            try:
                self.proc = subprocess.Popen(self.command, stdout=subprocess.PIPE, stdin=None)
            except OSError as exc:
                self.store.set_source(self.kind, "error", "не запустилась команда: %s" % exc)
                if self.max_runs is not None and self.runs >= self.max_runs:
                    return
                self.stop_event.wait(self.retry_s)
                continue
            first = True
            for raw in self.proc.stdout:
                if first:
                    self.store.set_source(self.kind, "connected", self.detail)
                    first = False
                if not raw.endswith(b"\n"):
                    self.store.count_partial_dropped()
                    continue
                self.store.ingest_line(raw, dedupe=True)
            self.proc.stdout.close()
            code = self.proc.wait()
            if self.stop_event.is_set():
                break
            self.store.set_source(self.kind, "reconnecting", "команда завершилась з кодом %s" % code)
            if self.max_runs is not None and self.runs >= self.max_runs:
                break
            self.stop_event.wait(self.retry_s)
        self.store.set_source(self.kind, "stopped", self.detail)
