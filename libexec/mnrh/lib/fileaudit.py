"""Ограниченная проверка локальных файлов. Результаты не участвуют в очистке."""
import os
import stat
import time


SF_DATALESS = getattr(stat, "SF_DATALESS", 0x40000000)


def issue(path, cutoff):
    name = path.lower()
    if not name.endswith((".wav", ".plist", ".crdownload", ".part", ".partial", ".tmp", ".download")):
        return
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_flags", 0) & SF_DATALESS:
        return
    if name.endswith(".plist"):
        return "пустой plist" if not info.st_size else None
    if name.endswith(".wav"):
        if not info.st_size:
            return "пустой WAV"
        with open(path, "rb", opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
            actual = os.fstat(f.fileno())
            if not os.path.samestat(info, actual) or actual.st_size != info.st_size:
                return
            data = f.read(12)
        if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
            size = int.from_bytes(data[4:8], "little")
            if size != 0xffffffff and size + 8 > info.st_size:
                return "длина RIFF больше файла"
        elif len(data) < 12:
            return "слишком короткий WAV"
        return
    if info.st_mtime < cutoff:
        return "возможная незавершённая загрузка или временный файл"


def inspect_files(home, projects):
    cutoff = time.time() - 86400
    roots = [(os.path.join(home, name), 8) for name in ("Downloads", "Desktop", "Documents", "Music")]
    roots.append((os.path.join(home, "Library", "Preferences"), 0))
    roots.extend((os.path.join(project, ".cache"), 1) for project in projects)
    skipped = 0
    findings = []

    def unavailable(error):
        nonlocal skipped
        skipped += 1

    for base, depth in roots:
        if not os.path.isdir(base) or os.path.realpath(base) != base:
            continue
        for root, dirs, files in os.walk(base, onerror=unavailable):
            dirs[:] = [d for d in dirs if root.count(os.sep) - base.count(os.sep) < depth
                       and not d.startswith(".") and not d.endswith((".app", ".photoslibrary"))
                       and d not in ("node_modules", "build", "Pods")]
            for name in files:
                path = os.path.join(root, name)
                try:
                    note = issue(path, cutoff)
                    if note:
                        findings.append((note, path))
                except OSError:
                    skipped += 1
    return sorted(findings), skipped
