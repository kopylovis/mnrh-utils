import io
import os
import plistlib
import runpy
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "libexec/mnrh"
sys.path.insert(0, str(CLI))
import disk
import deps
import launcher
import mnrhlib
import ntfy_alert
import ram
from swiftagent import SwiftAgent


class Audit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.dev = self.home / "Developer"
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), MNRH_PROJECTS=str(self.dev),
                        MNRH_AGENTMEISTER="/nonexistent", XDG_CONFIG_HOME=str(self.home / ".config"),
                        ANDROID_HOME=str(self.home / "sdk"), ANDROID_SDK_ROOT=str(self.home / "sdk"),
                        PATH=f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin", MNRH_NO_MENU="1",
                        PYTHONDONTWRITEBYTECODE="1")

    def stub(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)
        return path

    def cli(self, *args, success=True):
        proc = subprocess.run([ROOT / "bin/mnrh", *args], env=self.env, cwd=self.home, text=True,
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=15)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(proc.returncode == 0, success, proc.stdout + proc.stderr)
        return proc.stdout + proc.stderr

    def project(self, name):
        p = self.dev / name
        (p / "gradle").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", p], env=self.env, check=True)
        (p / ".git/info/exclude").write_text("/gradle/\n/gradlew\n/build.gradle\n")
        file = p / "gradle/libs.versions.toml"
        file.write_text('kotlin = "1.9.0"\n')
        return file

    def test_strict_scope(self):
        for tool in ("gradle", "kotlin", "build-tools"):
            for options in (["--all"], ["demo"], ["-y"], ["--typo", "-y"], ["--all", "-y", "demo"]):
                self.cli(tool, "update", *options, "--version", "2.0.0", success=False)

    def test_exact_name(self):
        a, b = self.project("demo"), self.project("demo-next")
        self.cli("kotlin", "update", "demo", "--version", "2.0.0", success=False)
        self.assertIn("1.9.0", a.read_text())
        self.cli("kotlin", "update", "demo", "-y", "--version", "2.0.0")
        self.assertIn("2.0.0", a.read_text())
        self.assertIn("1.9.0", b.read_text())
        self.cli("kotlin", "update", "dem", "-y", "--version", "3.0.0", success=False)

    def test_rollback(self):
        file = self.project("demo")
        wrapper = self.dev / "demo/gradlew"
        wrapper.write_text("#!/bin/sh\nexit 1\n")
        for mode in (0o755, 0o644):
            wrapper.chmod(mode)
            self.cli("kotlin", "update", "demo", "-y", "--version", "2.0.0", success=False)
            self.assertEqual(file.read_text(), 'kotlin = "1.9.0"\n')

    def test_disk_mode(self):
        for flags in (["status", "--apply", "-y"], ["clean", "--dry-run", "-y"], ["clean", "--typo", "-y"]):
            self.cli("disk", *flags, success=False)

    def test_gradle_tracked_and_open(self):
        project = self.project("demo").parents[1]
        (project / "build.gradle").touch()
        (project / ".gitignore").write_text("build/\n")
        folder = project / "build"
        folder.mkdir()
        file = folder / "data"
        file.touch()
        with patch.multiple(disk, HOME=str(self.home), DEV=str(self.dev), items=[], covered=set(), group_hints={}), \
                patch.object(disk, "projects", return_value=[str(project)]), \
                patch.object(disk, "project_idle_days", return_value=60):
            disk.scan_build_outputs()
            it = disk.items[0]
            self.assertTrue(it.marked)
            self.assertTrue(disk.guard_reason(it, {str(file)}))
            subprocess.run(["git", "-C", project, "add", "-f", file], check=True, env=self.env)
            self.assertTrue(disk.guard_reason(it, set()))
            disk.items.clear()
            disk.scan_build_outputs()
            self.assertEqual(disk.items, [])

    def test_avd_unknown_busy_and_exact(self):
        with patch.object(disk, "checked", side_effect=OSError()):
            self.assertTrue(disk.app_running("avd:demo"))
        with patch.object(disk, "checked", return_value="/bin/qemu qemu -avd demo.1 -x"):
            self.assertTrue(disk.app_running("avd:demo.1"))
            self.assertFalse(disk.app_running("avd:demo"))
        with patch.object(disk, "checked", return_value="/opt/bin/java java GradleWrapperMain"):
            self.assertTrue(disk.app_running("gradle"))

    def test_uninstall_exact_container(self):
        for name, bid in (("AuditExample", "org.example.audit"), ("Other", "org.example.audit.other")):
            folder = self.home / f"Applications/{name}.app/Contents"
            folder.mkdir(parents=True)
            (folder / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": bid, "CFBundleName": name}))
            (self.home / "Library/Containers" / bid).mkdir(parents=True)
        out = self.cli("uninstall", "AuditExample", "-n")
        self.assertIn("Containers/org.example.audit", out)
        self.assertNotIn("audit.other", out)
        self.stub("osascript", "exit 1")
        self.cli("uninstall", "AuditExample", "-y", success=False)
        self.assertTrue((self.home / "Library/Containers/org.example.audit").exists())

    def test_sim_confirmation_and_failure(self):
        self.stub("xcrun", """case "$*" in
'simctl list devices -j') echo '{"devices":{"id":[{"udid":"demo","isAvailable":false}]}}';;
'simctl runtime list -j') echo '{}';;
*) echo "$*" >> "$HOME/deletes"; exit 1;;
esac""")
        self.cli("sim", "clean", success=False)
        self.cli("sim", "clean", "--runtimes", "-n")
        self.assertFalse((self.home / "deletes").exists())
        self.cli("sim", "clean", "-y", success=False)
        self.assertEqual((self.home / "deletes").read_text().strip(), "simctl delete demo")

    def test_runtime_rules(self):
        rt = {str(i): {"version": str(i), "deletable": i != 2} for i in [1, 2, 3]}
        self.assertEqual([r[0] for r in disk.old_runtimes({}, rt)], ["1"])
        with patch.object(disk, "sim_inventory", return_value=({}, rt)), patch.object(disk, "checked"):
            self.assertFalse(disk.delete_sim("1", runtime=True))

    def test_errors_not_green(self):
        for tool in ("brew", "softwareupdate", "curl", "pgrep", "killall", "lsof"):
            self.stub(tool, "exit 1")
        out = self.cli("outdated", success=False)
        self.assertNotIn("Всё свежее", out)
        self.assertNotIn("Обновлений нет", out)
        self.cli("ports", success=False)
        self.cli("fix", "dock", success=False)
        self.cli("nomusic", "pause", "oops", success=False)
        self.cli("gradle", "oops", success=False)
        self.cli("sim", "oops", success=False)

    def test_version_intersection(self):
        targets = [("a", "org.example", "a", False), ("b", "org.example", "b", False)]
        with patch.object(deps, "versions_of", side_effect=[(["1.0", "2.0"], ""), (["1.0"], "")]):
            self.assertNotIn("stable", deps.check_one("shared", "1.0", targets))
        with patch.object(deps, "versions_of", return_value=([], "unavailable")):
            self.assertIn("error", deps.check_one("shared", "1.0", targets))

    def test_codex_manual_only(self):
        target = dict(id="session:1", key="session", manual=True)
        with patch.object(ram, "args", ["clean", "--sessions", "-y"]), patch.object(ram, "collect", return_value=[1]), \
                patch.object(ram, "find_targets", return_value=[target]), patch.object(ram, "stop") as stop, \
                redirect_stdout(io.StringIO()):
            ram.clean()
            stop.assert_not_called()

    def test_text_and_command(self):
        self.assertEqual(launcher.prompt("<текст>", io.StringIO(), io.StringIO("It's done")), ["It's done"])
        self.assertEqual(launcher.prompt("run <команда>", io.StringIO(), io.StringIO('echo "a b"')), ["run", "echo", "a b"])
        self.assertIsNone(launcher.prompt("run <команда>", io.StringIO(), io.StringIO("echo 'broken")))

    def test_alert_private(self):
        with patch.object(sys, "argv", ["alert", "run", "--private", "/bin/echo", "test-detail"]), \
                patch.object(ntfy_alert, "publish") as publish, redirect_stdout(io.StringIO()), \
                self.assertRaises(SystemExit) as result:
            runpy.run_path(str(CLI / "alert.py"))
        self.assertEqual(result.exception.code, 0)
        publish.assert_called_once()
        self.assertNotIn("test-detail", str(publish.call_args))

    def test_login_path_ignores_shell_integration(self):
        (self.home / ".zshrc").write_text(
            "printf '\\033]1337;RemoteHost=test\\007'\n"
            "export PATH='/usr/bin:/bin:/some folder'\n"
            "zshexit() { print done }\n")
        with patch.object(mnrhlib, "HOME", str(self.home)):
            self.assertEqual(mnrhlib.login_path(), ["/usr/bin", "/bin", "/some folder"])

    def test_path_preserves_conditionals(self):
        file = self.home / ".zshrc"
        line = 'export PATH="$HOME/missing:$PATH"\n'
        file.write_text("if [[ -n $FLAG ]]; then\n" + line + "else\n" + line + "fi\n")
        self.assertNotIn("-export", self.cli("path", "clean", "-n"))
        file.write_text(line)
        self.assertIn("-export", self.cli("path", "clean", "-n"))
        self.assertEqual(file.read_text(), line)
        self.cli("path", "clean", "-y")
        self.assertEqual(file.read_text(), "")
        self.assertEqual(next((self.home / ".config/mnrh/backup").glob("*/.zshrc")).read_text(), line)

    def test_lid_routes(self):
        self.env["MNRH_AGENTMEISTER"] = "/bin/echo"
        self.assertEqual(self.cli("sleep", "lid", "off").strip(), "lid release")
        self.assertEqual(self.cli("sleep", "lid", "setup").strip(), "lid setup")

    def test_port_signals(self):
        for force, replaced, expected in [(False, False, [signal.SIGTERM]),
                                          (True, True, [signal.SIGTERM]),
                                          (True, False, [signal.SIGTERM, signal.SIGKILL])]:
            signals = []
            calls = []

            def command(argv, **kwargs):
                if argv[0] == "lsof":
                    return "p999\ncjava\nn127.0.0.1:8123\n"
                calls.append(argv)
                pid_stamp = "new" if replaced and len(calls) >= 3 else "old"
                return f"{os.getuid()} {pid_stamp} java"

            flags = ["-f"] if force else []
            with patch.object(sys, "argv", ["ports", "kill", "8123", *flags]), \
                    patch.object(mnrhlib, "checked", side_effect=command), patch.object(mnrhlib, "run", return_value=""), \
                    patch("os.kill", side_effect=lambda pid, sig: signals.append(sig) if sig else None), \
                    patch("time.sleep"), redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as result:
                runpy.run_path(str(CLI / "ports.py"))
            self.assertEqual(signals, expected)
            self.assertNotEqual(result.exception.code, 0)

    def test_sim_stop_error(self):
        self.stub("xcrun", "exit 1")
        self.cli("sim", "status", success=False)
        self.cli("sim", "stop", success=False)

    def test_build_tools_deep_pin(self):
        self.project("demo")
        module = self.dev / "demo/a/b/c/d/e/f"
        module.mkdir(parents=True)
        for version in ("34.0.0", "35.0.0"):
            (self.home / "sdk/build-tools" / version).mkdir(parents=True)
        (module / "build.gradle.kts").write_text('android { buildToolsVersion = "34.0.0" }')
        out = self.cli("build-tools", "clean", "-n")
        self.assertIn("build-tools 35.0.0", out)
        self.assertIn("Остаются: 34.0.0", out)
        self.cli("build-tools", "update", "demo", "--version", "35.0.0", "-y", success=False)

    def test_apple_source(self):
        ok = subprocess.CompletedProcess([], 0, "", "No new software available.")
        with patch.object(mnrhlib, "result", return_value=ok):
            self.assertEqual(mnrhlib.apple_updates(), [])
            ok.stderr = ""
            with self.assertRaises(OSError):
                mnrhlib.apple_updates()

    def test_development_menu_and_direct_commands(self):
        names = {"agentmeister", "repos", "deps", "alert", "init"}
        registry = ROOT / "share/mnrh/commands.tsv"
        available = " ".join(sorted(names | {"ssh"}))
        menu = launcher.load(registry, available)
        self.assertEqual([(group, cmd) for group, cmd, *_ in menu], [("Разработка", "ssh")])
        short = self.cli("help")
        full = self.cli("help", "-a")
        for name in names:
            self.assertNotIn(name, short.split())
            self.assertIn(f"mnrh {name} ", full)
            with patch.object(launcher, "pick_action", return_value=None) as pick:
                self.assertEqual(launcher.actions(registry, name), 1)
                pick.assert_called_once()
        for name in ("todo", "shot"):
            self.assertEqual(launcher.actions(registry, name), 3)

    def test_ports_listed(self):
        self.assertIn("ports", self.cli("help"))
        for name in ("todo", "shot", "ports"):
            self.assertIn(f"mnrh {name}", self.cli("help", "-a"))

    def test_kd_without_args_lists(self):
        self.stub("ps", "exit 1")
        self.stub("top", "exit 1")
        self.cli("kd", success=False)

    def test_login_failure(self):
        self.stub("osascript", 'case "$*" in *delete*) exit 1;; *) echo "Example, /Applications/Example.app";; esac')
        self.cli("login", "off", "Example", success=False)

    def test_wifi_restores_power(self):
        calls = []

        def network(argv, **opts):
            calls.append(argv[-1])
            return "Wi-Fi Power (en0): On"

        with patch.object(sys, "argv", ["fix", "wifi"]), \
                patch.object(mnrhlib, "run", return_value="Hardware Port: Wi-Fi\nDevice: en0\n"), \
                patch.object(mnrhlib, "checked", side_effect=network), patch("time.sleep", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            runpy.run_path(str(CLI / "fix.py"))
        self.assertEqual(calls, ["en0", "off", "on", "en0"])

    def test_repos_unpublished_branch_and_fetch_failure(self):
        self.project("demo")
        self.stub("git", """shift 2
case "$1" in
  fetch) exit 1;;
  branch) echo main;;
  rev-parse) echo origin/main;;
  remote) echo origin;;
  for-each-ref) echo "unpublished tip";;
  rev-list) if test "$3" = tip; then echo 2; else echo 0; fi;;
esac""")
        out = self.cli("repos", "status")
        self.assertIn("unpublished (2)", out)
        self.assertIn("требуют внимания: 1", out)
        self.assertNotIn("всё отправлено", out)
        self.cli("repos", "--fetch", success=False)

    def test_incomplete_avd_config(self):
        avd = self.home / ".android/avd/test.avd"
        avd.mkdir(parents=True)
        sdk = self.home / "sdk"
        (sdk / "system-images/android-35/google/arm64").mkdir(parents=True)
        with patch.multiple(disk, HOME=str(self.home), items=[], covered=set(), group_hints={}), \
                patch.object(disk, "android_sdk", return_value=str(sdk)):
            disk.scan_avds()
            self.assertFalse(disk.items)

    def test_active_sim_not_erased(self):
        devices = {"rt": [{"udid": "test", "state": "Booted", "isAvailable": True}]}
        with patch.object(disk, "sim_inventory", return_value=(devices, {})), patch.object(disk, "checked") as call:
            self.assertFalse(disk.erase_device("test"))
            call.assert_not_called()

    def test_agp_ambiguous_cache(self):
        import zipfile
        self.project("demo").write_text('agp = "9.0.0"\n')
        (self.dev / "demo/build.gradle").write_text("android {\n}\n")
        jar = self.home / ".gradle/caches/modules-2/files-2.1/com.android.tools.build/builder/9.0.0/key/builder-9.0.0.jar"
        jar.parent.mkdir(parents=True)
        for version in ("34.0.0", "35.0.0"):
            (self.home / "sdk/build-tools" / version).mkdir(parents=True)
        for suffix in (b"", b"\x01\x00\x0635.0.0"):
            with zipfile.ZipFile(jar, "w") as archive:
                archive.writestr("com/android/builder/core/ToolsRevisionUtils.class", b"\x01\x00\x0634.0.0" + suffix)
            out = self.cli("build-tools", "clean", "-n")
            self.assertIn("ничего не удаляю" if suffix else "Остаются: 34.0.0", out)

    def test_restart_stale_pid(self):
        helper = SwiftAgent("scroll", "test", "example")
        with patch.object(helper, "launchctl", return_value=subprocess.CompletedProcess([], 0)), \
                patch.object(helper, "state", return_value={"pid": 7}), patch("time.sleep"):
            self.assertIsNone(helper.restart())


if __name__ == "__main__":
    unittest.main()
