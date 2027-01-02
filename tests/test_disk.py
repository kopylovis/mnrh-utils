import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libexec/mnrh"))
import disk
import disktools as dt
import exclusions
import mnrhlib
import snapshots


class DiskTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.dev = self.root / "Developer"
        self.dev.mkdir()
        self.local = patch.object(snapshots, "local_snapshots", return_value=[])
        self.local.start()
        self.addCleanup(self.local.stop)
        capacity = patch.object(dt, "measure", return_value=dt.Space(500_000_000_000, 10_000_000_000, None))
        self.capacity = capacity.start()
        self.addCleanup(capacity.stop)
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

    def test_marked_folder_stays_empty_with_its_mark(self):
        outside = self.write("important/data")
        for name in ("marked", "plain"):
            self.write(f"Developer/{name}/lib/a")
            self.write(f"Developer/{name}/.hidden")
            (self.dev / name / "link").symlink_to(outside.parent)
        marked, plain = self.dev / "marked", self.dev / "plain"
        exclusions.mark(str(marked))
        disk.remove(disk.Item(disk.SAFE, "build", [str(marked), str(plain)]))
        self.assertEqual(list(marked.iterdir()), [])
        self.assertTrue(exclusions.marked(str(marked)))
        self.assertFalse(plain.exists())
        self.assertTrue(outside.exists())
        disk.items = [disk.Item(disk.SAFE, "build", [str(marked)])]
        disk.measure_items(scoped=True)
        self.assertEqual(disk.items, [])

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
        self.capacity.side_effect = [dt.Space(500_000_000_000, 10_000_000_000, 62_000_000_000),
                                     dt.Space(500_000_000_000, 11_000_000_000, 64_500_000_000)]
        with redirect_stdout(out):
            pending = disk.plan(items)
            self.assertTrue(data.exists())
            self.assertEqual(disk.run_cleanup(pending), 0)
        self.assertFalse(data.exists())
        self.assertTrue(keep.exists())
        self.assertTrue((self.root / ".Trash/item").exists())
        for text in ("Всего к удалению  0.01 ГБ", "в Корзину  2.00 ГБ", "10.00 ГБ из 500.00 ГБ",
                     "11.00 ГБ из 500.00 ГБ", "+1.00 ГБ", "62.00 ГБ", "64.50 ГБ", "+2.50 ГБ"):
            self.assertIn(text, out.getvalue())

    def test_cleanup_warns_about_retained_paths(self):
        path = self.write("cache/remove")
        item = disk.Item(disk.SAFE, "cache", [str(path)], size=6000000)
        snap = snapshots.Snapshot("fixture", "test", "01.01.2026 15:30:00", True)
        out = io.StringIO()
        with patch.object(snapshots, "local_snapshots", return_value=[snap]), \
                patch.object(snapshots, "matching_snapshot", return_value=snap) as match, \
                patch.object(snapshots, "delete_one") as delete, patch.object(snapshots, "offer", return_value=0) as offer, \
                redirect_stdout(out):
            self.assertEqual(disk.run_cleanup(disk.plan([item])), 0)
            match.assert_called_once_with([snap], [str(path)])
            delete.assert_not_called()
            offer.assert_not_called()
            again = disk.Item(disk.SAFE, "cache", [str(self.write("cache/again"))], size=6000000)
            self.assertEqual(disk.run_cleanup([again], ask=True), 0)
            offer.assert_called_once_with([snap])
        self.assertFalse(path.exists())
        self.assertIn("удерживать блоки", out.getvalue())
        self.assertIn(snap.date, out.getvalue())
        self.assertIn("нет оценки", out.getvalue())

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

    def test_go_cache_keeps_top_folder(self):
        cache = self.root / "go-build"
        for name in ("README", "trim.txt", "log.txt", "0a/obj-d", "ff/obj-d"):
            self.write(cache / name)
        go = self.write("bin/go", f'#!/bin/sh\n[ "$1 $2" = "clean -cache" ] && rm -rf "{cache}"/??\n'.encode())
        go.chmod(0o755)
        with patch.object(disk.shutil, "which", side_effect=lambda name: str(go) if name == "go" else None), \
                patch.object(disk, "run", return_value=f"{cache}\n"), patch.object(disk, "find_traces", return_value=[]):
            disk.scan_dev_caches()
        item = next(it for it in disk.items if it.label == "Go: кеш сборки")
        disk.remove(item)
        self.assertTrue((cache / "README").exists())
        self.write(cache / "1b/obj-d")
        with self.assertRaises(OSError):
            dt.check_go_cache(str(cache))
        with self.assertRaises(OSError):
            dt.check_absent(str(cache))

    def test_derived_data_idle_from_contents_and_xcode_guard(self):
        derived = self.root / "Library/Developer/Xcode/DerivedData"
        old = time.time() - 30 * 86400
        for name in ("Active-abcdefghijklmnopqrstuvwxyzab", "Stale-abcdefghijklmnopqrstuvwxyzab"):
            for part in ("info.plist", "Build/Intermediates.noindex/x", "Logs/Build/a.xcactivitylog"):
                self.write(derived / name / part)
            for root, dirs, files in os.walk(derived / name, topdown=False):
                for entry in dirs + files + [""]:
                    os.utime(os.path.join(root, entry), (old, old))
        log = derived / "Active-abcdefghijklmnopqrstuvwxyzab/Logs/Build"
        os.utime(log, None)
        os.utime(derived / "Active-abcdefghijklmnopqrstuvwxyzab", (old, old))
        disk.scan_simple_caches()
        parts = {it.label.split(",")[0]: it for it in disk.items if it.group == "Xcode DerivedData"}
        self.assertFalse(parts["Active"].marked)
        self.assertTrue(parts["Stale"].marked)
        self.assertTrue(all(it.app == "Xcode" for it in parts.values()))

    def test_device_support_keeps_newest_os_for_every_model(self):
        base = self.root / "Library/Developer/Xcode/iOS DeviceSupport"
        watch = self.root / "Library/Developer/Xcode/watchOS DeviceSupport"
        old = time.time() - 30 * 86400
        names = {"iPhone18,1 26.6.2 (23G90)": False, "iPhone9,1 26.6.2 (23G90)": False, "iPad8,1 26.6 (23G80)": True,
                 "iPhone18,1 18.7 (22H20)": True, "17.0 (21A329) arm64e": True, "Recent 18.0 (22A1)": False,
                 "unknown": False}
        for name in names:
            folder = base / name
            folder.mkdir(parents=True)
            if not name.startswith("Recent"):
                os.utime(folder, (old, old))
        (watch / "Watch7,1 11.0 (22R1)").mkdir(parents=True)
        self.assertEqual({Path(p).name for p in disk.stale_device_support(list(map(str, base.iterdir())))},
                         {name for name, stale in names.items() if stale})
        self.assertEqual(disk.os_version("iPhone18,1 26.0 (23A1)"), disk.os_version("26 (23A2)"))
        with patch.object(disk, "scan_sim_data", side_effect=OSError("нет simctl")), redirect_stdout(io.StringIO()):
            disk.scan_simulators()
        self.assertEqual([it.label for it in disk.items], ["символы старых версий iOS для отладки на устройстве"])
        self.assertEqual(len(disk.items[0].paths), 3)

    def test_top_counts_chrome_clones_once(self):
        app = self.write("app/framework", os.urandom(16384))
        first = self.write("tmp/X/clones/a/framework", app.read_bytes())
        second = self.write("tmp/X/clones/b/framework", app.read_bytes())
        extra = self.write("tmp/X/clones/b/extra", os.urandom(32768))
        root = str(first.parents[1])
        parent = str(first.parents[3])
        size = extra.stat().st_blocks * 512
        with patch.object(disk, "CHROME_CLONES", root), patch.object(disk, "CHROME", str(app.parent)), \
                patch.object(dt, "clone_id", return_value=123), redirect_stdout(io.StringIO()):
            with patch.object(disk, "du_local", return_value=42) as du:
                self.assertEqual(disk.top_sizes([parent]), {parent: 42 + size})
                du.assert_called_once_with(parent, ignore="clones")
            self.assertEqual(disk.top_sizes([root]), {root: size})
            self.assertEqual(disk.top_sizes(disk.children(root)),
                             {str(first.parent): 0, str(second.parent): size})
            with patch.object(disk, "CHROME", str(self.root / "absent")):
                self.assertEqual(disk.top_sizes([root])[root], size + first.stat().st_blocks * 512)

    def test_estimate_survives_a_clone_that_disappears(self):
        kept = self.write("clones/a/file", os.urandom(16384))
        gone = self.write("clones/b/file", os.urandom(16384))
        size = kept.stat().st_blocks * 512
        real = os.lstat

        def lstat(path, *args, **kw):
            if os.fspath(path) == str(gone):
                raise FileNotFoundError(path)
            return real(path, *args, **kw)

        root = str(kept.parents[1])
        with patch.object(os, "lstat", lstat):
            self.assertEqual(dt.estimate([root]), size)
        with patch.object(os, "lstat", side_effect=PermissionError), self.assertRaises(PermissionError):
            dt.estimate([str(kept)])

    def test_top_unreadable_clones_are_not_replaced_by_raw_sizes(self):
        root = str(self.write("tmp/X/clones/file").parent)
        out = io.StringIO()
        with patch.object(disk, "CHROME_CLONES", root), patch.object(dt, "estimate_groups", side_effect=OSError), \
                patch.object(disk, "du_local", return_value=17), redirect_stdout(out):
            self.assertEqual(disk.top_sizes([str(self.root)]), {str(self.root): 17})
        self.assertIn("не включён", out.getvalue())

    def test_top_folder_named_like_number(self):
        self.write("2024/big", os.urandom(3 * 1048576))
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.root)
        calls = []
        real = disk.run
        for argv in (["top", "2024"], ["top", "-n", "3", "2024"]):
            out = io.StringIO()
            with patch.object(disk, "args", argv), redirect_stdout(out), \
                    patch.object(disk, "run", side_effect=lambda cmd, *a, **k: calls.append(cmd) or real(cmd, *a, **k)):
                disk.disk_top()
            self.assertIn("/2024, считаю", out.getvalue())
            self.assertIn("big", out.getvalue())
        self.assertTrue(calls and all(cmd[:2] == ["du", "-skx"] for cmd in calls))

    def test_overlapping_items_counted_once(self):
        old = time.time() - 90 * 86400
        downloads = self.root / "Downloads"
        downloads.mkdir()
        for name in ("run.ktrace", "Run.trace/data.bin", "video.mov"):
            path = self.write(downloads / name, b"")
            os.truncate(path, disk.FILE_MIN)
        with patch.object(disk, "last_used", return_value=old), patch.object(disk, "TRACE_SPOTS", [(str(downloads), 2)]):
            disk.add(disk.REVIEW, "traces", disk.find_traces())
            disk.scan_downloads()
        files = [it.paths for it in disk.items if it.group]
        self.assertEqual(files, [[str(downloads / "video.mov")]])

        avds = self.root / ".android/avd"
        for name in ("Idle", "Fresh"):
            self.write(avds / f"{name}.avd/userdata-qemu.img")
            self.write(avds / f"{name}.avd/config.ini", b"image.sysdir.1=system-images/android-36/google_apis/arm64-v8a/\n")
            self.write(avds / f"{name}.ini", f"path={avds / name}.avd\n".encode())
        for path in [*(avds / "Idle.avd").iterdir(), avds / "Idle.avd"]:
            os.utime(path, (old, old))
        disk.items.clear()
        with patch.object(disk, "du_bytes", return_value=disk.BIG), patch.object(disk, "android_sdk", return_value=None):
            disk.scan_avds()
        self.assertEqual(sorted(it.label.split(",")[0].split(":")[0] for it in disk.items), ["Idle", "эмулятор Fresh"])

        folder = self.write("cache/inner/file").parent.parent
        items = [disk.Item(disk.SAFE, "whole", [str(folder)], size=2000),
                 disk.Item(disk.REVIEW, "inner", [str(folder / "inner")], size=1000, group="downloads",
                           action=lambda: disk.to_trash(str(folder / "inner")))]
        disk.TO_TRASH.add("downloads")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(disk.run_cleanup(items), 0)
        self.assertIn("уже удалено", out.getvalue())
        self.assertNotIn("В Корзине", out.getvalue())

    def test_agentmeister_caches(self):
        for path in ("Library/Caches/agentmeister/Browser/chrome/a", ".cache/agentmeister/sessions-index/a",
                     ".cache/agentmeister/app-state/a", ".cache/agentmeister/logs/s/a.log", ".cache/agentmeister/shots/a.png",
                     ".cache/agentmeister/remote/uploads/a", ".cache/agentmeister/slim-backup/new.jsonl.gz",
                     ".cache/mnrh/slim-backup/old.jsonl.gz", ".cache/other/a"):
            self.write(path)
        with patch.object(disk, "du_bytes", return_value=disk.CACHE_MIN):
            disk.scan_app_caches()
        found = {it.label: {os.path.relpath(p, self.root) for p in it.paths} for it in disk.items}
        self.assertEqual(found, {
            "кеш other": {".cache/other"},
            "кеш браузера Agentmeister": {"Library/Caches/agentmeister/Browser"},
            "кеш Agentmeister: индекс и список сессий": {".cache/agentmeister/sessions-index", ".cache/agentmeister/app-state"},
            "резервные копии agentmeister sessions slim": {".cache/agentmeister/slim-backup/new.jsonl.gz",
                                                             ".cache/mnrh/slim-backup/old.jsonl.gz"}})
        self.assertTrue(all(it.level == disk.REVIEW and not it.marked for it in disk.items))
        disk.items.clear()
        disk.covered.clear()
        with patch.object(disk, "du_bytes", return_value=disk.CACHE_MIN // 2 - 1):
            disk.scan_app_caches()
        self.assertEqual([it.label for it in disk.items], ["резервные копии agentmeister sessions slim"])


if __name__ == "__main__":
    unittest.main()
