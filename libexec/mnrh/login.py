import glob
import os
import plistlib
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
from mnrhlib import checked, result, BAD, HOME, OK, WARN, has_flag, paint, run, settings_path, tilde

args = sys.argv[1:]
if has_flag(args, "-h", "--help") or (args and args[0] not in ("status", "off")):
    print("mnrh login              меню с действиями (без терминала — то же, что status)")
    print("mnrh login status       что запускается при входе и работает в фоне: чьё, подписано ли, запущено ли")
    print("mnrh login off <имя>    убрать из автозапуска (пункт входа или служба launchd; файл — в Корзину)")
    sys.exit(0 if has_flag(args, "-h", "--help") else 2)

UID = os.getuid()
PLACES = [
    ("Ваши службы (~/Library/LaunchAgents)", os.path.join(HOME, "Library", "LaunchAgents"), f"gui/{UID}", False),
    ("Службы для всех пользователей (/Library/LaunchAgents)", "/Library/LaunchAgents", f"gui/{UID}", True),
    ("Системные службы от root (/Library/LaunchDaemons)", "/Library/LaunchDaemons", "system", True),
]


def load(path):
    try:
        with open(path, "rb") as f:
            return plistlib.load(f)
    except Exception:
        return None


def program(p):
    prog = p.get("Program") or (p.get("ProgramArguments") or [None])[0]
    if prog and not prog.startswith("/"):
        # launchd ищет относительное имя в своём PATH.
        prog = shutil.which(prog, path="/usr/bin:/bin:/usr/sbin:/sbin") or prog
    if prog in ("/bin/sh", "/bin/bash", "/bin/zsh"):
        rest = [a for a in p.get("ProgramArguments", [])[1:] if a != "-c"]
        return prog, re.sub(r"\s+", " ", " ".join(rest)).strip()[:50]
    return prog, ""


def owner(prog):
    if not prog:
        return "?"
    app = re.search(r"/([^/]+)\.app/", prog)
    return app.group(1) if app else os.path.basename(prog)


def signature(prog):
    if not prog or not os.path.exists(prog):
        return None
    target = re.match(r"(.*?\.app)/", prog)
    out = subprocess.run(["codesign", "-dv", "--verbose=2", target.group(1) if target else prog],
                         capture_output=True, text=True).stderr
    if "not signed at all" in out:
        return "не подписано"
    if "Signature=adhoc" in out:
        return "adhoc"
    auth = re.search(r"Authority=([^\n]+)", out)
    if auth:
        who = auth.group(1)
        m = re.match(r"Developer ID Application: (.+?) \(", who)
        return m.group(1) if m else ("Apple" if "Software Signing" in who else who)
    return "?"


def running_labels():
    pids = {}
    for line in run(["launchctl", "list"]).splitlines()[1:]:
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and int(parts[0]) > 0:
            pids[parts[2]] = int(parts[0])
    for m in re.finditer(r"^\s+(\d+)\s+\S+\s+(\S+)$", run(["launchctl", "print", "system"]), re.M):
        if int(m.group(1)) > 0:
            pids.setdefault(m.group(2), int(m.group(1)))
    return pids


# По строке на пункт, имя и путь через табуляцию: в именах и путях бывает «, », и список {name, path} разъезжается.
LOGIN_ITEMS = ['set out to ""', 'tell application "System Events"', "repeat with i in every login item",
               "set out to out & (name of i as text) & tab & (path of i as text) & linefeed", "end repeat",
               "end tell", "return out"]


def login_items(strict=False):
    script = [a for line in LOGIN_ITEMS for a in ("-e", line)]
    out = (checked if strict else run)(["osascript", *script], timeout=15)
    items = []
    for line in out.splitlines():
        name, sep, path = line.partition("\t")
        if sep:
            items.append((name.strip(), path.strip()))
    return items


def loaded(domain, label):
    return result(["launchctl", "print", f"{domain}/{label}"]).returncode == 0


def status():
    pids = running_labels()
    items = login_items()
    if items:
        print(paint(f"Открываются при входе ({settings_path('settings', 'general', 'login')}):", "1;34"))
        for name, path in items:
            mark = OK if os.path.exists(path) else BAD
            print(f"  {mark} {name:<28} {paint(tilde(path), '2')}" + ("" if os.path.exists(path) else "  файла нет"))
    for title, folder, _, _ in PLACES:
        plists = sorted(glob.glob(os.path.join(folder, "*.plist")))
        if not plists:
            continue
        rows = []
        for path in plists:
            p = load(path)
            if p is None:
                rows.append((BAD, os.path.basename(path)[:-6], "не читается", "", "", ""))
                continue
            label = p.get("Label", os.path.basename(path)[:-6])
            prog, extra = program(p)
            rows.append([label, prog, extra, p])
        with ThreadPoolExecutor(max_workers=8) as pool:
            sigs = list(pool.map(lambda r: signature(r[1]) if len(r) == 4 else None, rows))
        print(f"\n{paint(title + ':', '1')}")
        for r, sig in zip(rows, sigs):
            if len(r) != 4:
                print(f"  {r[0]} {r[1]}  {r[2]}")
                continue
            label, prog, extra, p = r
            missing = prog and not os.path.exists(prog)
            if label.startswith("com.mnrh."):
                sig_note, level = "mnrh", OK
            elif missing:
                sig_note, level = "программы нет", BAD
            elif sig in ("не подписано", "adhoc"):
                sig_note, level = sig, WARN
            else:
                sig_note, level = sig or "?", OK
            state = "работает" if label in pids else ("выключено" if p.get("Disabled") else "ждёт")
            when = "при входе" if p.get("RunAtLoad") else "по событию"
            what = owner(prog)
            print(f"  {level} {label:<44} {what:<24} {paint(f'{sig_note}, {state}, {when}', '2')}")
            if extra:
                print(paint(f"      {os.path.basename(prog)}: {extra}", "2"))
    print(paint("\n✗ — программы уже нет: пункт мусорный. ! — не подписано: стоит понять, откуда оно."
                "\nУбрать: mnrh login off <имя>", "2"))


def off():
    target = " ".join(a for a in args[1:] if not a.startswith("-"))
    if not target:
        sys.exit("mnrh login off <имя или label>")
    low = target.lower()
    try:
        items, items_error = login_items(strict=True), None
    except OSError as err:
        # System Events недоступен: службы launchd всё равно можно выключить, пункты входа — нет.
        items, items_error = [], err
    for name, _ in items:
        if name.lower() == low:
            checked(["osascript", "-e", 'on run argv', "-e",
                     'tell application "System Events" to delete login item (item 1 of argv)', "-e", "end run", name])
            if any(n.lower() == low for n, _ in login_items(strict=True)):
                sys.exit("Элемент остался в списке входа.")
            print(f"{OK} «{name}» больше не открывается при входе.")
            return
    for title, folder, domain, needs_root in PLACES:
        for path in glob.glob(os.path.join(folder, "*.plist")):
            p = load(path) or {}
            label = p.get("Label", os.path.basename(path)[:-6])
            if low not in (label.lower(), os.path.basename(path)[:-6].lower()):
                continue
            if needs_root:
                print(f"{WARN} {label} — служба для всей системы, нужен sudo. Выполни в Терминале:")
                print(f"  sudo launchctl bootout {domain}/{label}; sudo mv '{path}' ~/.Trash/")
                return
            # Не загруженную службу (Disabled, launchctl disable) выгружать не нужно: bootout на ней падает.
            for where in [domain] + ([f"user/{UID}"] if domain.startswith("gui/") else []):
                if loaded(where, label):
                    checked(["launchctl", "bootout", f"{where}/{label}"])
            if any(line.split()[-1:] == [label] for line in checked(["launchctl", "list"]).splitlines()):
                sys.exit("Служба осталась загруженной.")
            dest = os.path.join(HOME, ".Trash", os.path.basename(path))
            if os.path.lexists(dest):
                dest += f".{os.getpid()}"
            shutil.move(path, dest)
            print(f"{OK} {label} остановлен и убран из автозапуска (файл в Корзине).")
            return
    if items_error:
        sys.exit(f"Не нашёл «{target}» среди служб, а объекты входа прочитать не удалось · {items_error}")
    sys.exit(f"Не нашёл «{target}» ни среди объектов входа, ни среди служб: mnrh login status")


if __name__ == "__main__":
    try:
        off() if args[:1] == ["off"] else status()
    except OSError as err:
        sys.exit(f"Сбой управления автозапуском · {err}")
