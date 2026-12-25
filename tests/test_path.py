import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libexec/mnrh"))
argv, sys.argv = sys.argv, sys.argv[:1]
import path as pathcmd
sys.argv = argv

JVM = "/Library/Java/JavaVirtualMachines"


class PathTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.versions = self.root / "versions"
        self.versions.mkdir()
        python = ("pyenv", str(self.versions), str(self.root / "version"), (".python-version",), "python")
        active = patch.dict(pathcmd.MANAGERS, python=python)
        active.start()
        self.addCleanup(active.stop)

    def install(self, *names):
        for n in names:
            (self.versions / n).mkdir()

    def test_quoted_path_before_a_semicolon(self):
        env = self.root / "env"
        line = f'if [ -f "{env}" ]; then . "{env}"; fi'
        self.assertEqual(pathcmd.dead_paths(line), [str(env)])
        env.touch()
        self.assertEqual(pathcmd.dead_paths(line), [])
        self.assertEqual(pathcmd.dead_paths(f"source {env}; true"), [])

    def test_java8_is_not_major_1(self):
        self.assertEqual(pathcmd.jdk_major("1.8.0"), "1.8")
        self.assertEqual(pathcmd.jdk_major("17.0.2"), "17")
        jdk8, jdk17 = f"{JVM}/jdk8.jdk/Contents/Home", f"{JVM}/jdk17.jdk/Contents/Home"
        jdks = [("1.8.0", "Oracle", jdk8), ("17.0.2", "Temurin", jdk17)]
        # java_home отдал JDK другой основной версии: ни одна не лишняя.
        with patch.object(pathcmd, "run", return_value=jdk17 + "\n"):
            self.assertEqual(pathcmd.spare_jdks(jdks), [])
        jdks.append(("17.0.9", "Zulu", f"{JVM}/zulu17.jdk/Contents/Home"))
        answers = {"1.8": jdk8, "17": f"{JVM}/zulu17.jdk/Contents/Home"}
        with patch.object(pathcmd, "run", side_effect=lambda cmd: answers[cmd[-1]]):
            self.assertEqual([v for v, _, _ in pathcmd.spare_jdks(jdks)], ["17.0.2"])

    def test_all_pinned_pythons_count(self):
        (self.root / ".python-version").write_text("3.11.4 3.9.1\n3.10.12\n")
        (self.root / ".tool-versions").write_text("nodejs 20.1.0\npython 3.8.2 3.7.9 # old\n")
        with patch.multiple(pathcmd, projects=lambda **kw: [], projects_dir=lambda: str(self.root),
                            HOME=str(self.root), hooked=lambda m: True):
            specs = sorted({spec for spec, _ in pathcmd.pins("python")})
            self.assertEqual(specs, ["3.10.12", "3.11.4", "3.7.9", "3.8.2", "3.9.1"])
            self.install("3.7.9", "3.8.2", "3.9.1", "3.10.12", "3.11.4", "3.12.1")
            self.assertEqual(pathcmd.spare_versions("python")[0], ["3.12.1"])

    def test_latest_is_plain_cpython(self):
        self.install("3.10.1", "3.12.1", "anaconda3-2024.02", "miniforge3", "pypy3.10-7.3.15")
        with patch.multiple(pathcmd, pins=lambda kind: [], hooked=lambda m: True):
            self.assertEqual(pathcmd.spare_versions("python")[0], ["3.10.1"])
        with patch.multiple(pathcmd, pins=lambda kind: [], hooked=lambda m: False):
            self.assertEqual(pathcmd.spare_versions("python")[0], ["3.10.1", "3.12.1"])

    def test_shims_in_path_mean_hooked(self):
        with patch.multiple(pathcmd, rc_lines=lambda: iter([]), shell_path=lambda: [f"{self.root}/.pyenv/shims"]), \
                patch.dict("os.environ", {"ZDOTDIR": ""}):
            self.assertTrue(pathcmd.hooked("pyenv"))
        with patch.multiple(pathcmd, rc_lines=lambda: iter([]), shell_path=lambda: ["/usr/bin"]), \
                patch.dict("os.environ", {"ZDOTDIR": str(self.root)}):
            (self.root / ".zshrc").write_text('eval "$(pyenv init -)"\n')
            self.assertTrue(pathcmd.hooked("pyenv"))
            self.assertFalse(pathcmd.hooked("rbenv"))

    def test_macports_unloaded_daemon(self):
        plist = "/Library/LaunchDaemons/org.macports.rsyncd.plist"
        trashed = []
        done = type("Done", (), {"returncode": 5})
        with patch.object(pathcmd.glob, "glob", return_value=[plist]), \
                patch.object(pathcmd.subprocess, "run", return_value=done), \
                patch.object(pathcmd, "result", return_value=type("Print", (), {"returncode": 113})), \
                patch.object(pathcmd, "trash", side_effect=lambda p: trashed.append(p) or True), \
                patch.object(pathcmd.os.path, "isdir", return_value=False):
            self.assertTrue(pathcmd.macports_remove())
        self.assertEqual(trashed, [plist])
        with patch.object(pathcmd.glob, "glob", return_value=[plist]), \
                patch.object(pathcmd.subprocess, "run", return_value=done), \
                patch.object(pathcmd, "result", return_value=type("Print", (), {"returncode": 0})), \
                patch.object(pathcmd, "trash", side_effect=AssertionError):
            self.assertFalse(pathcmd.macports_remove())


if __name__ == "__main__":
    unittest.main()
