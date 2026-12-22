import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libexec/mnrh/lib"))
from mnrhlib import GRADLE_DIST, version_key


class VersionKeyTests(unittest.TestCase):
    def test_release_above_its_prereleases(self):
        ordered = ["2.1.10", "2.1.20-dev-1234", "2.1.20-M1", "2.1.20-alpha1", "2.1.20-Beta1", "2.1.20-Beta2",
                   "2.1.20-RC", "2.1.20-RC2", "2.1.20", "2.1.21", "2.2.0-RC", "2.2.0"]
        self.assertEqual(sorted(reversed(ordered), key=version_key), ordered)
        for pre, release in [("35.0.0-rc1", "35.0.0"), ("9.1.0-rc-1", "9.1.0"), ("9.0-milestone-1", "9.0"),
                             ("3.13.0rc1", "3.13.0"), ("3.13.0a1", "3.13.0b1"), ("9.0-milestone-1", "9.0-rc-1")]:
            self.assertLess(version_key(pre), version_key(release), (pre, release))

    def test_plain_versions_and_names(self):
        self.assertLess(version_key("8.9"), version_key("8.14.3"))
        self.assertEqual(version_key("8.0"), version_key("8.0.0"))
        self.assertLess(version_key("2.33.0"), [2, 34])
        self.assertFalse(version_key("2.34") < [2, 34])
        self.assertLess(version_key("kotlin-native-prebuilt-macos-aarch64-2.1.0"),
                        version_key("kotlin-native-prebuilt-macos-aarch64-2.1.20"))
        self.assertLess(version_key("AndroidStudio2024.1"), version_key("AndroidStudio2024.2"))
        self.assertLess(version_key("22A3351"), version_key("22A3352"))
        self.assertLess(version_key("3.12.9"), version_key("3.13.0"))


class GradleDistTests(unittest.TestCase):
    def test_versions_from_wrapper_url(self):
        for url, version in [("gradle-8.14.3-bin.zip", "8.14.3"), ("gradle-9.1.0-rc-1-bin.zip", "9.1.0-rc-1"),
                             ("gradle-9.0-milestone-1-all.zip", "9.0-milestone-1"), ("gradle-8.0-all.zip", "8.0"),
                             ("gradle-8.11-20240701000000+0000-bin.zip", None)]:
            m = GRADLE_DIST.search("distributionUrl=https\\://services.gradle.org/distributions/" + url)
            self.assertEqual(m and m.group(1), version, url)


if __name__ == "__main__":
    unittest.main()
