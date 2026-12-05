#!/usr/bin/env bash
# Жёстко погасить процессы платы/стенда в этом проекте:
# klippy, Moonraker, пульт наладки (jog) и (по умолчанию) основной HMI.
# Супервизор (8096) НЕ трогает — для него есть scripts/0_supervisor_stop.sh /
# scripts/1_supervisor_start.sh.
#
#   ./scripts/4_kill_board.sh              # TERM всем найденным, через 5 с — KILL
#   ./scripts/4_kill_board.sh --dry-run    # только показать, кого убьёт
#   ./scripts/4_kill_board.sh --no-hmi     # не трогать основной HMI (app)
#   (супервизор 8096 не трогается никогда — у него свои 0/1-скрипты)
#   ./scripts/4_kill_board.sh -q           # без подробного вывода
#
# В отличие от scripts/3_pult_stop.sh (только pid-файлы), этот скрипт находит и
# процессы, запущенные вручную: по cwd проекта + командной строке, а также
# процессы, оставшиеся от прежнего пути проекта (родительский каталог),
# и добивает всё, что держит порты 7125/8081/8080, даже если оно вне дерева.
# Супервизор 8096 и чужие Klipper/Moonraker не затрагиваются.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$ROOT"

# проект могли перенести: старый корень — родитель нового (food-transport-board/..)
LEGACY="$(dirname "$ROOT")"
ROOTS=("$ROOT")
[ "$LEGACY" != "$ROOT" ] && ROOTS+=("$LEGACY")

DRY=0
QUIET=0
WITH_HMI=1

usage() {
  sed -n '2,15p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

for arg in "$@"; do
  case "$arg" in
    -n|--dry-run) DRY=1 ;;
    -q|--quiet)   QUIET=1 ;;
    --no-hmi)     WITH_HMI=0 ;;
    -h|--help)    usage; exit 0 ;;
    *) echo "неизвестный аргумент: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

say() { [ "$QUIET" = 1 ] || echo "$@"; }

PATTERNS=(
  "klipper/klippy/klippy.py"
  "moonraker/moonraker/moonraker.py"
  "jog.app:app"
)
if [ "$WITH_HMI" = 1 ]; then
  PATTERNS+=("-m app" "app.main:app")
fi

PIDFILES=(
  "$ROOT/run/jog.pid"
  "$ROOT/run/moonraker.pid"
  "$ROOT/run/klippy.pid"
)

declare -A FOUND=()   # pid -> args
FOUND_COUNT=0

is_python() {
  case "${1##*/}" in
    python*) return 0 ;;
  esac
  return 1
}

inside_roots() {
  local cwd="$1" args="$2" r
  for r in "${ROOTS[@]}"; do
    if [ "$cwd" = "$r" ] || [[ "$args" == *"$r/"* ]]; then
      return 0
    fi
  done
  return 1
}

matches() {
  local args="$1" cwd="$2" p
  for p in "${PATTERNS[@]}"; do
    if [[ "$args" == *"$p"* ]]; then
      if inside_roots "$cwd" "$args"; then
        return 0
      fi
    fi
  done
  return 1
}

remember() {
  local pid="$1" args="$2"
  case "$pid" in ''|*[!0-9]*) return 0 ;; esac
  [ "$pid" = "$$" ] && return 0
  [ "$pid" = "$PPID" ] && return 0
  FOUND["$pid"]="$args"
  FOUND_COUNT=$((FOUND_COUNT + 1))
}

# 1) pid-файлы от scripts/2_pult_start.sh и супервизора
for f in "${PIDFILES[@]}"; do
  [ -f "$f" ] || continue
  pid="$(cat "$f" 2>/dev/null || true)"
  [ -n "$pid" ] || continue
  kill -0 "$pid" 2>/dev/null || continue
  exe="$(readlink -f "/proc/$pid/exe" 2>/dev/null || true)"
  is_python "$exe" || continue
  args="$(ps -p "$pid" -o args= 2>/dev/null || true)"
  cwd="$(readlink -f "/proc/$pid/cwd" 2>/dev/null || true)"
  if matches "$args" "$cwd"; then
    remember "$pid" "$args"
  fi
done

# 2) все процессы, запущенные из каталога проекта (или прежнего пути проекта)
while read -r pid args; do
  [ -n "${pid:-}" ] || continue
  exe="$(readlink -f "/proc/$pid/exe" 2>/dev/null || true)"
  case "${exe##*/}" in
    python*) ;;
    *) continue ;;
  esac
  cwd="$(readlink -f "/proc/$pid/cwd" 2>/dev/null || true)"
  inside_roots "$cwd" "$args" || continue
  matches "$args" "$cwd" && remember "$pid" "$args"
done < <(ps -eo pid=,args=)

# 3) то, что держит наши порты, но осталось вне дерева (например, старый
#    Moonraker из прежнего пути проекта). Супервизор 8096 не трогаем.
declare -A PORT_PIDS=()
PORTS=(7125 8081)
[ "$WITH_HMI" = 1 ] && PORTS+=(8080)

port_pids() {
  local port="$1"
  # fuser -> PID'ы; если fuser нет — ss
  if command -v fuser >/dev/null 2>&1; then
    fuser "${port}/tcp" 2>/dev/null | tr -s ' ' '\n' | grep -E '^[0-9]+$' || true
  else
    ss -ltnp "sport = :$port" 2>/dev/null \
      | grep -oE 'pid=[0-9]+' | cut -d= -f2 || true
  fi
}

for port in "${PORTS[@]}"; do
  curl -sf --max-time 1 "http://127.0.0.1:$port/" >/dev/null 2>&1 \
    || curl -sf --max-time 1 "http://127.0.0.1:$port/server/info" >/dev/null 2>&1 \
    || curl -sf --max-time 1 "http://127.0.0.1:$port/api/status" >/dev/null 2>&1 \
    || { [ "$port" = 7125 ] && curl -sf --max-time 1 "http://127.0.0.1:$port/server/gcode_store?count=1" >/dev/null 2>&1; } \
    || continue
  for pid in $(port_pids "$port"); do
    [ "$pid" = "$$" ] && continue
    args="$(ps -p "$pid" -o args= 2>/dev/null || true)"
    # супервизор и чужие сервисы не трогаем
    [[ "$args" == *supervisor* ]] && continue
    PORT_PIDS["$pid"]="порт $port: $args"
  done
done

if [ "$FOUND_COUNT" -eq 0 ] && [ "${#PORT_PIDS[@]}" -eq 0 ]; then
  say "нечего убивать: процессов проекта не найдено"
  exit 0
fi

if [ "$FOUND_COUNT" -gt 0 ]; then
  say "найдено процессов проекта: $FOUND_COUNT"
  for pid in "${!FOUND[@]}"; do
    printf '  %-7s %s\n' "$pid" "${FOUND[$pid]:0:110}"
  done
fi

if [ "${#PORT_PIDS[@]}" -gt 0 ]; then
  say "найдено на портах (в т.ч. от прежнего пути): ${#PORT_PIDS[@]}"
  for pid in "${!PORT_PIDS[@]}"; do
    printf '  %-7s %s\n' "$pid" "${PORT_PIDS[$pid]:0:110}"
  done
fi

if [ "$DRY" = 1 ]; then
  say "dry-run: ничего не убивал"
  exit 0
fi

# 4) мягко, затем жёстко — и найденных по дереву, и держащих порты
ALL_PIDS=()
for pid in "${!FOUND[@]}" "${!PORT_PIDS[@]}"; do
  ALL_PIDS+=("$pid")
done

for pid in "${ALL_PIDS[@]}"; do
  kill -TERM "$pid" 2>/dev/null || true
done

alive() {
  local pid
  for pid in "${ALL_PIDS[@]}"; do
    kill -0 "$pid" 2>/dev/null && return 0
  done
  return 1
}

for _ in $(seq 1 50); do
  alive || break
  sleep 0.1
done

if alive; then
  for pid in "${ALL_PIDS[@]}"; do
    if kill -0 "$pid" 2>/dev/null; then
      say "  $pid не завершился по TERM — KILL"
      kill -KILL "$pid" 2>/dev/null || true
    fi
  done
  sleep 0.3
fi

for f in "${PIDFILES[@]}"; do rm -f "$f"; done

# 5) осиротевшие сокеты, если наш klippy точно не жив
if ! pgrep -f "klipper/klippy/klippy.py" >/dev/null 2>&1; then
  rm -f /tmp/klippy_uds /tmp/printer
fi

# 6) что осталось на портах (8096 — супервизор, его не проверяем)
left=0
for port in "${PORTS[@]}"; do
  if curl -sf --max-time 1 "http://127.0.0.1:$port/" >/dev/null 2>&1 \
     || curl -sf --max-time 1 "http://127.0.0.1:$port/server/info" >/dev/null 2>&1 \
     || curl -sf --max-time 1 "http://127.0.0.1:$port/api/status" >/dev/null 2>&1; then
    say "  порт $port всё ещё отвечает — процесс вне досягаемости (root/systemd?):"
    say "    sudo ss -ltnp | grep :$port"
    left=1
  fi
done

say "готово"
[ "$left" = 0 ] || exit 1
