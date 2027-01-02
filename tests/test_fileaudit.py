import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libexec/mnrh/lib"))
import fileaudit


class FileAudit(unittest.TestCase):
    def test_findings_are_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            project = home / "project"
            for rel, data in [("Documents/session/silent.wav", b""),
                              ("Documents/bad.WAV", b"RIFF\x12\0\0\0WAVE"),
                              ("Documents/fine.wav", b"RIFF\x04\0\0\0WAVE"),
                              ("Music/stream.wav", b"RIFF\xff\xff\xff\xffWAVE"),
                              ("Downloads/fresh.crdownload", b""),
                              ("Library/Preferences/test.plist", b""),
                              ("project/.cache/old.tmp", b"partial")]:
                path = home / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            old = project / ".cache/old.tmp"
            os.utime(old, (10, 10))
            (home / "Downloads/link.wav").symlink_to(home / "Documents/bad.WAV")
            (home / "Desktop").symlink_to(home / "Documents")
            found, errors = fileaudit.inspect_files(str(home), [str(project)])
            self.assertEqual(errors, 0)
            self.assertCountEqual([Path(p).name for _, p in found],
                                  ["silent.wav", "bad.WAV", "test.plist", "old.tmp"])
            self.assertEqual(old.read_bytes(), b"partial")
            with patch.object(fileaudit, "issue", side_effect=PermissionError):
                self.assertGreater(fileaudit.inspect_files(str(home), [])[1], 0)


if __name__ == "__main__":
    unittest.main()
