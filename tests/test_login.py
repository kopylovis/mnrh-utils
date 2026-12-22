import io
import plistlib
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libexec/mnrh"))
argv, sys.argv = sys.argv, sys.argv[:1]
import login
sys.argv = argv


class LoginTest(unittest.TestCase):
    def test_login_items_with_commas(self):
        out = "Foo, Bar\t/Applications/Foo, Bar.app\nBaz\t/Applications/Baz.app\n"
        with patch.object(login, "run", return_value=out):
            self.assertEqual(login.login_items(), [("Foo, Bar", "/Applications/Foo, Bar.app"),
                                                   ("Baz", "/Applications/Baz.app")])

    def test_off_unloaded_service_without_system_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            agents = home / "Library/LaunchAgents"
            agents.mkdir(parents=True)
            (home / ".Trash").mkdir()
            plist = agents / "com.example.idle.plist"
            plist.write_bytes(plistlib.dumps({"Label": "com.example.idle", "Disabled": True}))
            calls = []

            def checked(cmd, **kw):
                calls.append(cmd)
                if cmd[0] == "osascript":
                    raise OSError("osascript · код 1")
                return ""

            places = [("", str(agents), f"gui/{login.UID}", False)]
            with patch.multiple(login, HOME=str(home), PLACES=places, args=["off", "com.example.idle"],
                                checked=checked, loaded=lambda *a: False), redirect_stdout(io.StringIO()):
                login.off()
            self.assertFalse(plist.exists())
            self.assertTrue((home / ".Trash/com.example.idle.plist").exists())
            self.assertFalse(any("bootout" in c for c in calls))


if __name__ == "__main__":
    unittest.main()
