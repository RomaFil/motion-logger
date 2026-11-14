import io
import threading
import time
import unittest

from motion_dashboard import ledengine
from motion_dashboard.ledengine import LedEngine, pi_command


class FakeProc:
    def __init__(self, ready=True):
        self.stdin = io.StringIO()
        self._closed = False
        lines = ["READY\n"] if ready else []
        self.stdout = iter(lines)
        self.terminated = False

    def poll(self):
        return 0 if self._closed else None

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        self.terminated = True


class FakeStdin(io.StringIO):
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
        self.assertEqual(procs[0].stdin.getvalue(), "wait\ncapture\n")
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


if __name__ == "__main__":
    unittest.main()
