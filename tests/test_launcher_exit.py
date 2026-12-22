import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "libexec/mnrh/lib"))
import launcher
from menu import Output, Quit

REGISTRY = str(ROOT / "share/mnrh/commands.tsv")


class Screen:
    def close(self):
        pass


class ExitCode(unittest.TestCase):
    def run_here(self, code, stay):
        with patch.object(launcher, "run_framed", return_value=(code, Output())), \
                patch.object(launcher, "show_output", return_value=stay), \
                patch("builtins.open", unittest.mock.mock_open()):
            return launcher.run_here(Screen(), "ports", ["status"])

    def test_run_here(self):
        self.assertIsNone(self.run_here(1, True))
        self.assertEqual(self.run_here(0, False), 0)
        self.assertEqual(self.run_here(2, False), 2)
        self.assertEqual(self.run_here(3, False), 1)  # 3 значит «нет подменю» для bin/mnrh
        self.assertEqual(self.run_here(130, True), 130)

    def actions(self, picks, code=None):
        with patch.object(launcher, "pick_action", side_effect=picks), \
                patch.object(launcher, "run_here", return_value=code), \
                patch.object(launcher, "Screen", Screen):
            return launcher.actions(REGISTRY, "ports")

    def test_actions(self):
        self.assertEqual(launcher.actions(REGISTRY, "outdated"), 3)
        self.assertEqual(self.actions([None]), 0)
        self.assertEqual(self.actions([(0, ["status"])], code=2), 2)
        self.assertEqual(self.actions(Quit), 130)
        self.assertEqual(self.actions(KeyboardInterrupt), 130)


if __name__ == "__main__":
    unittest.main()
