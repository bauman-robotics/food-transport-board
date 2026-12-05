#!/usr/bin/env bash
# Поднять супервизор проекта 35_Dsh_Chipscale.
#
#   ./scripts/1_supervisor_start.sh                     # http://127.0.0.1:8096
#   SUP_PORT=8097 ./scripts/1_supervisor_start.sh
#
# Запускать в обычном терминале: супервизору нужен /dev/ttyACM* (плата
# MKS Monster8 / Marlin) или /dev/ttyUSB* (переходник). В песочнице агента
# /dev изолирован, и портов там не видно — это нормально.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SUP_DIR="$ROOT/supervisor"
PORT="${SUP_PORT:-8096}"
HOST="${SUP_HOST:-127.0.0.1}"
PIDFILE="$SUP_DIR/run/supervisor.pid"
LOG="$SUP_DIR/logs/supervisor.log"
URL="http://$HOST:$PORT"

# python: сначала venv проекта, иначе системный
if [ -x "$ROOT/.venv/bin/python" ]; then
  PY="$ROOT/.venv/bin/python"
else
  PY="${PYTHON:-python3}"
fi

mkdir -p "$SUP_DIR/run" "$SUP_DIR/logs" "$SUP_DIR/data"

# --- уже запущен? -----------------------------------------------------------
if curl -sf --max-time 2 "$URL/api/ping" >/dev/null 2>&1; then
  pid="$(curl -sf --max-time 2 "$URL/api/ping" | sed -n 's/.*"pid" *: *\([0-9]\+\).*/\1/p')"
  echo "уже работает: pid=${pid:-?}  $URL"
  exit 0
fi
rm -f "$PIDFILE"

# --- зависимости ------------------------------------------------------------
command -v "$PY" >/dev/null 2>&1 || { echo "нет $PY" >&2; exit 1; }
if ! "$PY" -c "import serial" 2>/dev/null; then
  echo "предупреждение: в $PY нет pyserial — UART работать не будет" >&2
  echo "  установите: $PY -m pip install pyserial" >&2
fi
if ! ls /dev/ttyACM* /dev/ttyUSB* >/dev/null 2>&1; then
  echo "предупреждение: не видно /dev/ttyACM* или /dev/ttyUSB*" >&2
  echo "  если это песочница агента — запускайте скрипт в обычном терминале" >&2
fi

# --- старт ------------------------------------------------------------------
: >>"$LOG"
echo "--- $(date -Is) старт ---" >>"$LOG"
nohup "$PY" "$SUP_DIR/supervisor.py" --host "$HOST" --port "$PORT" >>"$LOG" 2>&1 &
pid=$!
echo "$pid" >"$PIDFILE"

for _ in $(seq 1 50); do
  if curl -sf --max-time 1 "$URL/api/ping" >/dev/null 2>&1; then
    break
  fi
  if ! kill -0 "$pid" 2>/dev/null; then
    echo "супервизор упал при старте, лог:" >&2
    tail -20 "$LOG" >&2
    rm -f "$PIDFILE"
    exit 1
  fi
  sleep 0.2
done

if ! curl -sf --max-time 2 "$URL/api/ping" >/dev/null 2>&1; then
  echo "не дождались ответа от $URL, лог:" >&2
  tail -20 "$LOG" >&2
  exit 1
fi

# --- краткий отчёт ----------------------------------------------------------
"$PY" - "$URL" <<'PYEOF'
import json, sys, urllib.request
url = sys.argv[1]
d = json.load(urllib.request.urlopen(url + "/api/status", timeout=15))
sup = d["supervisor"]
print(f"супервизор : {url}   pid={sup['pid']}")
ports = d.get("ports", [])
if ports:
    for p in ports:
        by_id = p.get("by_id") or []
        tag = by_id[0].split("/")[-1] if by_id else ""
        hint = "  [MARLIN]" if "MARLIN" in tag.upper() else ""
        busy = "занят" if p.get("leased") else "свободен"
        print(f"UART       : {p['device']}  {busy}{hint}")
        if tag:
            print(f"             {tag}")
else:
    print("UART       : нет (нет /dev/ttyACM* или /dev/ttyUSB*)")
m = d.get("moonraker", {})
h = d.get("hmi", {})
print(f"Moonraker  : {'доступен' if m.get('ok') else 'нет'}  {m.get('url')}")
print(f"HMI        : {'доступен' if h.get('ok') else 'нет'}  {h.get('url')}")
print(f"pyserial   : {d.get('pyserial') or 'нет'}")
print(f"журнал     : {d['audit']}")
PYEOF

echo "лог: $LOG"
echo
echo "пример:"
echo "  curl -s -X POST $URL/api/uart/lease -H 'Content-Type: application/json' \\"
echo "       -d '{\"port\":\"/dev/ttyACM0\",\"baud\":115200}'"
echo "  curl -s -X POST $URL/api/uart/command -H 'Content-Type: application/json' \\"
echo "       -d '{\"lease\":\"<lease>\",\"cmd\":\"M115\"}'"
