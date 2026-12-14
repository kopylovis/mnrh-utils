import glob
import json
import os
import re
import shutil
import subprocess
import sys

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


def run(cmd, timeout=30, env=None):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=parse_env(env)).stdout
    except (subprocess.TimeoutExpired, FileNotFoundError, PermissionError):
        return ""


PS_BLOCKED = ("Список процессов прочитать не удалось: запуск ps и top запрещен (песочница proxy-сессии Claude Code "
              "или нет прав).")
PS_BLOCKED_HINT = ("Демоны, сироты и сессии отсюда не видны и не остановятся. Запусти команду в обычном терминале, "
                   "а из proxy-сессии через agentmeister host-run.")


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
TOSSLING_PATHS = tuple(os.path.join(d, name) for name in ("tossling", "tossy")
                    for d in ("/opt/homebrew/bin", "/usr/local/bin", os.path.join(HOME, ".local", "bin")))


def tossling_path():
    for name in ("tossling", "tossy"):
        found = shutil.which(name)
        if found:
            return found
    return next((p for p in TOSSLING_PATHS if os.access(p, os.X_OK)), None)


AGENTMEISTER_PATHS = tuple(os.path.join(d, "agentmeister")
                           for d in ("/opt/homebrew/bin", "/usr/local/bin", os.path.join(HOME, ".local", "bin")))


def agentmeister_path():
    """Путь к agentmeister: mnrh agentmeister, todo, shot и deps передают ему все аргументы."""
    forced = os.environ.get("MNRH_AGENTMEISTER")
    if forced is not None:
        return forced if os.access(forced, os.X_OK) else None
    return shutil.which("agentmeister") or next((p for p in AGENTMEISTER_PATHS if os.access(p, os.X_OK)), None)


def read_config():
    conf = {}
    try:
        with open(CONFIG) as f:
            for line in f:
                key, sep, value = line.strip().partition("=")
                if sep:
                    conf[key.strip()] = value.strip()
    except OSError:
        pass
    return conf


def write_config(**values):
    conf = read_config()
    conf.update(values)
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    with open(CONFIG, "w") as f:
        for key, value in conf.items():
            f.write(f"{key}={value}\n")


def projects_dir():
    path = os.environ.get("MNRH_PROJECTS") or read_config().get("projects") or DEFAULT_DEV
    return os.path.abspath(os.path.expanduser(path))


DEV = projects_dir()


def projects():
    if not os.path.isdir(DEV):
        return []
    return sorted(os.path.join(DEV, d) for d in os.listdir(DEV)
                  if os.path.isdir(os.path.join(DEV, d, ".git")))


def gradle_versions_in_use():
    used = {}
    for proj in projects():
        props = os.path.join(proj, "gradle", "wrapper", "gradle-wrapper.properties")
        try:
            text = open(props, encoding="utf-8").read()
        except OSError:
            continue
        m = re.search(r"gradle-([\d.]+)-(bin|all)\.zip", text)
        if m:
            used.setdefault(m.group(1), []).append(os.path.basename(proj))
    return used


def version_key(name):
    return [int(n) for n in re.findall(r"\d+", name)]


KOTLIN_TOML = re.compile(r'^(\s*kotlin(?:[-_]?[vV]ersion)?\s*=\s*")([^"]+)(")', re.M)
KOTLIN_PLUGIN = re.compile(r'((?:kotlin\("[\w.-]+"\)|id\("org\.jetbrains\.kotlin\.[\w.-]+"\))\s+version\s+")([^"$]+)(")')


def kotlin_version_of(proj):
    """(версия, файл, регулярка с версией во второй группе): libs.versions.toml, иначе plugins {} корневых скриптов."""
    for rel, rx in (("gradle/libs.versions.toml", KOTLIN_TOML), ("build.gradle.kts", KOTLIN_PLUGIN),
                    ("settings.gradle.kts", KOTLIN_PLUGIN)):
        path = os.path.join(proj, rel)
        try:
            text = open(path, encoding="utf-8").read()
        except OSError:
            continue
        m = rx.search(text)
        if m and re.fullmatch(r"\d+\.\d+\.\d+(-[\w.]+)?", m.group(2)):
            return m.group(2), path, rx
    return None


def kotlin_versions_in_use():
    used = {}
    for proj in projects():
        info = kotlin_version_of(proj)
        if info:
            used.setdefault(info[0], []).append(os.path.basename(proj))
    return used


KONAN = os.path.join(HOME, ".konan")


def konan_prebuilts():
    """{версия: [папки]} скачанных Kotlin/Native в ~/.konan."""
    found = {}
    for p in glob.glob(os.path.join(KONAN, "kotlin-native-prebuilt-*")):
        m = re.search(r"-(\d+\.\d+\.\d+(?:-[\w.]+)?)$", os.path.basename(p))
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
            props += open(os.path.join(p, "konan", "konan.properties"), encoding="utf-8", errors="replace").read()
        except OSError:
            pass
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
    return found


def remove_under_home(path):
    import shutil as _shutil
    if not path.startswith(HOME + os.sep) or path.rstrip("/") == HOME:
        return
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
    else:
        _shutil.rmtree(path, ignore_errors=True)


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
    out = run(["/bin/zsh", "-l", "-i", "-c", "echo $PATH"], timeout=20, env=env).strip().splitlines()
    return out[-1].split(":") if out else []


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


def project_root(cwd=None):
    cwd = os.path.abspath(cwd or os.getcwd())
    out = run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], timeout=5).strip()
    return out or cwd


def find_project(query=None, cwd=None):
    if not query:
        return project_root(cwd), None
    if query in ("~", "root", "home"):
        return HOME, None
    path = os.path.abspath(os.path.expanduser(query))
    if os.path.isdir(path) and ("/" in query or query.startswith(("~", "."))):
        return project_root(path), None
    root = projects_dir()
    names = sorted(d for d in os.listdir(root) if os.path.isdir(os.path.join(root, d)) and not d.startswith(".")) \
        if os.path.isdir(root) else []
    hits = [d for d in names if d.lower() == query.lower()] or \
        [d for d in names if d.lower().startswith(query.lower())]
    if len(hits) == 1:
        return os.path.join(root, hits[0]), None
    if hits:
        return None, f"«{query}» подходит к нескольким проектам: {', '.join(hits)}"
    return None, f"проекта «{query}» нет в {tilde(root)}"


# Остатки удаленных приложений в ~/Library: mnrh uninstall --orphans и mnrh disk.
SUFFIXES = (".plist", ".savedState", ".binarycookies")
BUNDLE_ID = re.compile(r"^[A-Za-z0-9-]+(\.[A-Za-z0-9_-]+){2,}$")
# Консольные инструменты и фоновые службы без своего .app: их данные не остатки.
TOOLS = ("org.swift.", "com.firebase.", "com.google.Keystone", "com.google.GoogleUpdater", "com.google.SoftwareUpdate",
         "com.microsoft.autoupdate", "org.cocoapods", "com.github.", "org.python.", "org.nodejs.", "com.docker.",
         "com.jetbrains.toolbox", "io.flutter.", "com.crashlytics.", "org.gradle.", "org.jetbrains.kotlin")
RECENT_DAYS = 7
ORPHAN_DIRS = ("Caches", "Containers", "Group Containers", "Application Support", "HTTPStorages", "WebKit",
               "Saved Application State", "Application Scripts", "Logs")


def strip(name):
    for s in SUFFIXES:
        if name.endswith(s):
            return name[: -len(s)]
    return name


def last_change(path):
    """Самое свежее изменение внутри (не глубже 3 уровней, чтобы не тормозить)."""
    newest = os.path.getmtime(path) if os.path.exists(path) else 0
    base = path.rstrip("/").count("/")
    for root, dirs, files in os.walk(path):
        if root.count("/") - base >= 3:
            dirs[:] = []
        for f in files:
            try:
                newest = max(newest, os.path.getmtime(os.path.join(root, f)))
            except OSError:
                pass
    return newest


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
