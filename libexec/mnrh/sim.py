import os
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
from disk import old_runtimes, scoped_clean, sim_inventory
from mnrhlib import checked, has_flag, human, paint, simulator_memory, version_key

args = sys.argv[1:]
if has_flag(args, "-h", "--help") or (args and args[0] not in ("status", "stop", "clean")):
    print("mnrh sim                     меню с действиями (без терминала — то же, что status)")
    print("mnrh sim status              запущенные симуляторы, устройства, runtime")
    print("mnrh sim stop                остановить все симуляторы и показать, сколько памяти вернулось")
    print("mnrh sim clean               удалить устройства без runtime")
    print("mnrh sim clean --runtimes    ещё runtime, которые не запускались 60 дней (кроме новейшего)")
    print("                             -n для предпросмотра, без терминала для удаления нужен -y")
    sys.exit(0 if has_flag(args, "-h", "--help") else 2)
cmd = args[0] if args else "status"


def moment(stamp):
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None


def last_used(d):
    """Когда устройство запускали: новые simctl пишут lastUsedAt, старые lastBootedAt. Берем более позднее."""
    stamps = [s for s in (d.get("lastUsedAt"), d.get("lastBootedAt")) if moment(s)]
    return max(stamps, key=moment) if stamps else None


def ago(stamp):
    when = moment(stamp) if stamp else None
    if not when:
        return "ни разу", None
    days = (datetime.now(timezone.utc) - when).days
    return ("сегодня" if days == 0 else f"{days} дн. назад"), days


PLATFORMS = {"iphonesimulator": "iOS", "watchsimulator": "watchOS", "appletvsimulator": "tvOS", "xrsimulator": "visionOS"}


def runtime_name(r):
    platform = r.get("platformIdentifier", "").rsplit(".", 1)[-1]
    return f"{PLATFORMS.get(platform, platform or '?')} {r.get('version', '?')}"


def status():
    devices, runtimes = sim_inventory()
    flat = [(rt, d) for rt, lst in devices.items() for d in lst]
    booted = [(rt, d) for rt, d in flat if d.get("state") == "Booted"]
    if booted:
        print(paint("Запущены:", "1;34"))
        for rt, d in booted:
            kind = d.get("deviceTypeIdentifier", "").split(".")[-1].replace("-", " ")
            print(f"  {d['name']} ({kind}, {rt.split('.')[-1].replace('-', ' ', 1).replace('-', '.')})")
        print(f"  память всех симуляторов: {human(simulator_memory())}" + paint("   -> mnrh sim stop", "2"))
    else:
        print("Запущенных симуляторов нет.")

    unavailable = [d for _, d in flat if not d.get("isAvailable", True)]
    data = sum(d.get("dataPathSize", 0) for _, d in flat)
    print(f"\n{paint('Устройства:', '1')} {len(flat)}, данные на диске {human(data)}"
          + (f", без runtime: {len(unavailable)}" + paint("   -> mnrh sim clean", "2") if unavailable else ""))
    for rt, d in sorted(flat, key=lambda x: -x[1].get("dataPathSize", 0)):
        when, _ = ago(last_used(d))
        print(f"  {human(d.get('dataPathSize', 0)):>9}  {d['name']:<24} запуск: {when}")

    if runtimes:
        print(f"\n{paint('Runtime:', '1')}")
        by_rt = {}
        for rt, d in flat:
            by_rt[rt] = by_rt.get(rt, 0) + 1
        old_ids = {row[0] for row in old_runtimes(devices, runtimes)}
        for rid, r in sorted(runtimes.items(), key=lambda x: version_key(x[1].get("version", "0")), reverse=True):
            when, _ = ago(r.get("lastUsedAt"))
            used_by = by_rt.get(r.get("runtimeIdentifier", ""), 0)
            mark = paint("   -> mnrh sim clean --runtimes", "2") if rid in old_ids else ""
            print(f"  {human(r.get('sizeBytes', 0)):>9}  {runtime_name(r):<14} запуск: {when:<13} устройств: {used_by}{mark}")


def stop():
    before = simulator_memory()
    checked(["xcrun", "simctl", "shutdown", "all"], timeout=120)
    for _ in range(10):
        devices, _ = sim_inventory()
        if all(d.get("state") == "Shutdown" for group in devices.values() for d in group if d.get("isAvailable", True)):
            print(f"Симуляторы остановлены. Память симуляторов {human(before)} → {human(simulator_memory())}")
            return
        time.sleep(1)
    sys.exit("Не удалось подтвердить остановку симуляторов.")


try:
    if cmd == "clean":
        scoped_clean("sim", args[1:])
    elif len(args) > 1:
        sys.exit(2)
    elif cmd == "stop":
        stop()
    else:
        status()
except OSError as error:
    sys.exit(f"Сбой simctl · {error}")
