import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "libexec/mnrh"))
with patch.object(sys, "argv", ["sleep"]):
    import sleep

LOG = ("2026-12-21 23:09:00 +0400 Sleep               \tEntering Sleep state due to 'Clamshell Sleep' Using AC\n"
       "2026-12-21 23:09:02 +0400 Wake Requests       \t[process=dasd request=SleepService deltaSecs=944]\n"
       "2026-12-21 23:09:08 +0400 Wake                \tWake from Deep Idle [CDNVA] : due to UserActivity Using AC\n")


def caffeinate(pid=500, timeout=None, details=""):
    return {"pid": pid, "proc": "caffeinate", "age": "00:10:00", "type": "PreventUserIdleSystemSleep",
            "name": "caffeinate command-line tool", "details": details, "for_pid": None, "timeout": timeout}


class Sleep(unittest.TestCase):
    def setUp(self):
        sleep.PS_WORKS[:] = [True]
        self.addCleanup(sleep.PS_WORKS.clear)

    def test_timed_flags(self):
        for command in ("caffeinate -t 60", "caffeinate -t60", "/usr/bin/caffeinate -dimt 3600", "caffeinate -i -t 5",
                        "caffeinate -w 12 -t 5"):
            self.assertTrue(sleep.timed(command), command)
        for command in ("caffeinate", "caffeinate -dims", "caffeinate -i make test-t", "caffeinate -w 77",
                        "caffeinate -- -t", "caffeinate -i ./build -t 5"):
            self.assertFalse(sleep.timed(command), command)

    def test_grouped_timeout_is_not_stale(self):
        procs = {500: {"ppid": 1, "etime": "10:00", "command": "caffeinate -dimt 3600"}}
        with patch.object(sleep, "ps", side_effect=procs.get):
            self.assertFalse(sleep.explain(caffeinate())[2])
            self.assertFalse(sleep.explain(caffeinate(details="caffeinate asserting for 300 secs"))[2])
        procs[500]["command"] = "caffeinate -dim"
        with patch.object(sleep, "ps", side_effect=procs.get):
            self.assertTrue(sleep.explain(caffeinate())[2])

    def test_no_ps_is_not_stale(self):
        sleep.PS_WORKS[:] = [False]
        with patch.object(sleep, "ps", return_value=None):
            who, what, stale = sleep.explain(caffeinate())
        self.assertFalse(stale)
        self.assertIn("ps недоступен", what)

    def test_wake_requests_are_not_events(self):
        lines = [l for l in LOG.splitlines() if sleep.EVENT.match(l)]
        self.assertEqual([l.split()[3] for l in lines], ["Sleep", "Wake"])

    def test_slow_log_keeps_what_was_read(self):
        real = subprocess.Popen
        script = "printf '%s' \"$1\"; exec sleep 30"
        fake = lambda *a, **kw: real(["/bin/sh", "-c", script, "sh", LOG], **kw)
        start = time.monotonic()
        with patch.object(sleep.subprocess, "Popen", side_effect=fake):
            lines, complete = sleep.pmset_events(6, timeout=1)
        self.assertLess(time.monotonic() - start, 10)
        self.assertFalse(complete)
        self.assertEqual(len(lines), 2)
        fast = lambda *a, **kw: real(["/bin/sh", "-c", "printf '%s' \"$1\"", "sh", LOG], **kw)
        with patch.object(sleep.subprocess, "Popen", side_effect=fast):
            self.assertEqual(sleep.pmset_events(1, timeout=5), ([LOG.splitlines()[2]], True))

    def test_zero_means_never(self):
        summary = sleep.idle_summary(" sleep                1 (sleep prevented by x)\n displaysleep         0\n")
        self.assertEqual(summary, "Без блокировок экран не гаснет сам, Mac засыпает никогда.")
        summary = sleep.idle_summary(" sleep 0\n displaysleep 10\n")
        self.assertEqual(summary, "Без блокировок экран гаснет через 10 мин простоя, Mac засыпает никогда.")
        summary = sleep.idle_summary(" sleep 1\n displaysleep 10\n")
        self.assertEqual(summary, "Без блокировок экран гаснет через 10 мин простоя, Mac засыпает через 10 мин.")


if __name__ == "__main__":
    unittest.main()
