import io
import plistlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libexec/mnrh"))
import backup
import exclusions as ex
import mnrhlib


class BackupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.dev = self.home / "Developer"
        self.app = self.dev / "app"
        self.app.mkdir(parents=True)
        for module, settings in [(ex, dict(HOME=str(self.home), DEV=str(self.dev))), (mnrhlib, dict(DEV=str(self.dev))),
                                 (backup, dict(PLIST=str(self.home / "Library/LaunchAgents/a.plist")))]:
            active = patch.multiple(module, **settings)
            active.start()
            self.addCleanup(active.stop)
        subprocess.run(["git", "init", "-q", str(self.app)], check=True)
        (self.app / ".gitignore").write_text("build/\n.gradle/\nLibrary/\nnode_modules/\n")

    def folder(self, path):
        path = self.home / path
        path.mkdir(parents=True)
        (path / "file").write_text("x")
        return str(path)

    def test_only_regenerated_folders(self):
        wanted = [self.folder(p) for p in (".gradle/caches", ".konan", "Developer/app/build", "Developer/app/lib/build",
                                           "Developer/app/.gradle", "Developer/app/game/Library")]
        for path in (".gradle/init.d", ".android/avd", "Library/Developer/Xcode/Archives", "Developer/app/docs/Library",
                     "Developer/app/game/Assets", "Developer/app/game/ProjectSettings", "Developer/app/.kotlin",
                     "Developer/notgit/build"):
            self.folder(path)
        nested = Path(self.folder("Developer/app/other/build")).parent
        subprocess.run(["git", "init", "-q", str(nested)], check=True)
        tracked = self.folder("Developer/app/kept/build")
        subprocess.run(["git", "-C", str(self.app), "add", "-f", tracked], check=True)
        (self.app / "linked").mkdir()
        (self.app / "linked/build").symlink_to(self.home / ".konan")
        self.assertEqual(ex.scan(), ([], sorted(wanted)))

    def test_mark_and_recreated_folder(self):
        path = Path(self.folder("Developer/app/build"))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(backup.main(["mark"]), 0)
            self.assertEqual(ex.scan(), ([str(path)], []))
            value = subprocess.run(["xattr", "-px", ex.ATTR.decode(), str(path)], capture_output=True, text=True)
            self.assertEqual(plistlib.loads(bytes.fromhex(value.stdout)), "com.apple.backupd")
            (path / "file").unlink()
            path.rmdir()
            path.mkdir()
            self.assertEqual(ex.scan(), ([], [str(path)]))
        size = len(out.getvalue())
        with redirect_stdout(out):
            backup.main(["mark"])
            size = len(out.getvalue())
            backup.main(["mark", "-q"])
        self.assertEqual(len(out.getvalue()), size)

    def test_agent(self):
        ok, missing = subprocess.CompletedProcess([], 0, "", ""), subprocess.CompletedProcess([], 113, "", "")
        with redirect_stdout(io.StringIO()):
            with patch.object(backup, "result", side_effect=[missing, ok]) as call:
                self.assertEqual(backup.main(["on"]), 0)
                self.assertEqual(call.call_args[0][0][1], "bootstrap")
            data = plistlib.loads(Path(backup.PLIST).read_bytes())
            self.assertEqual(data["ProgramArguments"][1:], ["backup", "mark", "-q"])
            with patch.object(backup, "result", side_effect=[ok, ok]):
                self.assertEqual(backup.main(["off"]), 0)
        self.assertFalse(Path(backup.PLIST).exists())

    def test_unknown_arguments(self):
        with patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(backup.main(["mark", "--all"]), 2)


if __name__ == "__main__":
    unittest.main()
