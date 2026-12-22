import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libexec/mnrh/lib"))
import mnrhlib

WRAPPER = "distributionUrl=https\\://services.gradle.org/distributions/gradle-{}-bin.zip\n"


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dev = Path(self.tmp.name)
        patcher = patch.object(mnrhlib, "DEV", str(self.dev))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def project(self, name, files):
        root = self.dev / name
        (root / ".git").mkdir(parents=True)
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        return str(root)

    def test_nested_gradle_wrappers(self):
        self.project("flutter_app", {"android/gradle/wrapper/gradle-wrapper.properties": WRAPPER.format("8.3"),
                                     "node_modules/lib/android/gradle/wrapper/gradle-wrapper.properties":
                                         WRAPPER.format("6.0"),
                                     "android/build/gradle/wrapper/gradle-wrapper.properties": WRAPPER.format("5.0")})
        self.project("mono", {"gradle/wrapper/gradle-wrapper.properties": WRAPPER.format("9.1.0-rc-1"),
                              "apps/mobile/android/gradle/wrapper/gradle-wrapper.properties": WRAPPER.format("8.9")})
        self.assertEqual(mnrhlib.gradle_versions_in_use(),
                         {"8.3": ["flutter_app/android"], "9.1.0-rc-1": ["mono"], "8.9": ["mono/apps/mobile/android"]})

    def test_kotlin_forms(self):
        cases = {
            "groovy_plugin": {"settings.gradle": "plugins {\n  id 'org.jetbrains.kotlin.multiplatform' version '2.4.21'\n}"},
            "groovy_dq": {"android/settings.gradle": 'id "org.jetbrains.kotlin.android" version "1.8.22" apply false'},
            "classpath_kts": {"build.gradle.kts": 'classpath("org.jetbrains.kotlin:kotlin-gradle-plugin:2.0.21")'},
            "classpath_groovy": {"build.gradle": "classpath 'org.jetbrains.kotlin:kotlin-gradle-plugin:1.9.24'"},
            "ext": {"android/build.gradle": "buildscript {\n    ext.kotlin_version = '1.7.10'\n"
                                            "    classpath \"org.jetbrains.kotlin:kotlin-gradle-plugin:$kotlin_version\"\n}"},
            "props": {"gradle.properties": "kotlin.version=2.1.0\n"},
            "toml_key": {"gradle/libs.versions.toml": '[versions]\nkotlin-gradle-plugin = "2.2.0-RC2"\n'},
            "toml_ref": {"gradle/libs.versions.toml": '[versions]\nkt = "2.3.0"\nkotlinx-coroutines = "1.8.0"\n[plugins]\n'
                                                      'kmp = { id = "org.jetbrains.kotlin.multiplatform", version.ref = "kt" }\n'},
            "toml_inline": {"gradle/deps.versions.toml": 'kgp = { module = "org.jetbrains.kotlin:kotlin-gradle-plugin", '
                                                         'version = "2.1.21" }\n'},
            "kts_mixed": {"build.gradle.kts": 'kotlin("multiplatform") version "2.1.20"\n'
                                              'kotlin("plugin.serialization") version "2.1.20"'},
        }
        expected = {"groovy_plugin": {"2.4.21"}, "groovy_dq": {"1.8.22"}, "classpath_kts": {"2.0.21"},
                    "classpath_groovy": {"1.9.24"}, "ext": {"1.7.10"}, "props": {"2.1.0"}, "toml_key": {"2.2.0-RC2"},
                    "toml_ref": {"2.3.0"}, "toml_inline": {"2.1.21"}, "kts_mixed": {"2.1.20"}}
        for name, files in cases.items():
            self.assertEqual(mnrhlib.kotlin_versions_of(self.project(name, files)), expected[name], name)
        used = mnrhlib.kotlin_versions_in_use()
        self.assertEqual(used["2.4.21"], ["groovy_plugin"])
        self.assertNotIn("1.8.0", used)

    def test_updatable_form_only_root_scripts(self):
        proj = self.project("groovy", {"build.gradle": "classpath 'org.jetbrains.kotlin:kotlin-gradle-plugin:1.9.24'"})
        self.assertIsNone(mnrhlib.kotlin_version_of(proj))


if __name__ == "__main__":
    unittest.main()
