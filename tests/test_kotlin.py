import os
import subprocess
import tempfile
import unittest
from pathlib import Path

MNRH = str(Path(__file__).resolve().parents[1] / "bin/mnrh")
KTS = ('plugins {\n    kotlin("multiplatform") version "2.1.0"\n    kotlin("plugin.serialization") version "2.1.0"\n'
       '    id("org.jetbrains.kotlin.plugin.compose") version "2.1.0" apply false\n'
       '    id("com.example.other") version "2.1.0"\n}\n')


class KotlinUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dev = Path(self.tmp.name).resolve()

    def project(self, name, files):
        root = self.dev / name
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-qm", "init"], check=True)
        return root

    def update(self, name, version):
        env = dict(os.environ, MNRH_PROJECTS=str(self.dev), XDG_CONFIG_HOME=str(self.dev / ".config"))
        return subprocess.run([MNRH, "kotlin", "update", name, "-y", "--version", version], env=env,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)

    def test_all_kts_plugins_updated(self):
        root = self.project("kmp", {"build.gradle.kts": KTS,
                                    "settings.gradle.kts": 'plugins { kotlin("jvm") version "2.1.0" apply false }\n'})
        proc = self.update("kmp", "2.2.0")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual((root / "build.gradle.kts").read_text(),
                         KTS.replace('version "2.1.0"', 'version "2.2.0"').replace(
                             'other") version "2.2.0"', 'other") version "2.1.0"'))
        self.assertIn('"2.2.0"', (root / "settings.gradle.kts").read_text())

    def test_ksp1_blocks_update(self):
        for name, files in {
            "toml": {"gradle/libs.versions.toml": '[versions]\nkotlin = "2.0.21"\nksp-version = "2.0.21-1.0.28"\n'},
            "ref": {"gradle/libs.versions.toml": '[versions]\nkotlin = "2.0.21"\nk = "2.0.21-1.0.28"\n[plugins]\n'
                                                 'ksp = { id = "com.google.devtools.ksp", version.ref = "k" }\n'},
            "kts": {"build.gradle.kts": 'kotlin("jvm") version "2.0.21"\nid("com.google.devtools.ksp") version "2.0.21-1.0.28"\n'},
            "groovy": {"gradle/libs.versions.toml": 'kotlin = "2.0.21"\n',
                       "app/build.gradle": "plugins { id 'com.google.devtools.ksp' version '2.0.21-1.0.28' }\n"},
        }.items():
            root = self.project(name, files)
            before = {rel: (root / rel).read_text() for rel in files}
            proc = self.update(name, "2.2.0")
            self.assertEqual(proc.returncode, 1, name + proc.stdout + proc.stderr)
            self.assertIn("KSP 2.0.21-1.0.28", proc.stdout, name)
            self.assertEqual({rel: (root / rel).read_text() for rel in files}, before, name)

    def test_ksp2_and_release_vs_prerelease(self):
        root = self.project("ksp2", {"gradle/libs.versions.toml": '[versions]\nkotlin = "2.2.0"\nksp = "2.2.0-2.0.2"\n'})
        proc = self.update("ksp2", "2.2.0-RC2")
        self.assertIn("отстающих нет", proc.stdout)
        proc = self.update("ksp2", "2.2.10")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('kotlin = "2.2.10"', (root / "gradle/libs.versions.toml").read_text())


if __name__ == "__main__":
    unittest.main()
