import io
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libexec/mnrh"))
argv, sys.argv = sys.argv, [sys.argv[0], "-n"]
import uninstall
sys.argv = argv


class UninstallTest(unittest.TestCase):
    def find(self, query, found, **mode):
        with patch.object(uninstall, "find_apps", return_value=found), \
                patch.multiple(uninstall, **{"dry": False, "assume_yes": False, **mode}), \
                redirect_stdout(io.StringIO()):
            return uninstall.find_app(query)

    def test_yes_needs_exact_name(self):
        with self.assertRaises(SystemExit) as stop:
            self.find("Code", ["/Applications/Xcode.app"], assume_yes=True)
        self.assertIn("Xcode", str(stop.exception.code))
        self.assertEqual(self.find("visual studio code.app", ["/Applications/Visual Studio Code.app"],
                               assume_yes=True), "/Applications/Visual Studio Code.app")

    def test_similar_name_asks(self):
        with patch.object(uninstall, "confirm", return_value=False) as ask, self.assertRaises(SystemExit):
            self.find("Code", ["/Applications/Xcode.app"])
        self.assertIn("Xcode", ask.call_args[0][0])
        with patch.object(uninstall, "confirm", return_value=True):
            self.assertEqual(self.find("Code", ["/Applications/Xcode.app"]), "/Applications/Xcode.app")

    def test_applescript_string(self):
        text = 'a "b" \\c'
        out = subprocess.run(["osascript", "-e", f"return {uninstall.as_string(text)}"],
                             capture_output=True, text=True).stdout
        self.assertEqual(out.rstrip("\n"), text)


if __name__ == "__main__":
    unittest.main()
