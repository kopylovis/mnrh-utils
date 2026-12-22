import os
import plistlib
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import exclusions
from mnrhlib import BAD, HOME, OK, WARN, has_flag, result, tilde

LABEL = "com.mnrh.backup"
PLIST = os.path.join(HOME, "Library", "LaunchAgents", f"{LABEL}.plist")
DOMAIN = f"gui/{os.getuid()}"
SHOW = 15


def usage():
    print("mnrh backup         меню с действиями (без терминала — то же, что status)")
    print("mnrh backup status  какие кеши и сборки Time Machine пропускает, а какие еще копирует")
    print("mnrh backup mark    пометить их, чтобы Time Machine не копировал (-q: молча, если нечего)")
    print("mnrh backup on      помечать новые папки в фоне раз в час")
    print("mnrh backup off     не помечать в фоне, готовые метки останутся")
    print()
    print("Метка стоит на самой папке и пропадает вместе с ней. Вернуть папку в копию: tmutil removeexclusion <папка>.")
    print("На локальные снимки метки не влияют, они снимаются со всего диска: mnrh disk snapshots.")


def loaded():
    return result(["launchctl", "print", f"{DOMAIN}/{LABEL}"]).returncode == 0


def status():
    done, new = exclusions.scan()
    print(f"{OK} Time Machine пропускает папок · {len(done)}")
    if new:
        print(f"{WARN} Без метки, попадут в копию · {len(new)}")
        for path in new[:SHOW]:
            print(f"    {tilde(path)}")
        if len(new) > SHOW:
            print(f"    и еще {len(new) - SHOW}")
        print("Пометить · mnrh backup mark")
    print("Новые папки помечаются в фоне раз в час" if loaded() else "В фоне не помечаются · mnrh backup on")
    return 0


def mark(quiet=False):
    _, new = exclusions.scan()
    failed = count = 0
    for path in new:
        try:
            exclusions.mark(path)
            count += 1
        except FileNotFoundError:
            continue
        except OSError as error:
            failed += 1
            print(f"{BAD} {tilde(path)} · {error.strerror}")
    if count or not quiet:
        print(f"{OK} Помечено папок · {count}" if count or failed else "Все папки уже с меткой.")
    return 1 if failed else 0


def program():
    # У Homebrew папка версии меняется при обновлении, ссылка в PATH остается.
    return shutil.which("mnrh") or os.path.realpath(os.path.join(os.path.dirname(__file__), "..", "..", "bin", "mnrh"))


def turn_on():
    env = {k: os.environ[k] for k in ("MNRH_PROJECTS",) if os.environ.get(k)}
    os.makedirs(os.path.dirname(PLIST), exist_ok=True)
    with open(PLIST, "wb") as f:
        plistlib.dump({"Label": LABEL, "ProgramArguments": [program(), "backup", "mark", "-q"], "RunAtLoad": True,
                       "StartInterval": 3600, "ProcessType": "Background", "LowPriorityIO": True,
                       "EnvironmentVariables": env}, f)
    if loaded():
        subprocess.run(["launchctl", "bootout", f"{DOMAIN}/{LABEL}"], capture_output=True)
    proc = result(["launchctl", "bootstrap", DOMAIN, PLIST])
    if proc.returncode:
        print(f"{BAD} launchd не запустил службу · {(proc.stderr or proc.stdout).strip()}")
        return 1
    print(f"{OK} Новые папки будут помечаться раз в час")
    return 0


def turn_off():
    if loaded() and result(["launchctl", "bootout", f"{DOMAIN}/{LABEL}"]).returncode:
        print(f"{BAD} Не удалось остановить службу {LABEL}")
        return 1
    if os.path.lexists(PLIST):
        os.unlink(PLIST)
    print("Фоновая пометка выключена, готовые метки остались.")
    return 0


def main(args):
    if has_flag(args, "-h", "--help"):
        usage()
        return 0
    if args in ([], ["status"]):
        return status()
    if args in (["mark"], ["mark", "-q"]):
        return mark("-q" in args)
    if args == ["on"]:
        return turn_on()
    if args == ["off"]:
        return turn_off()
    print("Неизвестные параметры backup. Справка · mnrh backup -h", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
