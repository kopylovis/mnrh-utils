"""Compatibility entry point. Agentmeister owns lid state and its watcher."""
import os
import sys

from mnrhlib import agentmeister_path, result


def main(args):
    tool = agentmeister_path()
    if not tool:
        sys.exit("Для управления крышкой нужен Agentmeister · brew install kopylovis/tap/agentmeister")
    if args == ["off"]:
        args = ["release"]
    os.execv(tool, [tool, "lid", *(args or ["status"])])


def status_lines():
    tool = agentmeister_path()
    if not tool:
        return ["Управление крышкой доступно через Agentmeister."]
    state = result([tool, "lid", "status"], timeout=10)
    if state.returncode or not state.stdout.strip():
        return ["Не удалось проверить состояние крышки · agentmeister lid status"]
    return state.stdout.splitlines()


if __name__ == "__main__":
    main(sys.argv[1:])
