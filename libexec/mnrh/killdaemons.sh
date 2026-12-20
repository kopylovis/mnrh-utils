#!/usr/bin/env bash
set -uo pipefail

mode=list
flags=()
for arg in "$@"; do
  case "$arg" in
    -h|--help)
      echo "mnrh killdaemons [-l]           список демонов без остановки"
      echo "mnrh killdaemons stop [-f] [-y] через ram clean --daemons, активные сборки защищены"
      exit 0 ;;
    stop) mode=stop ;;
    -f|--force) mode=stop; flags+=(-f) ;;
    -y|--yes) flags+=(-y) ;;
    -l|--list) list_only=1 ;;
    *) echo "Неизвестный параметр $arg" >&2; exit 2 ;;
  esac
done
cd "$(dirname "$0")" || exit 1
if [ "$mode" = list ] || [ -n "${list_only:-}" ]; then
  exec /usr/bin/python3 -B -c 'import ram; raise SystemExit(ram.clean(list_only=True))'
fi
exec /usr/bin/python3 ram.py clean --daemons ${flags[@]+"${flags[@]}"}
