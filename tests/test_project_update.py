import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libexec/mnrh/lib"))
from project_update import guarded


def write(proj, text):
    with open(os.path.join(proj, "a.txt"), "w") as f:
        f.write(text)
    return True, "ok"


def broken(proj, text):
    write(proj, text)
    return False, "сломалось"


class GuardedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        real = Path(tmp.name).resolve()
        (real / "dev/proj").mkdir(parents=True)
        (real / "dev/proj/a.txt").write_text("old")
        (real / "outside.txt").write_text("x")
        os.symlink(real / "outside.txt", real / "dev/proj/link.txt")
        os.symlink(real / "dev/proj", real / "dev/proj/sub")
        subprocess.run(["git", "init", "-q", str(real / "dev/proj")], check=True)
        subprocess.run(["git", "-C", str(real / "dev/proj"), "-c", "user.name=t", "-c", "user.email=t@t",
                        "-c", "commit.gpgsign=false", "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(real / "dev/proj"), "-c", "user.name=t", "-c", "user.email=t@t",
                        "-c", "commit.gpgsign=false", "commit", "-qm", "init"], check=True)
        os.symlink(real / "dev", real / "devlink")
        self.proj = str(real / "devlink/proj")

    def test_projects_dir_through_symlink(self):
        self.assertEqual(guarded(self.proj, [os.path.join(self.proj, "a.txt")], write, "new"), (True, "ok"))
        self.assertEqual(Path(self.proj, "a.txt").read_text(), "new")

    def test_rollback_through_symlinked_projects_dir(self):
        ok, _ = guarded(self.proj, [os.path.join(self.proj, "a.txt")], broken, "new")
        self.assertFalse(ok)
        self.assertEqual(Path(self.proj, "a.txt").read_text(), "old")

    def test_symlinks_inside_project_refused(self):
        for rel in ("link.txt", "sub/a.txt", "../outside.txt"):
            ok, message = guarded(self.proj, [os.path.join(self.proj, rel)], write, "new")
            self.assertFalse(ok, rel)
            self.assertIn("ссылку", message)
        self.assertEqual(Path(self.proj, "a.txt").read_text(), "old")


if __name__ == "__main__":
    unittest.main()
