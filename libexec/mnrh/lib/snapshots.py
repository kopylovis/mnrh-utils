"""Local Time Machine snapshots on the Mac data volume."""
import os
import plistlib
import re
import sys
from datetime import datetime
from typing import NamedTuple
from uuid import UUID
from xml.parsers.expat import ExpatError

import disktools as dt
from mnrhlib import result


DISKUTIL = "/usr/sbin/diskutil"
NAME = re.compile(r"com\.apple\.TimeMachine\.(\d{4}-\d\d-\d\d-\d{6})\.local")


class Snapshot(NamedTuple):
    name: str
    uuid: str
    date: str
    purgeable: bool


def plist(command):
    proc = result(command, timeout=10)
    if proc.returncode:
        return {}
    try:
        value = plistlib.loads(proc.stdout.encode())
    except (ValueError, plistlib.InvalidFileException, OverflowError, ExpatError):
        return {}
    return value if isinstance(value, dict) else {}


def local_snapshots():
    rows = plist([DISKUTIL, "apfs", "listSnapshots", dt.VOLUME, "-plist"]).get("Snapshots")
    if not isinstance(rows, list):
        return None
    found = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("SnapshotName"), str):
            return None
        match = NAME.fullmatch(row["SnapshotName"])
        if not match:
            continue
        try:
            date = datetime.strptime(match[1], "%Y-%m-%d-%H%M%S")
            uuid = str(UUID(str(row.get("SnapshotUUID")))).upper()
        except ValueError:
            return None
        found.append(Snapshot(match[0], uuid, date.strftime("%d.%m.%Y %H:%M:%S"), row.get("Purgeable") is True))
    return sorted(found, reverse=True)


def backup_running():
    state = plist(["/usr/bin/tmutil", "status", "-X"]).get("Running")
    if isinstance(state, int) and state in (0, 1):
        return bool(state)
    return None


def warning(snapshots):
    if snapshots is None:
        return "Не удалось проверить локальные снимки Time Machine."
    if not snapshots:
        return ""
    return (f"Локальных снимков Time Machine на томе данных · {len(snapshots)}. "
            "Они могут удерживать блоки удалённых файлов.")


def matching_snapshot(snapshots, paths):
    """Check a bounded sample on already mounted read-only snapshots, without mounting any."""
    if not snapshots or not paths:
        return None
    proc = result(["/sbin/mount", "-t", "apfs"], timeout=5)
    if proc.returncode:
        return None
    device = re.search(r"^(/dev/disk\S+) on " + re.escape(dt.VOLUME) + r" \(apfs,", proc.stdout, re.M)
    if not device:
        return None
    for snap in snapshots:
        prefix = f"{snap.name}@{device[1]} on "
        for line in proc.stdout.splitlines():
            if not line.startswith(prefix):
                continue
            root, _, options = line[len(prefix):].rpartition(" (apfs, ")
            if not root.startswith("/Volumes/com.apple.TimeMachine.localsnapshots/") or "read-only" not in options:
                continue
            for path in paths[:200]:
                path = os.path.normpath(path)
                if path.startswith(("/Users/", "/private/", "/Library/")) and os.path.lexists(root + path):
                    return snap
    return None


def delete_one(snapshot):
    # tmutil deletelocalsnapshots by date also affects other mounted disks.
    current = local_snapshots()
    if not snapshot.purgeable or current is None or snapshot not in current:
        print("Снимок изменился или недоступен. Удаление отменено.")
        return 1
    if backup_running() is not False:
        print("Не удалось подтвердить, что резервное копирование остановлено. Удаление отменено.")
        return 1
    proc = result([DISKUTIL, "apfs", "deleteSnapshot", dt.VOLUME, "-uuid", snapshot.uuid, "-wait"], timeout=120)
    remaining = local_snapshots()
    if proc.returncode or remaining is None or any(s.uuid == snapshot.uuid for s in remaining):
        print("Не удалось подтвердить удаление снимка. Проверь список заново.")
        if proc.returncode:
            print((proc.stderr or proc.stdout).strip())
        return 1
    print(f"Удалён локальный снимок {snapshot.date}.")
    return 0


def offer(snapshots):
    """После очистки: удалить снимки, которые могут держать удаленные файлы. Только в терминале и с подтверждением."""
    from menu import choice

    allowed = [s for s in snapshots or [] if s.purgeable]
    if not allowed or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return 0
    if backup_running() is not False:
        print("Идёт резервное копирование или его состояние неизвестно. Позже · mnrh disk snapshots")
        return 0
    dates = ", ".join(s.date for s in allowed)
    print(f"Локальные снимки · {dates}\nПосле удаления восстановить файлы из них не получится.")
    title = "Удалить снимок, чтобы место освободилось сейчас?" if len(allowed) == 1 else \
        "Удалить снимки, чтобы место освободилось сейчас?"
    if choice(title, [("keep", "Оставить"), ("delete", "Удалить")], back="keep") != "delete":
        return 0
    before = dt.measure()
    failed = sum(delete_one(snap) for snap in allowed)
    print(dt.space_report(before, dt.measure()))
    return 1 if failed else 0


def manage():
    from menu import choice, pick

    print(dt.space_status(dt.measure()))
    snapshots = local_snapshots()
    if snapshots is None:
        print(warning(None))
        return 1
    if not snapshots:
        print("Локальных снимков Time Machine на томе данных нет.")
        return 0
    print(warning(snapshots))
    for snap in snapshots:
        print(f"  {snap.date}" + ("" if snap.purgeable else " · удаление недоступно"))
    print("macOS автоматически освобождает место по мере необходимости.")
    running = backup_running()
    if running is not False:
        print(("Идёт резервное копирование." if running else "Состояние Time Machine неизвестно.")
              + " Удаление недоступно.")
        return 0
    allowed = [s for s in snapshots if s.purgeable]
    if not allowed or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return 0
    if choice("Выбрать снимок для удаления?", [("exit", "Нет"), ("pick", "Выбрать")],
              back="exit", esc="выход") != "pick":
        return 0
    at = 0
    while True:
        at = pick([(s.date, s.date) for s in allowed], title="Локальные снимки Time Machine",
                  default=at, esc="выход")
        if at is None:
            return 0
        snap = allowed[at]
        print(f"Том данных · {snap.date}\nВосстановить файлы из этого локального снимка больше не получится.")
        if choice("Удалить один снимок?", [("back", "К списку"), ("delete", "Удалить")], back="back") == "delete":
            before = dt.measure()
            code = delete_one(snap)
            if not code:
                print(dt.space_report(before, dt.measure()))
            return code
