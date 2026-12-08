#!/usr/bin/env bash
# Поднять стек пульта наладки в порядке: klippy → Moonraker → GUI.
#
#   ./scripts/2_pult_start.sh
#
#   klippy     klipper-host (python3.12) + config/printer.cfg, UDS /tmp/klippy_uds
#   Moonraker  HTTP 127.0.0.1:7125, подключается к UDS
#   пульт      uvicorn jog.app:app на 127.0.0.1:8081
#
# Запускать в обычном терминале: klippy нужен /dev/ttyACM* (в песочнице
# агента /dev изолирован). Повторный запуск при живом стеке только печатает
# статус. Остановка: ./scripts/3_pult_stop.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

RUN="$ROOT/run"
LOGS="$ROOT/logs"
KLIPPY_PID="$RUN/klippy.pid"
MOON_PID="$RUN/moonraker.pid"
GUI_PID="$RUN/jog.pid"
KLIPPY_LOG="$LOGS/klippy.log"
UDS="/tmp/klippy_uds"
MOON_URL="http://127.0.0.1:7125"
GUI_URL="http://127.0.0.1:8081"
STARTED=()
ARMED=0

mkdir -p "$RUN" "$LOGS"

cleanup() {
  [ "$ARMED" = 1 ] || return 0
  local p
  for p in "${STARTED[@]:-}"; do kill "$p" 2>/dev/null || true; done
  rm -f "$KLIPPY_PID" "$MOON_PID" "$GUI_PID"
}

fail() { echo "ОШИБКА: $*" >&2; cleanup; exit 1; }

dump_log() {
  local file="$1"
  [ -f "$file" ] && { echo "--- $file (хвост) ---" >&2; tail -n 25 "$file" >&2; }
}

status_line() {
  "$ROOT/.venv/bin/python" - "$GUI_URL" <<'PY'
import json, sys, urllib.request
try:
    d = json.load(urllib.request.urlopen(sys.argv[1] + "/api/status", timeout=5))
    p = d["position"]
    print(f"  state={d['state']}  homed={d['homed'] or '—'}  "
          f"X={p['x']:.1f} Y={p['y']:.1f} Z={p['z']:.1f}")
    if d["state"] == "shutdown":
        print("  ! Klipper в shutdown: в пульте нажми «Перезапуск прошивки», "
              "затем «Разрешить движение».")
except Exception as e:
    print(f"  статус не прочитан: {e}")
PY
}

# --- уже запущено? ----------------------------------------------------------
moon_up=0
gui_up=0
curl -sf --max-time 1 "$MOON_URL/server/info" >/dev/null 2>&1 && moon_up=1
curl -sf --max-time 1 "$GUI_URL/api/status" >/dev/null 2>&1 && gui_up=1
if [ "$moon_up" = 1 ] && [ "$gui_up" = 1 ]; then
  echo "уже запущено: Moonraker $MOON_URL, пульт $GUI_URL"
  status_line
  echo "остановка: ./scripts/3_pult_stop.sh"
  exit 0
fi
[ "$moon_up" = 1 ] && fail "Moonraker уже слушает 7125 — останови его (Ctrl+C в его терминале) и повтори."
[ "$gui_up" = 1 ] && fail "пульт уже слушает 8081 — останови его и повтори."
if pgrep -f "python.*klippy/klippy.py" >/dev/null 2>&1; then
  fail "klippy уже запущен вручную — останови его (Ctrl+C) и повтори."
fi
rm -f "$KLIPPY_PID" "$MOON_PID" "$GUI_PID"

# --- зависимости и плата ----------------------------------------------------
[ -x "$ROOT/klipper-host/bin/python" ] || fail "нет klipper-host/bin/python (venv klippy)"
[ -x "$ROOT/moonraker-env/bin/python" ] || fail "нет moonraker-env/bin/python"
[ -x "$ROOT/.venv/bin/python" ] || fail "нет .venv/bin/python"
[ -f "$ROOT/klipper/klippy/klippy.py" ] || fail "нет klipper/klippy/klippy.py"
[ -f "$ROOT/moonraker/moonraker/moonraker.py" ] || fail "нет moonraker/moonraker/moonraker.py"
[ -f "$ROOT/config/printer.cfg" ] || fail "нет config/printer.cfg"

SERIAL="$(sed -n 's/^serial: *//p' "$ROOT/config/printer.cfg" | head -1)"
if [ -n "$SERIAL" ] && [ ! -e "$SERIAL" ]; then
  fail "плата не видна: $SERIAL
  Проверь USB и питание Monster8. Если устройство другое — поправь
  serial в config/printer.cfg (лучше by-id, а не /dev/ttyACM0)."
fi

# Пробное открытие порта: Errno 5 (плата отваливается по USB) ловится сразу,
# иначе klippy упадёт с невнятной ошибкой через 40 секунд ожидания MCU.
if [ -n "$SERIAL" ] && [ -e "$SERIAL" ] && [ -x "$ROOT/.venv/bin/python" ]; then
  if ! "$ROOT/.venv/bin/python" - "$SERIAL" >/dev/null 2>&1 <<'PYPORT'
import sys
import serial

port = serial.Serial(sys.argv[1], 115200, timeout=1)
port.close()
PYPORT
  then
    echo "  !   порт не открывается ($SERIAL)"
    echo "      это USB-проблема (Errno 5), а не права:"
    echo "        ./scripts/7_usb_diag.sh                      # диагностика"
    echo "        ./scripts/7_usb_diag.sh --fix                # brltty/ModemManager"
    echo "        ./scripts/8_usb_power.sh --apply             # автоприостановка USB"
    echo "        ./scripts/9_grub_autosuspend.sh --apply      # флаг ядра (нужна перезагрузка)"
    echo "      подробности: docs/USB_serial.md"
  fi
fi

# --- 1. klippy --------------------------------------------------------------
ARMED=1
echo "→ klippy"
[ -f "$KLIPPY_LOG" ] && mv -f "$KLIPPY_LOG" "$KLIPPY_LOG.1"
: > "$LOGS/klippy.out"
nohup "$ROOT/klipper-host/bin/python" "$ROOT/klipper/klippy/klippy.py" \
  "$ROOT/config/printer.cfg" -l "$KLIPPY_LOG" -a "$UDS" -I /tmp/printer \
  >>"$LOGS/klippy.out" 2>&1 &
kpid=$!
echo "$kpid" > "$KLIPPY_PID"
STARTED+=("$kpid")

ok=0
for _ in $(seq 1 200); do
  if grep -q "Configured MCU" "$KLIPPY_LOG" 2>/dev/null; then ok=1; break; fi
  kill -0 "$kpid" 2>/dev/null || { dump_log "$KLIPPY_LOG"; dump_log "$LOGS/klippy.out"; fail "klippy упал при старте"; }
  sleep 0.2
done
[ "$ok" = 1 ] || { dump_log "$KLIPPY_LOG"; fail "klippy не дождался MCU за 40 с"; }
echo "  ok  pid=$kpid  $(grep -o 'Configured MCU.*' "$KLIPPY_LOG" | tail -1)"

# --- 2. Moonraker -----------------------------------------------------------
echo "→ Moonraker"
: > "$LOGS/moonraker.out"
nohup "$ROOT/moonraker-env/bin/python" "$ROOT/moonraker/moonraker/moonraker.py" \
  -d "$ROOT/moonraker-data" -c "$ROOT/config/moonraker.conf" \
  >>"$LOGS/moonraker.out" 2>&1 &
mpid=$!
echo "$mpid" > "$MOON_PID"
STARTED+=("$mpid")

ok=0
for _ in $(seq 1 200); do
  if curl -sf --max-time 1 "$MOON_URL/server/info" 2>/dev/null | grep -q '"klippy_connected":true'; then
    ok=1; break
  fi
  kill -0 "$mpid" 2>/dev/null || { dump_log "$LOGS/moonraker.out"; fail "Moonraker упал при старте"; }
  sleep 0.2
done
[ "$ok" = 1 ] || {
  dump_log "$LOGS/moonraker.out"
  dump_log "$ROOT/moonraker-data/logs/moonraker.log"
  fail "Moonraker не подключился к klippy за 40 с"
}
echo "  ok  pid=$mpid  $MOON_URL"

# --- 3. пульт ---------------------------------------------------------------
echo "→ пульт"
: > "$LOGS/jog.out"
nohup "$ROOT/.venv/bin/python" -m uvicorn jog.app:app \
  --host 127.0.0.1 --port 8081 >>"$LOGS/jog.out" 2>&1 &
gpid=$!
echo "$gpid" > "$GUI_PID"
STARTED+=("$gpid")

ok=0
for _ in $(seq 1 100); do
  if curl -sf --max-time 1 "$GUI_URL/api/status" >/dev/null 2>&1; then ok=1; break; fi
  kill -0 "$gpid" 2>/dev/null || { dump_log "$LOGS/jog.out"; fail "пульт упал при старте"; }
  sleep 0.2
done
[ "$ok" = 1 ] || { dump_log "$LOGS/jog.out"; fail "пульт не ответил на $GUI_URL за 20 с"; }
echo "  ok  pid=$gpid  $GUI_URL"

# --- отчёт ------------------------------------------------------------------
echo
echo "пульт      : $GUI_URL"
status_line
echo "Moonraker  : $MOON_URL"
echo "klippy     : pid $(cat "$KLIPPY_PID")  лог $KLIPPY_LOG"
echo "логи       : $LOGS/klippy.log, $LOGS/moonraker.out, $LOGS/jog.out"
echo "остановка  : ./scripts/3_pult_stop.sh"
