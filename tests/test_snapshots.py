import io
import plistlib
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libexec/mnrh/lib"))
import disktools as dt
import menu
import snapshots as tm


NAME = "com.apple.TimeMachine.2026-12-20-233428.local"
UUID = "11111111-1111-1111-1111-111111111111"
ROW = dict(SnapshotName=NAME, SnapshotUUID=UUID, Purgeable=True)
SNAP = tm.Snapshot(NAME, UUID, "20.12.2026 23:34:28", True)
SPACE = dt.Space(500_000_000_000, 19_000_000_000, 75_000_000_000)


def reply(data, code=0):
    text = data if isinstance(data, str) else plistlib.dumps(data).decode()
    return subprocess.CompletedProcess([], code, text, "")


class SpaceTests(unittest.TestCase):
    def test_capacity(self):
        for proc, expected in [(reply("75000000000\n"), SPACE.available), (reply("0"), 0),
                               (reply("-1"), None), (reply("500000000001"), None),
                               (reply("123", 1), None), (reply("unknown"), None)]:
            with patch.object(dt, "result", return_value=proc), patch.object(dt.shutil, "disk_usage", return_value=SPACE):
                self.assertEqual(dt.measure(), SPACE._replace(available=expected))

    def test_separate_deltas_with_rounding_and_missing_values(self):
        before = dt.Space(494_380_000_000, 18_026_000_000, 75_000_000_000)
        after = dt.Space(before.total, 19_234_000_000, 74_500_000_000)
        report = dt.space_report(before, after)
        for value in ("18.03", "19.23", "+1.21", "-0.50", "74.50"):
            self.assertIn(value, report)
        report = dt.space_report(before, after._replace(available=None))
        self.assertIn("нет данных", report)
        self.assertNotIn("-75.00", report)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        proc = patch.object(tm, "result", side_effect=AssertionError("unexpected external command"))
        self.result = proc.start()
        self.addCleanup(proc.stop)
        self.output = io.StringIO()
        stream = redirect_stdout(self.output)
        stream.__enter__()
        self.addCleanup(stream.__exit__, None, None, None)

    def test_only_local_time_machine(self):
        rows = [ROW, dict(ROW, SnapshotName="com.apple.os.update-111"),
                dict(ROW, SnapshotName=NAME + ".other"), dict(ROW, SnapshotName="other")]
        self.result.side_effect = [reply({"Snapshots": rows}), reply({"Snapshots": []}),
                                   reply("not plist"), reply({"Snapshots": [dict(ROW, SnapshotUUID="-")]})]
        self.assertEqual(tm.local_snapshots(), [SNAP])
        self.assertEqual(tm.local_snapshots(), [])
        self.assertIsNone(tm.local_snapshots())
        self.assertIsNone(tm.local_snapshots())

    def test_no_delete_without_safe_recheck(self):
        for current, status in [([ROW], reply({"Running": True})), ([ROW], reply("error", 1)),
                                ([ROW], reply({})), ([], None), ([dict(ROW, Purgeable=False)], None),
                                ([dict(ROW, SnapshotUUID="22222222-2222-2222-2222-222222222222")], None)]:
            self.result.side_effect = [reply({"Snapshots": current}), status]
            self.assertEqual(tm.delete_one(SNAP), 1)
        self.assertFalse(any("deleteSnapshot" in call.args[0] for call in self.result.call_args_list))

    def test_exact_target_and_verify(self):
        for returncode, remaining, expected in [(0, [], 0), (0, [ROW], 1), (1, [], 1), (0, None, 1)]:
            self.result.reset_mock()
            self.result.side_effect = [reply({"Snapshots": [ROW]}), reply({"Running": False}),
                                       reply("test", returncode), reply({"Snapshots": remaining} if remaining is not None else {})]
            self.assertEqual(tm.delete_one(SNAP), expected)
            self.assertEqual(self.result.call_args_list[2].args[0],
                             [tm.DISKUTIL, "apfs", "deleteSnapshot", dt.VOLUME, "-uuid", UUID, "-wait"])

    def test_matching_only_read_only_same_device(self):
        root = "/Volumes/com.apple.TimeMachine.localsnapshots/fixture/Data"
        base = "/dev/disk3s1 on /System/Volumes/Data (apfs, local)\n"
        for dev, mode, expected in [("disk3s1", "read-only", SNAP), ("disk4s1", "read-only", None),
                                    ("disk3s1", "local", None)]:
            self.result.side_effect = [reply(base + f"{NAME}@/dev/{dev} on {root} (apfs, local, {mode}, journaled)")]
            with patch.object(tm.os.path, "lexists", return_value=True) as exists:
                self.assertEqual(tm.matching_snapshot([SNAP], ["/Users/test/old"]), expected)
                if expected:
                    exists.assert_called_once_with(root + "/Users/test/old")
                else:
                    exists.assert_not_called()

    def test_management_confirmation(self):
        for tty, running, answers, picks, calls in [
                (False, False, [], [], 0), (True, True, [], [], 0), (True, None, [], [], 0),
                (True, False, ["exit"], [], 0), (True, False, ["pick", "back"], [0, None], 0),
                (True, False, ["pick", "delete"], [0], 1)]:
            with patch.object(tm, "local_snapshots", return_value=[SNAP]), patch.object(dt, "measure", return_value=SPACE), \
                    patch.object(tm, "backup_running", return_value=running), patch.object(tm, "delete_one", return_value=0) as delete, \
                    patch.object(sys.stdin, "isatty", return_value=tty), patch.object(sys.stdout, "isatty", return_value=tty), \
                    patch.object(menu, "choice", side_effect=answers), patch.object(menu, "pick", autospec=True, side_effect=picks):
                self.assertEqual(tm.manage(), 0)
                self.assertEqual(delete.call_count, calls)

    def test_offer_after_cleanup(self):
        kept = SNAP._replace(purgeable=False)
        for snaps, tty, running, answers, results, calls, code in [
                ([SNAP], False, False, [], [], 0, 0), ([kept], True, False, [], [], 0, 0), (None, True, False, [], [], 0, 0),
                ([SNAP], True, True, [], [], 0, 0), ([SNAP], True, None, [], [], 0, 0),
                ([SNAP], True, False, ["keep"], [], 0, 0), ([SNAP, kept, SNAP], True, False, ["delete"], [0, 0], 2, 0),
                ([SNAP, SNAP], True, False, ["delete"], [1, 0], 2, 1)]:
            with patch.object(dt, "measure", return_value=SPACE), patch.object(tm, "backup_running", return_value=running), \
                    patch.object(tm, "delete_one", side_effect=results) as delete, \
                    patch.object(sys.stdin, "isatty", return_value=tty), patch.object(sys.stdout, "isatty", return_value=tty), \
                    patch.object(menu, "choice", side_effect=answers) as choice:
                self.assertEqual(tm.offer(snaps), code)
                self.assertEqual(delete.call_count, calls)
                if answers:
                    self.assertEqual((choice.call_args[0][1][0][0], choice.call_args[1]), ("keep", {"back": "keep"}))


if __name__ == "__main__":
    unittest.main()
