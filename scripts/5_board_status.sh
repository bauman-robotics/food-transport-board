#!/usr/bin/env bash
# Показать процессы платы/стенда и состояние сервисов. Ничего не убивает.
#
#   ./scripts/5_board_status.sh
#
# Показывает klippy, Moonraker, пульт наладки (jog), супервизор, HMI,
# USB-устройство MCU из config/printer.cfg, состояние Klipper и ответы портов.
# Процессы ищутся и по pid-файлам, и по cwd проекта + командной строке,
# поэтому видны и ручные запуски. Чужие проекты/песочница не затрагиваются.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$ROOT"

if [ -t 1 ]; then
  OK=$'\e[32m'; ERR=$'\e[31m'; WARN=$'\e[33m'; DIM=$'\e[2m'; B=$'\e[1m'; OFF=$'\e[0m'
else
  OK=; ERR=; WARN=; DIM=; B=; OFF=
fi

PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3 || true)"

MOON="http://127.0.0.1:7125"
JOG="http://127.0.0.1:8081"
SUP="http://127.0.0.1:8096"
HMI="http://127.0.0.1:8080"

get() { curl -s --max-time 2 "$1" 2>/dev/null || true; }

moon_state() {
  get "$MOON/server/info" | "$PY" -c 'import sys,json
try:
    d = json.load(sys.stdin)["result"]
    print("klippy_connected=%s  state=%s" % (
        str(d.get("klippy_connected")).lower(), d.get("klippy_state", "?")))
except Exception:
    print("—")'
}

klipper_state() {
  get "$MOON/printer/info" | "$PY" -c 'import sys,json
try:
    d = json.load(sys.stdin)["result"]
    m = (d.get("state_message") or "").splitlines()
    print("%s | %s" % (d.get("state", "?"), m[0] if m else ""))
except Exception:
    print("—")'
}

jog_state() {
  get "$JOG/api/status" | "$PY" -c 'import sys,json
try:
    d = json.load(sys.stdin); p = d["position"]
    print("state=%s  homed=%s  X=%.1f Y=%.1f Z=%.1f" % (
        d.get("state"), d.get("homed") or "—", p["x"], p["y"], p["z"]))
except Exception:
    print("—")'
}

sup_state() {
  get "$SUP/api/status" | "$PY" -c 'import sys,json
try:
    d = json.load(sys.stdin); s = d.get("supervisor", {})
    print("pid=%s  uptime=%ss  port=%s" % (
        s.get("pid", "?"), int(s.get("uptime_s", 0)), s.get("port", "?")))
except Exception:
    print("—")'
}

hmi_state() {
  get "$HMI/api/state" | "$PY" -c 'import sys,json
try:
    d = json.load(sys.stdin)
    print("backend=%s  state=%s  step=%s" % (
        d.get("backend"), d.get("state"), d.get("step")))
except Exception:
    print("—")'
}

name_for() {
  case "$1" in
    *klipper/klippy/klippy.py*)          echo "klippy" ;;
    *moonraker/moonraker/moonraker.py*)  echo "Moonraker" ;;
    *supervisor/supervisor.py*)          echo "supervisor" ;;
    *jog.app:app*)                       echo "jog" ;;
    *"-m app"*|*app.main:app*)           echo "HMI" ;;
    *)                                   echo "" ;;
  esac
}

dump_proc() {
  local pid="$1" name="$2" args="$3" et rss st
  et="$(ps -p "$pid" -o etime= 2>/dev/null | tr -d ' ')"
  rss="$(ps -p "$pid" -o rss= 2>/dev/null | tr -d ' ')"
  st="$(ps -p "$pid" -o stat= 2>/dev/null | tr -d ' ')"
  printf '  %-12s pid %-7s up %-10s %4sM  %s\n' \
    "$name" "$pid" "${et:-?}" "$(( ${rss:-0} / 1024 ))" "${st:-?}"
  printf '      %s\n' "${args:0:150}"
}

declare -A RUNNING=()

echo "${B}=== Плата управления · 35_Dsh_Chipscale ===${OFF}"
echo

SERIAL="$(sed -n 's/^serial: *//p' "$ROOT/config/printer.cfg" | head -1)"
if [ -n "$SERIAL" ] && [ -e "$SERIAL" ]; then
  echo "MCU: $SERIAL  ${OK}[есть]${OFF}"
else
  echo "MCU: ${SERIAL:-не задан}  ${ERR}[НЕТ]${OFF}"
fi
echo

echo "${B}Процессы${OFF} (cwd проекта / по командной строке):"
while read -r pid args; do
  case "$pid" in ''|*[!0-9]*) continue ;; esac
  [ "$pid" = "$$" ] && continue
  [ "$pid" = "$PPID" ] && continue
  exe="$(readlink -f "/proc/$pid/exe" 2>/dev/null || true)"
  case "${exe##*/}" in
    python*) ;;
    *) continue ;;
  esac
  cwd="$(readlink -f "/proc/$pid/cwd" 2>/dev/null || true)"
  if [ "$cwd" != "$ROOT" ] && [[ "$args" != *"$ROOT/"* ]]; then
    continue
  fi
  name="$(name_for "$args")"
  [ -n "$name" ] || continue
  RUNNING["$name"]=1
  dump_proc "$pid" "$name" "$args"
done < <(ps -eo pid=,args=)

for name in klippy Moonraker jog supervisor HMI; do
  [ -n "${RUNNING[$name]:-}" ] && continue
  printf '  %-12s %s\n' "$name" "${DIM}не запущен${OFF}"
done

echo
if get "$MOON/server/info" | grep -q '"result"'; then
  ks="$(klipper_state)"
  case "$ks" in
    ready*)           kc="$OK" ;;
    shutdown*|error*) kc="$ERR" ;;
    *)                kc="$WARN" ;;
  esac
  echo "Klipper: ${kc}${ks}${OFF}"
else
  echo "Klipper: ${DIM}Moonraker не отвечает, состояние неизвестно${OFF}"
fi

echo
echo "${B}Сервисы:${OFF}"
printf '  %-10s %s  %s\n' "Moonraker" "$MOON" "$(moon_state)"
printf '  %-10s %s  %s\n' "jog" "$JOG" "$(jog_state)"
printf '  %-10s %s  %s\n' "supervisor" "$SUP" "$(sup_state)"
printf '  %-10s %s  %s\n' "HMI" "$HMI" "$(hmi_state)"

echo
echo "${B}Копии пульта и задержка Moonraker:${OFF}"
pult_list=$(pgrep -af "uvicorn jog\.app:app" 2>/dev/null | grep -v grep || true)
pult_n=$(printf '%s\n' "${pult_list:-}" | grep -c . || true)
if [ "${pult_n:-0}" -gt 0 ]; then
  printf '%s\n' "$pult_list" | sed 's/^/  /'
fi
if [ "${pult_n:-0}" -gt 1 ]; then
  echo "  ${ERR}!${OFF} копий пульта: $pult_n — лишние опрашивают Moonraker и тормозят Klipper"
  echo "    ${DIM}оставь одну (8081), тестовые запускай с JOG_NO_POLL=1 и гаси после${OFF}"
else
  echo "  ${OK}✓${OFF} копия пульта одна (или ни одной)"
fi
lat_ms=$(
  t0=$(date +%s%N 2>/dev/null || echo 0)
  curl -s -o /dev/null --max-time 3 "$MOON/printer/info" 2>/dev/null || true
  t1=$(date +%s%N 2>/dev/null || echo 0)
  [ "$t0" = 0 ] && echo "?" || echo $(( (t1 - t0) / 1000000 ))
)
if [ "${lat_ms:-0}" != "?" ] && [ "${lat_ms:-0}" -gt 200 ] 2>/dev/null; then
  echo "  ${ERR}!${OFF} Moonraker отвечает ${lat_ms} мс — движение будет рывками (норма < 50 мс)"
else
  echo "  ${OK}✓${OFF} Moonraker отвечает ${lat_ms} мс"
fi

echo
note_port() {
  local name="$1" url="$2"
  [ -n "${RUNNING[$name]:-}" ] && return 0
  if curl -sf --max-time 1 "$url" >/dev/null 2>&1; then
    echo "  ${WARN}!${OFF} $name: порт отвечает, но процесс не найден в этом namespace"
    echo "    (сервис systemd, другой пользователь или песочница агента)"
  fi
}
note_port "Moonraker" "$MOON/server/info"
note_port "jog" "$JOG/api/status"
note_port "supervisor" "$SUP/api/status"
note_port "HMI" "$HMI/api/state"
