"""Детализация временных папок. Не создаёт пунктов очистки и не запускает код из папок."""
import json
import os
import re
import stat
import subprocess
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import disktools as dt
import tempcheck


def visible(text):
    return "".join(c if c.isprintable() else "?" for c in text)


def inventory(root):
    """Один проход, без переходов на другие тома и по ссылкам."""
    first = os.lstat(root)
    if not stat.S_ISDIR(first.st_mode) or first.st_uid != os.getuid():
        raise OSError("чужая папка или ссылка")
    sizes, kinds, seen = Counter(), Counter(), set()
    newest, repos, missed = first.st_mtime, 0, 0
    stack = [(root, None)]
    while stack:
        folder, group = stack.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        missed += 1
                        continue
                    if info.st_dev != first.st_dev:
                        missed += 1
                        continue
                    newest = max(newest, info.st_mtime)
                    part = group or entry.name
                    if entry.name == ".git":
                        repos += 1
                    if stat.S_ISDIR(info.st_mode):
                        stack.append((entry.path, part))
                    elif stat.S_ISREG(info.st_mode):
                        if info.st_nlink > 1:
                            if info.st_ino in seen:
                                continue
                            seen.add(info.st_ino)
                        size = info.st_blocks * 512
                        sizes[part] += size
                        suffix = os.path.splitext(entry.name)[1].lower()
                        kinds[suffix if re.fullmatch(r"\.[a-z0-9]{1,10}", suffix) else "прочие"] += size
        except OSError:
            missed += 1
    return sizes, kinds, newest, repos, missed


def usage(paths):
    try:
        proc = subprocess.run(["lsof", "-nP", "-u", str(os.getuid()), "-F0pcfn"],
                              timeout=20, capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode or not proc.stdout:
        return None
    result = defaultdict(set)
    pid = command = fd = ""
    for field in proc.stdout.split(b"\0"):
        field = field.lstrip(b"\n")
        key, value = field[:1], os.fsdecode(field[1:])
        if key == b"p":
            pid, command, fd = value, "", ""
        elif key == b"c":
            command = value
        elif key == b"f":
            fd = value
        elif key == b"n" and value.startswith("/") and pid:
            if value.startswith("/tmp/"):
                value = "/private" + value
            path = value
            while path != os.path.dirname(path):
                if path in paths:
                    role = {"cwd": "рабочая папка", "txt": "код или ресурс"}.get(fd, "открыт файл")
                    result[path].add((command, pid, role, os.path.relpath(value, path)))
                    break
                path = os.path.dirname(path)
    return result


def live_sessions(home):
    directory = Path(home) / ".claude" / "sessions"
    if not directory.is_dir() or directory.is_symlink():
        return None
    try:
        proc = subprocess.run(["ps", "-A", "-o", "pid=,comm="], timeout=5, capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode:
        return None
    active = set()
    for line in proc.stdout.splitlines():
        fields = line.strip().split(None, 1)
        if len(fields) != 2 or os.path.basename(fields[1]) != b"claude" or not fields[0].isdigit():
            continue
        pid = int(fields[0])
        record = directory / f"{pid}.json"
        try:
            if not stat.S_ISREG(record.lstat().st_mode):
                return None
            data = json.loads(record.read_bytes())
            if data["pid"] != pid or not isinstance(data["sessionId"], str):
                return None
            active.add(data["sessionId"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
    return active


def references(home, paths):
    """Ищем только буквальные пути в локальных журналах Claude, текст не возвращаем."""
    root = Path(home) / ".claude" / "projects"
    if not root.is_dir() or root.is_symlink():
        return {}, None, 1
    by_id = {os.path.basename(os.path.dirname(p)): p for p in paths if p.endswith("/scratchpad")}
    pattern = re.compile(rb"/tmp/claude-%d/s/([0-9]+)/scratchpad\b" % os.getuid())
    hits, errors = defaultdict(set), 0
    live = live_sessions(home)

    def inaccessible(error):
        nonlocal errors
        errors += 1

    logs = (Path(folder) / name for folder, _, names in os.walk(root, onerror=inaccessible)
            for name in names if name.endswith(".jsonl"))
    for log in logs:
        try:
            info = log.lstat()
            if not stat.S_ISREG(info.st_mode):
                continue
            if getattr(info, "st_flags", 0) & 0x40000000:
                errors += 1
                continue
            found, tail = set(), b""
            with log.open("rb") as stream:
                while data := stream.read(1024 * 1024):
                    block = tail + data
                    found.update(pattern.findall(block))
                    tail = block[-128:]
            # <project>/<session>.jsonl or <project>/<session>/subagents/*.jsonl
            parts = log.relative_to(root).parts
            session = parts[1] if len(parts) > 2 else log.stem
            for key in map(bytes.decode, found):
                if key in by_id:
                    hits[by_id[key]].add(session)
        except OSError:
            errors += 1
    return hits, live, errors


def print_report(report, human):
    if report.repos:
        print(f"  Git · проверено папок с .git {report.repos} · группы могут пересекаться")
        for flag, label in tempcheck.GIT_LABELS.items():
            if report.git[flag]:
                examples = ", ".join(visible(name) for _, name in report.examples[flag])
                print(f"    {label} · {report.git[flag]} · {examples}")
    for kind, label in (("found", "Копия найдена"), ("missing", "Копия не найдена")):
        print(f"  {label} · файлов {report.count[kind]} · {human(report.size[kind])}")
        for size, name in sorted(report.examples[kind], reverse=True):
            print(f"    {human(size)} · {visible(name)}")
    if report.errors or report.special:
        print(f"  Ошибок {report.errors} · ссылок и других особых записей {report.special}")
    if report.reason():
        print(f"  Сохранить · {report.reason()}")


def show(candidates, human, home, sessions=False, check=None):
    def size_label(n):
        if n < 1024:
            return f"{n} Б"
        if n < 1048576:
            return f"{n / 1024:.1f} КиБ"
        return human(n)

    print("Временные папки · только просмотр. Считаю размеры и проверяю занятость…", flush=True)
    paths = {p for base, group in candidates for p in group if dt.direct_path(p, base) and os.path.isdir(p)}
    rows = []
    for path in sorted(paths):
        try:
            sizes, kinds, newest, repos, missed = inventory(path)
        except OSError:
            print(f"  Не удалось проверить {visible(path)}")
            continue
        rows.append((sum(sizes.values()), path, sizes, kinds, newest, repos, missed))
    reports = {}
    if check:
        projects = tempcheck.Projects(check, paths)
        print(f"Сверяю с {visible(projects.base)} по размеру и SHA-256. Проверяю Git локально…", flush=True)
        for i, row in enumerate(sorted(rows, reverse=True), 1):
            if os.isatty(1):
                print(f"\r  Проверяю папку {i} из {len(rows)}", end="", flush=True)
            reports[row[1]] = tempcheck.inspect(row[1], projects)
        if os.isatty(1):
            print()
        if projects.errors:
            print(f"Поиск копий неполный · ошибок при чтении проектов {projects.errors}")
        print("Сверка по содержимому без .git и метаданных. Копии могут быть и вне проектов.")
    hits, live, errors = references(home, paths) if sessions else ({}, None, 0)
    if sessions and live is None:
        print("Не удалось определить запущенные сессии Claude.")
    if errors:
        print("Поиск по журналам Claude неполный.")
    if not sessions:
        print("Для поиска упоминаний в журналах Claude запусти mnrh disk temp --sessions")
    opened = usage(paths)
    if opened is None:
        print("Не удалось проверить открытые файлы.")
    for size, path, sizes, kinds, newest, repos, missed in sorted(rows, reverse=True):
        users = sorted((opened or {}).get(path, ()))
        if not check and size < 1048576 and not (users or missed or repos or hits.get(path)):
            continue
        print(f"\n{size_label(size):>10}  {visible(path)}")
        print(f"  Последнее изменение: {datetime.fromtimestamp(newest):%d.%m.%Y %H:%M}")
        if missed:
            print(f"  Пропущено при обходе: {missed}. Оценка неполная.")
        if users:
            for command, pid, role, rel in users[:4]:
                print(f"  {visible(command)} (PID {pid}) · {role} · {visible(rel)}")
            if len(users) > 4:
                print(f"  Ещё открытых путей: {len(users) - 4}")
        elif opened is not None:
            print("  Открытых файлов не видно")
        if repos and not check:
            print(f"  Найдено .git: {repos} · проверь незакоммиченные изменения и локальные коммиты")
        if hits.get(path):
            print(f"  Сессий Claude с упоминанием пути · {len(hits[path])}")
            if live and live.intersection(hits[path]):
                print(f"  В том числе запущенных · {len(live.intersection(hits[path]))}")
        if sizes:
            print("  Внутри: " + " · ".join(f"{visible(k)} {size_label(v)}" for k, v in sizes.most_common(5)))
            print("  По типу: " + " · ".join(f"{k} {size_label(v)}" for k, v in kinds.most_common(4)))
        if check:
            print_report(reports[path], size_label)
    if check:
        for kind, label in (("found", "С копией в проектах"), ("missing", "Без найденной копии")):
            count = sum(r.count[kind] for r in reports.values())
            size = sum(r.size[kind] for r in reports.values())
            print(f"\n{label} · файлов {count} · {size_label(size)}")
        print("Совпадение содержимого не гарантирует, что можно удалить папку целиком.")
    print(f"\nВсего по файлам: {size_label(sum(row[0] for row in rows))}. На APFS общие блоки могут повторяться.")
    print("Даже без открытых файлов папка может понадобиться при возобновлении сессии.")
