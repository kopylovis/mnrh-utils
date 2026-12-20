import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libexec/mnrh"))
import disk
import disktools as dt
import mnrhlib


class DiskTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.dev = self.root / "Developer"
        self.dev.mkdir()
        for module, settings in [(disk, dict(HOME=str(self.root), DEV=str(self.dev), L=str(self.root / "Library"),
                                            busy={}, items=[], covered=set(), group_hints={}, TO_TRASH=set(),
                                            audit=False)),
                                 (mnrhlib, dict(DEV=str(self.dev)))]:
            active = patch.multiple(module, create=True, **settings)
            active.start()
            self.addCleanup(active.stop)

    def write(self, name, data=b"abc"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.dev / "main"), *args], check=True, capture_output=True)

    def test_builds_and_worktree(self):
        main = self.dev / "main"
        main.mkdir()
        self.git("init", "-q")
        work = self.dev / "work"
        self.git("worktree", "add", "--orphan", "-b", "fixture", str(work))
        self.write(work / ".gitignore", b"Library/\n.build/\nbuild/\n")
        for path in ["Assets/a", "ProjectSettings/ProjectVersion.txt", "app/Package.swift",
                     "ios/App.xcodeproj/project.pbxproj"]:
            self.write(work / path)
        self.assertIn(str(work), mnrhlib.projects(include_worktrees=True))
        for path in ["Library/Bee/a", "Library/PlayerDataCache/b", "Library/Private/c", "app/.build/obj",
                     "ios/build/sim/info.plist", "ios/build/sim/Build/file", "ios/build/sim/Logs/log",
                     "ios/build/release/archive.ipa", "other/.build/file"]:
            self.write(work / path)
        disk.scan_build_outputs()
        self.assertEqual({os.path.relpath(p, work) for it in disk.items for p in it.paths},
                         {"Library/Bee", "Library/PlayerDataCache", "app/.build", "ios/build/sim"})
        self.assertTrue(all(not it.marked and it.level == disk.REVIEW for it in disk.items))
        subprocess.run(["git", "-C", str(work), "add", "-f", "Library/Bee/a"], check=True)
        unity = next(it for it in disk.items if it.app == "Unity")
        self.assertTrue(disk.guard_reason(unity, set()))

    def test_updates_keep_latest_and_different_content(self):
        folder = self.root / "updates"
        for i, data in enumerate([b"abc", b"xyz", b"abc"]):
            zipfile = self.write(folder / f"UnityHubSetup-test ({i}).zip", data)
            os.utime(zipfile, (1000 + i, 1000 + i))
            self.write(zipfile.with_suffix(".extracted") / "file")
        self.assertEqual({Path(p).name for p in dt.unity_duplicates(str(folder))},
                         {"UnityHubSetup-test (0).zip", "UnityHubSetup-test (0).extracted"})

    def test_temp_and_open_files(self):
        path = self.write("scratchpad/dir/new")
        self.assertFalse(dt.stale_temp(str(path.parent)))
        old = time.time() - 172800
        for p in (path, path.parent):
            os.utime(p, (old, old))
        self.assertTrue(dt.stale_temp(str(path.parent)))
        self.assertTrue(dt.in_use([str(path.parent)], {str(path)}))
        self.assertTrue(dt.in_use([str(path.parent)], None))
        self.assertFalse(dt.in_use([str(path.parent)], {str(path.parent) + "-elsewhere"}))

    def test_links_and_outside(self):
        data = self.write("important/data")
        link = self.dev / "build"
        link.symlink_to(data.parent)
        for path in [link, link / "data", data, self.dev]:
            with self.assertRaises(ValueError):
                dt.remove_checked(str(path), [str(self.dev)])
        self.assertTrue(data.exists())

    def test_clone_estimate(self):
        first = self.write("one", os.urandom(16384))
        second = self.write("two", first.read_bytes())
        with patch.object(dt, "clone_id", return_value=123):
            self.assertEqual(dt.estimate([str(first), str(second)]), first.stat().st_blocks * 512)
        with patch.object(dt, "clone_id", return_value=None):
            self.assertEqual(dt.estimate([str(first), str(second)]),
                             (first.stat().st_blocks + second.stat().st_blocks) * 512)

    def test_confirmation_and_space(self):
        data = self.write("cache/data", os.urandom(6000000))
        keep = self.write("busy/data")
        trash = self.write("item")
        disk.TO_TRASH.add("downloads")
        items = [disk.Item(disk.SAFE, "cache", [str(data.parent)], size=6000000),
                 disk.Item(disk.REVIEW, "busy", [str(keep)], size=9000000000),
                 disk.Item(disk.REVIEW, "item", [str(trash)], size=2000000000,
                           group="downloads", action=lambda: disk.to_trash(str(trash)))]
        disk.busy[id(items[1])] = True
        out = io.StringIO()
        sizes = [SimpleNamespace(total=500000000000, free=n) for n in (10000000000, 11000000000)]
        with redirect_stdout(out), patch.object(disk.shutil, "disk_usage", side_effect=sizes):
            pending = disk.plan(items)
            self.assertTrue(data.exists())
            self.assertEqual(disk.run_cleanup(pending), 0)
        self.assertFalse(data.exists())
        self.assertTrue(keep.exists())
        self.assertTrue((self.root / ".Trash/item").exists())
        for text in ("Всего к удалению  0.01 ГБ", "в Корзину  2.00 ГБ", "10.00 ГБ из 500.00 ГБ",
                     "11.00 ГБ из 500.00 ГБ", "+1.00 ГБ"):
            self.assertIn(text, out.getvalue())

    def test_clean_y_only_marked_safe(self):
        cache = self.write("cache/item")
        app = self.write("app/.build/object")
        active = self.write("recent/build/object")
        safe = [disk.Item(disk.SAFE, "cache", [str(cache)], size=1000),
                disk.Item(disk.SAFE, "active", [str(active)], size=1000, marked=False)]
        review = [disk.Item(disk.REVIEW, "app", [str(app)], size=1000)]
        out = io.StringIO()
        with patch.multiple(disk, create=True, args=["clean", "-y"], apply=True, assume_yes=True,
                            safe=safe, review=review, scan_disk=lambda: None, run=lambda *a, **k: ""), \
                redirect_stdout(out), self.assertRaises(SystemExit) as result:
            disk.main()
        self.assertEqual(result.exception.code, 0)
        self.assertFalse(cache.exists())
        self.assertTrue(app.exists())
        self.assertTrue(active.exists())
        self.assertLess(out.getvalue().index("Всего к удалению"), out.getvalue().index("Было свободно"))

    def test_audit_cannot_apply(self):
        cache = self.write("cache/keep")
        cli = Path(disk.__file__).resolve().parent
        program = (
            "import sys; sys.path.insert(0, sys.argv.pop(1)); import disk; "
            "disk.scan_disk=lambda: None; disk.disk_audit=lambda: print('AUDIT'); "
            "disk.safe=disk.items=[disk.Item(disk.SAFE,'fixture', [disk.HOME+'/cache'],size=123)]; "
            "disk.review=[]; disk.busy={}; disk.main()"
        )
        result = subprocess.run([sys.executable, "-B", "-c", program, str(cli), "audit", "--apply", "-y"],
                                env=dict(os.environ, HOME=str(self.root)), capture_output=True, text=True, check=True)
        self.assertIn("AUDIT", result.stdout)
        self.assertTrue(cache.exists())

    def test_error_and_busy_recheck(self):
        path = self.write("busy/data")
        items = [disk.Item(disk.SAFE, "failed", [str(path.parent)]),
                 disk.Item(disk.SAFE, "external", action=lambda: False),
                 disk.Item(disk.SAFE, "active", [str(path)], app="Unity")]
        out = io.StringIO()
        with redirect_stdout(out), patch.object(disk, "app_running", side_effect=bool), \
                patch.object(dt.shutil, "rmtree", return_value=None):
            self.assertEqual(disk.run_cleanup(items), 1)
        self.assertTrue(path.exists())
        self.assertIn("пропущено 1 · ошибок 2", out.getvalue())
        self.assertNotIn("✓", out.getvalue())


if __name__ == "__main__":
    unittest.main()
