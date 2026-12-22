import os
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "libexec/mnrh/lib"))
import menu


class Utf8(unittest.TestCase):
    def test_cut_utf8(self):
        text = "Привет 🔑".encode()
        self.assertEqual(menu.cut_utf8(text), 0)
        self.assertEqual(menu.cut_utf8(b""), 0)
        self.assertEqual(menu.cut_utf8("ж".encode()[:1]), 1)
        self.assertEqual(menu.cut_utf8(text[:-1]), 3)
        self.assertEqual(menu.cut_utf8(text[:-3]), 1)
        self.assertEqual(menu.cut_utf8(b"\x1b[A"), 0)

    def test_output_chunks(self):
        data = ("строка вывода " * 20 + "\n" + "\x1b[32mготово\x1b[0m\n").encode()
        for size in (1, 3, 7, 64):
            out = menu.Output()
            for i in range(0, len(data), size):
                out.feed_bytes(data[i:i + size])
            out.feed_bytes(b"", final=True)
            self.assertNotIn("\ufffd", out.plain())
            self.assertEqual(menu.ANSI.sub("", out.plain()), data.decode().rstrip("\n").replace("\x1b[32m", "")
                             .replace("\x1b[0m", ""))

    def test_output_broken_tail(self):
        out = menu.Output()
        out.feed_bytes("ок".encode() + "ж".encode()[:1])
        out.feed_bytes(b"", final=True)
        self.assertEqual(out.plain(), "ок\ufffd")

    def test_read_keys_split_letter(self):
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        data = "длинная вставка".encode()
        cut = 3  # «д» целиком и первый байт «л»
        os.write(w, data[:cut])

        def rest():
            time.sleep(0.15)
            os.write(w, data[cut:])

        t = threading.Thread(target=rest)
        t.start()
        got = menu.read_keys(r)
        t.join()
        while menu.select.select([r], [], [], 0)[0]:
            got += menu.read_keys(r)
        self.assertEqual(got, "длинная вставка")

    def test_read_keys_lone_esc(self):
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        os.write(w, b"\x1b")
        start = time.monotonic()
        self.assertEqual(menu.read_keys(r), "\x1b")
        self.assertLess(time.monotonic() - start, 0.4)


if __name__ == "__main__":
    unittest.main()
