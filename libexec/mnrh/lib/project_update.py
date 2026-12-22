import argparse
import os
import re
import sys
from pathlib import Path

from mnrhlib import checked, projects


def scope(name, args):
    parser = argparse.ArgumentParser(prog=f"mnrh {name} update", allow_abbrev=False)
    parser.add_argument("--version")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("-y", "--yes", action="store_true")
    parser.add_argument("names", nargs="*")
    opts = parser.parse_intermixed_args(args)
    if opts.version is not None and not re.fullmatch(r"\d+(?:\.\d+){1,3}(?:-[a-zA-Z0-9.-]+)?", opts.version):
        parser.error("Неверная версия")
    if opts.all and opts.names:
        parser.error("Укажи либо --all, либо имена проектов")
    if opts.yes or not (sys.stdin.isatty() and sys.stdout.isatty()):
        if not opts.yes or not (opts.all or opts.names):
            parser.error("Без меню нужны -y и точные имена проектов либо --all -y")
    available = {os.path.basename(p): p for p in projects()}
    missing = set(opts.names) - available.keys()
    if missing:
        parser.error("Не найдены проекты · " + ", ".join(sorted(missing)))
    return opts.version, [p for n, p in available.items() if not opts.names or n in opts.names], opts.names


def inside(proj, f):
    """Файл лежит в проекте, и ни одна папка от корня проекта до него не ссылка. Ссылка выше корня
    (/tmp → /private/tmp, ~/Developer на другом диске) не мешает."""
    base = Path(proj).absolute()
    try:
        rel = f.absolute().relative_to(base)
    except ValueError:
        return False
    if not rel.parts or ".." in rel.parts:
        return False
    cur = base
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return False
    return base.resolve() in f.resolve().parents


def guarded(proj, paths, update, *params):
    files = [Path(p) for p in paths]
    saved = {}
    try:
        if not all(inside(proj, f) for f in files):
            return False, "путь ведёт через ссылку или за пределы проекта"
        if checked(["git", "-C", proj, "status", "--porcelain", "--",
                    *(os.path.relpath(f, proj) for f in files)]).strip():
            return False, "в файлах проекта есть незакоммиченные правки"
        for f in files:
            saved[f] = (f.read_bytes(), f.stat().st_mode & 0o777) if f.exists() else None
    except OSError as err:
        return False, f"проверка проекта не удалась · {err}"
    ok = False
    try:
        ok, message = update(proj, *params)
    except (OSError, ValueError, KeyError) as err:
        message = f"обновление прервано · {err}"
    finally:
        if not ok:
            for f, old in saved.items():
                if not inside(proj, f):
                    raise OSError(f"путь для отката изменился · {f}")
                if old is None:
                    f.unlink(missing_ok=True)
                else:
                    data, mode = old
                    if not f.exists() or f.read_bytes() != data:
                        f.write_bytes(data)
                    if f.stat().st_mode & 0o777 != mode:
                        f.chmod(mode)
    return ok, message
