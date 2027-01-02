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
import tempcheck
import tempview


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

    def test_temp_inventory_counts_files_once_and_skips_links(self):
        apk = self.write("pad/build/app.apk", os.urandom(16384))
        root = self.root / "pad"
        os.link(apk, root / "build/copy.apk")
        (root / ".git").mkdir()
        (root / "link").symlink_to(self.dev, target_is_directory=True)
        self.write("Developer/private", os.urandom(16384))
        sizes, kinds, _, repos, errors = tempview.inventory(root)
        size = apk.stat().st_blocks * 512
        self.assertEqual((dict(sizes), dict(kinds)), ({"build": size}, {".apk": size}))
        self.assertEqual((repos, errors), (1, 0))

    def test_temp_usage_checks_path_boundaries_and_failure(self):
        base = "/private/tmp/123/scratchpad"
        output = (b"p42\0cadb\0\nfcwd\0n/tmp/123/scratchpad/build\0\n"
                  b"f4\0n/private/tmp/123/scratchpad2/file\0\nf5\0n//\0")
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output)):
            self.assertEqual(tempview.usage({base})[base], {("adb", "42", "рабочая папка", "build")})
        with patch.object(subprocess, "run", side_effect=OSError):
            self.assertIsNone(tempview.usage({base}))

    def test_temp_sessions_group_subagents_and_check_process(self):
        path = f"/private/tmp/claude-{os.getuid()}/s/123/scratchpad"
        data = (path + "/one " + path + "/two").encode()
        self.write(".claude/projects/project/example.jsonl", data)
        self.write(".claude/projects/project/example/subagents/agent.jsonl", data)
        self.write(".claude/projects/project/other.jsonl", (path + "2").encode())
        self.write(".claude/sessions/42.json", b'{"pid":42,"sessionId":"example"}')
        ps = subprocess.CompletedProcess([], 0, b" 42 /bin/claude\n 43 /bin/other\n")
        with patch.object(subprocess, "run", return_value=ps):
            hits, live, errors = tempview.references(self.root, {path})
        self.assertEqual((hits[path], live, errors), ({"example"}, {"example"}, 0))

    def test_temp_default_skips_sessions_and_refuses_deletion(self):
        self.write("pad/.git/HEAD")
        output = io.StringIO()
        with patch.object(tempview, "references") as refs, patch.object(tempview, "usage", return_value=None):
            with redirect_stdout(output):
                tempview.show([(str(self.root), [str(self.root / "pad")])], disk.human, self.root)
            refs.assert_not_called()
        self.assertIn("Не удалось проверить открытые файлы", output.getvalue())
        self.assertIn(".git", output.getvalue())
        for option in ("-y", "--apply", "clean"):
            with patch.object(disk, "args", ["temp", option]), self.assertRaises(SystemExit):
                disk.main()
        self.assertTrue((self.root / "pad/.git/HEAD").exists())

    def test_temp_compare_bytes_renames_links_and_exclusions(self):
        pad = self.root / "pad"
        self.write("pad/source.txt", b"alpha")
        self.write("pad/other", b"bravo")
        self.write("Developer/source.txt", b"delta")
        self.write("Developer/renamed", b"alpha")
        self.write("Developer/build/other", b"bravo")
        self.write("Developer/remove/other", b"bravo")
        (self.dev / "alias").symlink_to(pad / "other")
        (pad / "alias").symlink_to(self.dev, target_is_directory=True)
        index = tempcheck.Projects(self.dev, [pad, self.dev / "remove"])
        report = tempcheck.inspect(str(pad), index)
        self.assertEqual(report.count, {"found": 1, "missing": 1})
        self.assertEqual(report.size, {"found": 5, "missing": 5})
        self.assertEqual(report.special, 1)
        self.assertTrue(report.reason())
        self.assertIn("renamed", report.examples["found"][0][1])
        self.assertEqual(tempcheck.inspect(str(pad), tempcheck.Projects(pad, [pad])).count["found"], 0)

    def test_temp_protects_unknown_and_changed_copy(self):
        f = self.write("pad/file", b"first")
        g = self.write("Developer/file", b"first")
        index = tempcheck.Projects(self.dev, [f.parent])
        def reason():
            return tempcheck.inspect(str(f.parent), index, guard=True).reason()
        self.assertFalse(reason())
        g.write_bytes(b"other")
        self.assertTrue(reason())
        with patch.object(tempcheck, "digest", side_effect=OSError):
            self.assertTrue(reason())
        (f.parent / ".git").mkdir()
        self.assertTrue(tempcheck.inspect(str(f.parent), tempcheck.Projects(self.dev, []), guard=True).reason())

    def test_temp_git_local_worktree_staged_new_and_disabled_filter(self):
        f = self.write("Developer/main/tracked")
        self.git("init", "-q")
        self.git("add", "tracked")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
                 "commit", "-qm", "test")
        repo = str(f.parent)
        self.assertEqual(tempcheck.git_state(repo), {"local"})
        self.git("update-ref", "refs/remotes/origin/test", "HEAD")
        self.assertEqual(tempcheck.git_state(repo), set())
        other = self.root / "linked"
        self.git("worktree", "add", "--detach", str(other))
        self.assertEqual(tempcheck.git_state(str(other)), set())
        self.write("Developer/main/new")
        f.write_bytes(b"edited")
        self.assertEqual(tempcheck.git_state(repo), {"tracked", "new"})
        self.git("add", "tracked")
        self.assertEqual(tempcheck.git_state(repo), {"tracked", "new"})
        self.git("config", "filter.test.clean", "false")
        self.assertEqual(tempcheck.git_state(repo), {"unknown"})
        self.assertEqual(tempcheck.git_state(str(self.root)), {"unknown"})

    def test_scratchpad_manual_plan_rechecks_and_trashes_only_matching_folder(self):
        f = self.write("123/scratchpad/data")
        copy = self.write("Developer/copied")
        path = str(f.parent)
        groups = [("Claude", str(self.root), [path])]
        with patch.object(disk, "temp_candidates", return_value=groups), patch.object(dt, "stale_temp", return_value=True), \
                patch.object(dt, "open_paths", return_value=set()), patch.object(tempview, "references") as refs, \
                redirect_stdout(io.StringIO()):
            disk.scan_extra_caches()
            item = next(it for it in disk.items if path in it.paths)
            item.size = 3
            self.assertEqual(item.level, disk.REVIEW)
            self.assertFalse(item.marked)
            for refs.return_value in (({}, None, 0), ({}, set(), 1), ({path: {"live"}}, {"live"}, 0)):
                self.assertEqual(disk.plan([item]), [])
            refs.return_value = {}, set(), 0
            self.assertEqual(disk.plan([item]), [item])
            copy.write_bytes(b"xyz")
            self.assertEqual(disk.run_cleanup([item]), 1)
            self.assertTrue(f.exists())
            copy.write_bytes(f.read_bytes())
            with patch.object(dt, "open_paths", side_effect=[set(), {str(f)}]):
                self.assertEqual(disk.plan([item]), [])
            self.assertEqual(disk.run_cleanup([item]), 0)
            self.assertEqual((self.root / ".Trash/scratchpad-123/data").read_bytes(), b"abc")
            self.assertTrue(copy.exists())

    def test_temp_check_is_read_only_and_sessions_are_optional(self):
        f = self.write("123/scratchpad/small")
        groups = [(str(self.root), [str(f.parent)])]
        with patch.object(disk, "temporary_groups", return_value=groups), patch.object(disk, "args", ["temp", "--check"]), \
                patch.object(tempview, "usage", return_value={}), patch.object(tempview, "references") as refs, \
                redirect_stdout(io.StringIO()) as out:
            disk.main()
            refs.assert_not_called()
        self.assertIn("Копия не найдена · файлов 1", out.getvalue())
        self.assertTrue(f.exists())

    def test_temporary_audit_separates_busy_and_unknown(self):
        path = self.write("session/data", os.urandom(2 * 1048576))
        groups = [("session", str(self.root), [str(path.parent)])]
        with patch.object(disk, "temp_candidates", return_value=groups):
            for opened, note in [(None, "неизвестна"), ({str(path)}, "есть открытые"), (set(), "свежие")]:
                out = io.StringIO()
                with patch.object(dt, "open_paths", return_value=opened), redirect_stdout(out):
                    disk.audit_temporary()
                self.assertIn(note, out.getvalue())
                self.assertFalse(disk.items)
            old = time.time() - 172800
            for entry in (path, path.parent):
                os.utime(entry, (old, old))
            with patch.object(dt, "open_paths", return_value=set()), redirect_stdout(io.StringIO()) as out:
                disk.audit_temporary()
            self.assertIn("старше суток", out.getvalue())
            self.assertTrue(path.exists())
            self.assertFalse(disk.items)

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
