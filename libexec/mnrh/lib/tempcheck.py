"""Локальная сверка содержимого временных папок с файлами проектов."""
import hashlib
import heapq
import os
import stat
import subprocess
from collections import Counter, defaultdict

import disktools as dt


SKIP = {".git", ".gradle", ".build", ".worktrees", "node_modules", "build", "DerivedData",
        ".venv", "__pycache__", "target", ".Trash", ".cache"}
GIT_LABELS = {"tracked": "изменения в индексе или рабочей копии", "new": "новые файлы",
              "local": "коммиты вне известных удалённых веток", "unknown": "проверка Git не завершена"}


def git_state(root):
    """Только локальные данные. Запрещаем хуки, сеть, внешние фильтры и запись индекса."""
    env = dict(PATH="/usr/bin:/bin", LC_ALL="C", GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_ALLOW_PROTOCOL="",
               GIT_TERMINAL_PROMPT="0", GIT_CEILING_DIRECTORIES=os.path.dirname(root))

    def git(*args):
        return subprocess.run(["/usr/bin/git", "-C", root, "-c", "core.fsmonitor=false",
                               "-c", "core.hooksPath=/dev/null", "-c", "core.untrackedCache=false", *args],
                              env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=True).stdout

    flags = set()
    try:
        if os.path.islink(os.path.join(root, ".git")):
            return {"unknown"}
        names = git("config", "--local", "--no-includes", "--name-only", "-z", "--list")
        if any(name.lower().startswith((b"filter.", b"include.", b"includeif.", b"extensions.worktreeconfig"))
               for name in names.split(b"\0")):
            return {"unknown"}
        if os.fsdecode(git("rev-parse", "--show-toplevel").rstrip(b"\n")) != root:
            return {"unknown"}
        records = git("status", "--porcelain=v1", "--no-renames", "-z", "--ignore-submodules=all",
                      "--untracked-files=normal")
        for entry in records.split(b"\0"):
            if entry:
                flags.add("new" if entry.startswith(b"?? ") else "tracked")
        if git("rev-list", "--max-count=1", "HEAD", "--all", "--not", "--remotes").strip():
            flags.add("local")
    except (OSError, subprocess.SubprocessError):
        flags.add("unknown")
    return flags


def digest(path, info):
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_flags", 0) & 0x40000000:
        raise OSError("файл недоступен локально")

    def version(s):
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns

    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if version(os.fstat(stream.fileno())) != version(info):
            raise OSError("файл подменён")
        h = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
        if version(os.lstat(path)) != version(info):
            raise OSError("файл изменился")
        return h.digest()


class Projects:
    """Индексируем по длине. Читаем содержимое только при совпадении размеров."""
    def __init__(self, base, excluded):
        self.base = os.path.realpath(base)
        self.excluded = {os.path.realpath(p) for p in excluded}
        self.sizes = defaultdict(list)
        self.copies = {}
        self.errors = 0
        self.ready = False

    def index(self):
        self.ready = True
        if any(self.base == p or dt.under(self.base, p) for p in self.excluded):
            self.errors += 1
            return
        stack = [self.base]
        try:
            device = os.stat(self.base).st_dev
        except OSError:
            self.errors += 1
            return
        while stack:
            try:
                with os.scandir(stack.pop()) as entries:
                    for entry in entries:
                        if entry.name in SKIP or entry.path in self.excluded:
                            continue
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError:
                            self.errors += 1
                            continue
                        if info.st_dev != device:
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            stack.append(entry.path)
                        elif stat.S_ISREG(info.st_mode):
                            self.sizes[info.st_size].append(entry.path)
            except OSError:
                self.errors += 1

    def match(self, path, info):
        if not self.ready:
            self.index()
        size = info.st_size
        if size not in self.sizes:
            return None
        key = (size, digest(path, info))
        paths = self.sizes[size]
        while key not in self.copies and paths:
            candidate = paths.pop()
            try:
                other = os.lstat(candidate)
                if other.st_size == size:
                    self.copies[size, digest(candidate, other)] = candidate
            except OSError:
                self.errors += 1
        return self.copies.get(key)


class Report:
    def __init__(self):
        self.count = Counter()
        self.size = Counter()
        self.examples = defaultdict(list)
        self.git = Counter()
        self.repos = 0
        self.errors = 0
        self.special = 0

    def example(self, kind, size, name):
        heap = self.examples[kind]
        heapq.heappush(heap, (size, name))
        if len(heap) > 3:
            heapq.heappop(heap)

    def reason(self):
        if self.repos:
            return "есть Git, включая возможную локальную историю"
        if self.errors or self.special:
            return "не все записи удалось сверить"
        if self.count["missing"]:
            return "не для всех файлов найдены копии в проектах"
        return ""


def inspect(root, projects, guard=False):
    report = Report()
    stack = [root]
    try:
        first = os.lstat(root)
        if not stat.S_ISDIR(first.st_mode) or first.st_uid != os.getuid():
            raise OSError("чужая папка или ссылка")
    except OSError:
        report.errors += 1
        return report
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name.lower() == ".git":
                        report.repos += 1
                        if guard:
                            return report
                        for flag in git_state(folder):
                            report.git[flag] += 1
                            report.example(flag, 0, os.path.relpath(folder, root))
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if info.st_dev != first.st_dev:
                            report.special += 1
                        elif stat.S_ISDIR(info.st_mode):
                            stack.append(entry.path)
                        elif stat.S_ISREG(info.st_mode):
                            copy = projects.match(entry.path, info)
                            kind = "found" if copy else "missing"
                            report.count[kind] += 1
                            report.size[kind] += info.st_size
                            if guard:
                                if not copy:
                                    return report
                                if (not dt.direct_path(copy, projects.base)
                                        or digest(copy, os.lstat(copy)) != digest(entry.path, info)):
                                    report.errors += 1
                                    return report
                            elif len(report.examples[kind]) < 3 or info.st_size > report.examples[kind][0][0]:
                                name = os.path.relpath(entry.path, root)
                                if copy:
                                    name += " → " + os.path.relpath(copy, projects.base)
                                report.example(kind, info.st_size, name)
                        else:
                            report.special += 1
                    except OSError:
                        report.errors += 1
        except OSError:
            report.errors += 1
    return report
