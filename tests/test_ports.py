import io
import os
import runpy
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "libexec/mnrh"
sys.path.insert(0, str(CLI / "lib"))
import mnrhlib


class Ports(unittest.TestCase):
    def ports(self, argv, listen, probe):
        """listen: (код, stdout) у lsof -iTCP; probe: вывод lsof о самом себе."""
        def result(cmd, *rest, **kwargs):
            return subprocess.CompletedProcess(cmd, listen[0], listen[1], "lsof: WARNING: can't stat()\n")

        def run(cmd, *rest, **kwargs):
            return probe if cmd[0] == "lsof" and "-p" in cmd else ""

        out = io.StringIO()
        with patch.object(sys, "argv", ["ports", *argv]), patch.object(mnrhlib, "result", side_effect=result), \
                patch.object(mnrhlib, "run", side_effect=run), patch("os.kill") as kill, redirect_stdout(out), \
                self.assertRaises(SystemExit) as code:
            runpy.run_path(str(CLI / "ports.py"))
        kill.assert_not_called()
        return code.exception.code, out.getvalue()

    def test_no_listeners_is_not_an_error(self):
        me = f"p{os.getpid()}\nfcwd\n"
        code, out = self.ports([], (1, ""), me)
        self.assertIn(code, (0, None))
        self.assertIn("Своих слушающих портов нет", out)
        code, out = self.ports(["kill", "8123"], (1, ""), me)
        self.assertIn(code, (0, None))
        self.assertIn("никто не слушает", out)

    def test_broken_lsof_is_an_error(self):
        code, out = self.ports([], (1, ""), "")
        self.assertIn("lsof · код 1", str(code))
        code, out = self.ports([], (124, ""), f"p{os.getpid()}\n")
        self.assertIn("таймаут", str(code))


if __name__ == "__main__":
    unittest.main()
