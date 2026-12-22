import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections import defaultdict

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
from mnrhlib import (HOME, PS_BLOCKED, PS_BLOCKED_HINT, adb_path, bundle_info, confirm, gradle_versions_in_use, has_flag,
                     parse_env, projects, ps_allowed, tilde)

args = sys.argv[1:]
if has_flag(args, "-h", "--help") or (args and args[0].isalpha() and args[0] not in ("audit", "clean", "status", "watch", "tune")):
    print("mnrh ram                 меню с действиями (без терминала — то же, что status)")
    print("mnrh ram status          кто ест оперативную память, сгруппировано по приложениям")
    print("mnrh ram -p              то же по отдельным процессам")
    print("mnrh ram -n 30           показать больше строк (по умолчанию 15)")
    print("mnrh ram watch           следить, кто растет в памяти с начала наблюдения; -i 2 обновлять раз в 2 с")
    print("                         (по умолчанию 5), Ctrl+C выход и итог")
    print("mnrh ram tune            сколько памяти разрешено демонам Gradle и Kotlin в проектах и как долго они живут")
    print("mnrh ram tune --apply    записать в ~/.gradle/gradle.properties выход демона через 30 минут простоя")
    print("mnrh ram audit           процессы разработки, MCP, сжатая память и кандидаты без остановки")
    print("mnrh ram clean           выбрать процессы, проверить объём и подтвердить остановку")
    print("mnrh ram clean -y        без меню, по умолчанию только простаивающие демоны Gradle и Kotlin")
    print("  --daemons, --gradle, --kotlin, --sim, --emulator, --apps, --sessions, --orphans, --tools, --browsers")
    print("  Флаги ограничивают список указанными категориями. Несколько флагов можно объединить.")
    print("  -f                     включить занятые демоны, если нет Gradle Wrapper, Worker или клиента")
    sys.exit(0)
limit = 15
interval = 5.0
if "-i" in args:
    try:
        interval = max(1.0, float(args[args.index("-i") + 1]))
    except (IndexError, ValueError):
        sys.exit("mnrh ram: после -i нужно число секунд")
if "-n" in args:
    try:
        limit = int(args[args.index("-n") + 1])
    except (IndexError, ValueError):
        sys.exit("mnrh ram: после -n нужно число")

CLEAN_HINT = "mnrh ram clean"
NO_PROCESSES = "Список процессов прочитать не удалось: ps и top ничего не вернули (песочница или нет прав)."


def no_processes():
    return PS_BLOCKED if not ps_allowed() else NO_PROCESSES


UNITS = {"B": 1 / 1048576, "K": 1 / 1024, "M": 1, "G": 1024, "T": 1048576}
BUSY_CPU = 5.0


def run(cmd, timeout=30, **env):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout,
                              env=dict(parse_env(), **env)).stdout
    except (subprocess.TimeoutExpired, FileNotFoundError, PermissionError):
        return ""


def to_mb(value):
    m = re.match(r"([\d.]+)([BKMGT]?)", value.strip())
    if not m:
        return 0.0
    return float(m.group(1)) * UNITS.get(m.group(2) or "B", 0)


def fmt(mb):
    return f"{mb / 1024:5.2f} ГБ" if mb >= 1024 else f"{mb:5.0f} МБ"


BUILD_TOOLS = {"xcodebuild", "swift", "swift-build", "swift-driver", "swift-frontend", "swiftc", "clang",
               "clang++", "ld", "sourcekit-lsp", "SourceKitService", "sourcekitd", "XCBBuildService",
               "UnityShaderCompiler", "bee_backend", "UnityPackageManager", "Unity.Licensing.Client"}
ORPHAN_BUILD_TOOLS = BUILD_TOOLS - {"swift", "xcodebuild", "Unity.Licensing.Client"}
SERVICES = {"app-server", "app-server-daemon", "mcp-server", "exec", "exec-server", "serve", "daemon",
            "resume-server", "watch", "review", "remote-control"}
SESSIONS = ("Claude Code (CLI)", "Codex (CLI)")


def classify(cmd, exe=""):
    java = re.match(r"^(/.*?/bin/java)(?:\s|$)", cmd) if not exe else None
    first = exe or (java[1] if java else cmd.partition(" ")[0])
    base = os.path.basename(first)
    if base.lower().startswith("python"):
        service = re.search(r"/(?:libexec/(?:agentmeister|claudemeister)/lib/(proxy|host_run)"
                            r"|(?:agentmeister|claudemeister)[^/]*/remote/relay/(relay))\.py(?:\s|$)", cmd)
        if service:
            return "Agentmeister · " + (service[1] or service[2]), "service"
    if base == "java":
        for main, label, kind in (("GradleWrapperMain", "Gradle wrapper", "build"),
                                  ("GradleWorkerMain", "Gradle worker", "build"),
                                  ("GradleMain", "Gradle client", "build"),
                                  ("GradleDaemon", "Gradle-демоны", "daemon"),
                                  ("KotlinCompileDaemon", "Kotlin-демоны", "daemon")):
            if re.search(r"(?:\s|[.])" + main + r"(?:\s|$)", cmd):
                return label, kind
        return "Java (прочее)", None
    if "/CoreSimulator/" in first or "CoreSimulator.framework" in first:
        return "iOS-симулятор", "sim"
    if base.startswith("qemu-system-") or "/emulator/crashpad_handler" in first:
        return "Android-эмулятор", "emulator"
    if base in BUILD_TOOLS:
        return base, "build"
    if (base == "codex" or base.startswith("codex-") or "/claude/versions/" in first or base == "claude"
            or (base == "node" and "@openai/codex/" in cmd)):
        codex = base.startswith("codex") or base == "node"
        if (base.startswith("codex-") or "/app-server-daemon/" in first or SERVICES.intersection(cmd.split()[1:])
                or re.search(r"(?:^|\s)(?:--print|-p|mcp serve|--sdk-url)(?:\s|$)", cmd)):
            return ("Codex" if codex else "Claude") + " · служебные процессы", "service"
        return SESSIONS[int(codex)], "session"
    if (re.search(r"(?:^|[/\s@._-])mcp(?:$|[/\s@._-])", cmd, re.I)
            and (base.lower().startswith(("python", "node", "npx", "uv", "bun")) or "mcp" in base.lower())):
        return "MCP", "mcp"
    if (re.search(r"chrome|chromium|firefox|headless_shell", base, re.I)
            and re.search(r"ms-playwright|puppeteer|--remote-debugging-pipe|--headless\b", cmd, re.I)):
        return "Браузер автоматизации", "browser"
    if "/Contents/Developer/" in first:
        return base, None
    app = re.search(r"/([^/]+)\.app/", first)
    if app:
        return app[1], "app"
    return base or "неизвестно", None


def process_table():
    # lstart пишется по LC_TIME: в ru_RU это «вторник, 22 декабря 2026 г. 09:48:26», 6 слов вместо 5, и колонки съезжают.
    out = run(["ps", "-ww", "-axo", "pid=,ppid=,uid=,pcpu=,etime=,lstart=,time=,tty=,command="], LC_TIME="C")
    table = {}
    for line in out.splitlines():
        p = line.split(None, 12)
        if len(p) != 13:
            continue
        try:
            clock = p[10].split(":")
            ticks = sum(float(x) * 60 ** i for i, x in enumerate(reversed(clock)))
            table[p[0]] = dict(pid=p[0], ppid=p[1], uid=int(p[2]), cpu=float(p[3]), age=seconds(p[4]),
                               start=" ".join(p[5:10]), ticks=ticks, tty=p[11], cmd=p[12])
        except ValueError:
            continue
    return table


def identity(r):
    return r["uid"], r["start"], r["cmd"]


def collect(sample=False):
    first = process_table()
    began = time.monotonic()
    stats = run(["top", "-l", "1", "-stats", "pid,mem,cmprs"])
    if sample:
        time.sleep(max(0, 0.8 - (time.monotonic() - began)))
    table = process_table() if sample else first
    duration = max(time.monotonic() - began, 0.01)
    names = dict(pair for line in run(["ps", "-ww", "-axo", "pid=,comm="]).splitlines()
                 for pair in [line.split(None, 1)] if len(pair) == 2)
    if not table or not names or not first:
        return []
    rows = []
    for line in stats.splitlines():
        cols = line.split()
        if len(cols) < 3 or cols[0] not in table:
            continue
        pid = cols[0]
        r = table[pid]
        old = first.get(pid)
        r["stable"] = bool(old and pid in names and identity(old) == identity(r) and old["ppid"] == r["ppid"])
        if sample and r["stable"]:
            r["cpu"] = max(old["cpu"], r["cpu"], 100 * (r["ticks"] - old["ticks"]) / duration)
        r["exe"] = names.get(pid, "")
        r["label"], r["kind"] = classify(r["cmd"], r["exe"])
        r.update(mem=to_mb(cols[1]), cmprs=to_mb(cols[2]))
        rows.append(r)
    return rows


def seconds(etime):
    """Время работы из ps etime ([[дд-]чч:]мм:сс) в секундах."""
    days, _, rest = etime.rpartition("-")
    total = 0
    for part in rest.split(":"):
        total = total * 60 + int(part or 0)
    return total + int(days or 0) * 86400 if rest.replace(":", "").isdigit() else 0


def descendants(rows, roots):
    """{pid: корень} для корней и всех их потомков по ppid."""
    owner = dict(roots)
    children = defaultdict(list)
    for r in rows:
        children[r["ppid"]].append(r["pid"])
    todo = list(owner)
    while todo:
        pid = todo.pop()
        for child in children.get(pid, []):
            if child not in owner:
                owner[child] = owner[pid]
                todo.append(child)
    return owner


DEVICE_DIR = re.compile(r"/CoreSimulator/Devices/([0-9A-F-]{36})/")


PRESSURE = {"1": "норма", "2": "повышенное", "4": "критическое"}


def memory_state():
    vm = run(["vm_stat"])
    match = re.search(r"page size of (\d+)", vm)
    capacity = run(["sysctl", "-n", "hw.memsize"]).strip()
    if not match or not capacity.isdigit():
        sys.exit("Не удалось измерить память через vm_stat и sysctl.")
    page = int(match[1])

    def pages(name):
        m = re.search(r"^" + re.escape(name) + r":\s+(\d+)", vm, re.M)
        return int(m.group(1)) if m else 0

    gb = 1073741824
    total = int(capacity) / gb
    wired = pages("Pages wired down") * page / gb
    compressed = pages("Pages occupied by compressor") * page / gb
    app = (pages("Anonymous pages") - pages("Pages purgeable")) * page / gb
    swap = re.search(r"used = ([\d.]+)M", run(["sysctl", "-n", "vm.swapusage"]))
    stored = pages("Pages stored in compressor")
    occupied = pages("Pages occupied by compressor")
    level = run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"]).strip()
    return {"total": total, "active": pages("Pages active") * page / gb, "wired": wired, "compressed": compressed, "app": app,
            "pressure": PRESSURE.get(level, "неизвестно"),
            "used": app + wired + compressed, "swap": float(swap.group(1)) / 1024 if swap else 0,
            "ratio": stored / occupied if occupied else 0}


def grouped(rows):
    """{подпись: [память, сжато, процессов, вид]} по приложениям."""
    groups = defaultdict(lambda: [0.0, 0.0, 0, None])
    for r in rows:
        g = groups[r["label"]]
        g[0] += r["mem"]
        g[1] += r["cmprs"]
        g[2] += 1
        g[3] = g[3] or r["kind"]
    return groups


def header(s):
    return (f"Давление памяти: {s['pressure']}. Занято {s['used']:.1f} из {s['total']:.0f} ГБ · приложения {s['app']:.1f} · активные страницы {s['active']:.1f}"
            f" · wired {s['wired']:.1f} · сжато {s['compressed']:.1f} · свободно {max(s['total'] - s['used'], 0):.1f}"
            f" · swap {s['swap']:.1f}")


def growth(start, now):
    """[(подпись, память, прирост, новое ли)] по убыванию прироста."""
    out = [(label, mb, mb - start.get(label, 0.0), label not in start) for label, mb in now.items()]
    return sorted(out, key=lambda x: -x[2])


def signed(mb):
    return ("+" if mb >= 0 else "-") + fmt(abs(mb)).strip()


def watch():
    rows = collect()
    if not rows:
        sys.exit(no_processes())
    start = {label: g[0] for label, g in grouped(rows).items()}
    first = memory_state()
    if not sys.stdout.isatty():
        print("mnrh ram watch следит в терминале. Без него один снимок:\n")
        show()
        return
    began = time.time()
    now = start
    try:
        while True:
            time.sleep(interval)
            rows = collect()
            now = {label: g[0] for label, g in grouped(rows).items()}
            s = memory_state()
            spent = int(time.time() - began)
            lines = [header(s), f"Слежу {spent // 60} мин {spent % 60:02d} с, обновление раз в {interval:g} с, "
                                f"занято {signed((s['used'] - first['used']) * 1024)} с начала. Ctrl+C выход", "",
                     f"{'ПАМЯТЬ':>9}  {'РОСТ':>10}  ПРИЛОЖЕНИЕ"]
            for label, mem, delta, new in growth(start, now)[:limit]:
                lines.append(f"{fmt(mem):>9}  {signed(delta):>10}  {label}" + ("  (новое)" if new else ""))
            sys.stdout.write("\x1b[H\x1b[2J" + "\n".join(lines) + "\n")
            sys.stdout.flush()
    except KeyboardInterrupt:
        top = [x for x in growth(start, now) if x[2] >= 50][:5]
        print("\nЗа время наблюдения выросли больше всех: " + (", ".join(f"{label} {signed(d)}" for label, _, d, _ in top)
                                                            if top else "никто заметно не вырос"))


def show():
    rows = collect()
    s = memory_state()
    print(header(s))
    if s["pressure"] in ("повышенное", "критическое"):
        print("macOS уже не хватает памяти, она сжимает страницы и уводит их в swap. Освободить: " + CLEAN_HINT)
    print()
    if not rows:
        print(no_processes())
        print("Общие цифры выше верные, разбивки по приложениям нет.")
        return

    if "-p" in args:
        rows.sort(key=lambda r: r["mem"], reverse=True)
        print(f"{'ПАМЯТЬ':>9}  {'СЖАТО':>9}  {'PID':>6}  ПРОЦЕСС")
        for r in rows[:limit]:
            print(f"{fmt(r['mem']):>9}  {fmt(r['cmprs']):>9}  {r['pid']:>6}  {r['label']}")
    else:
        ordered = sorted(grouped(rows).items(), key=lambda kv: kv[1][0], reverse=True)
        print(f"{'ПАМЯТЬ':>9}  {'СЖАТО':>9}  {'ПРОЦ':>4}  ПРИЛОЖЕНИЕ")
        for label, (mem, cmprs, count, kind) in ordered[:limit]:
            print(f"{fmt(mem):>9}  {fmt(cmprs):>9}  {count:>4}  {label}")

    print()
    print("ПАМЯТЬ — полный объём процесса, сжатая часть в нём учтена в несжатом размере.")
    if s["ratio"]:
        print(f"Сейчас macOS сжимает в {s['ratio']:.1f} раза, поэтому сумма колонки больше, чем «Занято».")
    print("В Stats всё сжатое — одна полоса Compressed без разбивки по процессам.")
    if any(r["kind"] in ("build", "daemon", "browser", "mcp", "session", "sim", "emulator") for r in rows):
        print("\nПодробности и кандидаты на остановку · mnrh ram audit")


def simulator_list():
    try:
        data = json.loads(run(["xcrun", "simctl", "list", "devices", "-j"]))
        return {d["udid"]: (d["state"], d["name"], rt.split(".")[-1].replace("-", " ", 1).replace("-", "."))
                for rt, lst in data["devices"].items() for d in lst}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def emulator_list(adb):
    if not adb or not run(["pgrep", "-x", "adb"]).strip():
        return None
    data = run([adb, "devices"])
    if "List of devices attached" not in data:
        return None
    return {p[0]: p[1] for line in data.splitlines() for p in [line.split()]
            if len(p) >= 2 and p[0].startswith("emulator-")}


def avd_name(adb, serial):
    lines = run([adb, "-s", serial, "emu", "avd", "name"], timeout=10).splitlines()
    return lines[0].strip() if lines and lines[-1].strip() == "OK" else None


def front_pid():
    asn = run(["lsappinfo", "front"], timeout=5).strip()
    if asn:
        out = run(["lsappinfo", "info", "-only", "pid", asn], timeout=5)
        match = re.search(r'\bpid"?\s*=\s*(\d+)\b', out)
        if match:
            return match[1]
    return None


def ancestors(rows, pid):
    parent = {r["pid"]: r["ppid"] for r in rows}
    chain = set()
    while pid and pid not in chain and pid != "1":
        chain.add(pid)
        pid = parent.get(pid)
    return chain


def launchd_jobs():
    return {line.split()[0] for line in run(["launchctl", "list"]).splitlines()
            if line.split() and line.split()[0].isdigit()}


def gradle_version(cmd):
    # 9.1.0-rc-1 и 9.0-milestone-1 целиком: иначе демон проекта на RC сошел бы за демон ненужного 9.1.0
    match = re.search(r"GradleDaemon (\d+(?:\.\d+)+(?:-[\w.-]+)?)", cmd)
    return match[1] if match else None


CLAUDE_SESSIONS = os.path.join(HOME, ".claude", "sessions")
KEEP_APPS = ("/System/", "/Library/Developer/", "/Applications/Xcode.app/Contents/Developer/")
IDES = {"Android Studio", "IntelliJ IDEA", "IntelliJ IDEA CE", "IntelliJ IDEA Ultimate", "Fleet"}
ORPHAN_TOOLS = re.compile(r"(?:^|[/\s])(?:vite|metro|webpack|next-server|esbuild|tsserver|eslint_d|"
                          r"kotlin-lsp|gopls|rust-analyzer|typescript-language-server)(?:[.\s/]|$)")
INTERPRETERS = re.compile(r"(?:node|bun|deno|python[\d.]*|ruby|java)", re.I)


def idle_session(row):
    if row["tty"] == "??" or row["cpu"] >= 1 or row["ppid"] == "1":
        return None
    if row["label"] == SESSIONS[0]:
        try:
            with open(os.path.join(CLAUDE_SESSIONS, row["pid"] + ".json")) as f:
                info = json.load(f)
            quiet = time.time() - info["statusUpdatedAt"] / 1000
            if (info["pid"] == int(row["pid"]) and info["status"] == "idle"
                    and 1800 <= quiet <= row["age"] + 2):
                return f"статус idle {int(quiet // 60)} мин"
        except (OSError, KeyError, TypeError, ValueError):
            pass
    elif row["age"] >= 3600:
        return f"работает {row['age'] // 60} мин, низкая нагрузка, проверь сессию"
    return None


def family(rows, roots):
    owners = descendants(rows, roots)
    result = defaultdict(list)
    for row in rows:
        if row["pid"] in owners:
            result[owners[row["pid"]]].append(row)
    return result


def members(rows):
    return {r["pid"]: (r["mem"], r["cmprs"]) for r in rows}


def totals(targets):
    counted = {}
    for t in targets:
        counted.update(t["members"])
    return len(counted), sum(m for m, _ in counted.values()), sum(c for _, c in counted.values())


def target(key, label, rows, note, **kwargs):
    return dict(key=key, label=label, members=members(rows), note=note,
                mb=sum(r["mem"] for r in rows), **kwargs)


def process_target(key, row, note, rows=None):
    pid = row["pid"]
    label = row["label"]
    if key in ("script", "orphan"):
        script = re.search(r"(?:^|[\s/])([\w.-]+\.(?:py|js|mjs|rb))(?:\s|$)", row["cmd"])
        if script:
            label += " · " + script[1][:60]
    return target(key, f"{label} · PID {pid}", rows or [row], note,
                  id=f"{key}:{pid}", pid=pid, identity=identity(row))


def app_targets(rows, protected, front):
    if not front or not any(r["pid"] == front for r in rows):
        return []
    apps = defaultdict(list)
    for r in rows:
        match = re.match(r"(.*?/[^/]+\.app)/", r["exe"])
        if r["kind"] == "app" and match and r["uid"] == os.getuid() and not match[1].startswith(KEEP_APPS):
            apps[match[1]].append(r)
    result = []
    identifiers = {path: bundle_info(path) for path in apps}
    all_bids = [bid for bid, _ in identifiers.values()]
    for path, group in apps.items():
        name = os.path.basename(path)[:-4]
        if name not in ("Unity", "Unity Hub", "Xcode") and sum(r["mem"] for r in group) < 1024:
            continue
        if any(r["pid"] in protected for r in group):
            continue
        mains = [r for r in group if r["exe"].startswith(path + "/Contents/MacOS/")]
        if not mains or not all(r["stable"] for r in mains):
            continue
        tree = descendants(rows, {r["pid"]: True for r in mains})
        if any(r["pid"] in tree and r["kind"] in ("build", "session", "service") for r in rows):
            continue
        bid, title = identifiers[path]
        if not bid or all_bids.count(bid) > 1 or not re.fullmatch(r"[\w.-]+", bid):
            continue
        result.append(target("app", title, group, "обычное закрытие, проверь несохранённые документы",
                             id="app:" + path, bundle=bid,
                             mains={r["pid"]: identity(r) for r in mains}))
    return result


def device_targets(rows):
    sims = family(rows, {r["pid"]: match[1] for r in rows for match in [DEVICE_DIR.search(r["cmd"])] if match})
    for udid, (state, name, runtime) in (simulator_list() or {}).items():
        if state != "Booted":
            continue
        yield target("sim", f"{name} ({runtime})", sims[udid], "выключить симулятор без сброса",
                     id="sim:" + udid, udid=udid)
    adb = adb_path()
    emus = family(rows, {r["pid"]: m[1] for r in rows if r["kind"] == "emulator"
                         for m in [re.search(r"(?:^|\s)-avd\s+(\S+)", r["cmd"])] if m})
    for serial, state in (emulator_list(adb) or {}).items():
        if state != "device":
            continue
        name = avd_name(adb, serial)
        if name:
            yield target("emulator", f"Android · {name} ({serial})", emus[name], "остановить эмулятор",
                         id="emulator:" + serial + ":" + name, adb=adb, serial=serial, name=name)


def find_targets(rows):
    front = front_pid()
    protected = ancestors(rows, str(os.getpid())) | ancestors(rows, front)
    jobs = launchd_jobs()
    owned = [r for r in rows if r["uid"] == os.getuid()]
    used = gradle_versions_in_use()
    building = any(r["label"] in ("Gradle wrapper", "Gradle client", "Gradle worker") for r in owned)
    ide = any(r["label"] in IDES for r in owned)
    session_ids = {r["pid"] for r in owned if r["kind"] == "session"}
    roots = {pid: pid for pid in session_ids if not (ancestors(rows, pid) - {pid}) & session_ids}
    sessions = family(rows, roots)
    targets = []
    for r in owned:
        pid = r["pid"]
        if pid in protected or not r["stable"] or pid in jobs:
            continue
        kind = r["kind"]
        if kind == "daemon":
            if building or any(c["ppid"] == pid and c["kind"] == "build" for c in owned):
                continue
            key = "kotlin" if r["label"].startswith("Kotlin") else "gradle"
            version = gradle_version(r["cmd"])
            note = f"Gradle {version}" if version else "низкая нагрузка"
            if version and used and version not in used:
                note += ", версия не найдена в проектах"
            if r["cpu"] > BUSY_CPU or r["age"] < 60 or ide:
                key += "-busy"
                note = "возможна активная сборка, остановка только с -f"
            targets.append(process_target(key, r, note))
        elif kind == "session" and pid in roots:
            note = idle_session(r)
            group = sessions[pid]
            if note and not any(child["cpu"] > BUSY_CPU or child["kind"] in ("build", "daemon")
                                or child["pid"] in protected for child in group):
                candidate = process_target("session", r, note, group)
                candidate["manual"] = r["label"] == SESSIONS[1]
                targets.append(candidate)
        elif (jobs and r["ppid"] == "1" and r["age"] >= 300 and r["cpu"] <= BUSY_CPU
              and not r["exe"].startswith(("/System/", "/usr/libexec/", "/Library/Apple/"))):
            if kind == "browser" and "--type=" not in r["cmd"] and "--headless" in r["cmd"]:
                key = "browser"
            elif kind == "build" and os.path.basename(r["exe"]) in ORPHAN_BUILD_TOOLS:
                if any(app["label"] in ("Unity", "Xcode") or app["label"] in IDES for app in owned):
                    continue
                key = "tool"
            elif kind == "mcp" or (kind is None and (ORPHAN_TOOLS.search(r["exe"]) or
                    (INTERPRETERS.fullmatch(os.path.basename(r["exe"])) and ORPHAN_TOOLS.search(r["cmd"])))):
                key = "orphan"
            elif kind is None and INTERPRETERS.fullmatch(os.path.basename(r["exe"])):
                key = "script"
            else:
                continue
            tree = family(rows, {pid: pid})[pid]
            if any(child["cpu"] > BUSY_CPU or child["pid"] in protected or
                   child["kind"] in ("session", "service", "daemon") for child in tree):
                continue
            targets.append(process_target(key, r, "PPID 1, проверь фоновую задачу", tree))
    targets.extend(app_targets(rows, protected, front))
    targets.extend(device_targets(rows))
    return sorted(targets, key=lambda t: -t["mb"])


FILTERS = {"--gradle": {"gradle"}, "--kotlin": {"kotlin"}, "--daemons": {"gradle", "kotlin"},
           "--sim": {"sim"}, "--emulator": {"emulator"}, "--apps": {"app"}, "--sessions": {"session"},
           "--orphans": {"orphan"}, "--tools": {"tool"}, "--browsers": {"browser"}}


def wanted_keys():
    unknown = set(args[1:]) - set(FILTERS) - {"-y", "--yes", "-f", "--force"}
    if unknown:
        sys.exit("Неизвестные параметры ram clean · " + ", ".join(sorted(unknown)))
    keys = set().union(*(FILTERS[a] for a in args if a in FILTERS)) or {"gradle", "kotlin"}
    if has_flag(args, "-f", "--force"):
        keys |= {k + "-busy" for k in ("gradle", "kotlin") if k in keys}
    return keys


def print_totals(chosen, title="Процессов в выборе"):
    count, mb, cmprs = totals(chosen)
    print(f"{title}  {count} · занимают {mb / 1024:.2f} ГБ · из них сжато {cmprs / 1024:.2f} ГБ")
    if any(not t["members"] for t in chosen):
        print("Для части устройств объём памяти неизвестен и не включён в сумму.")
    print("Объём процессов может отличаться от изменения свободной памяти.")


def choose(targets, marked):
    from menu import pick_many
    rows = [(t["id"], f"{fmt(t['mb']):>9}  {t['label']}  \x1b[2m{t['note']}\x1b[0m") for t in targets]

    def summary(marks):
        _, mb, _ = totals([targets[i] for i in marks])
        return f"отмечено {len(marks)} · {mb / 1024:.2f} ГБ"

    picked = pick_many(rows, title="\x1b[1;35mmnrh ram\x1b[0m  что остановить?",
                       marked={i for i, t in enumerate(targets) if t["id"] in marked}, summary=summary)
    return None if picked is None else [targets[i] for i in sorted(picked)]


def show_plan(chosen):
    for t in chosen:
        print(f"  {fmt(t['mb'])}  {t['label']} · {t['note']}")
    print_totals(chosen)


def audit(rows, targets):
    print(header(memory_state()))
    protected = {r["pid"]: f"{r['label']} · PID {r['pid']}" for r in rows if r["kind"] in ("session", "service")}
    owners = descendants(rows, protected)
    groups = defaultdict(list)
    for r in rows:
        kind = r["kind"]
        if kind == "mcp":
            label = "MCP · " + owners.get(r["pid"], "без родительской CLI-сессии")
        elif kind in ("service", "build", "daemon", "browser", "session", "sim", "emulator"):
            label = r["label"]
        elif r["label"] in ("Unity", "Unity Hub", "Xcode") or r["label"] in IDES:
            label = r["label"]
        else:
            continue
        groups[label].append(r)
    print("\nРазработка и автоматизация · только просмотр")
    print(f"{'ПАМЯТЬ':>10}  {'НЕ СЖАТО':>10}  {'СЖАТО':>10}  ПРОЦЕССЫ")
    for label, group in sorted(groups.items(), key=lambda p: -sum(r["mem"] for r in p[1])):
        mb = sum(r["mem"] for r in group)
        cmprs = sum(r["cmprs"] for r in group)
        print(f"{fmt(mb):>10}  {fmt(max(mb - cmprs, 0)):>10}  {fmt(cmprs):>10}  {label} ×{len(group)}")
    if not groups:
        print("  Процессов разработки не найдено.")
    front = front_pid()
    active = next((r["label"] for r in rows if r["pid"] == front), None)
    if active:
        print(f"Активное приложение защищено · {active}")
    else:
        print("Не удалось определить активное окно. Закрытие приложений отключено.")
    if any(r["label"] in ("Gradle wrapper", "Gradle client", "Gradle worker") for r in rows):
        print("Обнаружен Gradle Wrapper, Worker или клиент. Демоны исключены из очистки.")
    if any(r["kind"] == "emulator" for r in rows) and not any(t["key"] == "emulator" for t in targets):
        print("Эмулятор виден в процессах, но не подтверждён через adb. Остановка отключена.")
    print("\nКандидаты для ram clean · ничего не останавливаю")
    for t in targets:
        mode = "вручную"
        if t["key"] in ("gradle", "kotlin"):
            mode = "по умолчанию"
        elif t["key"].endswith("-busy"):
            mode = "только с -f"
        else:
            mode = next((flag for flag, keys in FILTERS.items() if t["key"] in keys), mode)
        print(f"  {fmt(t['mb'])}  {t['label']} · {mode} · {t['note']}")
    if not targets:
        print("  Нет доступных кандидатов.")
    else:
        print_totals(targets, "Процессов во всех категориях")
        default = [t for t in targets if t["key"] in ("gradle", "kotlin")]
        count, mb, _ = totals(default)
        print(f"По умолчанию для clean -y  {count} · {mb / 1024:.2f} ГБ")


def request_stop(t):
    if "pid" in t:
        table = process_table()
        row = table.get(t["pid"])
        if (not row or identity(row) != t["identity"] or row["uid"] != os.getuid()
                or (not t["key"].endswith("-busy") and row["cpu"] > BUSY_CPU)
                or row["pid"] in ancestors(table.values(), str(os.getpid()))):
            return False
        if t["key"] in ("gradle", "kotlin") and any(
                other["uid"] == os.getuid() and re.search(r"(?:^|/)java\s", other["cmd"]) and
                re.search(r"\bGradle(?:WrapperMain|WorkerMain|Main)\b", other["cmd"]) for other in table.values()):
            return False
        try:
            os.kill(int(t["pid"]), signal.SIGTERM)
        except ProcessLookupError:
            pass  # успел завершиться сам между проверкой и сигналом
        return True
    if t["key"] == "app":
        table = process_table()
        front = front_pid()
        if (not front or front not in table or front in t["members"]
                or any(pid not in table or identity(table[pid]) != stamp for pid, stamp in t["mains"].items())):
            return False
        script = (f'if application id "{t["bundle"]}" is running then\nignoring application responses\n'
                  f'tell application id "{t["bundle"]}" to quit\nend ignoring\nend if')
        cmd = ["osascript", "-e", script]
    elif t["key"] == "sim":
        cmd = ["xcrun", "simctl", "shutdown", t["udid"]]
    else:
        cmd = [t["adb"], "-s", t["serial"], "emu", "kill"]
    result = subprocess.run(cmd, capture_output=True, timeout=60)
    if result.returncode:
        raise OSError(f"код возврата {result.returncode}")
    return True


def finished(t, table, sims, emus):
    if t["key"] == "sim":
        return bool(sims and t["udid"] in sims and sims[t["udid"]][0] == "Shutdown")
    if t["key"] == "emulator":
        return emus is not None and t["serial"] not in emus
    roots = t["mains"] if "mains" in t else {t["pid"]: t["identity"]}
    return bool(table) and all(pid not in table or table[pid]["start"] != stamp[1] for pid, stamp in roots.items())


def report(before, after):
    def free(state):
        return max(state["total"] - state["used"], 0)

    print(f"Было свободно   {free(before):.2f} ГБ из {before['total']:.0f} ГБ")
    print(f"Стало свободно  {free(after):.2f} ГБ из {after['total']:.0f} ГБ")
    print(f"Изменение свободной памяти  {free(after) - free(before):+.2f} ГБ")
    print(f"Сжато  {before['compressed']:.2f} → {after['compressed']:.2f} ГБ"
          f" · swap  {before['swap']:.2f} → {after['swap']:.2f} ГБ")
    print(f"Давление памяти  {before['pressure']} → {after['pressure']}")


def stop(chosen):
    print("Повторно проверяю процессы…", flush=True)
    rows = collect(sample=True)
    if not rows:
        print(no_processes())
        return 1
    current = {t["id"]: t for t in find_targets(rows)}
    before = memory_state()
    waiting = []
    skipped = errors = done = 0
    for old in chosen:
        t = current.get(old["id"])
        try:
            if (not t or t.get("identity") != old.get("identity") or t.get("mains") != old.get("mains")
                    or t.get("bundle") != old.get("bundle")
                    or ("pid" in t and not t["members"].keys() <= old["members"].keys())
                    or not request_stop(t)):
                print(f"  Пропущено · {old['label']} · состояние изменилось")
                skipped += 1
                continue
            waiting.append(t)
        except (OSError, subprocess.SubprocessError) as err:
            print(f"  Ошибка · {old['label']} · {err}")
            errors += 1
    deadline = time.monotonic() + 10
    while waiting and time.monotonic() < deadline:
        time.sleep(0.5)
        table = process_table()
        sims = simulator_list() if any(t["key"] == "sim" for t in waiting) else None
        adb = next((t["adb"] for t in waiting if t["key"] == "emulator"), None)
        emus = emulator_list(adb) if adb else None
        for t in waiting[:]:
            if finished(t, table, sims, emus):
                print(f"  ✓ {t['label']}")
                done += 1
                waiting.remove(t)
    for t in waiting:
        print(f"  Не удалось подтвердить остановку · {t['label']}")
    errors += len(waiting)
    print(f"\nЗавершено {done} · пропущено {skipped} · ошибок {errors}")
    report(before, memory_state())
    return 1 if errors else 0


def clean(audit_only=False):
    keys = set() if audit_only else wanted_keys()
    rows = collect(sample=True)
    if not rows:
        print(no_processes())
        print(PS_BLOCKED_HINT)
        return 1
    targets = find_targets(rows)
    if audit_only:
        audit(rows, targets)
        return 0
    if any(t["key"].endswith("-busy") and t["key"][:-5] in keys and t["key"] not in keys for t in targets):
        print("Занятые или недавно запущенные демоны пропущены. Подробности · mnrh ram audit")
    targets = [t for t in targets if not t["key"].endswith("-busy") or t["key"] in keys]
    if any(flag in FILTERS for flag in args):
        targets = [t for t in targets if t["key"] in keys]
    if not targets:
        print("Нет подходящих процессов. Подробности · mnrh ram audit")
        return 0
    marked = {t["id"] for t in targets if t["key"] in keys and not t.get("manual")}
    if any(t.get("manual") and t["key"] in keys for t in targets):
        print("Сессии Codex выбираются только вручную. Низкая нагрузка не подтверждает простой.")
    if has_flag(args, "-y", "--yes") or not (sys.stdin.isatty() and sys.stdout.isatty()):
        chosen = [t for t in targets if t["id"] in marked]
        if not chosen:
            print("Нет отмеченных процессов. Посмотреть остальные · mnrh ram audit")
            return 0
        show_plan(chosen)
        if not has_flag(args, "-y", "--yes"):
            print("Без терминала для остановки требуется -y.")
            return 2
        return stop(chosen)

    from menu import choice
    while True:
        chosen = choose(targets, marked)
        if not chosen:
            break
        show_plan(chosen)
        answer = choice("Остановить?", [("go", "Остановить", "yд"), ("back", "← К списку", "nн"),
                                        ("quit", "Выйти", "qй")], default=1, back="back")
        if answer == "go":
            return stop(chosen)
        if answer == "quit":
            break
        marked = {t["id"] for t in chosen}
    print("Ничего не остановлено.")
    return 0


GRADLE_PROPS = os.path.join(HOME, ".gradle", "gradle.properties")
IDLE_KEY = "org.gradle.daemon.idletimeout"
IDLE_WANTED = 30 * 60 * 1000
IDLE_DEFAULT = 3 * 3600 * 1000


def logical_lines(text):
    """Логические строки .properties: (ключ, значение, номера физических строк). Строка с нечётным числом
    обратных слэшей в конце продолжается на следующей; комментарии не продолжаются."""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        start, line = i, lines[i].lstrip(" \t\f")
        i += 1
        if not line or line.startswith(("#", "!")):
            continue
        while (len(line) - len(line.rstrip("\\"))) % 2 and i < len(lines):
            line = line[:-1] + lines[i].lstrip(" \t\f")
            i += 1
        if (len(line) - len(line.rstrip("\\"))) % 2:
            line = line[:-1]
        key, value = split_prop(line)
        yield key, value, range(start, i)


def split_prop(line):
    """Ключ кончается на первом неэкранированном =, : или пробеле, как в java.util.Properties."""
    n = 0
    while n < len(line) and line[n] not in "=: \t\f":
        n += 2 if line[n] == "\\" else 1
    key, rest = line[:n], line[n:].lstrip(" \t\f")
    if rest[:1] in ("=", ":"):
        rest = rest[1:].lstrip(" \t\f")
    return unescape(key), unescape(rest.rstrip(" \t\f"))


def unescape(text):
    codes = {"t": "\t", "n": "\n", "r": "\r", "f": "\f"}

    def one(m):
        c = m.group(1)
        return chr(int(c[1:], 16)) if len(c) == 5 else codes.get(c, c)
    return re.sub(r"\\(u[0-9a-fA-F]{4}|.)", one, text)


def read_props(path):
    """Только ключи и значения gradle.properties; остальное в файле (пароли и т.п.) никуда не выводится."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None
    return {key: value for key, value, _ in logical_lines(text)}


def xmx_mb(text):
    m = re.search(r"-Xmx(\d+)([kKmMgG]?)", text or "")
    if not m:
        return None
    return int(m.group(1)) * {"k": 1 / 1024, "m": 1, "g": 1024, "": 1 / 1048576}[m.group(2).lower()]


def daemon_heaps(props):
    """(Xmx Gradle-демона, Xmx Kotlin-демона, откуда Kotlin) в МБ; None, если не задано."""
    jvm = props.get("org.gradle.jvmargs", "")
    gradle = xmx_mb(jvm)
    kotlin = xmx_mb(props.get("kotlin.daemon.jvmargs"))
    if kotlin is not None:
        return gradle, kotlin, "kotlin.daemon.jvmargs"
    m = re.search(r'-Dkotlin\.daemon\.jvm\.options="?([^" ]+)', jvm)
    if m and xmx_mb(m.group(1)) is not None:
        return gradle, xmx_mb(m.group(1)), "kotlin.daemon.jvm.options"
    return gradle, None, "как у Gradle"


def gb(mb):
    return f"{mb / 1024:g} ГБ" if mb >= 1024 else f"{mb:g} МБ"


def tune():
    total_mb = int(run(["sysctl", "-n", "hw.memsize"]) or 0) / 1048576
    cap = max(2048, min(4096, total_mb // 4))
    home = read_props(GRADLE_PROPS) or {}
    print(f"Демоны сборки на Mac с {total_mb / 1024:.0f} ГБ памяти. Разумный потолок одного демона {gb(cap)}.\n")

    idle = home.get(IDLE_KEY)
    idle_ms = int(idle) if idle and idle.isdigit() else None
    if idle_ms is None:
        print(f"Простой: {IDLE_KEY} не задан, демон Gradle держит память 3 ч после последней сборки.")
    else:
        print(f"Простой: {IDLE_KEY}={idle_ms}, демон уходит через {idle_ms // 60000} мин после последней сборки.")
    need_idle = (idle_ms or IDLE_DEFAULT) > 2 * IDLE_WANTED
    if need_idle:
        print(f"  совет: {IDLE_KEY}={IDLE_WANTED} (30 мин) в {tilde(GRADLE_PROPS)}, записать: mnrh ram tune --apply")
    if "org.gradle.jvmargs" in home:
        print(f"  org.gradle.jvmargs задан в {tilde(GRADLE_PROPS)} и перекрывает jvmargs всех проектов целиком")
    print()

    rows = []
    for proj in projects(include_worktrees=True):
        props = read_props(os.path.join(proj, "gradle.properties"))
        if props is None:
            continue
        merged = dict(props, **home)
        gradle, kotlin, source = daemon_heaps(merged)
        if gradle is None and kotlin is None:
            continue
        rows.append((os.path.basename(proj), gradle, kotlin, source))
    if rows:
        print(f"{'GRADLE':>8}  {'KOTLIN':>8}  ПРОЕКТ")
        for name, gradle, kotlin, source in sorted(rows, key=lambda r: -((r[1] or 512) + (r[2] or r[1] or 512))):
            g = gb(gradle) if gradle else "512 МБ"
            k = gb(kotlin) if kotlin else f"={g}"
            over = [what for what, mb in (("Gradle", gradle), ("Kotlin", kotlin)) if mb and mb > cap]
            note = f"  больше {gb(cap)}: {', '.join(over)}" if over else ""
            print(f"{g:>8}  {k:>8}  {name}{note}")
        worst = max((r[1] or 512) + (r[2] or r[1] or 512) for r in rows)
        print("=X у Kotlin: отдельно не задано, Kotlin-демон берет столько же, сколько Gradle.")
        print(f"\nGradle и Kotlin-демон одного проекта вместе могут взять до {gb(worst)}.")
        if any((r[1] or 0) > cap or (r[2] or 0) > cap for r in rows):
            print(f"Снизить: -Xmx{int(cap // 1024)}g в org.gradle.jvmargs и kotlin.daemon.jvmargs в gradle.properties "
                  "этих проектов. Если сборка начнет падать с OutOfMemoryError, верни прежнее значение.")
        print("Еще вариант: kotlin.compiler.execution.strategy=in-process. Тогда Kotlin компилирует внутри "
              "демона Gradle,\nотдельного Kotlin-демона нет, но Gradle-демону нужно больше памяти.")
        print(f"\n-Xmx в {tilde(GRADLE_PROPS)} mnrh не пишет: глобальный org.gradle.jvmargs заменил бы jvmargs "
              "каждого проекта целиком.")

    if not has_flag(args, "--apply"):
        return
    if not need_idle:
        print("\nЗаписывать нечего: простой демона уже короткий.")
        return
    line = f"{IDLE_KEY}={IDLE_WANTED}"
    if not confirm(f"Записать {line} в {tilde(GRADLE_PROPS)}?", has_flag(args, "-y", "--yes")):
        print("Не записано.")
        return
    write_prop(GRADLE_PROPS, IDLE_KEY, str(IDLE_WANTED))
    print(f"Записано. Уже запущенные демоны живут по-старому, новые уйдут через 30 минут простоя "
          f"(снять сразу: {CLEAN_HINT} --gradle).")


def write_prop(path, key, value):
    """Меняет строку key=... на месте или дописывает в конец; остальные строки и права файла не трогает.
    Ключ ищется так же, как его читает read_props; ссылка на файл остаётся ссылкой, пишется её цель."""
    path = os.path.realpath(path)
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        text = ""
    found = [rows for k, _, rows in logical_lines(text) if k == key]
    if found:
        lines = text.splitlines(keepends=True)
        for rows in reversed(found):
            end = lines[rows[-1]][len(lines[rows[-1]].rstrip("\r\n")):] or "\n"
            lines[rows[0]:rows[-1] + 1] = [f"{key}={value}{end}"] if rows is found[0] else []
        text = "".join(lines)
    else:
        if text and not text.endswith("\n"):
            text += "\n"
        tail = text.rstrip("\r\n")
        if (len(tail) - len(tail.rstrip("\\"))) % 2:
            text += "\n"  # пустая строка обрывает продолжение, иначе наши строки приклеятся к последнему значению
        text += f"# mnrh ram tune: демон Gradle уходит через 30 минут простоя\n{key}={value}\n"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".mnrh-tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    if os.path.exists(path):
        shutil.copymode(path, tmp)
    else:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


if __name__ == "__main__":
    if args and args[0] == "clean":
        sys.exit(clean())
    elif args and args[0] == "audit":
        sys.exit(clean(audit_only=True))
    elif args and args[0] == "watch":
        watch()
    elif args and args[0] == "tune":
        tune()
    else:
        show()
