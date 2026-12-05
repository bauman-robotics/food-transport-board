#!/usr/bin/env bash
# Остановить супервизор проекта 35_Dsh_Chipscale.
#
#   ./scripts/0_supervisor_stop.sh                 # TERM, затем /api/shutdown, затем KILL
#   SUP_PORT=8097 ./scripts/0_supervisor_stop.sh
#
# Остановка идёт через HTTP (/api/shutdown), потому что процесс мог быть
# запущен в другом PID-namespace, и тогда `kill` по pid его не видит.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SUP_DIR="$ROOT/supervisor"
PIDFILE="$SUP_DIR/run/supervisor.pid"
PORT="${SUP_PORT:-8096}"
HOST="${SUP_HOST:-127.0.0.1}"
URL="http://$HOST:$PORT"

alive() { curl -sf --max-time 1 "$URL/api/ping" >/dev/null 2>&1; }

if ! alive; then
  echo "супервизор не запущен (порт $PORT не отвечает)"
  rm -f "$PIDFILE"
  exit 0
fi

pid="$(curl -sf --max-time 2 "$URL/api/ping" | sed -n 's/.*"pid" *: *\([0-9]\+\).*/\1/p')"
echo "останавливаю pid=${pid:-?} ($URL) ..."

# 1) мягкий TERM, если pid виден в этом namespace
if [ -n "${pid:-}" ] && kill -0 "$pid" 2>/dev/null; then
  kill -TERM "$pid" 2>/dev/null
  for _ in $(seq 1 15); do
    alive || break
    sleep 0.2
  done
fi

# 2) штатная остановка через API — не зависит от namespace
if alive; then
  curl -sf --max-time 3 -X POST "$URL/api/shutdown" \
       -H "Content-Type: application/json" -d '{}' >/dev/null 2>&1
  for _ in $(seq 1 25); do
    alive || break
    sleep 0.2
  done
fi

# 3) последняя мера
if alive && [ -n "${pid:-}" ] && kill -0 "$pid" 2>/dev/null; then
  echo "не отвечает на shutdown — KILL"
  kill -KILL "$pid" 2>/dev/null
  sleep 0.3
fi

rm -f "$PIDFILE"
if alive; then
  echo "не удалось остановить супервизор на порту $PORT" >&2
  exit 1
fi
echo "остановлен, порт $PORT свободен"
