import os
import sys
import tempfile
import unittest
from pathlib import Path

OUTDATED = Path(__file__).resolve().parents[1] / "libexec/mnrh/outdated.py"
# Только определения: проверки с сетью запускаются ниже этой строки.
SOURCE = OUTDATED.read_text().split('\nprint("Проверяю обновления', 1)[0]
OLD_XML = "Warning: This version only understands SDK XML versions up to 3 but an SDK XML file of version 4 was encountered."


class CmdlineToolsTests(unittest.TestCase):
    def android(self, folders, output="Installed packages:\n"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        sdk = Path(tmp.name)
        for name, revision in folders.items():
            tool = sdk / "cmdline-tools" / name / "bin/sdkmanager"
            tool.parent.mkdir(parents=True)
            tool.write_text(f"#!/bin/sh\necho {name} >&2\ncat <<'EOF'\n{output}\nEOF\n")
            tool.chmod(0o755)
            if revision:
                (sdk / "cmdline-tools" / name / "source.properties").write_text(
                    f"Pkg.Path=cmdline-tools;{name}\nPkg.Revision={revision}\n")
        old = {k: os.environ.get(k) for k in ("ANDROID_HOME", "ANDROID_SDK_ROOT")}
        os.environ.pop("ANDROID_HOME", None)
        os.environ["ANDROID_SDK_ROOT"] = str(sdk)
        try:
            namespace = {"__file__": str(OUTDATED), "__name__": "outdated"}
            sys.argv = [str(OUTDATED)]
            exec(compile(SOURCE, str(OUTDATED), "exec"), namespace)
            return namespace["android"]()
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_versioned_folder_is_not_outdated(self):
        info = self.android({"19.0": "19.0", "bootstrap": "10.0"})
        self.assertEqual(info["tools"], "19.0")
        self.assertFalse(info["old_tools"])

    def test_latest_preferred_and_old_xml_detected(self):
        self.assertEqual(self.android({"latest": "16.0", "19.0": "19.0"})["tools"], "16.0")
        info = self.android({"bootstrap": "10.0"}, OLD_XML)
        self.assertEqual(info["tools"], "10.0")
        self.assertTrue(info["old_tools"])


if __name__ == "__main__":
    unittest.main()
