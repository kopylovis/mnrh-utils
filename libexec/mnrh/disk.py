import glob
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import disktools as dt
import exclusions
import snapshots
from mnrhlib import (checked, clean_options, confirm, DEV, HOME, RECENT_DAYS, android_sdk, du_bytes, gradle_versions_in_use, has_flag,
                     konan_prebuilts, konan_unused, kotlin_versions_in_use, last_change, orphan_paths, paint, projects,
                     run, tilde, version_key)

args = sys.argv[1:]
if __name__ == "__main__" and has_flag(args, "-h", "--help"):
    print("mnrh disk              меню с действиями (без терминала — то же, что status)")
    print("mnrh disk status       что можно почистить: безопасное и то, что удалять осознанно")
    print("mnrh disk audit        кандидаты на очистку и крупные папки для ручной проверки, без удаления")
    print("mnrh disk temp         временные папки, размеры, процессы и типы файлов")
    print("mnrh disk temp --check проверка Git и поиск копий в проектах. --sessions ищет пути в журналах Claude")
    print("mnrh disk clean        отметить в списке, что удалить (безопасное уже отмечено), и удалить")
    print("mnrh disk clean -n     показать план автоматической очистки без удаления")
    print("mnrh disk clean -y     без вопросов удалить безопасное, что в меню отмечено заранее, для скриптов")
    print("mnrh disk snapshots    локальные снимки Time Machine, в терминале можно выбрать один для удаления")
    print("mnrh disk top          куда ушло место на всем диске, по папкам")
    print("mnrh disk top <папка>  что внутри папки, по убыванию; -n 30 показать больше строк (по умолчанию 15)")
    print()
    print("До и после очистки видны свободное место и оценка macOS с учётом освобождаемого места.")
    print("Кеши Unity, сборки SwiftPM и Xcode в проектах, CoreDevice и папки Claude выбираются вручную.")
    print("Крупные пункты разбиты на части: build/ по проектам, DerivedData, версии Gradle и Kotlin/Native.")
    print("build/ и DerivedData заранее отмечены только у проектов, где давно ничего не менялось.")
    print()
    print("Кеши приложений, которые сейчас открыты (Chrome, Android Studio…), пропускаются: закрой и повтори.")
    sys.exit(0)
audit = args[:1] == ["audit"]
apply = args[:1] == ["clean"]
assume_yes = has_flag(args, "-y", "--yes")

L = os.path.join(HOME, "Library")
SAFE, REVIEW = "safe", "review"
VOLUME = dt.VOLUME


def human(size):
    return dt.gb(size) if size >= 1e9 else f"{size / 1e6:.0f} МБ"


MIN_SHOW = 1048576
BIG = 300 * 1048576


IDLE_DAYS = 30
SHOW_PARTS = 5


class Item:
    def __init__(self, level, label, paths=(), hint=None, action=None, size=None, app=None, group=None, marked=None, guard=None,
                 verify=None):
        self.level = level
        self.label = label
        self.paths = [p for p in paths if os.path.lexists(p)]
        self.hint = hint
        self.action = action
        self.size = size
        self.app = app
        self.group = group
        self.guard = guard
        # Проверка пути после action, если команда оставляет саму папку. По умолчанию путь должен исчезнуть.
        self.verify = verify or dt.check_absent
        self.marked = level == SAFE if marked is None else marked


items = []
covered = set()
group_hints = {}


def add(level, label, paths=(), hint=None, action=None, size=None, app=None, group=None, marked=None, guard=None,
        verify=None):
    it = Item(level, label, paths, hint, action, size, app, group, marked, guard, verify)
    covered.update(os.path.realpath(p) for p in it.paths)
    if it.paths or it.size or (it.action and it.size == 0):
        items.append(it)


def add_group(level, title, parts, hint=None, app=None):
    """Крупный пункт по частям: каждая часть отмечается в меню отдельно. parts: (подпись, пути, отметить ли)."""
    group_hints[title] = hint
    for label, paths, marked in parts:
        add(level, label, paths, app=app, group=title, marked=marked)


def days_since(ts):
    return max(int((time.time() - ts) // 86400), 0)


def ago(days):
    return "сегодня" if days == 0 else "вчера" if days == 1 else f"{days} дн. назад"


def project_idle_days(proj):
    """Сколько дней в проекте ничего не происходило: последний коммит или изменение индекса git."""
    times = []
    ct = run(["git", "-C", proj, "log", "-1", "--format=%ct"], timeout=10).strip()
    if ct.isdigit():
        times.append(int(ct))
    for name in ("index", "HEAD"):
        try:
            times.append(os.path.getmtime(os.path.join(proj, ".git", name)))
        except OSError:
            pass
    return days_since(max(times)) if times else None


def app_running(app):
    if not app:
        return False
    if app == "Unity":
        return bool(run(["pgrep", "-x", "Unity"]).strip())
    if app == "Xcode":
        return bool(run(["pgrep", "-x", r"Xcode|swift-frontend|swift-build|xcodebuild|clang|clang\+\+"]).strip())
    if app == "gradle" or app.startswith("avd:") or app == "android-images":
        try:
            procs = checked(["ps", "-axww", "-o", "comm=,args="]).strip()
        except OSError:
            return True
        if not procs:
            return True
        if app == "gradle":
            return any(re.search(r"(?:^|/)java\s", line) and
                       re.search(r"GradleDaemon|GradleWrapperMain|GradleWorkerMain|KotlinCompileDaemon|GradleMain", line)
                       for line in procs.splitlines())
        if app == "android-images":
            return bool(re.search(r"(?:^|/)(?:emulator|qemu-system-\S+)\s", procs, re.M))
        name = re.escape(app[4:])
        return bool(re.search(rf"(?:^|\s)(?:-avd\s+|@){name}(?:\s|$)", procs))
    if app == "instruments":
        return bool(run(["pgrep", "-f", "/Instruments.app/Contents/MacOS/|/usr/bin/xctrace "]).strip())
    return bool(run(["pgrep", "-f", rf"/{re.escape(app)}\.app/Contents/MacOS/"]).strip())


def newest_keep(paths, recent_days=7):
    if not paths:
        return set()
    keep = {max(paths, key=lambda p: version_key(os.path.basename(p)))}
    cutoff = datetime.now().timestamp() - recent_days * 86400
    keep |= {p for p in paths if os.path.getmtime(p) > cutoff}
    return keep


def stale_ide_dirs(pattern_dirs, name_re):
    stale = []
    for base in pattern_dirs:
        groups = {}
        for p in glob.glob(os.path.join(base, "*")):
            m = re.match(name_re, os.path.basename(p))
            if m and os.path.isdir(p):
                groups.setdefault(m.group(1), []).append(p)
        for paths in groups.values():
            keep = newest_keep(paths)
            stale += [p for p in paths if p not in keep]
    return stale


def scan_ides():
    as_re = r"(AndroidStudio)[\d.]+$"
    jb_re = r"([A-Za-z]+?)(\d{4}\.\d+)$"
    caches = stale_ide_dirs([f"{L}/Caches/Google"], as_re) + stale_ide_dirs([f"{L}/Caches/JetBrains"], jb_re)
    logs = stale_ide_dirs([f"{L}/Logs/Google"], as_re) + stale_ide_dirs([f"{L}/Logs/JetBrains"], jb_re)
    settings = (stale_ide_dirs([f"{L}/Application Support/Google"], as_re)
                + stale_ide_dirs([f"{L}/Application Support/JetBrains"], jb_re))
    by_version = {}
    for p in caches + logs:
        by_version.setdefault(os.path.basename(p), []).append(p)
    add_group(SAFE, "кеши и логи старых версий Android Studio и JetBrains",
              [(name, paths, True) for name, paths in sorted(by_version.items())])
    add_group(REVIEW, "настройки старых версий Android Studio и JetBrains",
              [(os.path.basename(p), [p], False) for p in sorted(settings)],
              hint="плагины и настройки прошлых версий, текущая их уже перенесла")


def scan_build_outputs(gradle_only=False):
    build_title = f"build/ и .gradle/ в проектах {tilde(DEV)}"
    group_hints[build_title] = f"отмечены игнорируемые сборки основных копий без коммитов {IDLE_DAYS}+ дн."
    group_hints["node_modules в проектах"] = "вернутся через npm install"
    hints = {"Unity": "кеши Bee, PlayerDataCache и BurstCache, первая сборка будет дольше",
             "SwiftPM": ".build с зависимостями, потребуется повторная сборка",
             "Xcode": "локальная DerivedData, сборка и индексы пересоздадутся"}
    for proj in projects(include_worktrees=True):
        if not dt.direct_path(proj, HOME) or not dt.direct_path(proj, DEV):
            continue
        name = os.path.basename(proj)
        worktree = os.path.isfile(os.path.join(proj, ".git"))
        idle = project_idle_days(proj)
        when = f", последний коммит {ago(idle)}" if idle is not None else ""
        gradle, found = [], []
        outputs = {key: [] for key in hints}
        for root, dirs, files in os.walk(proj):
            if root != proj and (".git" in dirs or ".git" in files):
                dirs.clear()
                continue
            if "node_modules" in dirs:
                found.append(os.path.join(root, "node_modules"))
            if "build" in dirs and {"build.gradle", "build.gradle.kts"}.intersection(files):
                gradle.append(os.path.join(root, "build"))
            if root == proj and ".gradle" in dirs:
                gradle.append(os.path.join(root, ".gradle"))
            for kind, path in dt.project_outputs(root, dirs, files):
                if dt.ignored_output(proj, path):
                    outputs[kind].append(path)
            dirs[:] = [d for d in dirs if d not in (".git", "build", ".gradle", ".build", ".idea",
                                                    "Library", "Pods", "node_modules", "DerivedData")]
        gradle = [path for path in gradle if dt.ignored_output(proj, path)]
        found = [path for path in found if dt.ignored_output(proj, path)]
        if gradle:
            add(SAFE, name + when, gradle, group=build_title, app="gradle", guard=("project", proj),
                marked=not worktree and idle is not None and idle >= IDLE_DAYS)
        if gradle_only:
            continue
        if found:
            add(REVIEW, name + when, found, group="node_modules в проектах", guard=("project", proj))
        for kind, paths in outputs.items():
            if paths:
                title = f"{kind} · сборки проектов"
                group_hints[title] = hints[kind]
                add(REVIEW, name, paths, app="Unity" if kind == "Unity" else "Xcode",
                    group=title, guard=("project", proj))


def scan_gradle(versions_only=False):
    used = gradle_versions_in_use()
    g = os.path.join(HOME, ".gradle")
    if not used or not os.path.isdir(g):
        return
    stale = {}
    for p in glob.glob(os.path.join(g, "caches", "*")):
        v = os.path.basename(p)
        if re.fullmatch(r"\d+\.\d+(\.\d+)?", v) and v not in used:
            stale.setdefault(v, []).append(p)
    for p in glob.glob(os.path.join(g, "wrapper", "dists", "gradle-*")):
        v = re.sub(r"gradle-([\d.]+)-(bin|all)", r"\1", os.path.basename(p))
        if re.fullmatch(r"[\d.]+", v) and v not in used:
            stale.setdefault(v, []).append(p)
    add_group(SAFE, f"Gradle: версии, которые не использует ни один проект (в работе: {', '.join(sorted(used))})",
              [(f"Gradle {v}", paths, True) for v, paths in sorted(stale.items(), key=lambda kv: version_key(kv[0]))], app="gradle")
    if versions_only:
        return
    day_ago = time.time() - 86400
    tmp = [p for p in glob.glob(os.path.join(g, ".tmp", "*")) + glob.glob(os.path.join(g, ".tmp", ".*"))
           if os.path.basename(p) != ".DS_Store" and os.path.lexists(p) and os.lstat(p).st_mtime < day_ago]
    add(SAFE, "Gradle: временные файлы и отчеты configuration cache в ~/.gradle/.tmp", tmp,
        hint="Gradle их не удаляет, берутся только старше суток")
    add(SAFE, "Gradle: build cache", [os.path.join(g, "caches", "build-cache-1")], app="gradle",
        hint="при запущенных демонах Gradle пропускается")
    current = [os.path.join(g, "caches", v) for v in sorted(used) if os.path.isdir(os.path.join(g, "caches", v))]
    add(REVIEW, f"Gradle {', '.join(sorted(used))}: трансформации и служебные кеши", current, app="gradle",
        hint="пересоздадутся, первая сборка будет долгой")
    add(REVIEW, "Gradle: скачанные зависимости", [os.path.join(g, "caches", "modules-2")], app="gradle",
        hint="скачаются заново при сборке, нужен интернет")


def scan_konan():
    used = kotlin_versions_in_use()
    if not used or not konan_prebuilts():
        return
    old, deps = konan_unused(used)
    add_group(SAFE, f"Kotlin/Native старых версий (в проектах: {', '.join(sorted(used))})",
              [(os.path.basename(p).replace("kotlin-native-prebuilt-", "Kotlin/Native "), [p], True)
               for p in sorted(old, key=lambda p: version_key(os.path.basename(p)))],
              app="gradle", hint="скачается снова, если какой-то проект вернется на эту версию")
    add(SAFE, "Kotlin/Native: LLVM и инструменты от старых версий", deps, app="gradle",
        hint="текущим версиям Kotlin не нужны")


def erase_device(udid):
    devices, _ = sim_inventory()
    if not any(d["udid"] == udid and d.get("state") == "Shutdown" and d.get("isAvailable") is True
               for group in devices.values() for d in group):
        return False
    checked(["xcrun", "simctl", "erase", udid], timeout=120)
    return True


def scan_devices(devs):
    for rt, lst in devs.items():
        runtime = rt.split(".")[-1].replace("-", " ", 1).replace("-", ".")
        for d in lst:
            size = d.get("dataPathSize", 0)
            if size < BIG or not d.get("isAvailable") or d.get("state") != "Shutdown":
                continue
            data = d.get("dataPath", "")
            try:
                days = int((time.time() - os.path.getmtime(data)) // 86400)
            except OSError:
                days = None
            when = f"не менялся {days} дн." if days else "менялся сегодня" if days == 0 else ""
            udid = d["udid"]
            add(REVIEW, f"симулятор {d['name']} ({runtime}): приложения и данные, {when}".rstrip(", "), size=size,
                hint="сбросится до чистого, само устройство останется",
                action=lambda u=udid: erase_device(u))


AVD_IDLE_DAYS = 60


def avd_last_run(avd):
    """Эмулятор переписывает файлы в своей папке при каждом запуске: берем самый свежий из верхнего уровня."""
    times = [os.path.getmtime(avd)]
    for f in os.listdir(avd):
        try:
            times.append(os.path.getmtime(os.path.join(avd, f)))
        except OSError:
            pass
    return max(times)


def scan_avds():
    avd_dir = os.path.join(HOME, ".android", "avd")
    images, idle = set(), []
    complete = not any(os.environ.get(k) for k in ("ANDROID_AVD_HOME", "ANDROID_USER_HOME", "ANDROID_EMULATOR_HOME"))
    for ini in glob.glob(os.path.join(avd_dir, "*.ini")):
        try:
            with open(ini, encoding="utf-8", errors="replace") as stream:
                config = stream.read()
            actual = re.search(r"^path=(.+)$", config, re.M)
            expected = os.path.splitext(ini)[0] + ".avd"
            if not actual or not os.path.isdir(expected) or os.path.realpath(actual[1]) != os.path.realpath(expected):
                complete = False
        except OSError:
            complete = False
    for avd in sorted(glob.glob(os.path.join(avd_dir, "*.avd"))):
        name = os.path.basename(avd)[:-4]
        try:
            config = open(os.path.join(avd, "config.ini"), encoding="utf-8", errors="replace").read()
        except OSError:
            config = ""
        refs = re.findall(r"^image\.sysdir\.\d+\s*=\s*(.+)$", config, re.M)
        if not refs or any(not ref.strip().startswith("system-images/") for ref in refs):
            complete = False
        images.update(os.path.normpath(ref.strip()) for ref in refs)
        days = days_since(avd_last_run(avd))
        if days >= AVD_IDLE_DAYS:
            # Эмулятор и так предлагается удалить целиком, его данные отдельно не показываем.
            idle.append((f"{name}, не запускался {days} дн.", [avd, os.path.join(avd_dir, name + ".ini")], name))
            continue
        data = glob.glob(os.path.join(avd, "userdata-qemu.img*")) + glob.glob(os.path.join(avd, "cache.img*")) + \
            glob.glob(os.path.join(avd, "snapshots")) + glob.glob(os.path.join(avd, "*.qcow2"))
        size = sum(du_bytes(p) for p in data)
        if size < BIG:
            continue
        add(REVIEW, f"эмулятор {name}: данные и снимки Quick Boot, не запускался {days} дн." if days
            else f"эмулятор {name}: данные и снимки Quick Boot", data, size=size, app=f"avd:{name}",
            hint="как Wipe Data: приложения и вход в аккаунты сбросятся")
    title = f"эмуляторы Android, которые не запускались {AVD_IDLE_DAYS}+ дн."
    group_hints[title] = "удалятся целиком, создать заново можно в Device Manager"
    for label, paths, name in idle:
        add(REVIEW, label, paths, group=title, marked=False, app=f"avd:{name}")

    sdk = android_sdk()
    if not complete or not sdk or not os.path.isdir(avd_dir):
        return
    unused = []
    for p in sorted(glob.glob(os.path.join(sdk, "system-images", "*", "*", "*"))):
        rel = os.path.relpath(p, sdk)
        if os.path.isdir(p) and rel not in images:
            unused.append((rel.replace("system-images/", "", 1), [p], False))
    add_group(REVIEW, "образы Android, которые не нужны ни одному эмулятору", unused,
              hint="скачаются снова, если создать эмулятор на этом образе", app="android-images")


def scan_archives():
    found, names = {}, {}
    for arc in glob.glob(os.path.join(L, "Developer", "Xcode", "Archives", "*", "*.xcarchive")):
        try:
            with open(os.path.join(arc, "Info.plist"), "rb") as f:
                info = plistlib.load(f)
        except (OSError, plistlib.InvalidFileException):
            continue
        ap = info.get("ApplicationProperties") or {}
        key = (ap.get("CFBundleIdentifier") or info.get("Name"), ap.get("CFBundleShortVersionString"))
        build = ap.get("CFBundleVersion") or "0"
        found.setdefault(key, []).append((version_key(build), info.get("CreationDate") or datetime.min, arc))
        names[key] = info.get("Name") or os.path.basename(arc).rsplit(" ", 2)[0]
    parts = []
    for (bundle, version), arcs in sorted(found.items(), key=lambda kv: str(kv[0])):
        arcs.sort()
        old = [a for _, _, a in arcs[:-1]]
        if old:
            parts.append((f"{names[(bundle, version)]} {version or ''}".strip() + f": старых сборок {len(old)}",
                          old, False))
    add_group(REVIEW, "архивы Xcode: старые сборки тех же версий", parts,
              hint="у каждой версии остается последняя сборка с dSYM для расшифровки падений")


FRIENDLY = {"com.unity3d.UnityEditor": ("Unity Editor", "Unity"),
            "com.openai.codex": ("Codex", "Codex"), "codex-runtimes": ("Codex: среды выполнения", "Codex"),
            "termius-updater": ("Termius: загруженные обновления", None), "com.spotify.client": ("Spotify", "Spotify"),
            "puppeteer": ("Puppeteer: браузеры для тестов", None), "mcp-devices": ("MCP mobile", None),
            "Yarn": ("Yarn", None), "ms-playwright": ("Playwright: браузеры для тестов", None),
            "com.tinyspeck.slackmacgap": ("Slack", "Slack"), "ru.keepcoder.Telegram": ("Telegram", "Telegram"),
            "com.microsoft.VSCode.ShipIt": ("VS Code: загруженные обновления", None)}
SKIP_CACHES = {"Homebrew", "pip", "org.swift.swiftpm", "CocoaPods", "JetBrains", "Google", "CloudKit"}
CACHE_MIN = 100 * 1048576


def scan_agentmeister():
    """Папок agentmeister две. В ~/Library/Caches лежит кеш браузера, который приложение открывает через proxy. В
    ~/.cache/agentmeister рядом с кешем лежат логи сборок, снимки, файлы с телефона и состояние открытых сессий, сами они
    не вернутся, поэтому предлагается только то, что стирает и само приложение (AppCache в AppRestart.swift)."""
    own = os.path.join(HOME, ".cache", "agentmeister")
    for label, paths, app, hint in (
            ("кеш браузера Agentmeister", glob.glob(os.path.join(L, "Caches", "[Aa]gentmeister", "Browser")),
             "Google Chrome", "вход на сайты сохранится"),
            ("кеш Agentmeister: индекс и список сессий", [os.path.join(own, d) for d in ("sessions-index", "app-state")],
             None, "приложение пересоздаст")):
        size = sum(du_bytes(p) for p in paths if os.path.isdir(p))
        if size >= CACHE_MIN:
            add(REVIEW, label, paths, size=size, app=app, hint=hint)
    # До переименования копии лежали в ~/.cache/mnrh
    add(REVIEW, "резервные копии agentmeister sessions slim",
        [p for name in ("agentmeister", "mnrh") for p in glob.glob(os.path.join(HOME, ".cache", name, "slim-backup", "*"))],
        hint="после удаления сжатие уже не вернуть через --undo")


def scan_app_caches():
    for base in (os.path.join(L, "Caches"), os.path.join(HOME, ".cache")):
        for p in glob.glob(os.path.join(base, "*")):
            name = os.path.basename(p)
            if name in SKIP_CACHES or name.startswith("com.apple.") or name.lower() in ("mnrh", "agentmeister") or not os.path.isdir(p) \
                    or os.path.realpath(p) in covered:
                continue
            size = du_bytes(p)
            if size < CACHE_MIN:
                continue
            label, app = FRIENDLY.get(name, (name, None))
            add(REVIEW, f"кеш {label}", [p], size=size, app=app, hint="приложение пересоздаст")
    google = os.path.join(L, "Caches", "Google")
    for p in glob.glob(os.path.join(google, "AndroidStudio*")):
        if os.path.realpath(p) not in covered:
            add(REVIEW, f"кеш {os.path.basename(p)}: индексы", [p], app="Android Studio",
                hint="переиндексирует проекты при следующем запуске")
    for p in glob.glob(os.path.join(L, "Caches", "JetBrains", "*")):
        if os.path.realpath(p) not in covered and du_bytes(p) >= 50 * 1048576:
            ide = re.match(r"([A-Za-z]+?)(\d{4}\.\d+)$", os.path.basename(p))
            add(REVIEW, f"кеш JetBrains {os.path.basename(p)}" + (": индексы" if ide else ""), [p],
                hint="переиндексирует при запуске" if ide else "приложение пересоздаст")
    scan_agentmeister()
    add(SAFE, "снимки старых версий mnrh shot", [os.path.join(HOME, ".cache", "mnrh", "shots")])



def scan_extra_caches():
    updates = f"{L}/Application Support/UnityHub/hub-gpui/updates"
    if dt.direct_path(updates, HOME):
        duplicates = list(dt.unity_duplicates(updates))
        archives = sum(p.endswith(".zip") for p in duplicates)
        add(REVIEW, f"Unity Hub · повторы обновлений ({archives} архивов)",
            duplicates, app="Unity Hub", guard=("updates", updates),
            hint="одинаковые ZIP и их распаковки, последняя копия останется")
    deltas = f"{L}/Containers/com.apple.CoreDevice.CoreDeviceService/Data/Library/Caches/AppInstallationBinaryDeltas"
    if dt.direct_path(deltas, HOME):
        add(REVIEW, "CoreDevice · кеш установки приложений на устройства", [deltas], app="Xcode",
            guard=("cache", HOME), hint="следующая установка может занять больше времени")
    for title, base, paths in temp_candidates():
        group_hints[title] = "не менялись больше суток, проверь содержимое перед удалением"
        for path in paths:
            if dt.direct_path(path, base) and dt.stale_temp(path):
                name = path if base == "/private/tmp" else os.path.basename(path)
                if os.path.basename(path) == "scratchpad":
                    group_hints[title] = "в Корзину после сверки Git, копий и журналов сессий · disk temp --check"
                    TO_TRASH.add(title)
                    add(REVIEW, name, [path], group=title, guard=("scratchpad", base),
                        action=lambda p=path: to_trash(p, "scratchpad-" + os.path.basename(os.path.dirname(p))))
                else:
                    add(REVIEW, name, [path], group=title, guard=("temp", base))


def temp_candidates():
    base = f"/private/tmp/claude-{os.getuid()}/s"
    pads = [p for p in glob.glob(f"{base}/*/scratchpad") if os.path.basename(os.path.dirname(p)).isdigit()]
    yield "Claude · временные рабочие папки", "/private/tmp", pads
    yield "Robolectric · распакованные ресурсы", USER_TEMP, [f"{USER_TEMP}/robolectric-nativeruntime-assets"]


def scan_simple_caches():
    derived = []
    for p in sorted(glob.glob(f"{L}/Developer/Xcode/DerivedData/*")):
        name = re.sub(r"-[a-z]{28}$", "", os.path.basename(p))
        try:
            idle = days_since(dt.newest_mtime(p))
        except OSError:
            idle = None
        derived.append((f"{name}, менялся {ago(idle)}" if idle is not None else name, [p],
                        idle is None or idle >= 7))
    add_group(SAFE, "Xcode DerivedData", derived, app="Xcode",
              hint="Xcode пересоберет и переиндексирует, заранее отмечено то, что не менялось 7+ дн.")
    add(SAFE, "кеш npm", [os.path.join(HOME, ".npm", "_cacache"), os.path.join(HOME, ".npm", "_npx")])
    add(SAFE, "кеши pip, SwiftPM, CocoaPods",
        [f"{L}/Caches/pip", f"{L}/Caches/org.swift.swiftpm", f"{L}/Caches/CocoaPods"])
    add(REVIEW, "кеш Chrome", [f"{L}/Caches/Google/Chrome"], app="Google Chrome", hint="вход на сайты сохранится")
    add(REVIEW, "Корзина", glob.glob(os.path.join(HOME, ".Trash", "*")) + glob.glob(os.path.join(HOME, ".Trash", ".*")),
        hint="удалится насовсем")


def brew_frees(out):
    m = re.search(r"free approximately ([\d.]+)\s*([KMG]B)", out)
    return float(m.group(1)) * {"KB": 1024, "MB": 1048576, "GB": 1073741824}[m.group(2)] if m else 0


def scan_brew():
    if not shutil.which("brew"):
        return
    env = dict(os.environ, HOMEBREW_NO_AUTOREMOVE="1")
    with ThreadPoolExecutor(max_workers=2) as pool:
        old = pool.submit(run, ["brew", "cleanup", "-n"], 120, env)
        every = pool.submit(run, ["brew", "cleanup", "-n", "--prune=all"], 120, env)
        size, whole = brew_frees(old.result()), brew_frees(every.result())
    if size:
        add(SAFE, "Homebrew: старые версии и кеш загрузок", size=size,
            action=lambda: subprocess.run(["brew", "cleanup"], capture_output=True, env=env).returncode == 0)
    if whole - size >= MIN_SHOW:
        add(REVIEW, "Homebrew: загрузки текущих версий", size=whole - size,
            hint="нужны, только чтобы переустановить без интернета",
            action=lambda: subprocess.run(["brew", "cleanup", "--prune=all"], capture_output=True, env=env).returncode == 0)


USER_CACHE = os.path.realpath(run(["getconf", "DARWIN_USER_CACHE_DIR"], timeout=5).strip() or "/nonexistent")
USER_TEMP = os.path.realpath(run(["getconf", "DARWIN_USER_TEMP_DIR"], timeout=5).strip() or "/nonexistent")
TRACE_SPOTS = [(DEV, 5), (os.path.join(HOME, "Desktop"), 2), (os.path.join(HOME, "Downloads"), 2),
               (os.path.join(HOME, "Documents"), 2), ("/private/tmp", 2)]


def find_traces():
    """Записи Instruments: пакеты .trace и файлы .ktrace там, куда их обычно сохраняют."""
    found = []
    for base, depth in TRACE_SPOTS:
        base_depth = base.rstrip("/").count("/")
        for root, dirs, files in os.walk(base):
            found += [os.path.join(root, d) for d in dirs if d.endswith(".trace")]
            found += [os.path.join(root, f) for f in files if f.endswith(".ktrace")]
            dirs[:] = [d for d in dirs if not d.endswith(".trace") and not d.startswith(".")
                       and d not in ("node_modules", "build", "Pods", "DerivedData", "Library")
                       and root.count("/") - base_depth < depth]
    return found


INSTALLERS = (".dmg", ".pkg", ".xip", ".iso")
TO_TRASH = set()
FILE_DAYS = 14
FILE_MIN = 100 * 1048576


def last_used(path):
    """Когда файл открывали в последний раз или меняли, что позже."""
    when = os.path.getmtime(path)
    used = run(["mdls", "-name", "kMDItemLastUsedDate", "-raw", path], timeout=10).strip()
    try:
        when = max(when, datetime.strptime(used[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
    except ValueError:
        pass
    return when


def to_trash(path, name=None):
    trash = os.path.join(HOME, ".Trash")
    name = name or os.path.basename(path)
    target = os.path.join(trash, name)
    n = 1
    while os.path.lexists(target):
        stem, ext = os.path.splitext(name)
        target = os.path.join(trash, f"{stem} {n}{ext}")
        n += 1
    os.makedirs(trash, exist_ok=True)
    os.rename(path, target)


def is_covered(path):
    """Путь уже есть в другом пункте сам или внутри его папки (записи Instruments в Загрузках)."""
    real = os.path.realpath(path)
    return real in covered or any(dt.under(real, c) for c in covered)


def scan_downloads():
    installers, other = [], []
    for base in (os.path.join(HOME, "Downloads"), os.path.join(HOME, "Desktop")):
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if not d.startswith(".") and not d.endswith((".app", ".photoslibrary"))
                       and root == base]
            for f in files:
                p = os.path.join(root, f)
                try:
                    if os.path.islink(p) or os.path.getsize(p) < FILE_MIN or is_covered(p):
                        continue
                    days = days_since(last_used(p))
                except OSError:
                    continue
                if days < FILE_DAYS:
                    continue
                (installers if f.lower().endswith(INSTALLERS) else other).append((p, days))
    for title, found, marked in (("установщики в Загрузках и на Рабочем столе", installers, False),
                                 ("крупные файлы в Загрузках и на Рабочем столе", other, False)):
        group_hints[title] = f"не открывались {FILE_DAYS}+ дн., уйдут в Корзину"
        TO_TRASH.add(title)
        for p, days in found:
            add(REVIEW, f"{tilde(p)}, открывался {ago(days)}", [p], group=title, marked=marked,
                action=lambda path=p: to_trash(path))


def scan_orphans():
    """Данные в ~/Library приложений, которых уже нет. Свежие (менялись за неделю) чем-то используются, их не трогаем."""
    now = time.time()
    found = [p for p in orphan_paths() if now - last_change(p) >= RECENT_DAYS * 86400]
    title = "остатки удаленных приложений в ~/Library"
    group_hints[title] = "приложений с такими bundle id нет, уйдут в Корзину"
    TO_TRASH.add(title)
    for p in found:
        add(REVIEW, tilde(p), [p], group=title, marked=False, guard=("orphan", HOME), action=lambda path=p: to_trash(path))


def scan_dev_caches():
    add(SAFE, "кеш модулей clang", [os.path.join(USER_CACHE, "clang", "ModuleCache")], app="Xcode",
        hint="Xcode и clang соберут модули заново при следующей сборке")
    add(SAFE, "временные файлы Instruments", glob.glob(os.path.join(USER_TEMP, "instruments*.ktrace")),
        app="instruments", hint="остаются после профилирования, одна запись бывает на 5-20 ГБ")
    traces = find_traces()
    add_group(REVIEW, "записи Instruments (.trace, .ktrace)",
              [(f"{tilde(p)}, {ago(days_since(os.path.getmtime(p)))}", [p], False) for p in traces],
              hint="удаляются насовсем, нужные цифры перенеси до этого", app="instruments")
    go = shutil.which("go")
    if go:
        gocache, modcache = (run([go, "env", "GOCACHE", "GOMODCACHE"], timeout=20).splitlines() + ["", ""])[:2]
        if gocache:
            add(SAFE, "Go: кеш сборки", [gocache], verify=dt.check_go_cache,
                action=lambda: subprocess.run([go, "clean", "-cache"], capture_output=True).returncode == 0)
        if modcache:
            add(REVIEW, "Go: скачанные модули", [modcache], hint="скачаются заново при сборке, нужен интернет",
                action=lambda: subprocess.run([go, "clean", "-modcache"], capture_output=True).returncode == 0)
    pub = os.environ.get("PUB_CACHE") or os.path.join(HOME, ".pub-cache")
    add(REVIEW, "Dart и Flutter: скачанные пакеты", [pub], hint="вернутся через flutter pub get, нужен интернет")


PLATFORMS = {"iphonesimulator": "iOS", "watchsimulator": "watchOS", "appletvsimulator": "tvOS", "xrsimulator": "visionOS"}


def sim_inventory():
    try:
        devices = json.loads(checked(["xcrun", "simctl", "list", "devices", "-j"]))["devices"]
        runtimes = json.loads(checked(["xcrun", "simctl", "runtime", "list", "-j"]))
        if (not isinstance(devices, dict) or not isinstance(runtimes, dict)
                or any(not isinstance(group, list) or any(not isinstance(d, dict) or not d.get("udid")
                                                          for d in group) for group in devices.values())
                or any(not isinstance(r, dict) for r in runtimes.values())):
            raise ValueError()
    except (ValueError, KeyError, TypeError) as err:
        raise OSError("неполный ответ simctl") from err
    return devices, runtimes


def old_runtimes(devs, runtimes):
    count = {rt: len(lst) for rt, lst in devs.items() if lst}
    by_platform = {}
    for rid, r in runtimes.items():
        by_platform.setdefault(r.get("platformIdentifier", ""), []).append((rid, r))
    now = datetime.now(timezone.utc)
    for platform, rts in by_platform.items():
        name = next((n for key, n in PLATFORMS.items() if key in platform), "")
        # Оставляем самый новый runtime. Сборок одной версии бывает несколько (iOS-27-2 и iOS-27-2-iPhone19-4
        # под одно устройство), тогда ту, на которой больше симуляторов.
        newest = max(rts, key=lambda x: (version_key(x[1].get("version", "0")),
                                         count.get(x[1].get("runtimeIdentifier"), 0),
                                         version_key(x[1].get("build", ""))))[0]
        for rid, r in rts:
            if rid == newest or r.get("deletable") is False:
                continue
            last = r.get("lastUsedAt")
            try:
                days = (now - datetime.fromisoformat(last.replace("Z", "+00:00"))).days if last else None
            except (TypeError, ValueError, AttributeError):
                continue
            if days is None or days > 60:
                yield rid, r, name, days, count.get(r.get("runtimeIdentifier"), 0)


def unavailable_ids(devs):
    return {d["udid"] for group in devs.values() for d in group if d.get("isAvailable") is False
            and d.get("state") in (None, "Shutdown")}


def delete_sim(identifier, runtime=False):
    devices, runtimes = sim_inventory()
    if runtime:
        if identifier not in {row[0] for row in old_runtimes(devices, runtimes)}:
            return False
        checked(["xcrun", "simctl", "runtime", "delete", identifier], timeout=600)
    else:
        if identifier not in unavailable_ids(devices):
            return False
        checked(["xcrun", "simctl", "delete", identifier], timeout=120)
    devices, runtimes = sim_inventory()
    if runtime:
        return identifier not in runtimes
    return all(d["udid"] != identifier for group in devices.values() for d in group)


def scan_sim_data(include_runtime=True):
    devs, runtimes = sim_inventory()
    unavailable = unavailable_ids(devs)
    for group in devs.values():
        for d in group:
            uid = d["udid"]
            if uid in unavailable:
                add(REVIEW, f"симулятор без runtime · {d.get('name', '?')} · {uid}", size=d.get("dataPathSize") or 0,
                    hint="данные устройства будут удалены", action=lambda u=uid: delete_sim(u))
    if include_runtime:
        for rid, r, name, days, count in old_runtimes(devs, runtimes):
            when = f"не запускался {days} дн." if days is not None else "ни разу не запускался"
            add(REVIEW, f"runtime {name} {r.get('version')} ({r.get('build')}) · {when} · устройств {count}",
                size=r.get("sizeBytes") or 0, hint="симуляторы этой версии перестанут запускаться",
                action=lambda key=rid: delete_sim(key, runtime=True))
    return devs


def scan_simulators():
    try:
        scan_devices(scan_sim_data())
    except OSError as err:
        print(f"Не удалось проверить симуляторы · {err}")
    for base in sorted(glob.glob(f"{L}/Developer/Xcode/* DeviceSupport")):
        platform = os.path.basename(base)[:-len(" DeviceSupport")]
        add(REVIEW, f"символы старых версий {platform} для отладки на устройстве",
            stale_device_support(glob.glob(os.path.join(glob.escape(base), "*"))),
            hint="скачаются снова при подключении устройства с этой версией")


def os_version(name):
    """Версия системы из имени папки DeviceSupport: «iPhone18,1 26.6.2 (23G90)» и «17.0 (21A329) arm64e»."""
    m = re.search(r"(?:^|\s)(\d+(?:\.\d+)*)\s+\(", name)
    if not m:
        return None
    key = [int(n) for n in m.group(1).split(".")]
    while len(key) > 1 and key[-1] == 0:
        key.pop()
    return tuple(key)


def stale_device_support(paths, recent_days=7):
    """Папки версий старше самой новой, любой модели. Новейшая версия, нераспознанные и свежие остаются."""
    versions = {p: os_version(os.path.basename(p)) for p in paths if os.path.isdir(p)}
    known = [v for v in versions.values() if v]
    if not known:
        return []
    newest, cutoff = max(known), time.time() - recent_days * 86400
    stale = []
    for p, v in sorted(versions.items()):
        try:
            if v and v < newest and os.path.getmtime(p) <= cutoff:
                stale.append(p)
        except OSError:
            pass
    return stale


def size_col(n):
    return paint(f"{human(n):>9}", "36")


def du_local(path):
    """Размер без других томов внутри: образы симуляторов в /Library/Developer/CoreSimulator/Volumes, DeviceFS."""
    m = re.match(r"(\d+)", run(["du", "-skx", "--", path], timeout=300))
    return int(m.group(1)) * 1024 if m else 0


def sizes_of(paths, size=du_bytes):
    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(zip(paths, pool.map(size, paths)))


def children(path):
    try:
        return [os.path.join(path, n) for n in os.listdir(path) if not os.path.islink(os.path.join(path, n))]
    except OSError:
        return []


def top_lines(sizes, limit, indent="  ", min_size=MIN_SHOW):
    ordered = sorted(sizes.items(), key=lambda kv: -kv[1])
    shown = [(p, n) for p, n in ordered[:limit] if n >= min_size]
    for p, n in shown:
        print(f"{indent}{size_col(n)}  {os.path.basename(p)}{'/' if os.path.isdir(p) else ''}")
    rest = sum(n for _, n in ordered[len(shown):])
    if rest >= min_size:
        print(paint(f"{indent}{human(rest):>9}  остальное ({len(ordered) - len(shown)})", "2"))


def top_limit():
    if "-n" in args:
        try:
            return int(args[args.index("-n") + 1])
        except (IndexError, ValueError):
            sys.exit("mnrh disk top: после -n нужно число")
    return 15


def temporary_groups():
    for _, base, group in temp_candidates():
        yield base, group
    yield "/private/tmp", [f"/private/tmp/android-{os.path.basename(HOME)}"]


def audit_temporary():
    """Показываем и занятые папки, не добавляя их в список очистки."""
    candidates = [p for base, group in temporary_groups() for p in group
                  if os.path.isdir(p) and dt.direct_path(p, base)]
    large = [(size, path) for path, size in sizes_of(candidates).items() if size >= MIN_SHOW]
    if not large:
        return
    opened = dt.open_paths()
    print(paint("Временные папки · только диагностика", "1;34"))
    for size, path in sorted(large, reverse=True):
        if opened is None:
            state = "занятость неизвестна"
        elif dt.in_use([path], opened):
            state = "есть открытые файлы"
        elif dt.stale_temp(path):
            state = "старше суток, открытых файлов не видно · проверить содержимое"
        else:
            state = "свежие изменения или неполная проверка"
        print(f"  {size_col(size)}  {tilde(path)} · {state}")
    print("Сюда входят и временные папки из предыдущих разделов. Размеры не суммируются.")


def disk_audit():
    print(paint("Дополнительная проверка · только просмотр", "1;34"))
    system = {f"{VOLUME}/macOS Install Data": "остатки установщика macOS",
              "/Library/Developer/CoreSimulator/Caches": "системный кеш симуляторов",
              "/Library/Updates": "обновления macOS",
              f"{L}/Developer/Xcode/iOS DeviceSupport": "символы отладки iOS",
              f"{L}/Android/sdk/system-images": "образы Android"}
    for path in glob.glob(f"{VOLUME}/System/Library/AssetsV2/*SimulatorRuntime"):
        system[path] = "образы симуляторов Apple"
    for path, label in system.items():
        size = du_bytes(path)
        if size >= MIN_SHOW:
            print(f"  {size_col(size)}  {label} · {tilde(path)}")

    clones = os.path.join(os.path.dirname(USER_TEMP), "X", "com.google.Chrome.code_sign_clone")
    chrome = "/Applications/Google Chrome.app"
    if os.path.isdir(clones) and os.path.isdir(chrome):
        try:
            extra = dt.estimate([clones], exclude=[chrome])
            print(f"  {size_col(extra)}  копии Chrome сверх установленной версии · оценка APFS")
        except OSError:
            print("  Не удалось оценить копии Chrome.")
    paths = []
    for pattern in ("Containers/*/Data/Library/Caches", "Group Containers/*/Library/Caches",
                    "Application Support/*/Cache", "Application Support/*/Code Cache",
                    "Application Support/*/updates", "Caches/*"):
        paths.extend(glob.glob(os.path.join(glob.escape(L), pattern)))
    paths.extend(children(os.path.join(HOME, ".cache")))
    audit_temporary()
    for project in projects(include_worktrees=True):
        for name in ("build", "Builds", "Library", ".build", "out", "dist", "target"):
            paths.append(os.path.join(project, name))
    extra = {p for p in paths if os.path.isdir(p) and not os.path.islink(p)
             and not any(p == c or dt.under(p, c) for c in covered)}
    print(paint("Крупные папки для проверки · могут включать уже показанные файлы", "1;34"))
    for path, size in sorted(sizes_of(extra).items(), key=lambda pair: -pair[1]):
        if size >= BIG:
            print(f"  {size_col(size)}  {tilde(path)}")
    print("Эти размеры не суммируются. Здесь могут быть нужные данные и активные сборки.\n")


def disk_top():
    rest = [a for i, a in enumerate(args[1:], 1) if not a.startswith("-") and args[i - 1] != "-n"]
    limit = top_limit()
    if rest:
        path = os.path.abspath(os.path.expanduser(rest[0]))
        if not os.path.isdir(path):
            sys.exit(f"mnrh disk top: нет такой папки {rest[0]}")
        print(paint(f"{tilde(path)}, считаю размеры…", "2"))
        found = sizes_of(children(path), du_local)
        top_lines(found, limit)
        print(paint(f"  {human(sum(found.values())):>9}  всего", "1"))
        print(paint("Глубже: mnrh disk top <папка>. Что из этого можно почистить: mnrh disk", "2"))
        return
    space = dt.measure()
    used = space.total - space.free
    print(f"Занято {human(used)}")
    print(dt.space_status(space))
    print(paint("Считаю размеры, это займет около минуты…", "2") + "\n")
    lib = os.path.join(HOME, "Library")
    # Папки с разбивкой считаем по детям за один проход: итог папки = сумма детей.
    split = {HOME: [c for c in children(HOME) if c != lib], lib: children(lib),
             "/Applications": children("/Applications"), "/Library": children("/Library")}
    whole = [(f"{VOLUME}/macOS Install Data", "установщик macOS"), ("/private/tmp", "временные файлы /private/tmp"),
             ("/opt/homebrew", "Homebrew /opt/homebrew"), ("/usr/local", "/usr/local"),
             ("/private/var/folders", "временные файлы /private/var/folders"),
             ("/private/var/vm", "swap и образ сна /private/var/vm"), ("/Users/Shared", "/Users/Shared")]
    whole = [(p, label) for p, label in whole if os.path.isdir(p)]
    # -x: смонтированные внутри тома не входят в этот диск, иначе /Library раздувают runtime симуляторов.
    found = sizes_of([c for kids in split.values() for c in kids] + [p for p, _ in whole], du_local)
    part = {d: {c: found[c] for c in kids} for d, kids in split.items()}
    part[HOME][lib] = sum(part[lib].values())
    big = {d: sum(v.values()) for d, v in part.items() if d != lib}
    big.update({p: found[p] for p, _ in whole})
    labels = {HOME: "домашняя папка ~", "/Applications": "/Applications", "/Library": "/Library",
              **{p: label for p, label in whole}}
    for p in sorted(big, key=lambda d: -big[d]):
        if big[p] < MIN_SHOW:
            continue
        print(f"{size_col(big[p])}  {paint(labels[p], '1')}")
        if p in part:
            top_lines(part[p], limit if p == HOME else 8, min_size=BIG)
        if p == HOME:
            print(paint(f"  {'':>9}  в ~/Library:", "2"))
            top_lines(part[lib], 6, indent="    ", min_size=BIG)
    rest_size = max(used - sum(big.values()), 0)
    print(f"{size_col(rest_size)}  {paint('macOS, снимки Time Machine и то, что нельзя прочитать без прав', '1')}")
    print()
    print(paint("Часть папок закрыта правами macOS (Корзина, почта, данные других пользователей), "
                "их размер попал в последнюю строку.", "2"))
    print(paint("Глубже: mnrh disk top ~/Library. Что можно почистить: mnrh disk", "2"))


def scan_disk():
    global items, safe, review, busy
    items.clear()
    covered.clear()
    group_hints.clear()
    for scan in (scan_ides, scan_build_outputs, scan_gradle, scan_konan, scan_simple_caches, scan_extra_caches,
                 scan_brew, scan_dev_caches, scan_downloads, scan_orphans, scan_simulators, scan_avds,
                 scan_archives, scan_app_caches):
        scan()
    measure_items()


def measure_items(scoped=False):
    global items, safe, review, busy
    with ThreadPoolExecutor(max_workers=8) as pool:
        pending = {it: [pool.submit(du_bytes, p) for p in it.paths] for it in items if it.size is None}
        for it, futs in pending.items():
            it.size = sum(f.result() for f in futs)

    items = [it for it in items if (scoped and (it.size or it.action)) or it.size >= MIN_SHOW
             or (it.action and not it.paths)]
    safe = sorted((i for i in items if i.level == SAFE), key=lambda i: -i.size)
    review = sorted((i for i in items if i.level == REVIEW), key=lambda i: -i.size)
    running = {app: app_running(app) for app in {it.app for it in items if it.app}}
    busy = {id(it): running[it.app] for it in items if it.app}


def scoped_clean(scope, options):
    allowed = {"gradle": ("--builds",), "sim": ("--runtimes",), "kotlin": ()}
    dry = clean_options(options, *allowed[scope])
    items.clear()
    covered.clear()
    group_hints.clear()
    if scope == "gradle":
        scan_gradle(versions_only=True)
        if "--builds" in options:
            scan_build_outputs(gradle_only=True)
    elif scope == "kotlin":
        scan_konan()
    else:
        try:
            scan_sim_data("--runtimes" in options)
        except OSError as err:
            sys.exit(f"Проверка симуляторов не удалась · {err}")
    measure_items(scoped=True)
    if not items:
        print("Удалять нечего.")
        return
    for it in items:
        print(f"  {human(it.size)}  {label_of(it)}")
    pending = plan(items)
    if dry:
        return
    if not pending:
        sys.exit("Все пункты пропущены.")
    if confirm("Удалить перечисленное?", has_flag(options, "-y", "--yes")):
        sys.exit(run_cleanup(pending, skipped=len(items) - len(pending)))
    print("Отменено.")


def app_name(it):
    if it.app == "Xcode":
        return "Xcode или дождись завершения сборки"
    if it.app == "gradle":
        return "демоны Gradle (mnrh ram clean --daemons)"
    if it.app == "android-images":
        return "Android Emulator"
    if it.app.startswith("avd:"):
        return f"эмулятор {it.app[4:]}"
    return it.app


def blocked(it):
    return busy.get(id(it), False)


def entries(group):
    """Пункты и группы по убыванию размера: (размер, пункт или None, заголовок группы, части группы)."""
    out, groups = [], {}
    for it in group:
        if it.group:
            groups.setdefault(it.group, []).append(it)
        else:
            out.append((it.size, it, None, None))
    for title, parts in groups.items():
        if len(parts) == 1:
            out.append((parts[0].size, parts[0], None, None))
        else:
            out.append((sum(p.size for p in parts), None, title, sorted(parts, key=lambda p: -p.size)))
    return sorted(out, key=lambda e: -e[0])


def label_of(it):
    """Подпись пункта вне группы: у одиночной части группы к ней добавляется заголовок группы."""
    return f"{it.group} ({it.label})" if it.group else it.label


def hint_of(it):
    return group_hints.get(it.group) if it.group else it.hint


def note_of(it):
    hint = hint_of(it)
    return paint(f"   закрой {app_name(it)}", "33") if blocked(it) else paint(f"   {hint}", "2") if hint else ""


def show(title, group, parts_shown=SHOW_PARTS):
    if not group:
        return
    print(paint(title, "1;34"))
    for size, it, gtitle, parts in entries(group):
        if it:
            print(f"  {size_col(size)}  {label_of(it)}{note_of(it)}")
            continue
        hint = group_hints.get(gtitle)
        print(f"  {size_col(size)}  {gtitle}" + (paint(f"   {hint}", "2") if hint else ""))
        for p in parts[:parts_shown]:
            print(f"    {paint(f'{human(p.size):>9}', '2')}  {p.label}{note_of(p) if blocked(p) else ''}")
        rest = parts[parts_shown:]
        if rest:
            print(paint(f"    {'':>9}  и еще {len(rest)} на {human(sum(p.size for p in rest))}", "2"))
    print(paint(f"  {human(sum(i.size for i in group)):>9}  сумма размеров", "1") + "\n")


def scratch_checks(chosen):
    paths = {p for it in chosen if it.guard and it.guard[0] == "scratchpad" for p in it.paths}
    if not paths or audit:
        return None
    import tempcheck
    import tempview
    print("Сверяю папки Claude с проектами и журналами сессий…", flush=True)
    excluded = {p for _, group in temporary_groups() for p in group}
    excluded.update(p for it in chosen for p in it.paths)
    projects = tempcheck.Projects(DEV, excluded)
    return projects, tempview.references(HOME, paths)


def guard_reason(it, opened, checks=None):
    if not it.guard:
        return ""
    kind, base = it.guard
    if not all(dt.direct_path(path, base) for path in it.paths):
        return "путь изменился или ведёт через ссылку"
    if dt.in_use(it.paths, opened):
        return "есть открытые файлы" if opened is not None else "не удалось проверить открытые файлы"
    if kind == "orphan" and (not set(it.paths) <= set(orphan_paths())
                             or any(time.time() - last_change(p) < RECENT_DAYS * 86400 for p in it.paths)):
        return "данные изменились или приложение установлено"
    if kind in ("temp", "scratchpad") and not all(dt.stale_temp(path) for path in it.paths):
        return "временные файлы ещё используются или изменились"
    if kind == "scratchpad":
        if checks is None or len(it.paths) != 1:
            return "нужна отдельная сверка при ручном выборе"
        import tempcheck
        path = it.paths[0]
        projects, (hits, live, errors) = checks
        if errors or live is None:
            return "не удалось проверить сессии Claude"
        if live.intersection(hits.get(path, set())):
            return "путь упомянут в запущенной сессии Claude"
        report = tempcheck.inspect(path, projects, guard=True)
        if report.reason():
            return report.reason()
        if projects.errors:
            return "поиск копий в проектах не завершён"
        if not dt.direct_path(path, base) or not dt.stale_temp(path) or dt.in_use([path], dt.open_paths()):
            return "папка занята, изменилась или недоступна"
    if kind == "project" and not all(dt.ignored_output(base, path) for path in it.paths):
        return "состав проекта изменился, проверь Git"
    if kind == "updates" and not set(it.paths).issubset(dt.unity_duplicates(base)):
        return "набор дубликатов изменился"
    return ""


def remove(it):
    if it.action:
        if it.action() is False:
            raise OSError("команда завершилась с ошибкой")
        for path in it.paths:
            it.verify(path)
    else:
        for path in it.paths:
            # Метка Time Machine лежит на самой папке, новая папка на ее месте снова попала бы в копию.
            dt.remove_checked(path, (HOME, USER_CACHE, USER_TEMP, "/private/tmp"), keep_folder=exclusions.marked(path))


def plan(chosen):
    checks = scratch_checks(chosen)
    opened = dt.open_paths() if any(it.guard for it in chosen) else None
    pending = []
    for it in chosen:
        reason = "занят" if app_running(it.app) or blocked(it) else guard_reason(it, opened, checks)
        if reason:
            print(paint(f"  Пропущено · {label_of(it)} · {reason}", "33"))
        else:
            pending.append(it)
    trash = sum(it.size for it in pending if it.group in TO_TRASH)
    direct = [it for it in pending if it.group not in TO_TRASH]
    raw = sum(it.size for it in direct)
    title = "Сумма размеров" if audit else "Всего к удалению"
    print(paint(f"{title}  {dt.gb(raw)}", "1;36"), flush=True)
    if trash:
        print(f"Отдельно в Корзину  {dt.gb(trash)} · место освободится после её очистки")
    if raw >= MIN_SHOW:
        try:
            size = dt.estimate([p for it in direct for p in it.paths])
            size += sum(it.size for it in direct if not it.paths)
            print(f"Оценка без повторного учёта клонов APFS  {dt.gb(size)}")
        except OSError:
            print("Не удалось проверить все клоны APFS, показана сумма размеров.")
        print("Это размер файлов. Общие блоки APFS могут остаться занятыми.")
    if raw:
        note = snapshots.warning(snapshots.local_snapshots())
        if note:
            print(paint(note, "33"))
    return pending


def run_cleanup(chosen, skipped=0, ask=False):
    checks = scratch_checks(chosen)
    opened = dt.open_paths() if any(it.guard for it in chosen) else None
    sys.stdout.flush()
    removed = []
    before = dt.measure()
    done = failed = trashed = 0
    for it in chosen:
        name = label_of(it)
        if it.paths and not any(os.path.lexists(p) for p in it.paths):
            # Удалено раньше вместе с другим пунктом, который включал этот путь.
            done += 1
            print(f"  {paint('✓', '32')} {name} · уже удалено", flush=True)
            continue
        try:
            reason = f"закрой {app_name(it)}" if app_running(it.app) else guard_reason(it, opened, checks)
            if reason:
                print(f"  {paint('пропущено', '33')} · {name} · {reason}")
                skipped += 1
                continue
            remove(it)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            failed += 1
            print(f"  {paint('✗ ошибка', '31')} · {name} · {error}")
            continue
        if it.group in TO_TRASH:
            trashed += it.size
        else:
            removed.extend(it.paths)
        done += 1
        print(f"  {paint('✓', '32')} {name}", flush=True)
    after = dt.measure()
    print(f"\nВыполнено {done} · пропущено {skipped} · ошибок {failed}")
    print(paint(dt.space_report(before, after), "1"))
    print("Оценка macOS уже включает свободное место. На оба показателя влияют другие процессы.")
    if done:
        local = snapshots.local_snapshots()
        match = snapshots.matching_snapshot(local, removed)
        if match:
            print(paint(f"В снимке Time Machine от {match.date} найдены пути удалённых файлов или папок.", "33"))
            print("Их блоки могут остаться занятыми. Размер удерживаемых данных неизвестен.")
        elif local is None or local:
            print(paint(snapshots.warning(local), "33"))
        if local:
            print("macOS освобождает это место по мере необходимости. Просмотр · mnrh disk snapshots")
            if ask and removed:
                failed += snapshots.offer(local)
    if trashed:
        print(f"В Корзине ещё {dt.gb(trashed)}. Место освободится после её очистки.")
    return 1 if failed or skipped else 0


def ordered(group):
    """Пункты в том порядке, в каком они в меню и в сводке: группы целиком, части по убыванию."""
    return [x for _, it, _, parts in entries(group) for x in ([it] if it else parts)]


def choose(previous=None):
    from menu import pick_many
    rows, order = [], []
    for title, group in (("Безопасно, пересоздается само", safe), ("Осознанно, прочитай пояснение", review)):
        if not group:
            continue
        rows.append((None, title))
        order.append(None)
        for size, it, gtitle, parts in entries(group):
            if gtitle:
                hint = group_hints.get(gtitle)
                rows.append((None, f"  {gtitle} · {human(size)}" + (f"  \x1b[2m{hint}\x1b[0m" if hint else "")))
                order.append(None)
            for x in [it] if it else parts:
                note = f"закрой {app_name(x)}" if blocked(x) else ((x.hint or "") if gtitle else (hint_of(x) or ""))
                indent = "    " if gtitle else ""
                label = x.label if gtitle else label_of(x)
                rows.append((label, f"{human(x.size):>8}  {indent}{label}" +
                             (f"  \x1b[2m{note}\x1b[0m" if note else "")))
                order.append(x)
    marked = {i for i, it in enumerate(order) if it is not None and it.marked and not blocked(it)}
    if previous is not None:
        marked = {i for i, it in enumerate(order) if it is not None and it in previous}

    def summary(marks):
        selected = [order[i] for i in marks if order[i] is not None and not blocked(order[i])]
        trash = sum(it.size for it in selected if it.group in TO_TRASH)
        total = sum(it.size for it in selected) - trash
        return f"удалить {dt.gb(total)}" + (f" · в Корзину {dt.gb(trash)}" if trash else "")

    picked = pick_many(rows, title="\x1b[1;35mmnrh disk\x1b[0m  \x1b[2mчто удалить?\x1b[0m", marked=marked, summary=summary)
    if picked is None:
        return None
    return [order[i] for i in sorted(picked) if order[i] is not None]


def main():
    dry = clean_options(args[1:]) if apply else False
    if args[:1] == ["temp"]:
        if set(args[1:]) - {"--sessions", "--check"} or len(args) != len(set(args)):
            sys.exit("mnrh disk temp [--check] [--sessions] · только просмотр")
        import tempview
        tempview.show(temporary_groups(), human, HOME, sessions="--sessions" in args,
                      check=DEV if "--check" in args else None)
        return
    if args[:1] == ["snapshots"]:
        if len(args) != 1:
            sys.exit("mnrh disk snapshots не принимает параметры. Удаление доступно только в меню.")
        sys.exit(snapshots.manage())
    if args[:1] == ["top"]:
        disk_top()
        sys.exit(0)
    if audit and set(args[1:]) - {"--apply", "-y", "--yes"}:
        sys.exit("Неизвестные параметры disk audit")
    if not apply and not audit and args not in ([], ["status"]):
        sys.exit("Неизвестные параметры disk. Справка · mnrh disk -h")

    if sys.stdout.isatty():
        print(paint("Проверяю сборки, кеши и занятые файлы…", "2"), flush=True)
    scan_disk()
    print(dt.space_status(dt.measure()))
    if not apply and not audit:
        local = snapshots.local_snapshots()
        if local is None or local:
            print(snapshots.warning(local))
        if local:
            print("Просмотр · mnrh disk snapshots")
    print()
    if not apply:
        show("Безопасно, пересоздается само:", safe)
        show("Осознанно, прочитай пояснение:", review, len(review) if audit else SHOW_PARTS)
        print("Временные папки, включая занятые · mnrh disk temp")
        if audit:
            if items:
                print(paint("Оценка для всех доступных пунктов без системных папок", "1;34"))
                plan(items)
                print()
            disk_audit()

    if not safe and not review:
        print("Чистить нечего.")
        sys.exit(0)
    if not apply:
        print(paint("Выбрать и удалить: mnrh disk clean", "2"))
        sys.exit(0)

    if dry:
        preset = [it for it in safe if it.marked]
        show("Предпросмотр без удаления", preset)
        plan(ordered(preset))
        return
    interactive = sys.stdin.isatty() and sys.stdout.isatty() and not assume_yes
    if not interactive:
        if not assume_yes:
            print("Не терминал, выбрать нельзя. Удалить только безопасное без вопросов: mnrh disk clean -y")
            sys.exit(2)
        preset = [it for it in safe if it.marked]
        if not preset:
            print("Безопасно удалять нечего.")
            sys.exit(0)
        show("Предварительно отмечено:", preset)
        pending = plan(ordered(preset))
        if not pending:
            print("Нет доступных пунктов. Ничего не удалено.")
            sys.exit(0)
        sys.exit(run_cleanup(pending, skipped=len(preset) - len(pending)))

    from menu import choice

    chosen = None
    while True:
        chosen = choose(chosen)
        if not chosen:
            print("Ничего не удалено.")
            sys.exit(0)
        print(paint(f"\nВыбрано пунктов  {len(chosen)}", "1;34"))
        for size_, it, gtitle, parts in entries(chosen):
            if it:
                warn = paint(f"  {hint_of(it)}", "2") if it.level == REVIEW and hint_of(it) else ""
                print(f"  {size_col(size_)}  {label_of(it)}{warn}")
                continue
            hint = group_hints.get(gtitle)
            warn = paint(f"  {hint}", "2") if parts[0].level == REVIEW and hint else ""
            print(f"  {size_col(size_)}  {gtitle}{warn}")
            for p in parts:
                print(f"    {paint(f'{human(p.size):>9}', '2')}  {p.label}")
        print()
        pending = plan(chosen)
        if not pending:
            print("Все выбранные пункты пропущены. Ничего не удалено.")
            sys.exit(0)
        answer = choice("Удалить?", [("go", "Удалить", "yд"), ("back", "← К списку", "nн"), ("quit", "Выйти", "qй")],
                        default=1, back="back")
        if answer == "go":
            break
        if answer == "quit":
            print("Ничего не удалено.")
            sys.exit(0)
    sys.exit(run_cleanup(pending, skipped=len(chosen) - len(pending), ask=True))


if __name__ == "__main__":
    main()
