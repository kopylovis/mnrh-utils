import functools
import glob
import json
import os
import re
import subprocess
import sys
import tempfile

HOME = os.path.expanduser("~")
TTY = sys.stdout.isatty()


def parse_env(env=None):
    """Окружение для команд, чей вывод разбираем. В ru_RU ps и top пишут 0,1 вместо 0.1, и float() падает.
    LC_ALL перекрывает LC_NUMERIC, поэтому его значение переносим в LANG: язык сообщений остается тем же."""
    env = dict(os.environ if env is None else env)
    if env.get("LC_ALL"):
        env["LANG"] = env.pop("LC_ALL")
    env.pop("LC_ALL", None)
    env["LC_NUMERIC"] = "C"
    return env


def result(cmd, timeout=30, env=None):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout, env=parse_env(env))
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"таймаут {timeout} с")
    except OSError as exc:
        return subprocess.CompletedProcess(cmd, 127, "", str(exc))


def checked(cmd, timeout=30, env=None):
    proc = result(cmd, timeout, env)
    if proc.returncode:
        reason = "таймаут" if proc.returncode == 124 else f"код {proc.returncode}"
        raise OSError(f"{os.path.basename(cmd[0])} · {reason}")
    return proc.stdout


def run(cmd, timeout=30, env=None):
    return result(cmd, timeout, env).stdout


def apple_updates():
    proc = result(["softwareupdate", "--list"], timeout=120)
    output = proc.stdout + "\n" + proc.stderr
    items = re.findall(r"Title: ([^,\n]+), Version: ([^,\n]+),([^\n]*)", output)
    if proc.returncode or (not items and "No new software available" not in output):
        raise OSError("проверить обновления macOS не удалось" + (" (таймаут)" if proc.returncode == 124 else ""))
    return [(t.strip(), v.strip(), "Action: restart" in extra) for t, v, extra in items]


def brew_check(*args):
    return checked(["brew", *args], env=dict(os.environ, HOMEBREW_NO_AUTO_UPDATE="1"), timeout=120)


def clean_options(args, *extra):
    unknown = set(args) - {"-n", "--dry-run", "-y", "--yes", *extra}
    if unknown:
        sys.exit("Неизвестные параметры очистки · " + ", ".join(sorted(unknown)))
    dry = has_flag(args, "-n", "--dry-run")
    if dry and has_flag(args, "-y", "--yes"):
        sys.exit("Предпросмотр несовместим с -y. Ничего не изменено.")
    return dry


PS_BLOCKED = ("Список процессов прочитать не удалось: запуск ps и top запрещен (песочница proxy-сессии Claude Code "
              "или нет прав).")
PS_BLOCKED_HINT = "Демоны, сироты и сессии отсюда не видны и не остановятся. Запусти команду в обычном терминале."


def ps_allowed():
    """ps и top — setuid-программы, песочница proxy-сессии запрещает их запуск (pgrep при этом работает)."""
    try:
        subprocess.run(["ps", "-p", str(os.getpid()), "-o", "pid="], capture_output=True, timeout=10)
    except PermissionError:
        return False
    except (OSError, subprocess.TimeoutExpired):
        pass
    return True


def paint(text, code):
    return f"\033[{code}m{text}\033[0m" if TTY else text


OK = paint("✓", "32")
WARN = paint("!", "33")
BAD = paint("✗", "31")
DIM = "2"


def human(nbytes):
    gb = nbytes / 1073741824
    if gb >= 1:
        return f"{gb:.1f} ГБ"
    return f"{nbytes / 1048576:.0f} МБ"


def du_bytes(path):
    out = run(["du", "-sk", "--", path], timeout=300)
    m = re.match(r"(\d+)", out)
    return int(m.group(1)) * 1024 if m else 0


def tilde(path):
    return path.replace(HOME, "~", 1) if path.startswith(HOME) else path


# Entries macOS itself puts into PATH even when the folder does not exist yet:
# cryptex mounts and /etc/paths.d/10-pmk-global (/pkg/env/global/bin), which comes with the OS.
MACOS_PATH_ENTRIES = ("/pkg/env/global/bin",)


def macos_path_entry(path):
    return path in MACOS_PATH_ENTRIES or "cryptexd" in path or path.startswith("/var/run/com.apple.")


def has_flag(args, *names):
    return any(a in args for a in names)


SETTINGS_NAMES = {
    "settings": ("Системные настройки", "System Settings"),
    "privacy": ("Конфиденциальность и безопасность", "Privacy & Security"),
    "accessibility": ("Универсальный доступ", "Accessibility"),
    "automation": ("Автоматизация", "Automation"),
    "screen": ("Запись экрана и аудио", "Screen & System Audio Recording"),
    "notifications": ("Уведомления", "Notifications"),
    "allow": ("Разрешить уведомления", "Allow notifications"),
    "general": ("Основные", "General"),
    "login": ("Объекты входа и расширения", "Login Items & Extensions"),
    "background": ("Разрешить в фоне", "Allow in the Background"),
    "update": ("Обновление ПО", "Software Update"),
    "network": ("Сеть", "Network"),
    "firewall": ("Брандмауэр", "Firewall"),
    "trackpad": ("Трекпад", "Trackpad"),
    "scroll": ("Прокрутка и масштаб", "Scroll & Zoom"),
    "natural": ("Естественная прокрутка", "Natural scrolling"),
}
_english = None


def system_english():
    global _english
    if _english is None:
        langs = run(["defaults", "read", "-g", "AppleLanguages"], timeout=5)
        m = re.search(r'"?([A-Za-z]{2})', langs)
        _english = bool(m) and m.group(1).lower() != "ru"
    return _english


def settings_name(key):
    names = SETTINGS_NAMES.get(key)
    return (names[1] if system_english() else names[0]) if names else key


def settings_path(*keys):
    return " → ".join(settings_name(k) for k in keys)


CONFIG = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config"), "mnrh", "config")
DEFAULT_DEV = os.path.join(HOME, "Developer")
CONFIG_KEYS = {"projects", "icons", "scroll_mouse", "scroll_trackpad", "scroll_step"}


def shared_config():
    legacy = os.path.join(os.path.dirname(os.path.dirname(CONFIG)), "agentmeister", "config")
    return os.path.islink(CONFIG) and os.path.realpath(CONFIG) == os.path.realpath(legacy)


def read_config(*, strict=False):
    conf = {}
    shared = shared_config()
    try:
        with open(CONFIG, encoding="utf-8") as f:
            for line in f:
                key, sep, value = line.strip().partition("=")
                key = key.strip()
                if sep and (not shared or key in CONFIG_KEYS):
                    conf[key] = value.strip()
    except FileNotFoundError:
        pass
    except OSError:
        if strict:
            raise
    return conf


def write_config(**values):
    # Заменяем старую общую ссылку локальным файлом. Свои ссылки на dotfiles сохраняем.
    dest = CONFIG if shared_config() else os.path.realpath(CONFIG)
    conf = read_config(strict=True)
    conf.update(values)
    folder = os.path.dirname(dest)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for key, value in conf.items():
                f.write(f"{key}={value}\n")
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def projects_dir():
    path = os.environ.get("MNRH_PROJECTS") or read_config().get("projects") or DEFAULT_DEV
    return os.path.abspath(os.path.expanduser(path))


DEV = projects_dir()


def projects(include_worktrees=False):
    if not os.path.isdir(DEV):
        return []
    found = []
    for name in sorted(os.listdir(DEV)):
        path = os.path.join(DEV, name)
        git = os.path.join(path, ".git")
        if not os.path.islink(path) and os.path.isdir(git):
            found.append(path)
        elif include_worktrees and os.path.isfile(git) and not os.path.islink(path):
            if run(["git", "-C", path, "rev-parse", "--is-inside-work-tree"]).strip() == "true":
                found.append(path)
    return found


# gradle-8.14.3-bin.zip, gradle-9.1.0-rc-1-all.zip, gradle-9.0-milestone-1-bin.zip.
GRADLE_DIST = re.compile(r"gradle-(\d+(?:\.\d+)*(?:-[\w.-]+?)?)-(bin|all)\.zip")


SKIP_DIRS = {"build", "node_modules", "Pods", "DerivedData", "vendor"}


@functools.lru_cache(maxsize=None)
def project_dirs(proj, depth=3):
    """[(папка, файлы)]: сам проект и подпапки до depth уровней. Flutter, React Native и монорепозитории держат
    Gradle в android/ или apps/*/. Без build/, node_modules/, Pods/ и скрытых папок."""
    found = []
    for root, dirs, files in os.walk(proj):
        level = 0 if root == proj else os.path.relpath(root, proj).count(os.sep) + 1
        dirs[:] = sorted(d for d in dirs if level < depth and not d.startswith(".") and d not in SKIP_DIRS)
        found.append((root, tuple(files)))
    return tuple(found)


def project_label(proj, path):
    rel = os.path.relpath(path, proj)
    return os.path.basename(proj) + ("" if rel == "." else "/" + rel)


def gradle_versions_in_use():
    """{версия: [проекты]} из gradle-wrapper.properties в корне проекта и во вложенных папках (android/ и т. п.)."""
    used = {}
    for proj in projects(include_worktrees=True):
        for root, _ in project_dirs(proj):
            try:
                with open(os.path.join(root, "gradle", "wrapper", "gradle-wrapper.properties"), encoding="utf-8") as f:
                    text = f.read()
            except OSError:
                continue
            m = GRADLE_DIST.search(text)
            if m:
                used.setdefault(m.group(1), []).append(project_label(proj, root))
    return used


PRERELEASE = re.compile(r"\d+(?:\.\d+)+([-.]?(dev|snapshot|milestone|m|eap|preview|pre|alpha|a|beta|b|rc|cr)[-.]?(\d*))$",
                        re.I)
PRERELEASE_RANK = {"dev": -5, "snapshot": -5, "milestone": -4, "m": -4, "eap": -4, "preview": -4, "pre": -4,
                   "alpha": -3, "a": -3, "beta": -2, "b": -2, "rc": -1, "cr": -1}


def version_key(name):
    """Ключ сортировки версий: числа по порядку, нули в конце не важны (8.0 == 8.0.0), выпуск выше своих
    предварительных: 2.2.0-dev < -M1 < -alpha < -Beta1 < -RC < -RC2 < 2.2.0. Сравнивается и со списком чисел."""
    m = PRERELEASE.search(name)
    head = name[:m.start(1)] if m else name
    nums = [int(n) for n in re.findall(r"\d+", head)]
    while nums and nums[-1] == 0:
        nums.pop()
    return nums + ([PRERELEASE_RANK[m.group(2).lower()], int(m.group(3) or 0)] if m else [0])


KOTLIN_TOML = re.compile(r'^(\s*kotlin(?:[-_]?[vV]ersion)?\s*=\s*")([^"]+)(")', re.M)
KOTLIN_PLUGIN = re.compile(r'((?:kotlin\("[\w.-]+"\)|id\("org\.jetbrains\.kotlin\.[\w.-]+"\))\s+version\s+")([^"$]+)(")')


def kotlin_version_of(proj):
    """(версия, файл, регулярка с версией во второй группе): libs.versions.toml, иначе plugins {} корневых скриптов."""
    for rel, rx in (("gradle/libs.versions.toml", KOTLIN_TOML), ("build.gradle.kts", KOTLIN_PLUGIN),
                    ("settings.gradle.kts", KOTLIN_PLUGIN)):
        path = os.path.join(proj, rel)
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        m = rx.search(text)
        if m and re.fullmatch(r"\d+\.\d+\.\d+(-[\w.-]+)?", m.group(2)):
            return m.group(2), path, rx
    return None


KOTLIN_FILES = {"build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "gradle.properties"}
KOTLIN_ANY = [
    # kotlin("jvm") version "…", id("org.jetbrains.kotlin.android") version "…", id 'org.jetbrains.kotlin.jvm' version '…'
    re.compile(r"""(?:kotlin\(\s*["'][\w.-]+["']\s*\)|\bid\s*\(?\s*["']org\.jetbrains\.kotlin\.[\w.-]+["']\s*\)?)"""
               r"""\s*version\s*\(?\s*["']([^"'$]+)["']"""),
    # classpath("org.jetbrains.kotlin:kotlin-gradle-plugin:…"), classpath 'org.jetbrains.kotlin:kotlin-gradle-plugin:…'
    re.compile(r"""["']org\.jetbrains\.kotlin:kotlin-gradle-plugin:([^"'$]+)["']"""),
    # ext.kotlin_version = '…', val kotlinVersion = "…", extra["kotlin_version"] = "…", kotlin_version=… в gradle.properties
    re.compile(r"""\bkotlin[_.-]?[vV]ersion["']?\s*\]?\s*=\s*["']?(\d[^"'\s$]*)""", re.M),
    # libs.versions.toml: kotlin-gradle-plugin = "…", kotlinPlugin = "…"
    re.compile(r'^\s*kotlin(?:[-_]?(?:gradle[-_]?plugin|plugin|lang))?\s*=\s*"([^"]+)"', re.M | re.I),
]
KOTLIN_TOML_ENTRY = re.compile(r"""^.*["']org\.jetbrains\.kotlin(?:[.:][\w.-]+)?["'].*$""", re.M)


def kotlin_versions_of(proj):
    """Все версии Kotlin, которые нашлись в проекте и его вложенных Gradle-сборках, в любой форме записи.
    Для очистки: лишняя версия оставит Kotlin/Native на диске, пропущенная удалит нужный."""
    found = set()
    for root, files in project_dirs(proj):
        paths = [os.path.join(root, f) for f in files if f in KOTLIN_FILES or f.endswith(".versions.toml")]
        for path in paths:
            try:
                with open(path, encoding="utf-8", errors="replace") as stream:
                    text = stream.read()
            except OSError:
                continue
            versions = [m.group(1) for rx in [KOTLIN_TOML] + KOTLIN_ANY for m in rx.finditer(text)]
            if path.endswith(".toml"):
                for line in KOTLIN_TOML_ENTRY.findall(text):
                    m = re.search(r'version\.ref\s*=\s*"([\w.-]+)"', line)
                    if m:
                        ref = re.search(rf'^\s*{re.escape(m.group(1))}\s*=\s*"([^"]+)"', text, re.M)
                        versions += [ref.group(1)] if ref else []
                    versions += re.findall(r'\bversion\s*=\s*"([^"]+)"', line)
            found.update(v for v in versions if re.fullmatch(r"\d+\.\d+\.\d+(-[\w.-]+)?", v))
    info = kotlin_version_of(proj)
    if info:
        found.add(info[0])
    return found


def kotlin_versions_in_use():
    used = {}
    for proj in projects(include_worktrees=True):
        for v in kotlin_versions_of(proj):
            used.setdefault(v, []).append(os.path.basename(proj))
    return used


KONAN = os.path.join(HOME, ".konan")


def konan_prebuilts():
    """{версия: [папки]} скачанных Kotlin/Native в ~/.konan."""
    found = {}
    for p in glob.glob(os.path.join(KONAN, "kotlin-native-prebuilt-*")):
        m = re.search(r"-(\d+\.\d+\.\d+(?:-[\w.-]+)?)$", os.path.basename(p))
        if m:
            found.setdefault(m.group(1), []).append(p)
    return found


def konan_unused(used):
    """(Kotlin/Native версий не из used, LLVM и инструменты, которые не нужны оставшимся версиям)."""
    pre = konan_prebuilts()
    old = [p for v, paths in pre.items() if v not in used for p in paths]
    keep = [p for v, paths in pre.items() if v in used for p in paths]
    props = ""
    for p in keep:
        try:
            with open(os.path.join(p, "konan", "konan.properties"), encoding="utf-8", errors="replace") as stream:
                props += stream.read()
        except OSError:
            return old, []
    if not props:
        return old, []
    deps = [d for d in glob.glob(os.path.join(KONAN, "dependencies", "*"))
            if os.path.isdir(d) and os.path.basename(d) != "cache" and os.path.basename(d) not in props]
    return old, deps


def agp_of(proj):
    """Версия AGP: agp = "..." в libs.versions.toml, иначе id("com.android.…") version "..." в корневом скрипте."""
    for rel, rx in (("gradle/libs.versions.toml", r'^\s*agp\s*=\s*"([^"]+)"'),
                    ("build.gradle.kts", r'id\("com\.android\.[\w.]+"\)\s+version\s+"([^"$]+)"'),
                    ("settings.gradle.kts", r'id\("com\.android\.[\w.]+"\)\s+version\s+"([^"$]+)"')):
        try:
            text = open(os.path.join(proj, rel), encoding="utf-8").read()
        except OSError:
            continue
        m = re.search(rx, text, re.M)
        if m:
            return m.group(1)
    return None


def android_sdk():
    for sdk in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"),
                os.path.join(HOME, "Library", "Android", "sdk")):
        if sdk and os.path.isdir(sdk):
            return sdk
    return None


def process_memory():
    units = {"B": 1, "K": 1024, "M": 1048576, "G": 1073741824}
    mem, started = {}, False
    for line in run(["top", "-l", "1", "-stats", "pid,mem"]).splitlines():
        if line.startswith("PID"):
            started = True
            continue
        cols = line.split()
        if started and len(cols) >= 2:
            m = re.match(r"([\d.]+)([BKMG])", cols[1])
            if m:
                mem[cols[0]] = float(m.group(1)) * units[m.group(2)]
    return mem


def process_commands():
    cmds = {}
    for line in run(["ps", "-axo", "pid=,command="]).splitlines():
        parts = line.strip().split(" ", 1)
        if len(parts) == 2:
            cmds[parts[0]] = parts[1]
    return cmds


def simulator_memory():
    mem = process_memory()
    return sum(mem.get(pid, 0) for pid, cmd in process_commands().items()
               if "/CoreSimulator/" in cmd or "CoreSimulator.framework" in cmd)


def confirm(question, assume_yes):
    import sys as _sys
    if assume_yes:
        return True
    if not _sys.stdin.isatty():
        print("Не терминал, подтвердить нельзя. Повтори с -y")
        _sys.exit(2)
    try:
        from menu import choice
        return choice(question, [("yes", "Да", "yд"), ("no", "Нет", "nн")], default=1, back="no", esc="нет") == "yes"
    except OSError:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes", "д", "да")


def gradle_build_dirs(project):
    found = []
    for root, dirs, files in os.walk(project):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".idea", "Pods")]
        if "build" in dirs and ({"build.gradle", "build.gradle.kts"} & set(files)):
            found.append(os.path.join(root, "build"))
        dirs[:] = [d for d in dirs if d not in ("build", ".gradle")]
    pg = os.path.join(project, ".gradle")
    if os.path.isdir(pg):
        found.append(pg)
    from disktools import ignored_output
    return [p for p in found if ignored_output(project, p)]


def adb_path():
    import shutil as _shutil
    for sdk in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"),
                os.path.join(HOME, "Library", "Android", "sdk")):
        if sdk and os.access(os.path.join(sdk, "platform-tools", "adb"), os.X_OK):
            return os.path.join(sdk, "platform-tools", "adb")
    return _shutil.which("adb")


APP_DIRS = ["/Applications", os.path.join(HOME, "Applications"), "/Applications/Utilities"]


def bundle_info(app):
    """(bundle id, имя) из Info.plist приложения."""
    import plistlib as _plistlib
    try:
        with open(os.path.join(app, "Contents", "Info.plist"), "rb") as f:
            info = _plistlib.load(f)
    except Exception:
        return None, None
    return info.get("CFBundleIdentifier"), info.get("CFBundleName") or os.path.basename(app)[:-4]


def find_apps(query):
    """Приложения по имени: точное совпадение, иначе все, где имя начинается с запроса или содержит его."""
    import glob as _glob
    q = query.lower().removesuffix(".app")
    if os.path.isdir(query) and query.endswith(".app"):
        return [os.path.abspath(query)]
    candidates = []
    for d in APP_DIRS + ["/System/Applications", "/System/Applications/Utilities", "/System/Library/CoreServices"]:
        for app in _glob.glob(os.path.join(d, "*.app")):
            name = os.path.basename(app)[:-4].lower()
            if name == q:
                return [app]
            if q in name:
                candidates.append(app)
    return candidates


def login_path():
    """PATH, как в новой вкладке Терминала: login и interactive zsh."""
    env = {"HOME": HOME, "TERM": "xterm", "SHELL": "/bin/zsh"}
    # Shell integration can print control sequences before and after the command.
    out = run(["/bin/zsh", "-l", "-i", "-c", r"""builtin printf '\0%s\0' "$PATH" """], timeout=20, env=env)
    fields = out.split("\0")
    return fields[-2].split(":") if len(fields) >= 3 and fields[-2] else []


def git_versions():
    """[(путь, версия)] всех git, которыми пользуются терминал, IDE и Sourcetree; первый — тот, что в PATH."""
    found, seen = [], set()
    candidates = [os.path.join(d, "git") for d in login_path()]
    candidates += ["/usr/bin/git", "/Applications/Sourcetree.app/Contents/Resources/git_local/bin/git"]
    for path in candidates:
        if not os.access(path, os.X_OK) or os.path.isdir(path):
            continue
        real = os.path.realpath(path)
        if real in seen:
            continue
        seen.add(real)
        m = re.search(r"git version (\d+(?:\.\d+)+)", run([path, "--version"]))
        if m:
            found.append((path, m.group(1)))
    return found



# Остатки удаленных приложений в ~/Library: mnrh uninstall --orphans и mnrh disk.
SUFFIXES = (".plist", ".savedState", ".binarycookies")
BUNDLE_ID = re.compile(r"^[A-Za-z0-9-]+(\.[A-Za-z0-9_-]+){2,}$")
# Консольные инструменты и фоновые службы без своего .app: их данные не остатки.
TOOLS = ("org.swift.", "com.firebase.", "com.google.Keystone", "com.google.GoogleUpdater", "com.google.SoftwareUpdate",
         "com.microsoft.autoupdate", "org.cocoapods", "com.github.", "org.python.", "org.nodejs.", "com.docker.",
         "com.jetbrains.toolbox", "io.flutter.", "com.crashlytics.", "org.gradle.", "org.jetbrains.kotlin")
RECENT_DAYS = 7
ORPHAN_DIRS = ("Caches", "Containers", "Application Support", "HTTPStorages", "WebKit",
               "Saved Application State", "Application Scripts", "Logs")


def strip(name):
    for s in SUFFIXES:
        if name.endswith(s):
            return name[: -len(s)]
    return name


def last_change(path):
    def failed(err):
        raise err

    try:
        newest = os.lstat(path).st_mtime
        for root, dirs, files in os.walk(path, onerror=failed):
            for name in dirs + files:
                newest = max(newest, os.lstat(os.path.join(root, name)).st_mtime)
        return newest
    except OSError:
        return float("inf")


def installed_ids():
    ids = set()
    out = run(["mdfind", "-attr", "kMDItemCFBundleIdentifier", "kMDItemContentType == 'com.apple.application-bundle'"],
              timeout=60)
    for line in out.splitlines():
        m = re.search(r"kMDItemCFBundleIdentifier = (\S+)", line)
        if m and m.group(1) != "(null)":
            ids.add(m.group(1))
    # Без Spotlight тоже работаем: пробегаем папки приложений сами.
    for d in APP_DIRS + ["/System/Applications", "/System/Applications/Utilities"]:
        for app in glob.glob(os.path.join(d, "*.app")):
            bid, _ = bundle_info(app)
            if bid:
                ids.add(bid)
    return ids


def orphan_paths():
    """Папки и файлы в ~/Library с bundle id приложений, которых нет в системе. Без размеров и без проверки свежести."""
    lowered = {i.lower() for i in installed_ids()}

    def owned(base):
        b = base.lower()
        if b.startswith("com.apple.") or b.startswith("group.com.apple.") or \
                any(b.startswith(t.lower()) for t in TOOLS):
            return True
        if b.startswith("group."):
            b = b[len("group."):]
        b = re.sub(r"^[a-z0-9]{10}\.", "", b)  # префикс Team ID у Group Containers
        return any(b == i or b.startswith(i + ".") or i.startswith(b + ".") for i in lowered)

    found = []
    for sub in ORPHAN_DIRS:
        d = os.path.join(HOME, "Library", sub)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            base = strip(n)
            if BUNDLE_ID.match(base) and not owned(base):
                found.append(os.path.join(d, n))
    return found
