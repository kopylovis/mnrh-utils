import glob
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
from mnrhlib import (APP_DIRS, checked, clean_options, HOME, OK, BAD, RECENT_DAYS, SUFFIXES, bundle_info, confirm, du_bytes, find_apps, has_flag, human,
                     last_change, orphan_paths, paint, run, strip, tilde)

args = sys.argv[1:]
if has_flag(args, "-h", "--help") or not args:
    print("mnrh uninstall                меню с действиями (без терминала — эта справка)")
    print("mnrh uninstall <Приложение>   удалить приложение вместе с его данными в ~/Library (в Корзину)")
    print("mnrh uninstall --orphans      остатки приложений, которых уже нет: кеши, контейнеры, данные")
    print("   -y                         не спрашивать; без терминала обязателен")
    print("   -n                         только показать, ничего не трогать")
    sys.exit(0 if args else 2)
assume_yes = has_flag(args, "-y", "--yes")
dry = clean_options([a for a in args if a.startswith("-")], "--orphans")

LIB = os.path.join(HOME, "Library")
# Где приложения оставляют данные и как там называются папки и файлы.
BY_ID = ["Caches", "Preferences", "Containers", "Saved Application State", "HTTPStorages",
         "WebKit", "Application Scripts", "Cookies", "Application Support", "Logs", "LaunchAgents",
         os.path.join("Preferences", "ByHost")]
def find_app(query):
    candidates = [a for a in find_apps(query) if not a.startswith("/System/")]
    if len(candidates) > 1:
        print("Подходит несколько, уточни:")
        for c in candidates:
            print(f"  {os.path.basename(c)[:-4]}")
        sys.exit(2)
    if not candidates:
        return None
    app = candidates[0]
    name = os.path.basename(app)[:-4]
    exact = name.lower() == query.lower().removesuffix(".app") or \
        (query.endswith(".app") and os.path.realpath(query) == os.path.realpath(app))
    if exact or dry:
        if not exact:
            print(f"Приложения «{query}» нет, ближе всего: {name}")
        return app
    # find_apps нашёл только похожее имя: «Code» — это и Xcode. Удалять не то нельзя молча.
    if assume_yes:
        sys.exit(f"Приложения «{query}» нет, похоже только {name}. С -y нужно точное имя: mnrh uninstall -y \"{name}\"")
    if not confirm(f"Приложения «{query}» нет. Имелось в виду {name} ({tilde(app)})?", False):
        sys.exit("Отменено.")
    return app


def as_string(text):
    """Строка для AppleScript: кавычки и обратные слэши в путях и идентификаторах не ломают скрипт."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def leftovers(bundle_id, target):
    for directory in APP_DIRS:
        for app in glob.glob(os.path.join(directory, "*.app")):
            if os.path.realpath(app) != os.path.realpath(target) and bundle_info(app)[0] == bundle_id:
                print("Установлена ещё одна копия приложения. Общие данные останутся.")
                return []
    found = []
    for sub in BY_ID:
        d = os.path.join(LIB, sub)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            if strip(n) == bundle_id and not os.path.islink(os.path.join(d, n)):
                found.append(os.path.join(d, n))
    return sorted(found)


def sizes(paths):
    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(zip(paths, pool.map(du_bytes, paths)))


def brew_cask(app):
    """Если приложение ставил brew, удалять лучше через него — иначе brew будет считать его установленным."""
    name = os.path.basename(app)
    for meta in glob.glob("/opt/homebrew/Caskroom/*/.metadata/*/*/Casks/*") + \
            glob.glob("/usr/local/Caskroom/*/.metadata/*/*/Casks/*"):
        try:
            with open(meta, errors="ignore") as f:
                text = f.read()
            if re.search(r"""(?:\bapp\s+|"app"\s*:\s*\[\s*)["']""" + re.escape(name) + r"""["']""", text):
                return meta.split("/Caskroom/")[1].split("/")[0]
        except OSError:
            continue
    return None


def to_trash(paths):
    """В Корзину через Finder, чтобы работало «Вернуть». Не вышло — переносим сами."""
    if not paths:
        return []
    items = ", ".join(f"POSIX file {as_string(p)}" for p in paths)
    r = subprocess.run(["osascript", "-e", f"tell application \"Finder\" to delete {{{items}}}"],
                       capture_output=True, text=True)
    if r.returncode == 0:
        return paths
    trash = os.path.join(HOME, ".Trash")
    moved = []
    for p in paths:
        dest = os.path.join(trash, os.path.basename(p))
        if os.path.exists(dest):
            dest += f" {time.strftime('%H-%M-%S')}"
        try:
            shutil.move(p, dest)
            moved.append(p)
        except OSError as e:
            print(f"{BAD} {tilde(p)}: {e.strerror}")
    return moved


def uninstall(query):
    app = find_app(query)
    if not app:
        sys.exit(f"Не нашёл приложение «{query}» в /Applications и ~/Applications")
    bundle_id, name = bundle_info(app)
    if not bundle_id:
        sys.exit(f"У {app} нет Info.plist с идентификатором — не рискую.")
    if app.startswith("/System/") or bundle_id in ("com.apple.Safari",):
        sys.exit("Это системное приложение macOS, удалить его нельзя.")
    rest = leftovers(bundle_id, app)
    size = sizes([app] + rest)
    print(f"{paint(os.path.basename(app)[:-4], '1')} ({bundle_id}), {human(size[app])}")
    if rest:
        print("Данные в ~/Library:")
        for p in rest:
            print(f"  {human(size[p]):>9}  {tilde(p)}")
    else:
        print("Данных в ~/Library не нашёл.")
    total = sum(size.values())
    cask = brew_cask(app)
    if cask:
        print(paint(f"Поставлено через brew ({cask}): приложение удалю через brew uninstall --cask.", "2"))
    if dry:
        return
    action = "Удалить приложение через brew, данные в Корзину" if cask else "Перенести в Корзину"
    if not confirm(f"{action}, всего {human(total)}?", assume_yes):
        print("Отменено.")
        return
    test = f"application id {as_string(bundle_id)} is running"
    try:
        checked(["osascript", "-e", f"if {test} then tell application id {as_string(bundle_id)} to quit"], timeout=15)
        if checked(["osascript", "-e", test], timeout=10).strip() != "false":
            sys.exit("Приложение не закрылось. Данные оставлены на месте.")
        if bundle_info(app)[0] != bundle_id or not set(rest) <= set(leftovers(bundle_id, app)):
            sys.exit("Список данных изменился. Повтори проверку.")
        if cask:
            checked(["brew", "uninstall", "--cask", cask], timeout=300)
            if os.path.lexists(app):
                sys.exit("Homebrew не удалил приложение. Данные оставлены на месте.")
    except OSError as err:
        sys.exit(f"Удаление прервано · {err}. Данные оставлены на месте.")
    if cask:
        targets = rest
    else:
        targets = [app] + rest
    moved = to_trash(targets) if targets else []
    if len(moved) != len(targets) or any(os.path.lexists(p) for p in targets):
        sys.exit(f"Удалено не всё. В Корзине {len(moved)} из {len(targets)}.")
    print(f"{OK} Приложение удалено. В Корзине {len(moved)} объектов.")


def orphans():
    found = orphan_paths()
    size = sizes(found)
    found = [p for p in found if size[p] >= 1048576]
    found.sort(key=lambda p: -size[p])
    if not found:
        print("Остатков удалённых приложений больше 1 МБ нет.")
        return
    now = time.time()
    fresh = {p for p in found if now - last_change(p) < RECENT_DAYS * 86400}
    print(paint("Остатки приложений, которых нет в системе:", "1;34"))
    for p in found:
        note = paint(f"   менялось за {RECENT_DAYS} дней — чем-то используется, не трогаю", "2") if p in fresh else ""
        print(f"  {human(size[p]):>9}  {tilde(p)}{note}")
    found = [p for p in found if p not in fresh]
    total = sum(size[p] for p in found)
    print(f"  {human(total):>9}  можно убрать")
    print(paint("Проверь список: бывает, что программа живёт не в /Applications (CLI, плагин, утилита из архива).", "2"))
    if dry or not found:
        return
    if not confirm("Перенести в Корзину то, что можно убрать?", assume_yes):
        print("Отменено.")
        return
    if not set(found) <= set(orphan_paths()) or any(time.time() - last_change(p) < RECENT_DAYS * 86400 for p in found):
        sys.exit("Список остатков изменился. Повтори проверку.")
    moved = to_trash(found)
    if len(moved) != len(found):
        sys.exit("Удалены не все остатки.")
    print(f"{OK} В Корзине: {len(moved)}, около {human(sum(size[p] for p in moved))}")


if __name__ == "__main__":
    if has_flag(args, "--orphans"):
        orphans()
    else:
        query = next((a for a in args if not a.startswith("-")), None)
        if not query or sum(not a.startswith("-") for a in args) != 1:
            sys.exit("mnrh uninstall <Приложение>")
        uninstall(query)
