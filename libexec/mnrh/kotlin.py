import os
import re
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
from mnrhlib import (BAD, KOTLIN_FILES, KOTLIN_PLUGIN, OK, du_bytes, has_flag, human, konan_prebuilts, konan_unused,
                     kotlin_version_of, kotlin_versions_in_use, kotlin_versions_of, paint, project_dirs, projects,
                     version_key)

from project_update import guarded, scope

args = sys.argv[1:]
if has_flag(args, "-h", "--help") or (args and args[0] not in ("status", "clean", "--check", "update")):
    print("mnrh kotlin                    меню с действиями (без терминала — то же, что status)")
    print("mnrh kotlin status             версии Kotlin: какие проекты на чём, скачанные Kotlin/Native")
    print("mnrh kotlin --check            ещё сверить с последней версией Kotlin (нужна сеть)")
    print("mnrh kotlin update             обновить Kotlin до последней версии: выбрать проекты в списке")
    print("mnrh kotlin update <проект>… -y   без вопросов; --all — все отстающие; --version 2.4.21 — своя версия")
    print("mnrh kotlin clean              удалить Kotlin/Native версий, которые не использует ни один проект")
    print("                               -n для предпросмотра, без терминала для удаления нужен -y")
    sys.exit(0 if has_flag(args, "-h", "--help") else 2)
assume_yes = has_flag(args, "-y", "--yes")
METADATA = "https://repo1.maven.org/maven2/org/jetbrains/kotlin/kotlin-gradle-plugin/maven-metadata.xml"


def sizes(paths):
    with ThreadPoolExecutor(max_workers=8) as pool:
        return sum(pool.map(du_bytes, paths))


def latest():
    try:
        with urllib.request.urlopen(METADATA, timeout=10) as r:
            text = r.read().decode()
    except Exception:
        return None
    stable = [v for v in re.findall(r"<version>([^<]+)</version>", text) if re.fullmatch(r"\d+\.\d+\.\d+", v)]
    return max(stable, key=version_key) if stable else None


def status():
    used = kotlin_versions_in_use()
    native = konan_prebuilts()
    newest = latest() if has_flag(args, "--check") else None
    if not used and not native:
        print("Ни в одном проекте не нашёл версию Kotlin, Kotlin/Native не скачан.")
        return
    print(paint("Версии Kotlin:", "1;34"))
    for v in sorted(set(used) | set(native), key=version_key, reverse=True):
        who = ", ".join(sorted(used.get(v, [])))
        print(f"  {v:<8} " + (f"проекты: {who}" if who else paint("не используется", "33")))
        size = sizes(native.get(v, []))
        if size:
            hint = paint("   -> mnrh kotlin clean", "2") if not who else ""
            print(f"           Kotlin/Native {human(size)}{hint}")
    if used:
        old, deps = konan_unused(used)
        if deps:
            print(f"\nLLVM и инструменты от старых Kotlin/Native: {human(sizes(deps))}"
                  + paint("   -> mnrh kotlin clean", "2"))
    if newest:
        behind = [v for v in used if version_key(v) < version_key(newest)]
        print(f"\nПоследняя версия Kotlin: {newest}"
              + (f". Отстают: {', '.join(sorted(behind, key=version_key))}" if behind else ", все проекты на ней."))
        if behind:
            print(paint("Обновить: mnrh kotlin update", "2"))


def clean():
    from disk import scoped_clean
    scoped_clean("kotlin", args[1:])


KSP = [
    # libs.versions.toml и gradle.properties: ksp, ksp-version, kspVersion, google-ksp; ext.ksp_version = '…'
    re.compile(r"""^\s*(?:ext\.)?[\w-]*ksp[\w-]*["']?\s*=\s*["']?([^"'\s]+)""", re.M | re.I),
    # id("com.google.devtools.ksp") version "…", id 'com.google.devtools.ksp' version '…', classpath и { id = …, version = … }
    re.compile(r"""["']com\.google\.devtools\.ksp["']\s*\)?\s*version\s*\(?\s*["']([^"']+)["']"""),
    re.compile(r"""com\.google\.devtools\.ksp(?::symbol-processing-gradle-plugin:|["'].*?\bversion\s*=\s*")([^"'$]+)"""),
]


def ksp_tied(proj, target):
    """KSP1 вида 2.0.21-1.0.28 собран под одну версию Kotlin, KSP2 (2.x.y) от неё не зависит."""
    for root, files in project_dirs(proj, 2):
        for name in files:
            if name not in KOTLIN_FILES and not name.endswith(".versions.toml"):
                continue
            try:
                with open(os.path.join(root, name), encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            found = [m.group(1) for rx in KSP for m in rx.finditer(text)]
            for ref in re.findall(r'com\.google\.devtools\.ksp".*?version\.ref\s*=\s*"([\w.-]+)"', text):
                found += re.findall(rf'^\s*{re.escape(ref)}\s*=\s*"([^"]+)"', text, re.M)
            for ksp in found:
                m = re.fullmatch(r"(\d+\.\d+\.\d+(?:-[\w.]+?)?)-1\.0\.\d+", ksp)
                if m and m.group(1) != target:
                    return ksp, m.group(1)
    return None


def kotlin_files(proj):
    """Что правит update: один ключ в libs.versions.toml либо все корневые kts с плагинами Kotlin текущей версии."""
    current, path, rx = kotlin_version_of(proj)
    if rx is not KOTLIN_PLUGIN:
        return [path]
    found = []
    for rel in ("build.gradle.kts", "settings.gradle.kts"):
        try:
            with open(os.path.join(proj, rel), encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        if any(m.group(2) == current for m in rx.finditer(text)):
            found.append(os.path.join(proj, rel))
    return found


def update_one(proj, target):
    current, path, rx = kotlin_version_of(proj)
    ksp = ksp_tied(proj, target)
    if ksp:
        return False, f"KSP {ksp[0]} собран под Kotlin {ksp[1]}: сначала обнови KSP (KSP2, версии 2.x, от Kotlin не зависит)"
    paths = kotlin_files(proj)
    rel = ", ".join(os.path.relpath(p, proj) for p in paths)
    for p in paths:
        with open(p, encoding="utf-8") as f:
            saved = f.read()
        if rx is KOTLIN_PLUGIN:
            text = rx.sub(lambda m: m.group(1) + target + m.group(3) if m.group(2) == current else m.group(0), saved)
        else:
            text = rx.sub(lambda m: m.group(1) + target + m.group(3), saved, count=1)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
    if not os.path.exists(os.path.join(proj, "gradlew")):
        return True, f"изменён {rel}; gradlew нет, сборку не проверял"
    started = time.time()
    try:
        r = subprocess.run(["./gradlew", "help", "--no-daemon", "-q"], cwd=proj, capture_output=True, text=True,
                           timeout=1800, stdin=subprocess.DEVNULL)
        ok, out = r.returncode == 0, (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        ok, out = False, "не уложился в 30 минут"
    if not ok:
        m = re.search(r"\* What went wrong:\s*(.*?)(?:\n\s*\* Try:|\Z)", out, re.S)
        tail = "\n".join("      " + l.strip() for l in (m.group(1) if m else out).splitlines() if l.strip())[-1200:]
        return False, f"проект на Kotlin {target} не настроился, {rel} вернул как был:\n{tail}"
    return True, f"за {int(time.time() - started)} с, изменён {rel}"


def update():
    target, selected, names = scope("kotlin", args[1:])
    target = target or latest()
    if not target:
        sys.exit("Не узнал последнюю версию Kotlin: нет сети? Укажи сам: mnrh kotlin update --version 2.4.21")
    behind, manual = [], []
    for proj in selected:
        info = kotlin_version_of(proj)
        if info and version_key(info[0]) < version_key(target):
            behind.append((proj, info[0]))
        elif not info and any(version_key(v) < version_key(target) for v in kotlin_versions_of(proj)):
            manual.append(os.path.basename(proj))
    if manual:
        print(paint(f"Не обновляю сам: {', '.join(manual)}. Kotlin там задан не в libs.versions.toml и не в plugins {{}} "
                    "корневых build.gradle.kts и settings.gradle.kts (Groovy, classpath, ext, вложенная папка) — "
                    "поправь руками.", "33"))
    if not behind:
        if not manual:
            print(f"Все проекты уже на Kotlin {target} или новее." if not names else "Среди названных отстающих нет.")
        return
    interactive = sys.stdin.isatty() and sys.stdout.isatty() and not assume_yes
    if interactive:
        from menu import choice, pick_many
        rows = [(os.path.basename(p), f"{os.path.basename(p):<22} {cur} → {target}") for p, cur in behind]
        marked = set(range(len(rows)))
        while True:
            picked = pick_many(rows, title=f"\x1b[1;35mmnrh kotlin update\x1b[0m  \x1b[2mобновить до {target}\x1b[0m",
                               marked=marked, summary=lambda m: f"отмечено {len(m)}")
            if not picked:
                print("Ничего не менял.")
                return
            marked = picked
            names_line = ", ".join(os.path.basename(behind[i][0]) for i in sorted(picked))
            answer = choice(f"Обновить {names_line} до Kotlin {target}?",
                            [("go", "Обновить", "yд"), ("back", "← К списку", "nн"), ("quit", "Выйти", "qй")],
                            default=1, back="back")
            if answer == "go":
                break
            if answer == "quit":
                print("Ничего не менял.")
                return
        behind = [behind[i] for i in sorted(picked)]
    print(paint(f"Обновляю до Kotlin {target}: {', '.join(os.path.basename(p) for p, _ in behind)}", "1;34"))
    print(paint("Каждый проект настраивается на новой версии (./gradlew help) — это и есть проверка. "
                "Первый раз скачаются плагины Kotlin.", "2"))
    done = []
    for proj, cur in behind:
        print(f"  {os.path.basename(proj)}: {cur} → {target} …", flush=True)
        ok, msg = guarded(proj, kotlin_files(proj), update_one, target)
        print(f"    {OK if ok else BAD} {msg}")
        if ok:
            done.append(os.path.basename(proj))
    if done:
        print(paint(f"\nГотово: {', '.join(done)}. Изменения не закоммичены — проверь сборку и закоммить. "
                    f"Старый Kotlin/Native убрать потом: mnrh kotlin clean", "2"))
    if len(done) != len(behind):
        sys.exit(1)


if args and args[0] == "clean":
    clean()
elif args and args[0] == "update":
    update()
else:
    status()
