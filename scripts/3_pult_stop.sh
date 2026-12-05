#!/usr/bin/env bash
# Остановить стек пульта наладки в обратном порядке: GUI → Moonraker → klippy.
#
#   ./scripts/3_pult_stop.sh
#   ./scripts/3_pult_stop.sh --quiet
#
# Останавливает только процессы, запущенные через scripts/2_pult_start.sh (по pid-
# файлам в run/). Если Moonraker/klippy/пульт были запущены вручную, скрипт
# подскажет, какой pkill использовать, но сам их не трогает.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN="$ROOT/run"
QUIET=0
[ "${1:-}" = "--quiet" ] && QUIET=1
say() { [ "$QUIET" = 1 ] || echo "$@"; }

stop_pid() {
  local name="$1" file="$2" pid
  if [ ! -f "$file" ]; then
    say "$name: pidfile нет"
    return 0
  fi
  pid="$(cat "$file")"
  if kill -0 "$pid" 2>/dev/null; then
    say "останавливаю $name (pid $pid) ..."
    kill -TERM "$pid" 2>/dev/null
    for _ in $(seq 1 50); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.2
    done
    if kill -0 "$pid" 2>/dev/null; then
      say "  не завершился по TERM — KILL"
      kill -KILL "$pid" 2>/dev/null
    fi
  else
    say "$name: pid $pid уже не жив"
  fi
  rm -f "$file"
}

stop_pid "пульт"     "$RUN/jog.pid"
stop_pid "Moonraker" "$RUN/moonraker.pid"
stop_pid "klippy"    "$RUN/klippy.pid"

# --- подсказки про процессы, запущенные не скриптом ------------------------
if [ "$QUIET" = 0 ]; then
  if curl -sf --max-time 1 http://127.0.0.1:7125/server/info >/dev/null 2>&1; then
    echo "Moonraker всё ещё слушает 7125 — вероятно, запущен вручную:"
    echo "  pkill -f 'moonraker/moonraker/moonraker.py'"
  fi
  if curl -sf --max-time 1 http://127.0.0.1:8081/api/status >/dev/null 2>&1; then
    echo "пульт всё ещё слушает 8081:"
    echo "  pkill -f 'uvicorn jog.app:app'"
  fi
  if pgrep -f "python.*klippy/klippy.py" >/dev/null 2>&1; then
    echo "klippy всё ещё запущен:"
    echo "  pkill -f 'klippy/klippy.py'"
  fi
fi

# --- осиротевшие сокеты, если klippy точно не жив --------------------------
if ! pgrep -f "python.*klippy/klippy.py" >/dev/null 2>&1; then
  rm -f /tmp/klippy_uds /tmp/printer
fi

say "готово"
