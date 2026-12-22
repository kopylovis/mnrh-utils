import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "libexec/mnrh/lib"))
import swiftagent
from swiftagent import SwiftAgent

REAL_RUN = subprocess.run


class SwiftAgentLifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.agent = SwiftAgent("scroll", "Test Helper", "example.test", service_args=["--config", "x"],
                                app_dir=str(self.tmp / "apps"))
        self.agent.state_file = str(self.tmp / "cache/mnrh/scroll.json")
        old = Path(self.agent.bin)
        old.parent.mkdir(parents=True)
        old.write_text("old")
        old.chmod(0o755)

    def fake_run(self, swiftc_ok=True, calls=None):
        def run(cmd, *a, **kw):
            if calls is not None:
                calls.append(os.path.basename(cmd[0]))
            name = os.path.basename(cmd[0])
            if name == "swiftc":
                if not swiftc_ok:
                    return subprocess.CompletedProcess(cmd, 1, "", "error: broken")
                Path(cmd[cmd.index("-o") + 1]).write_text("new")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if name == "ditto":
                return REAL_RUN(cmd, *a, **kw)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return run

    def test_failed_build_keeps_running_helper(self):
        stop = []
        with patch.object(swiftagent.subprocess, "run", self.fake_run(swiftc_ok=False)), \
                patch.object(swiftagent.shutil, "which", return_value="/usr/bin/swiftc"), \
                patch.object(self.agent, "make_icns", return_value=False), \
                self.assertRaises(SystemExit):
            self.agent.build(before_install=lambda: stop.append(1))
        self.assertEqual(stop, [])
        self.assertEqual(Path(self.agent.bin).read_text(), "old")
        self.assertFalse(os.path.exists(self.agent.app + ".new"))

    def test_stop_only_right_before_swap(self):
        seen = []

        def stop():
            seen.append((Path(self.agent.bin).read_text(), os.path.isdir(self.agent.app + ".new")))
        with patch.object(swiftagent.subprocess, "run", self.fake_run()), \
                patch.object(swiftagent.shutil, "which", return_value="/usr/bin/swiftc"), \
                patch.object(self.agent, "make_icns", return_value=False):
            self.assertTrue(self.agent.build(before_install=stop))
        self.assertEqual(seen, [("old", True)])
        self.assertEqual(Path(self.agent.bin).read_text(), "new")
        self.assertFalse(os.path.exists(self.agent.app + ".new"))
        self.assertEqual(Path(self.agent.stamp).read_text().strip(), self.agent.source_hash())

    def test_start_creates_state_dir(self):
        with patch.object(self.agent, "service", return_value="enabled"), \
                patch.object(self.agent, "launchctl"), patch.object(self.agent, "wait_state", return_value=True):
            self.assertIs(self.agent.start(), True)
        self.assertTrue(os.path.isdir(os.path.dirname(self.agent.state_file)))

    def test_needs_approval(self):
        with patch.object(self.agent, "service", return_value="requiresApproval"):
            self.assertTrue(self.agent.needs_approval())
        with patch.object(self.agent, "service", return_value="enabled"):
            self.assertFalse(self.agent.needs_approval())


class ScrollApproval(unittest.TestCase):
    """Помощник зарегистрирован, но не разрешён в Объектах входа: status и restart говорят, что делать."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        stubs = home / "bin"
        stubs.mkdir()
        self.log = home / "calls"
        for name in ("open", "launchctl", "tccutil", "osascript", "swiftc", "codesign"):
            path = stubs / name
            path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n')
            path.chmod(0o755)
        app = home / "Library/Application Support/mnrh/mnrh Scroll.app/Contents"
        (app / "Library/LaunchAgents").mkdir(parents=True)
        (app / "MacOS").mkdir()
        helper = app / "MacOS/mnrh-scroll"
        helper.write_text("#!/bin/sh\necho requiresApproval\n")
        helper.chmod(0o755)
        self.env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), MNRH_NO_MENU="1",
                        PATH=f"{stubs}:/usr/bin:/bin:/usr/sbin:/sbin", PYTHONDONTWRITEBYTECODE="1")

    def cli(self, *args):
        return subprocess.run([ROOT / "bin/mnrh", "scroll", *args], env=self.env, text=True, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=30)

    def test_status_asks_for_approval(self):
        proc = self.cli("status")
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("ждёт разрешения", proc.stdout)
        self.assertNotIn("scroll restart", proc.stdout)

    def test_restart_asks_for_approval(self):
        proc = self.cli("restart")
        self.assertNotIn("Traceback", proc.stderr)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("ждёт разрешения", proc.stdout)
        calls = self.log.read_text() if self.log.exists() else ""
        self.assertIn("open x-apple.systempreferences", calls)
        self.assertNotIn("kickstart", calls)


if __name__ == "__main__":
    unittest.main()
