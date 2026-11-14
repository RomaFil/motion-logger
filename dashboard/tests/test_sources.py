import os
import shutil
import sys
import tempfile
import time
import unittest

from motion_dashboard.sources import CommandSource, FileSource, ssh_command
from motion_dashboard.store import Store

OPEN = '{"t_ms":100,"src":"log","event":"open","boot_id":"aaaa","unix_ms":1794665579089}'
ACCEL = '{"t_ms":1000,"src":"accel","second":0,"moving":false,"avg_dev_g":0.0058}'
MOVE = '{"t_ms":59620,"src":"accel","event":"MOVE_START"}'


def wait_for(predicate, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class FileSourceTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "motion.jsonl")
        self.store = Store()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, text, mode="w"):
        with open(self.path, mode, encoding="utf-8", newline="") as f:
            f.write(text)

    def test_import_file_with_truncated_last_line(self):
        self.write("\n".join([OPEN, ACCEL, MOVE]) + "\n" + MOVE[:25])
        src = FileSource(self.path, self.store, follow=False)
        src.start()
        self.assertTrue(src.done.wait(5))
        c = self.store.snapshot()["counters"]
        self.assertEqual(c["lines"], 3)
        self.assertEqual(c["bad_lines"], 1)  # обірваний останній рядок не ламає імпорт
        self.assertEqual(c["events_total"], 1)

    def test_import_file_with_empty_lines_and_crlf(self):
        self.write(OPEN + "\r\n\r\n" + ACCEL + "\r\n\r\n")
        src = FileSource(self.path, self.store, follow=False)
        src.start()
        self.assertTrue(src.done.wait(5))
        c = self.store.snapshot()["counters"]
        self.assertEqual((c["lines"], c["bad_lines"]), (2, 0))

    def test_missing_file_import_finishes(self):
        src = FileSource(os.path.join(self.dir, "nope.jsonl"), self.store, follow=False)
        src.start()
        self.assertTrue(src.done.wait(5))
        self.assertEqual(self.store.snapshot()["counters"]["lines"], 0)

    def test_follow_waits_for_complete_line(self):
        self.write(OPEN + "\n")
        src = FileSource(self.path, self.store, follow=True, poll_s=0.02)
        src.start()
        try:
            self.assertTrue(wait_for(lambda: self.store.snapshot()["counters"]["lines"] == 1))
            self.write(MOVE[:20], mode="a")  # половина рядка
            time.sleep(0.2)
            c = self.store.snapshot()["counters"]
            self.assertEqual((c["lines"], c["bad_lines"]), (1, 0))  # напівзаписаний рядок ще не прийнято
            self.write(MOVE[20:] + "\n", mode="a")
            self.assertTrue(wait_for(lambda: self.store.snapshot()["counters"]["events_total"] == 1))
            self.assertEqual(self.store.snapshot()["counters"]["bad_lines"], 0)
        finally:
            src.stop()

    def test_follow_restarts_after_rotation(self):
        self.write(OPEN + "\n" + ACCEL + "\n")
        src = FileSource(self.path, self.store, follow=True, poll_s=0.02)
        src.start()
        try:
            self.assertTrue(wait_for(lambda: self.store.snapshot()["counters"]["lines"] == 2))
            os.replace(self.path, self.path + ".1")  # ротація: старий файл став .1
            self.write('{"t_ms":50,"src":"log","event":"open","boot_id":"bbbb","unix_ms":1794665999000}\n')
            self.assertTrue(wait_for(lambda: self.store.snapshot()["counters"]["boots"] == 2))
        finally:
            src.stop()


class FileTruncationTests(unittest.TestCase):
    def test_follow_restarts_after_truncate_in_place(self):
        # той самий файл (той самий inode), але став коротшим: читати треба з початку
        d = tempfile.mkdtemp()
        try:
            path = os.path.join(d, "motion.jsonl")
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(OPEN + "\n" + ACCEL + "\n")
            store = Store()
            src = FileSource(path, store, follow=True, poll_s=0.02)
            src.start()
            try:
                self.assertTrue(wait_for(lambda: store.snapshot()["counters"]["lines"] == 2))
                with open(path, "w", encoding="utf-8", newline="") as f:
                    f.write('{"t_ms":50,"src":"log","event":"open","boot_id":"bbbb","unix_ms":1794665999000}\n')
                self.assertTrue(wait_for(lambda: store.snapshot()["counters"]["boots"] == 2))
            finally:
                src.stop()
        finally:
            shutil.rmtree(d, ignore_errors=True)


class CommandSourceTests(unittest.TestCase):
    def script(self, body):
        return [sys.executable, "-c", body]

    def test_reads_lines_drops_partial_and_dedupes_after_reconnect(self):
        body = ("import sys\n"
                "w = sys.stdout.write\n"
                "w(%r + '\\n'); w(%r + '\\n'); w(%r[:18])\n" % (OPEN, ACCEL, MOVE))
        store = Store()
        src = CommandSource(self.script(body), store, kind="test", retry_s=0.05, max_runs=2)
        src.start()
        src.join(10)
        c = store.snapshot()["counters"]
        self.assertEqual(c["lines"], 2)  # open і accel, повтор після перепідключення відкинуто
        self.assertEqual(c["duplicates"], 2)
        self.assertEqual(c["partial_dropped"], 2)  # обірваний хвіст не став «пошкодженим рядком»
        self.assertEqual(c["bad_lines"], 0)
        self.assertEqual(src.runs, 2)

    def test_missing_command_reports_error_and_stops(self):
        store = Store()
        src = CommandSource(["/definitely/not/a/command"], store, kind="test", retry_s=0.05, max_runs=1)
        src.start()
        src.join(10)
        self.assertFalse(src.is_alive())
        self.assertEqual(store.snapshot()["source"]["status"], "error")

    def test_stop_terminates_running_command(self):
        store = Store()
        src = CommandSource(self.script("import time; print('x', flush=True); time.sleep(60)"), store,
                            kind="test", retry_s=0.05)
        src.start()
        self.assertTrue(wait_for(lambda: store.snapshot()["source"]["status"] == "connected"))
        src.stop()
        src.join(10)
        self.assertFalse(src.is_alive())


class SshCommandTests(unittest.TestCase):
    def test_default_command_follows_remote_log(self):
        cmd = ssh_command("root@192.168.10.123")
        self.assertEqual(cmd[0], "ssh")
        self.assertEqual(cmd[-2], "root@192.168.10.123")
        self.assertIn("tail -n 1000 -F /data/motion.jsonl", cmd[-1])

    def test_custom_remote_command_and_args(self):
        cmd = ssh_command("pi", "cat /x", extra_args=["-p", "2222"])
        self.assertIn("-p", cmd)
        self.assertEqual(cmd[-2:], ["pi", "cat /x"])


if __name__ == "__main__":
    unittest.main()
