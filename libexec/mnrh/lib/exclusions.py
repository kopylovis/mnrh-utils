"""Метки «не копировать в Time Machine» на папках, которые скачиваются или собираются заново."""
import ctypes
import os
import plistlib
import subprocess
import sys

import disktools as dt
from mnrhlib import DEV, HOME, projects

ATTR = b"com.apple.metadata:com_apple_backup_excludeItem"
# То же значение пишет tmutil addexclusion, но он тратит на папку до 10 секунд.
VALUE = plistlib.dumps("com.apple.backupd", fmt=plistlib.FMT_BINARY)
NOFOLLOW = 1

# Только то, что вернется само. Рядом лежат gradle.properties, init.d, ключи adb и архивы Xcode, их копировать нужно.
CACHES = [".gradle/" + d for d in ("caches", "wrapper", "daemon", "jdks", "native", "nodejs", "yarn", "binaryen")] + [
    ".konan", ".npm", *(".platformio/" + d for d in ("packages", "platforms", "tools", ".cache", "dist")),
    "Library/Developer/Xcode/DerivedData", "Library/Developer/Xcode/iOS DeviceSupport",
    "Library/Developer/CoreSimulator/Caches", "Library/Android/sdk"]
OUTPUTS = {"build", ".gradle", ".kotlin", ".build", "node_modules", "DerivedData", "Pods"}
SKIP = OUTPUTS | {".git", ".venv", "venv"}

_LIBC = ctypes.CDLL(None, use_errno=True) if sys.platform == "darwin" else None
if _LIBC:
    _LIBC.getxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t,
                               ctypes.c_uint32, ctypes.c_int]
    _LIBC.getxattr.restype = ctypes.c_ssize_t
    _LIBC.setxattr.argtypes = _LIBC.getxattr.argtypes


def marked(path):
    return bool(_LIBC) and _LIBC.getxattr(os.fsencode(path), ATTR, None, 0, 0, NOFOLLOW) > 0


def mark(path):
    if not _LIBC or _LIBC.setxattr(os.fsencode(path), ATTR, VALUE, len(VALUE), 0, NOFOLLOW):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), path)


def ignored(project, paths):
    """Папки, которые git игнорирует и в которых нет файлов под его учетом. При любой ошибке git папка не подходит."""
    if not paths:
        return []
    git = ["git", "-C", project]
    rels = {os.path.relpath(p, project): p for p in paths}
    try:
        proc = subprocess.run(git + ["check-ignore", "-z", "--stdin"], input="\0".join(rels).encode(),
                              capture_output=True, timeout=30)
        if proc.returncode:
            return []
        found = [r for r in os.fsdecode(proc.stdout).split("\0") if r in rels]
        proc = subprocess.run(git + ["--literal-pathspecs", "ls-files", "-z", "--", *found],
                              capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode:
        return []
    tracked = [f for f in os.fsdecode(proc.stdout).split("\0") if f]
    return [rels[r] for r in found if not any(dt.under(f, r) for f in tracked)]


def project_folders(project):
    found = []
    for root, dirs, files in os.walk(project):
        if root != project and (".git" in dirs or ".git" in files):
            dirs.clear()
            continue
        names = OUTPUTS.intersection(dirs)
        unity = {"ProjectSettings", "Assets", "Library"} <= set(dirs)
        if unity:
            names.add("Library")
        found += [os.path.join(root, d) for d in names if not os.path.islink(os.path.join(root, d))]
        dirs[:] = [d for d in dirs if d not in SKIP and not (unity and d == "Library")]
    return found


def scan():
    """(уже с меткой, без метки)."""
    done, new = [], []
    for rel in CACHES:
        path = os.path.join(HOME, rel)
        if os.path.isdir(path) and dt.direct_path(path, HOME):
            (done if marked(path) else new).append(path)
    for project in projects(include_worktrees=True):
        if not dt.direct_path(project, DEV):
            continue
        fresh = []
        for path in project_folders(project):
            (done if marked(path) else fresh).append(path)
        new += ignored(project, fresh)
    return sorted(done), sorted(new)
