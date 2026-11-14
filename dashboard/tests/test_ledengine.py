import io
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from motion_dashboard import ledengine
from motion_dashboard.ledengine import LedEngine, pi_command


class FakeProc:
    def __init__(self, ready=True):
        self.stdin = io.BytesIO()
        self._closed = False
        lines = [b"READY\n"] if ready else []
        self.stdout = iter(lines)
        self.terminated = False

    def poll(self):
        return 0 if self._closed else None

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        self.terminated = True


class FakeStdin(io.BytesIO):
    def close(self):
        self.closed_flag = True
        super().close()


class ScriptTests(unittest.TestCase):
    def test_remote_command_shape(self):
        cmd = pi_command()
        self.assertTrue(cmd.startswith("sh -c '") and cmd.endswith("'"))
        inner = cmd[len("sh -c '"):-1]
        self.assertNotIn("'", inner)                       # усередині одинарних лапок жодної одинарної
        for needle in ("gpioset -m time -u", "22=$2 6=$3 27=$4", "S99motion_logger stop", "S99motion_logger start", "trap cleanup EXIT HUP INT TERM",
                       "exec 3<&0", "read c <&3", "setsid sh -c", "sleep 900"):
            self.assertIn(needle, inner)
        for pattern in ledengine.PATTERNS:
            self.assertIn(pattern, inner)
        self.assertIn("READY", inner)

    def test_script_is_valid_sh(self):
        import shutil
        import subprocess
        import tempfile
        sh = shutil.which("sh")
        if not sh:
            self.skipTest("нема sh")
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
            f.write(ledengine.PI_SCRIPT % {"watchdog": ledengine.WATCHDOG_S})
        self.assertEqual(subprocess.run([sh, "-n", f.name]).returncode, 0)


class EngineTests(unittest.TestCase):
    def make(self, ready=True):
        procs = []

        def popen(argv, **kw):
            p = FakeProc(ready)
            p.stdin = FakeStdin()
            procs.append(p)
            return p

        return LedEngine(["ssh"], popen=popen), procs

    def test_start_waits_for_ready_and_sets_patterns(self):
        eng, procs = self.make()
        t0 = time.time()
        self.assertTrue(eng.start())
        self.assertLess(time.time() - t0, 3)                # не чекає весь тайм-аут
        self.assertTrue(eng.set("wait"))
        self.assertTrue(eng.set("capture"))
        self.assertEqual(procs[0].stdin.getvalue(), b"wait\ncapture\n")      # байти й лише LF, без CR з Windows
        self.assertEqual(eng.pattern, "capture")
        with self.assertRaises(ValueError):
            eng.set("disco")

    def test_start_without_ready_reports_false(self):
        eng, _ = self.make(ready=False)
        self.assertFalse(eng.start(timeout=1.0))

    def test_stop_closes_stdin_so_the_board_restores_logging(self):
        eng, procs = self.make()
        eng.start()
        eng.stop()
        self.assertTrue(getattr(procs[0].stdin, "closed_flag", False))
        self.assertFalse(eng.set("wait"))                  # після stop команди не проходять

    def test_set_before_start_is_false(self):
        eng, _ = self.make()
        self.assertFalse(eng.set("wait"))



@unittest.skipUnless(sys.platform.startswith("linux"), "рушій запускається під Linux (sh, kill, tr, sleep з дробами)")
class ScriptRuntimeTests(unittest.TestCase):
    """Справжній запуск скрипта рушія з підробними gpioset, S99 і setsid: перевіряє значення, які він виставляє на лініях."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        t = self.tmp
        os.makedirs(os.path.join(t, "bin"))
        with open(os.path.join(t, "bin", "gpioset"), "w") as f:
            f.write('#!/bin/sh\n# -m time -u US chip 22=a 6=b 27=c\necho "${6#22=} ${7#6=} ${8#27=}" >> %s/gpio.log\nsleep "$(echo $4 | awk \'{printf "%%.3f", $1/1000000}\')"\n' % t)
        for name, body in (("pidof", "exit 1"), ("setsid", "exit 0")):
            with open(os.path.join(t, "bin", name), "w") as f:
                f.write("#!/bin/sh\n%s\n" % body)
        with open(os.path.join(t, "S99"), "w") as f:
            f.write('#!/bin/sh\necho "$1" >> %s/logger.log\n' % t)
        for p in ("bin/gpioset", "bin/pidof", "bin/setsid", "S99"):
            os.chmod(os.path.join(t, p), 0o755)
        script = ledengine.PI_SCRIPT % {"watchdog": 900}
        script = script.replace("/etc/init.d/S99motion_logger", os.path.join(t, "S99")).replace("/tmp/ledcmd", t + "/ledcmd") \
            .replace("/tmp/ledengine.pid", t + "/ledengine.pid").replace("/run/dash_led.dm", t + "/dash_led.dm")
        self.script = os.path.join(t, "engine.sh")
        with open(self.script, "w") as f:
            f.write(script)

    def run_engine(self, commands, wait=1.4):
        env = dict(os.environ, PATH=os.path.join(self.tmp, "bin") + os.pathsep + os.environ["PATH"])
        p = subprocess.Popen(["sh", self.script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
        self.assertEqual(p.stdout.readline().strip(), b"READY")
        for c in commands:
            p.stdin.write(c)       # байти як є, зокрема з CRLF
            p.stdin.flush()
            time.sleep(wait)
        p.stdin.close()
        p.wait(timeout=10)
        log = open(os.path.join(self.tmp, "gpio.log")).read().split("\n")
        return [l for l in log if l], open(os.path.join(self.tmp, "logger.log")).read().split()

    def test_wait_pattern_blinks_even_with_crlf_commands(self):
        gpio, logger = self.run_engine([b"wait\r\n"])
        self.assertIn("1 1 1", gpio)                       # лінії справді піднімаються (раніше були лише нулі)
        self.assertIn("0 0 0", gpio)
        self.assertEqual(logger[0], "stop")                # запис зупинено перед керуванням світлодіодами
        self.assertEqual(logger[-1], "start")              # і повернуто після завершення (EOF)

    def test_capture_runs_1_2_3_and_error_alternates_1_3_with_lf_commands(self):
        gpio, _ = self.run_engine([b"capture\n"], wait=3.4)
        firsts = [g for g in gpio if g != "0 0 0"]
        self.assertEqual(firsts[:1], ["1 0 0"])
        self.assertIn("0 1 0", gpio)
        self.assertIn("0 0 1", gpio)
        self.assertLess(gpio.index("1 0 0"), gpio.index("0 1 0"))
        self.assertLess(gpio.index("0 1 0"), gpio.index("0 0 1"))
        os.remove(os.path.join(self.tmp, "gpio.log"))
        os.remove(os.path.join(self.tmp, "logger.log"))
        gpio, _ = self.run_engine([b"error\r\n"], wait=1.0)
        self.assertIn("1 0 0", gpio)
        self.assertIn("0 0 1", gpio)
        self.assertNotIn("0 1 0", gpio)

    def test_ok_and_done_patterns(self):
        gpio, _ = self.run_engine([b"ok\r\n"], wait=0.8)
        lit = gpio[gpio.index("1 1 1"):]                   # перший крок до приходу команди ще «off»: це залежить від таймінгу
        self.assertEqual(set(lit), {"1 1 1"})
        os.remove(os.path.join(self.tmp, "gpio.log"))
        os.remove(os.path.join(self.tmp, "logger.log"))
        gpio, _ = self.run_engine([b"done\r\n"], wait=3.2)
        lit = [g for g in gpio if g != "0 0 0"]       # перший крок до приходу команди ще «off»
        self.assertEqual(lit[0], "1 0 0")                  # бігучий вогник починається з першого
        self.assertIn("0 0 1", gpio)
        self.assertEqual(gpio[-1], "1 1 1")                # і закінчується тим, що всі горять


if __name__ == "__main__":
    unittest.main()
