import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "libexec/mnrh/lib"))
import launcher


class FakeScreen:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = []

    def ask(self, question, title="", note=()):
        self.asked.append(question)
        return self.answers.pop(0)


class Ask(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(launcher.ask("status -a", FakeScreen()), ["status", "-a"])

    def test_ports(self):
        screen = FakeScreen("8080 ")
        self.assertEqual(launcher.ask("kill <порт>", screen), ["kill", "8080"])
        self.assertEqual(screen.asked, ["порт"])
        self.assertEqual(launcher.ask("kill <порт>", FakeScreen(" 3000, 8080  5173,")),
                         ["kill", "3000", "8080", "5173"])

    def test_names(self):
        self.assertEqual(launcher.ask("off <имя>", FakeScreen(" Telegram ")), ["off", "Telegram"])
        self.assertEqual(launcher.ask("<Приложение>", FakeScreen("Visual Studio Code ")), ["Visual Studio Code"])

    def test_video_path(self):
        registry = ROOT / "share/mnrh/commands.tsv"
        actions = launcher.load(registry, "video")[0][3]
        path = "/tmp/Моя запись.mov"
        for value in (path, f"'{path}'", r"/tmp/Моя\ запись.mov "):
            self.assertEqual(launcher.ask(actions[0][0], FakeScreen(value)), [path])
            self.assertEqual(launcher.ask(actions[1][0], FakeScreen(value)), ["--crf", "28", path])
        self.assertIsNone(launcher.ask(actions[0][0], FakeScreen(None)))

    def test_empty(self):
        for value in ("", "   ", None):
            self.assertIsNone(launcher.ask("kill <порт>", FakeScreen(value)))


if __name__ == "__main__":
    unittest.main()
