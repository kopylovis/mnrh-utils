import os
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "libexec/mnrh/lib"))
os.environ["MNRH_ICONS"] = "emoji"
import menu


def frame(text):
    """Строки кадра без цвета: последнее перемещение курсора к началу и стирание отбрасываются."""
    return [menu.ANSI.sub("", line) for line in text.split("\r\n")]


class Pipe:
    def __init__(self, test):
        self.r, self.w = os.pipe()
        test.addCleanup(os.close, self.r)
        test.addCleanup(os.close, self.w)

    def read(self):
        data = b""
        while menu.select.select([self.r], [], [], 0)[0]:
            data += os.read(self.r, 1 << 20)
        return data.decode()


class PlainMenu(unittest.TestCase):
    def draw(self, items, title, sel, rows, cols):
        pipe = Pipe(self)
        m = menu.Menu(pipe.w, items, title, "", 1, sel)
        with patch.object(menu.Menu, "size", return_value=(rows, cols)):
            m.draw()
        return m, frame(pipe.read())

    def test_fits_screen(self):
        items = [(None, "Группа")] + [(f"cmd{i}", f"команда {i}") for i in range(40)]
        for rows in (10, 14, 24):
            for sel in (0, 20, 40):
                m, lines = self.draw(items, "Заголовок", sel, rows, 40)
                self.assertLessEqual(len(lines), rows, (rows, sel))
                self.assertEqual(m.drawn, len(lines))

    def test_long_title_and_items(self):
        items = [(f"k{i}", "🔑" * 40) for i in range(3)]
        _, lines = self.draw(items, "Очень длинный заголовок " * 10, 1, 24, 40)
        for line in lines:
            self.assertLess(menu.width(line), 40, line)


class FramedCursor(unittest.TestCase):
    def test_cursor_after_text(self):
        pipe = Pipe(self)
        screen = type("S", (), {"fd": pipe.w})()
        out = menu.Output()
        out.feed("первая\nВведите имя: ")
        menu.draw_output(screen, out, "mnrh test", running=True)
        text = pipe.read()
        m = list(re.finditer(r"\x1b\[(\d+);(\d+)H", text))[-1]
        pos, row, col = m.start(), int(m.group(1)), int(m.group(2))
        lines = frame(text[:pos].replace("\x1b[K", "").replace("\x1b[J", "").replace("\x1b[H", ""))
        line = lines[row - 1]
        start = line.index("Введите")
        # колонки CSI с 1: курсор сразу за последним символом вывода
        self.assertEqual(col, start + 1 + menu.width("Введите имя: "))


if __name__ == "__main__":
    unittest.main()
