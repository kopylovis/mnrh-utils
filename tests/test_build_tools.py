import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

MNRH = str(Path(__file__).resolve().parents[1] / "bin/mnrh")


class BuildToolsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.sdk = self.home / "sdk"
        for v in ("34.0.0", "35.0.0", "36.0.0", "37.0.0"):
            (self.sdk / "build-tools" / v).mkdir(parents=True)
        self.dev = self.home / "Developer"

    def agp(self, version, default):
        jar = (self.home / ".gradle/caches/modules-2/files-2.1/com.android.tools.build/builder" / version / "abc"
               / f"builder-{version}.jar")
        jar.parent.mkdir(parents=True)
        with zipfile.ZipFile(jar, "w") as z:
            z.writestr("com/android/builder/core/ToolsRevisionUtils.class",
                       b"\x01\x00" + bytes([len(default)]) + default.encode() + b"\x07\x00")

    def project(self, name, files):
        root = self.dev / name
        (root / ".git").mkdir(parents=True)
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)

    def mnrh(self, *argv):
        env = dict(os.environ, HOME=str(self.home), ANDROID_HOME=str(self.sdk), ANDROID_SDK_ROOT=str(self.sdk),
                   MNRH_PROJECTS=str(self.dev), XDG_CONFIG_HOME=str(self.home / ".config"))
        return subprocess.run([MNRH, "build-tools", *argv], env=env, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=60).stdout

    def test_pin_forms_and_agp_minimum(self):
        self.agp("9.1.1", "36.0.0")
        self.project("call", {"gradle/libs.versions.toml": 'agp = "9.1.1"\n',
                              "app/build.gradle.kts": 'android {\n    buildToolsVersion("37.0.0")\n}\n'})
        self.project("extra", {"gradle/libs.versions.toml": 'agp = "9.1.1"\n',
                               "build.gradle.kts": 'extra["buildToolsVersion"] = "34.0.0"\n'})
        out = self.mnrh("clean", "-n")
        self.assertIn("build-tools 35.0.0", out)
        removed = out.split("build-tools ", 1)[1].splitlines()[0]
        self.assertEqual(removed, "35.0.0", out)

    def test_unknown_minimum_blocks_clean(self):
        self.project("pinned", {"gradle/libs.versions.toml": 'agp = "9.1.1"\n',
                                "app/build.gradle": "android {\n    buildToolsVersion '37.0.0'\n}\n"})
        self.assertIn("Пока ничего не удаляю", self.mnrh("clean", "-n"))


if __name__ == "__main__":
    unittest.main()
