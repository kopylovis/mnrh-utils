"""Главное меню, подменю команд и справка по share/mnrh/commands.tsv."""
import os
import re
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import menu as menu_lib
from menu import Quit, Screen, run_framed, show_output, width

TTY = sys.stdout.isatty()


def title(text):
    return f"\033[1;35m{text}\033[0m" if TTY else text


def subtitle(text):
    return f"\033[1;34m{text}\033[0m" if TTY else text


def load(registry, have):
    """[(группа, имя, описание, [(аргументы, что делает)])] — только команды, которые есть."""
    have = have.split()
    items, seen = [], set()
    with open(registry, encoding="utf-8") as f:
        for line in f:
            cols = line.rstrip("\n").split("\t")
            if line.startswith("#") or len(cols) < 3 or cols[1] not in have:
                continue
            seen.add(cols[1])
            actions = []
            for part in (cols[3].split(";;") if len(cols) > 3 and cols[3] else []):
                a, _, label = part.partition("|")
                actions.append((a.strip(), label.strip()))
            items.append((cols[0], cols[1], cols[2], actions or [("", cols[2])]))
    for name in have:
        if name not in seen:
            items.append(("Другое", name, "", [("", "")]))
    return items


def show_help(items, version, full):
    print(title(f"mnrh {version}") + " — утилиты для обслуживания Mac\n")
    groups = list(dict.fromkeys(g for g, *_ in items))
    width = max(len(g) for g in groups)
    for g in groups:
        if full:
            print(subtitle(g))
            for gg, n, desc, _ in items:
                if gg == g:
                    print(f"  mnrh {n:<12} {desc}")
            print()
        else:
            print(f"  {subtitle(g.ljust(width))}   {' · '.join(n for gg, n, *_ in items if gg == g)}")
    if not full:
        print()
    print("  mnrh                 меню: стрелки, поиск набором, Enter — выбрать")
    print("  mnrh <команда>       без аргументов — меню действий этой команды")
    print("  mnrh help -a         все команды с описаниями")
    print("  mnrh <команда> -h    справка по команде")


# значения, которых можно ввести несколько через пробел или запятую: каждое станет своим аргументом
MANY = {"порт"}


def ask(action, screen, title="", note=()):
    if "<" not in action:
        return shlex.split(action)
    out = []
    for p in shlex.split(action.replace("<", "'<").replace(">", ">'")):
        if p.startswith("<") and p.endswith(">"):
            value = (screen.ask(p[1:-1], title=title, note=note) or "").strip()
            if not value:
                return None
            if p == "<путь к видео>" and not os.path.exists(os.path.expanduser(value)):
                # При перетаскивании из Finder терминал экранирует пробелы или добавляет кавычки.
                try:
                    parts = shlex.split(value)
                except ValueError:
                    parts = []
                if len(parts) == 1:
                    value = parts[0]
            # «8080 » или «Telegram » с пробелом в конце команда не узнала бы
            out += [v for v in re.split(r"[\s,]+", value) if v] if p[1:-1] in MANY else [value]
        else:
            out.append(p)
    return out


def dim(text):
    return f"\x1b[2m{text}\x1b[0m"


# значки только шириной в две клетки и без VS16, иначе едут рамки меню
ICONS = {"ssh": "🔑", "ram": "🧠",
         "disk": "💽", "backup": "💾", "gradle": "🐘", "kotlin": "🟣", "build-tools": "🔨", "sim": "📱",
         "doctor": "🏥", "fix": "🔧", "path": "🧭", "outdated": "⏰", "login": "🚪", "sleep": "😴", "scroll": "🐭",
         "video": "🎬", "nomusic": "🔇", "uninstall": "🧹", "ports": "🔌"}


def icon(name):
    mark = ICONS.get(name, "")
    return mark if width(mark) == 2 else "  "


def command_info(name, desc, actions):
    """Правая панель главного меню: что делает команда и какие у нее действия."""
    lines = [f"\x1b[1mmnrh {name}\x1b[0m", ""]
    if desc:
        lines += [desc, ""]
    if len(actions) > 1:
        lines.append(dim("ДЕЙСТВИЯ, ENTER ОТКРОЕТ СПИСОК"))
        for a, label in actions:
            lines += [label, dim(f"  mnrh {name} {a}".rstrip())]
    else:
        lines += [dim("ENTER ЗАПУСТИТ"), dim(f"mnrh {name} {actions[0][0]}".rstrip())]
    return lines


def action_info(name, desc, action):
    a, label = action
    lines = [f"\x1b[1m{label}\x1b[0m", "", dim(f"$ mnrh {name} {a}".rstrip())]
    asks = [p[1:-1] for p in shlex.split(a.replace("<", "'<").replace(">", ">'")) if p.startswith("<")]
    if asks:
        lines += ["", "Спросит " + ", ".join(asks) + " перед запуском."]
    if desc:
        lines += ["", dim(f"MNRH {name.upper()}"), desc]
    return lines


MNRH = os.path.join(menu_lib.ROOT, "bin", "mnrh")


def exit_code(code):
    """Код выхода меню после команды. 3 занят: по нему bin/mnrh понимает, что подменю нет, и запустил бы
    команду второй раз."""
    return 1 if code == 3 else code


def run_here(screen, name, rest):
    """Команду в рамке на этом же экране. Ответ: None, если остаться в меню, иначе код выхода. При выходе
    по q вывод остается в обычном терминале, а код выхода берется у команды."""
    title = " ".join(["mnrh", name] + [shlex.quote(a) for a in rest])
    code, out = run_framed(screen, [MNRH, name] + rest, title, env=dict(os.environ, MNRH_NO_MENU="1"))
    if code == 130:
        return 130
    if show_output(screen, out, title, code):
        return None
    screen.close()
    with open("/dev/tty", "w") as tty:
        tty.write(f"\x1b[2m$ {title}\x1b[0m\n")
        text = out.plain()
        if text:
            tty.write(text + "\n")
    return exit_code(code)


def pick_action(screen, name, desc, actions, back, at=0):
    """Действия одной команды на экране screen. Ответ: (позиция, аргументы) или None по Esc."""
    wide = max(len(l) for _, l in actions) + 3
    rows = [(f"{a} {label}", f"{label.ljust(wide)}{dim(f'mnrh {name} {a}'.rstrip())}") for a, label in actions]
    while True:
        at = screen.pick(rows, title=f"mnrh {name}", default=at, numbers=False, back=back,
                         describe=lambda i, w: action_info(name, desc, actions[i]))
        if at is None:
            return None
        a, label = actions[at]
        rest = ask(a, screen, title=f"mnrh {name}", note=[f"\x1b[1m{label}\x1b[0m", dim(f"mnrh {name} {a}")])
        if rest is not None:
            return at, rest


def menu(items):
    at = 0
    rows, index, group = [], [], None
    for k, (g, name, desc, _) in enumerate(items):
        if g != group:
            rows.append((None, g))
            index.append(None)
            group = g
        rows.append((f"{name} {desc} {g}", f"{icon(name)} {name}"))
        index.append(k)

    def describe(i, w):
        _, name, desc, actions = items[index[i]]
        return command_info(name, desc, actions)

    screen = Screen()
    try:
        while True:
            i = screen.pick(rows, title="Команды", default=at, numbers=False, back="выход", describe=describe)
            if i is None:
                return None
            at = i
            _, name, desc, actions = items[index[i]]
            if len(actions) == 1:
                rest = ask(actions[0][0], screen, title=f"mnrh {name}", note=[desc])
            else:
                got = pick_action(screen, name, desc, actions, back="назад")
                rest = None if got is None else got[1]
            if rest is None:
                continue
            code = run_here(screen, name, rest)
            if code is not None:
                return code
    except (Quit, KeyboardInterrupt):
        return 130
    except EOFError:
        return 0
    finally:
        screen.close()


def main():
    mode, registry, arg = sys.argv[1:4]
    if mode == "actions":
        return actions(registry, arg)
    items = load(registry, arg)
    if mode == "help":
        show_help(items, sys.argv[4], sys.argv[5:6] == ["all"])
        return 0
    return menu(items) or 0


def actions(registry, name):
    found = [(d, a) for _, n, d, a in load(registry, name) if n == name]
    if not found or len(found[0][1]) < 2:
        return 3
    desc, acts = found[0]
    at = 0
    screen = Screen()
    try:
        while True:
            got = pick_action(screen, name, desc, acts, back="выход", at=at)
            if got is None:
                return 0
            at = got[0]
            code = run_here(screen, name, got[1])
            if code is not None:
                return code
    except (Quit, KeyboardInterrupt):
        return 130
    except EOFError:
        return 0
    finally:
        screen.close()


if __name__ == "__main__":
    sys.exit(main())
