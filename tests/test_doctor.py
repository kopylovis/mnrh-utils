import sys
import unittest
from pathlib import Path

DOCTOR = Path(__file__).resolve().parents[1] / "libexec/mnrh/doctor.py"
# Только определения: проверки системы запускаются ниже этой строки.
SOURCE = DOCTOR.read_text().split("\nfor fn in (check_disk", 1)[0]
sys.argv = [str(DOCTOR)]
doctor = {"__file__": str(DOCTOR), "__name__": "doctor"}
exec(compile(SOURCE, str(DOCTOR), "exec"), doctor)

NETSTAT = """Active Internet connections (including servers)
Proto Recv-Q Send-Q  Local Address          Foreign Address        (state)    
tcp4       0      0  127.0.0.1.3945         *.*                    LISTEN     
tcp4       0      0  *.22                   *.*                    LISTEN     
tcp6       0      0  *.5900                 *.*                    LISTEN     
tcp6       0      0  ::1.445                *.*                    LISTEN     
tcp4       0      0  192.168.1.5.548        17.1.1.1.443           ESTABLISHED
"""
CUSTOM = """System Integrity Protection status: unknown (Custom Configuration).

Configuration:
\tApple Internal: disabled
\tKext Signing: enabled
\tFilesystem Protections: disabled
\tDebugging Restrictions: enabled

This is an unsupported configuration, likely to break in the future and leave your machine in an unknown state.
"""


class DoctorTests(unittest.TestCase):
    def test_open_ports(self):
        self.assertEqual(doctor["open_ports"](NETSTAT), {"22", "5900"})

    def test_sip(self):
        sip = doctor["sip_state"]
        self.assertEqual(sip("System Integrity Protection status: enabled.\n"), ("ok", "SIP включён"))
        self.assertEqual(sip("System Integrity Protection status: disabled.\n")[0], "bad")
        level, text = sip(CUSTOM)
        self.assertEqual(level, "warn")
        self.assertIn("Filesystem Protections", text)
        self.assertNotIn("Apple Internal", text)
        self.assertEqual(sip("System Integrity Protection status: enabled (Custom Configuration).\n")[0], "warn")
        self.assertIsNone(sip(""))


if __name__ == "__main__":
    unittest.main()
