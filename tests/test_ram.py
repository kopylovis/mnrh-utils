import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libexec/mnrh"))
import ram


JAVA = "/Applications/Android Studio.app/Contents/jbr/Contents/Home/bin/java"
GRADLE = "org.gradle.launcher.daemon.bootstrap.GradleDaemon 7.6"
STATE = dict(total=16, used=11, compressed=2, swap=1, pressure="норма", active=7, app=6, wired=3)


def row(pid, exe, args="", **kwargs):
    cmd = (exe + " " + args).rstrip()
    label, kind = ram.classify(cmd, exe)
    data = dict(pid=str(pid), ppid="1", uid=os.getuid(), age=7200, cpu=0.1, cmd=cmd, label=label,
                kind=kind, exe=exe, tty="ttys007", start="start", mem=128, cmprs=32, stable=True)
    data.update(kwargs)
    return data


class RamTests(unittest.TestCase):
    def setUp(self):
        for name, value in [("front_pid", None), ("launchd_jobs", {"70001"}),
                            ("gradle_versions_in_use", {"9.0": ["demo"]}), ("simulator_list", {}),
                            ("adb_path", None), ("memory_state", STATE)]:
            p = patch.object(ram, name, return_value=value)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)
        prevent = patch.object(ram.os, "kill", side_effect=AssertionError("unexpected signal"))
        self.kill = prevent.start()
        self.addCleanup(prevent.stop)

    def test_java_paths_and_workers(self):
        self.assertEqual(ram.classify(JAVA + " " + GRADLE)[1], "daemon")
        self.assertNotEqual(ram.classify("echo " + GRADLE)[1], "daemon")
        daemon = row(80001, JAVA, GRADLE)
        self.assertEqual(ram.find_targets([daemon])[0]["key"], "gradle")
        for main in ("GradleWorkerMain", "GradleWrapperMain", "GradleMain"):
            worker = row(80002, JAVA, main)
            self.assertEqual(ram.find_targets([daemon, worker]), [])

    def test_daemon_filter(self):
        rows = [row(80001, JAVA, GRADLE), row(80002, JAVA, "KotlinCompileDaemon"),
                row(80003, JAVA, GRADLE, cpu=32), row(80004, "/opt/node", "mcp-server.js")]
        with patch.object(ram, "args", ["clean", "--daemons", "-y"]), \
                patch.object(ram, "collect", return_value=rows), \
                patch.object(ram, "stop", return_value=0) as stop, redirect_stdout(io.StringIO()):
            self.assertEqual(ram.clean(), 0)
            stop.assert_called_once()
            self.assertCountEqual([t["key"] for t in stop.call_args.args[0]], ["gradle", "kotlin"])

    def test_busy_or_untrusted(self):
        for main, kind in [(GRADLE, "gradle"), ("KotlinCompileDaemon", "kotlin")]:
            for changes in (dict(cpu=32), dict(age=5)):
                t = ram.find_targets([row(80001, JAVA, main, **changes)])[0]
                self.assertEqual(t["key"], kind + "-busy")
                self.assertNotIn(t["key"], ram.wanted_keys())
            for proc in (row(80001, JAVA, main, uid=os.getuid()+1), row(80001, JAVA, main, stable=False),
                         row(70001, JAVA, main), row(os.getpid(), JAVA, main)):
                self.assertFalse(ram.find_targets([proc]))

    def test_flags_are_exclusive(self):
        for flag, keys in ram.FILTERS.items():
            with patch.object(ram, "args", ["clean", "-y", flag]):
                self.assertEqual(ram.wanted_keys(), keys)
        with patch.object(ram, "args", ["clean", "-y", "--sessions", "--sim"]):
            self.assertEqual(ram.wanted_keys(), {"session", "sim"})
        with patch.object(ram, "args", ["clean", "-y", "--typo"]):
            self.assertRaises(SystemExit, ram.wanted_keys)
        with patch.object(ram, "args", ["clean", "-y"]):
            self.assertEqual(ram.wanted_keys(), {"gradle", "kotlin"})

    def test_exclude_codex_services_and_active_session(self):
        for mode in ["app-server", "mcp-server", "exec", "serve"]:
            self.assertFalse(ram.find_targets([row(80001, "/opt/codex", mode, ppid="20")]))
        self.assertFalse(ram.find_targets([row(80001, "/opt/codex-code-mode-host", ppid="20")]))
        session = row(80001, "/opt/codex", ppid="20")
        active = row(80002, "/bin/bash", ppid="80001", cpu=10)
        self.assertFalse(ram.find_targets([session, active]))
        active.update(cpu=0, pid=str(os.getpid()))
        self.assertFalse(ram.find_targets([session, active]))
        self.assertEqual(ram.find_targets([session])[0]["key"], "session")

    def test_apps_and_build_tools(self):
        app = row(80001, "/Applications/Unity.app/Contents/MacOS/Unity")
        front = row(80002, "/System/Applications/Preview.app/Contents/MacOS/Preview")
        shader = row(80003, "/opt/UnityShaderCompiler", ppid="80001")
        with patch.object(ram, "bundle_info", return_value=("com.example.Unity", "Unity")):
            self.assertFalse(ram.find_targets([app, front]))
            self.front_pid.return_value = app["pid"]
            self.assertFalse(ram.find_targets([app, front]))
            self.front_pid.return_value = front["pid"]
            self.assertEqual(ram.find_targets([app, front])[0]["key"], "app")
            self.assertFalse(ram.find_targets([app, front, shader]))
        self.assertFalse(ram.find_targets([row(80005, "/opt/Unity.Licensing.Client")]))
        for exe in ("UnityShaderCompiler", "swift-frontend", "clang", "sourcekit-lsp"):
            tool = row(80004, "/opt/" + exe)
            self.assertEqual(ram.find_targets([tool])[0]["key"], "tool")
            self.assertFalse(ram.find_targets([dict(tool, ppid="55")]))

    def test_agentmeister_background_services(self):
        for script in ("libexec/agentmeister/lib/proxy.py", "libexec/agentmeister/lib/host_run.py",
                       "agentmeister-wt/remote/relay/relay.py"):
            process = row(80001, "/opt/bin/python3", "/opt/" + script)
            self.assertEqual(process["kind"], "service")
            self.assertFalse(ram.find_targets([process]))
        script = row(80001, "/opt/bin/python3", "/tmp/script.py")
        self.assertIn("script.py", ram.find_targets([script])[0]["label"])

    def test_browser_orphans_and_mcp(self):
        browser = row(80001, "/tmp/ms-playwright/chrome", "--headless")
        self.assertEqual(ram.find_targets([browser])[0]["key"], "browser")
        self.assertFalse(ram.find_targets([dict(browser, ppid="55")]))
        self.assertFalse(ram.find_targets([dict(browser, cpu=12)]))
        mcp = row(80002, "/opt/node", "mcp-server.js")
        self.assertEqual(ram.find_targets([mcp])[0]["key"], "orphan")
        self.launchd_jobs.return_value = set()
        self.assertFalse(ram.find_targets([browser, mcp]))

    def test_totals_and_audit(self):
        session = row(80001, "/opt/codex", ppid="12")
        mcp = row(80002, "/opt/node", "mcp-server.js", ppid=session["pid"])
        rows = [session, mcp]
        t = ram.find_targets(rows)[0]
        self.assertEqual(ram.totals([t, t]), (2, 256, 64))
        out = io.StringIO()
        with patch.object(ram, "collect", return_value=rows), patch.object(ram, "stop") as stop, \
                redirect_stdout(out), patch.object(ram, "args", ["audit", "-y"]):
            self.assertEqual(ram.clean(audit_only=True), 0)
            stop.assert_not_called()
        self.assertIn("MCP · Codex (CLI) · PID 80001", out.getvalue())
        self.assertIn("По умолчанию для clean -y  0 · 0.00 ГБ", out.getvalue())

    def test_unverified_devices(self):
        ios = dict(key="sim", udid="a")
        android = dict(key="emulator", serial="emulator-5554")
        self.assertFalse(ram.finished(ios, {}, None, None))
        self.assertFalse(ram.finished(ios, {}, {"a": ("Shutting Down",)}, None))
        self.assertTrue(ram.finished(ios, {}, {"a": ("Shutdown",)}, None))
        self.assertFalse(ram.finished(android, {}, None, None))
        self.assertFalse(ram.finished(android, {}, None, {"emulator-5554": "offline"}))
        self.assertTrue(ram.finished(android, {}, None, {}))

    def test_recheck_before_signal(self):
        daemon = row(80001, JAVA, GRADLE)
        t = ram.find_targets([daemon])[0]
        for change in (dict(cpu=80), dict(start="reused"), dict(uid=os.getuid()+1)):
            with patch.object(ram, "process_table", return_value={"80001": dict(daemon, **change)}):
                self.assertFalse(ram.request_stop(t))
        with patch.object(ram, "collect", return_value=[dict(daemon, cpu=80)]), redirect_stdout(io.StringIO()):
            self.assertEqual(ram.stop([t]), 0)
            self.kill.assert_not_called()
        self.assertFalse(ram.finished(t, {"80001": dict(daemon, cmd="changed")}, None, None))
        self.assertFalse(ram.finished(t, {}, None, None))

    def test_report_and_error(self):
        daemon = row(80001, JAVA, GRADLE)
        out = io.StringIO()
        self.memory_state.side_effect = [STATE, dict(STATE, used=12)]
        with patch.object(ram, "collect", return_value=[daemon]), redirect_stdout(out), \
                patch.object(ram, "request_stop", side_effect=PermissionError()):
            self.assertEqual(ram.stop(ram.find_targets([daemon])), 1)
        for text in ("ошибок 1", "5.00 ГБ из 16 ГБ", "4.00 ГБ из 16 ГБ", "-1.00 ГБ", "swap"):
            self.assertIn(text, out.getvalue())


    def test_process_gone_before_signal(self):
        daemon = row(80001, JAVA, GRADLE)
        t = ram.find_targets([daemon])[0]
        self.kill.side_effect = ProcessLookupError()
        with patch.object(ram, "process_table", return_value={"80001": daemon}), \
                patch.object(ram, "ancestors", return_value=set()):
            self.assertTrue(ram.request_stop(t))
        out = io.StringIO()
        with patch.object(ram, "collect", return_value=[daemon]), patch.object(ram, "ancestors", return_value=set()), \
                patch.object(ram, "process_table", side_effect=[{"80001": daemon}, {"1": row(1, "launchd")}]), \
                patch.object(ram.time, "sleep"), redirect_stdout(out):
            self.assertEqual(ram.stop([t]), 0)
        self.assertIn("ошибок 0", out.getvalue())


class PropsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_java_properties_syntax(self):
        file = self.dir / "gradle.properties"
        file.write_text("# note \\\nhidden=1\n  org.gradle.jvmargs = -Xmx4g \\\n    -Dfile.encoding=UTF-8\n"
                        "kotlin.daemon.jvmargs:-Xmx2g\norg.gradle.daemon.idletimeout 10800000  \na\\=b=c\n")
        self.assertEqual(ram.read_props(str(file)), {
            "hidden": "1", "org.gradle.jvmargs": "-Xmx4g -Dfile.encoding=UTF-8", "kotlin.daemon.jvmargs": "-Xmx2g",
            "org.gradle.daemon.idletimeout": "10800000", "a=b": "c"})

    def test_write_matches_read(self):
        real = self.dir / "real.properties"
        real.write_text("org.gradle.daemon.idletimeout 10800000\norg.gradle.jvmargs=-Xmx4g \\\n  -Dx=1\nlast=a\\")
        link = self.dir / "gradle.properties"
        link.symlink_to(real)
        ram.write_prop(str(link), "org.gradle.jvmargs", "-Xmx2g")
        ram.write_prop(str(link), ram.IDLE_KEY, "1800000")
        ram.write_prop(str(link), "new.key", "1")
        self.assertTrue(link.is_symlink())
        self.assertEqual(ram.read_props(str(link)), {
            ram.IDLE_KEY: "1800000", "org.gradle.jvmargs": "-Xmx2g", "last": "a", "new.key": "1"})
        self.assertEqual(real.read_text().splitlines()[:2], [f"{ram.IDLE_KEY}=1800000", "org.gradle.jvmargs=-Xmx2g"])


class MacTest(unittest.TestCase):
    def test_ps_time_format(self):
        with patch.object(ram, "run", return_value="") as run:
            ram.process_table()
        self.assertEqual(run.call_args.kwargs, {"LC_TIME": "C"})
        line = "80001 1 501 0.0 01:00 Tue Dec 22 09:48:26 2026 0:01.50 ttys007 " + JAVA
        with patch.object(ram, "run", return_value=line):
            proc = ram.process_table()["80001"]
        self.assertEqual((proc["start"], proc["tty"], proc["ticks"]), ("Tue Dec 22 09:48:26 2026", "ttys007", 1.5))

    def test_frontmost_format(self):
        for response in ['"pid"=421', '    pid = 421 !cgsConnection', 'pid=421']:
            with patch.object(ram, "run", side_effect=["ASN:0x1", response]):
                self.assertEqual(ram.front_pid(), "421")

    def test_second_sample(self):
        proc = row(80001, JAVA, GRADLE, ticks=1)
        with patch.object(ram, "process_table", side_effect=[{"80001": proc}, {"80001": dict(proc, ticks=2)}]), \
                patch.object(ram, "run", side_effect=["80001 1G 200M", "80001 " + JAVA]), \
                patch.object(ram.time, "sleep"), patch.object(ram.time, "monotonic", side_effect=[0, 0.1, 1]):
            result = ram.collect(sample=True)
        self.assertEqual(result[0]["cpu"], 100)
        self.assertEqual(result[0]["mem"], 1024)


class GradleVersionTest(unittest.TestCase):
    def test_daemon_version_keeps_prerelease(self):
        base = "/usr/bin/java -cp gradle-daemon-main.jar org.gradle.launcher.daemon.bootstrap.GradleDaemon "
        self.assertEqual(ram.gradle_version(base + "9.1.0-rc-1"), "9.1.0-rc-1")
        self.assertEqual(ram.gradle_version(base + "9.0-milestone-1"), "9.0-milestone-1")
        self.assertEqual(ram.gradle_version(base + "8.14.3"), "8.14.3")
        self.assertIsNone(ram.gradle_version("/usr/bin/java -jar other.jar"))


if __name__ == "__main__":
    unittest.main()
