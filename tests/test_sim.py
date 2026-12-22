import sys
import unittest
from pathlib import Path

SIM = Path(__file__).resolve().parents[1] / "libexec/mnrh/sim.py"
# Только определения: команда запускается ниже этой строки.
SOURCE = SIM.read_text().split("\ntry:\n    if cmd ==", 1)[0]
sys.path.insert(0, str(SIM.parent))
sys.argv = [str(SIM)]
sim = {"__file__": str(SIM), "__name__": "sim"}
exec(compile(SOURCE, str(SIM), "exec"), sim)


class SimTests(unittest.TestCase):
    def test_last_used(self):
        last_used = sim["last_used"]
        self.assertEqual(last_used({"lastUsedAt": "2026-09-24T10:10:24Z"}), "2026-09-24T10:10:24Z")
        self.assertEqual(last_used({"lastBootedAt": "2025-01-02T03:04:05Z"}), "2025-01-02T03:04:05Z")
        self.assertEqual(last_used({"lastBootedAt": "2026-10-01T00:00:00Z", "lastUsedAt": "2026-09-24T10:10:24Z"}),
                         "2026-10-01T00:00:00Z")
        self.assertIsNone(last_used({"lastUsedAt": "мусор"}))
        self.assertEqual(sim["ago"](None), ("ни разу", None))
        self.assertNotEqual(sim["ago"]("2026-09-24T10:10:24Z")[0], "ни разу")


if __name__ == "__main__":
    unittest.main()
