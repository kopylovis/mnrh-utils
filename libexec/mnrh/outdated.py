import glob
import os
import plistlib
import re
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
from mnrhlib import (apple_updates, android_sdk, brew_check, checked, OK, WARN, gradle_versions_in_use, has_flag, paint,
                     settings_path, version_key)

args = sys.argv[1:]
if has_flag(args, "-h", "--help") or args:
    print("mnrh outdated   что пора обновить: macOS и программы Apple, Homebrew, Android Studio и SDK,")
    print("                Gradle в проектах. Только показывает, ничего не ставит (нужна сеть, до двух минут)")
    sys.exit(0 if has_flag(args, "-h", "--help") else 2)

SDK = android_sdk()
STUDIO = "/Applications/Android Studio.app"


def brew():
    if not shutil.which("brew"):
        return None
    return [l for l in brew_check("outdated", "--verbose").splitlines() if l.strip()]


def android():
    info = {}
    try:
        with open(os.path.join(STUDIO, "Contents", "Info.plist"), "rb") as f:
            p = plistlib.load(f)
        info["studio"] = p.get("CFBundleShortVersionString")
    except OSError:
        pass
    tools = {}
    for m in glob.glob(os.path.join(SDK, "cmdline-tools", "*", "bin", "sdkmanager")) if SDK else []:
        folder = os.path.dirname(os.path.dirname(m))
        tools[m] = (os.path.basename(folder), tools_revision(folder))
    # Папка latest — та, что ставит SDK Manager; bootstrap — временная копия, берем ее, только если других нет.
    manager = max(tools, key=lambda m: (tools[m][0] != "bootstrap", tools[m][0] == "latest",
                                        version_key(tools[m][1] or "0")), default=None)
    info["tools"] = (tools[manager][1] or tools[manager][0]) if manager else None
    if manager:
        env = dict(os.environ)
        jbr = os.path.join(STUDIO, "Contents", "jbr", "Contents", "Home")
        if not env.get("JAVA_HOME") and os.path.isdir(jbr):
            env["JAVA_HOME"] = jbr
        out = checked([manager, "--list", "--newer"], env=env, timeout=120)
        if not out.strip():
            raise OSError("sdkmanager не вернул данные")
        info["old_tools"] = "only understands SDK XML versions up to" in out
        updates = out.split("Available Updates:", 1)[1] if "Available Updates:" in out else ""
        info["updates"] = [re.sub(r"\s*\|\s*", " ", l).strip() for l in updates.splitlines()
                           if "|" in l and not l.strip().startswith(("ID", "--", "Path"))]
    return info


def tools_revision(folder):
    """Pkg.Revision из source.properties: имя папки (latest, 19.0, bootstrap) о версии не говорит."""
    try:
        with open(os.path.join(folder, "source.properties"), encoding="utf-8", errors="replace") as f:
            m = re.search(r"^Pkg\.Revision\s*=\s*(\S+)", f.read(), re.M)
    except OSError:
        return None
    return m.group(1) if m else None


def gradle_latest():
    out = checked(["curl", "-fsS", "--max-time", "10", "https://services.gradle.org/versions/current"])
    m = re.search(r'"version"\s*:\s*"([^"]+)"', out)
    if not m:
        raise OSError("нет данных о Gradle")
    return m.group(1)


def section(title):
    print(f"\n{paint(title, '1')}")


print("Проверяю обновления…", flush=True)
errors = {}


def read_check(name, future, fallback):
    try:
        return future.result()
    except (OSError, ValueError, plistlib.InvalidFileException) as err:
        errors[name] = str(err)
        return fallback


with ThreadPoolExecutor(max_workers=4) as pool:
    jobs = [pool.submit(fn) for fn in (apple_updates, brew, android, gradle_latest)]
    mac = read_check("macOS", jobs[0], [])
    formulae = read_check("Homebrew", jobs[1], None)
    droid = read_check("Android", jobs[2], {})
    gradle_now = read_check("Gradle", jobs[3], None)
for name, reason in errors.items():
    print(f"{WARN} {name} · не удалось проверить · {reason}")

section("macOS и программы Apple")
if not mac and "macOS" not in errors:
    print(f"  {OK} Обновлений нет")
for title, version, restart in mac:
    name = title if title.endswith(version) else f"{title} {version}"
    print(f"  {WARN} {name}" + paint("  (с перезагрузкой)" if restart else "", "2"))
if mac:
    print(paint(f"  Поставить: {settings_path('settings', 'general', 'update')}", "2"))

if formulae is not None:
    section("Homebrew")
    if not formulae:
        print(f"  {OK} Всё свежее")
    else:
        names = [l.split()[0] for l in formulae]
        print(f"  {WARN} Устарело пакетов: {len(names)}")
        print(paint("  " + ", ".join(names[:25]) + (" …" if len(names) > 25 else ""), "2"))
        print(paint("  Обновить: brew upgrade (а сначала посмотреть: brew outdated)", "2"))

section("Android")
if droid.get("studio"):
    print(f"  Android Studio {droid['studio']}" + paint("  (обновляется из самой студии: Help → Check for Updates)", "2"))
if "Android" in errors:
    print("  Данные SDK недоступны")
elif droid.get("tools") is None:
    print(f"  {WARN} Нет command-line tools: SDK Manager → SDK Tools → Android SDK Command-line Tools (latest)")
elif droid.get("old_tools"):
    print(f"  {WARN} Command-line tools устарели ({droid['tools']}): не понимают новый формат SDK.")
    print(paint("  Поставить свежие: SDK Manager → SDK Tools → Android SDK Command-line Tools (latest)", "2"))
if droid.get("updates"):
    print(f"  {WARN} Обновления SDK: {len(droid['updates'])}")
    for u in droid["updates"][:10]:
        print(paint(f"    {u}", "2"))
elif droid.get("tools") and not droid.get("old_tools"):
    print(f"  {OK} SDK свежий")

section("Gradle в проектах")
used = gradle_versions_in_use()
if not used:
    print("  Проектов с Gradle wrapper нет.")
for v in sorted(used, key=version_key, reverse=True):
    behind = gradle_now and version_key(v) < version_key(gradle_now)
    mark = WARN if behind or not gradle_now else OK
    print(f"  {mark} {v:<8} {', '.join(sorted(used[v]))}")
if gradle_now and any(version_key(v) < version_key(gradle_now) for v in used):
    print(paint(f"  Последний Gradle {gradle_now}. Обновить проект: ./gradlew wrapper --gradle-version {gradle_now}", "2"))

sys.exit(1 if errors else 0)
