import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "libexec/mnrh"))
import video


class Video(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.source = self.folder / "Экран 1.2.mov"
        self.target = self.source.with_suffix(".mp4")

    def cli(self, *args, env=None):
        return subprocess.run([ROOT / "bin/mnrh", "video", *args], env=env, text=True,
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=30)

    def test_existing_paths(self):
        self.target.write_bytes(b"keep")
        self.assertEqual(video.destination(self.source, None), self.folder / "Экран 1.2 (2).mp4")
        self.assertEqual(video.destination(self.target, None), self.folder / "Экран 1.2 (2).mp4")
        with self.assertRaises(ValueError):
            video.destination(self.target, self.target)
        with self.assertRaises(ValueError):
            video.destination(self.source, self.source)
        self.assertEqual(self.target.read_bytes(), b"keep")

    def test_invalid_args_and_missing_tools(self):
        self.assertNotEqual(self.cli(self.source).returncode, 0)
        self.source.write_bytes(b"source")
        for value in ("0", "52", "invalid"):
            self.assertEqual(self.cli(self.source, "--crf", value).returncode, 2)
        proc = self.cli(self.source, env=dict(os.environ, PATH="/usr/bin:/bin"))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("brew install ffmpeg", proc.stderr)
        self.assertFalse(self.target.exists())

    def test_interrupted_or_failed_conversion(self):
        self.source.write_bytes(b"source")

        def fail(cmd):
            Path(cmd[-1]).write_bytes(b"partial")
            raise KeyboardInterrupt

        with patch.object(video.shutil, "which", return_value="tool"), \
                patch.object(video, "audio_options", return_value=["-an"]), \
                patch.object(video.subprocess, "run", side_effect=fail), patch("builtins.print"):
            with self.assertRaises(KeyboardInterrupt):
                video.convert(self.source, self.target, 22)
        self.assertEqual(list(self.folder.iterdir()), [self.source])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg не установлен")
    def test_convert(self):
        for codec in ("aac", "pcm_s16le", None):
            with self.subTest(codec=codec):
                audio = ["-f", "lavfi", "-i", "sine=duration=0.25", "-c:a", codec] if codec else []
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                                "testsrc=size=127x95:duration=0.25", *audio, "-c:v", "png", self.source],
                               check=True, timeout=15)
                original = self.source.read_bytes()
                proc = self.cli(self.source, "--crf", "28")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("CRF 28", proc.stdout)
                self.assertEqual(original, self.source.read_bytes())
                streams = json.loads(subprocess.check_output(
                    ["ffprobe", "-v", "error", "-show_streams", "-of", "json", self.target]))["streams"]
                self.assertEqual([s["codec_name"] for s in streams], ["h264", "aac"] if codec else ["h264"])
                self.assertEqual((streams[0]["width"], streams[0]["height"]), (128, 96))
                self.target.unlink()


if __name__ == "__main__":
    unittest.main()
