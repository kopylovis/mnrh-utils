"""Проверки для mnrh disk, без запуска сканирования при импорте."""
import ctypes
import glob
import hashlib
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import time
from collections import defaultdict
from typing import NamedTuple, Optional

from mnrhlib import result


VOLUME = "/System/Volumes/Data"
_CAPACITY = """
ObjC.import("Foundation")
function run(args) {
    const url = $.NSURL.fileURLWithPath(args[0])
    const bytes = Ref()
    if (url.getResourceValueForKeyError(bytes, $.NSURLVolumeAvailableCapacityForImportantUsageKey, null))
        return ObjC.unwrap(bytes[0])
}
"""


class Space(NamedTuple):
    total: int
    free: int
    available: Optional[int]


def measure():
    # macOS includes space it can reclaim for user-requested writes in this estimate.
    proc = result(["/usr/bin/osascript", "-l", "JavaScript", "-e", _CAPACITY, VOLUME], timeout=5)
    usage = shutil.disk_usage(VOLUME)
    raw = proc.stdout.strip()
    available = int(raw) if not proc.returncode and re.fullmatch(r"[0-9]{1,20}", raw) else None
    if available is not None and available > usage.total:
        available = None
    return Space(usage.total, usage.free, available)


def gb(size):
    if 0 < abs(size) < 5_000_000:
        return f"{size / 1e6:.2f} МБ"
    return f"{size / 1e9:.2f} ГБ"


def available_text(space):
    return gb(space.available) if space.available is not None else "нет оценки"


def space_status(space):
    return (f"Свободно сейчас  {gb(space.free)} из {gb(space.total)}\n"
            f"Доступно для записи по оценке macOS  {available_text(space)}")


def change(start, end):
    if start is None or end is None:
        return "нет данных"
    delta = end - start
    return ("+" if delta > 0 else "") + gb(delta)


def space_report(before, after):
    return (f"Было свободно  {gb(before.free)} из {gb(before.total)}\n"
            f"Стало свободно {gb(after.free)} из {gb(after.total)}\n"
            f"Изменение свободного места  {change(before.free, after.free)}\n"
            f"Доступно для записи по оценке macOS\n"
            f"  Было {available_text(before)}  →  стало {available_text(after)}"
            f"  ·  изменение {change(before.available, after.available)}")


def under(path, base):
    return path.startswith(base.rstrip(os.sep) + os.sep)


def direct_path(path, root):
    return (under(path, root) and os.path.realpath(path) ==
            os.path.join(os.path.realpath(root), os.path.relpath(path, root)))


def newest_mtime(path, depth=3, limit=5000):
    """Самое свежее изменение в папке: она сама и записи не глубже depth уровней, всего не больше limit записей.
    Сборка и индексация меняют вложенные папки (Build/, Logs/Build, Index.noindex), а не верхнюю."""
    newest = os.lstat(path).st_mtime
    level, seen = [path], 0
    for _ in range(depth):
        deeper = []
        for folder in level:
            try:
                listing = os.scandir(folder)
            except OSError:
                continue
            with listing:
                for entry in listing:
                    seen += 1
                    if seen > limit:
                        return newest
                    try:
                        newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
                        if entry.is_dir(follow_symlinks=False):
                            deeper.append(entry.path)
                    except OSError:
                        pass
        level = deeper
    return newest


def check_absent(path):
    try:
        os.lstat(path)
    except FileNotFoundError:
        return
    raise OSError(f"путь остался на диске: {path}")


def check_go_cache(path):
    """go clean -cache оставляет саму папку, README и trim.txt, удаляет только подпапки 00…ff с данными."""
    left = glob.glob(os.path.join(glob.escape(path), "[0-9a-f][0-9a-f]"))
    if left:
        raise OSError(f"в кеше Go остались данные: {left[0]}")


def remove_checked(path, roots, keep_folder=False):
    """keep_folder: удалить все внутри, а саму папку оставить вместе с ее атрибутами."""
    path = os.path.abspath(path)
    if not any(direct_path(path, root) for root in roots):
        raise ValueError(f"путь вне разрешённых папок или через ссылку: {path}")
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return
    if stat.S_ISDIR(mode):
        if keep_folder:
            for name in os.listdir(path):
                child = os.path.join(path, name)
                if stat.S_ISDIR(os.lstat(child).st_mode):
                    shutil.rmtree(child)
                else:
                    os.unlink(child)
            left = os.listdir(path)
            if left:
                raise OSError(f"в папке остались данные: {os.path.join(path, left[0])}")
            return
        shutil.rmtree(path)
    else:
        os.unlink(path)
    check_absent(path)


def ignored_output(project, path):
    if not direct_path(path, project) or not os.path.isdir(path):
        return False
    git = ["git", "-C", project]
    rel = os.path.relpath(path, project)
    try:
        ignored = subprocess.run(git + ["check-ignore", "-q", "--", rel], capture_output=True, timeout=10)
        if ignored.returncode:
            return False
        tracked = subprocess.run(git + ["--literal-pathspecs", "ls-files", "-z", "--", rel], capture_output=True, timeout=10)
        return tracked.returncode == 0 and not tracked.stdout
    except (OSError, subprocess.TimeoutExpired):
        return False


def project_outputs(root, dirs, files):
    if "Package.swift" in files and ".build" in dirs:
        yield "SwiftPM", os.path.join(root, ".build")
    if "build" in dirs and any(d.endswith((".xcodeproj", ".xcworkspace")) for d in dirs):
        build = os.path.join(root, "build")
        for path in [build] + glob.glob(os.path.join(glob.escape(build), "*")):
            if (os.path.isfile(os.path.join(path, "info.plist")) and
                    os.path.isdir(os.path.join(path, "Build")) and
                    any(os.path.isdir(os.path.join(path, d)) for d in ("Logs", "Index.noindex", "ModuleCache.noindex"))):
                yield "Xcode", path
                if path == build:
                    break
    if {"ProjectSettings", "Assets", "Library"} <= set(dirs) and os.path.isfile(
            os.path.join(root, "ProjectSettings", "ProjectVersion.txt")):
        for name in ("Bee", "PlayerDataCache", "BurstCache"):
            path = os.path.join(root, "Library", name)
            if os.path.isdir(path):
                yield "Unity", path


def file_hash(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.digest()


def unity_duplicates(base):
    groups = defaultdict(list)
    for path in glob.glob(os.path.join(glob.escape(base), "UnityHubSetup-*.zip")):
        if not direct_path(path, base) or not os.path.isfile(path):
            continue
        name = re.sub(r" \(\d+\)\.zip$", ".zip", os.path.basename(path))
        try:
            groups[name, os.path.getsize(path)].append((os.path.getmtime(path), path))
        except OSError:
            continue
    for group in groups.values():
        if len(group) < 2:
            continue
        seen = set()
        for _, path in sorted(group, reverse=True):
            try:
                digest = file_hash(path)
            except OSError:
                continue
            if digest not in seen:
                seen.add(digest)
                continue
            yield path
            unpacked = path[:-4] + ".extracted"
            if direct_path(unpacked, base) and os.path.isdir(unpacked):
                yield unpacked


def open_paths():
    try:
        proc = subprocess.run(["lsof", "-nP", "-u", str(os.getuid()), "-Fn"],
                              timeout=20, capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode:
        return None
    paths = {os.fsdecode(line[1:]) for line in proc.stdout.splitlines() if line.startswith(b"n/")}
    return paths or None


def in_use(paths, opened):
    if opened is None:
        return True
    for path in paths:
        real = os.path.realpath(path)
        if any(f == real or under(f, real) for f in opened):
            return True
    return False


def _raise_walk_error(error):
    raise error


def stale_temp(path, days=1):
    cutoff = time.time() - days * 86400
    try:
        if os.path.islink(path) or not os.path.isdir(path) or os.stat(path).st_uid != os.getuid():
            return False
        for root, dirs, files in os.walk(path, onerror=_raise_walk_error):
            if os.stat(root).st_mtime > cutoff:
                return False
            if any(os.lstat(os.path.join(root, name)).st_mtime > cutoff for name in files + dirs):
                return False
        return True
    except OSError:
        return False


# Darwin sys/attr.h: ATTR_CMN_RETURNED_ATTRS, ATTR_CMNEXT_CLONEID.
_GETATTR = getattr(ctypes.CDLL(None), "getattrlist", None) if sys.platform == "darwin" else None
_REQUEST = struct.pack("=HHIIIII", 5, 0, 0x80000000, 0, 0, 0, 0x100)
if _GETATTR:
    _GETATTR.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong]


def clone_id(path):
    if _GETATTR:
        buf = ctypes.create_string_buffer(32)
        if _GETATTR(os.fsencode(path), _REQUEST, buf, len(buf), 0x21) == 0:
            length, flags, ident = struct.unpack_from("=I16xIQ", buf)
            if length == 32 and flags & 0x100:
                return ident
    return None


def estimate(paths, exclude=()):
    """Блоки файлов в выборе. Снимки и общие блоки вне выбора могут уменьшить реальный выигрыш."""
    return sum(estimate_groups(paths, exclude).values())


def estimate_groups(paths, exclude=()):
    """Общие блоки относятся к первому пути в порядке сортировки."""
    seen = set()

    def count(path):
        try:
            s = os.lstat(path)
        except FileNotFoundError:
            return 0  # временные копии исчезают, пока идёт подсчёт
        size = s.st_blocks * 512
        if not size or not stat.S_ISREG(s.st_mode):
            return size
        ident = clone_id(path)
        key = (s.st_dev, bool(ident), ident or s.st_ino, s.st_size, size)
        if key in seen:
            return 0
        seen.add(key)
        return size

    def failed(error):
        if not isinstance(error, FileNotFoundError):
            raise error

    def scan(path):
        if not os.path.isdir(path) or os.path.islink(path):
            return count(path)
        return sum(count(os.path.join(root, name))
                   for root, _, files in os.walk(path, onerror=failed) for name in files)

    for path in exclude:
        scan(path)
    return {path: scan(path) for path in sorted(set(paths))}
