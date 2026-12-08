#!/usr/bin/env bash
# Подготовить машину к запуску стенда: клоны Klipper/Moonraker + три venv.
#
#   ./scripts/6_setup_env.sh
#
# Клонирует (если нет) Klipper v0.14.0 и Moonraker v0.11.0, создаёт:
#   klipper-host/   python3.12 — окружение klippy (Klipper host)
#   moonraker-env/  python3.12 — окружение Moonraker
#   .venv/          python3     — пульт наладки и HMI (requirements.txt)
#
# Повторный запуск безопасен: уже существующие папки не трогаются.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

KLIPPER_TAG="${KLIPPER_TAG:-v0.14.0}"
MOONRAKER_TAG="${MOONRAKER_TAG:-v0.11.0}"
KLIPPER_REPO="https://github.com/Klipper3d/klipper"
MOONRAKER_REPO="https://github.com/Arksine/moonraker"

ok()   { printf '  ok  %s\n' "$*"; }
warn() { printf '  !   %s\n' "$*"; }
die()  { printf 'ОШИБКА: %s\n' "$*" >&2; exit 1; }

py312() {
  for c in python3.12 python3.11 python3; do
    command -v "$c" >/dev/null 2>&1 || continue
    "$c" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null && { echo "$c"; return 0; }
  done
  return 1
}

echo "=== 1. Python ==="
PY_KLP="$(py312)" || die "нужен python3 (>=3.9); поставь python3.12: sudo apt install python3.12 python3.12-venv"
ok "klippy/Moonraker: $PY_KLP ($($PY_KLP -V 2>&1))"
command -v python3 >/dev/null || die "нет python3"
ok "пульт: python3 ($(python3 -V 2>&1))"

echo "=== 2. Клоны Klipper и Moonraker ==="
if [ -f klipper/klippy/klippy.py ]; then
  ok "klipper уже есть ($(git -C klipper describe --tags 2>/dev/null || echo 'без тега'))"
else
  git clone --depth 1 --branch "$KLIPPER_TAG" "$KLIPPER_REPO" klipper || die "не удалось клонировать Klipper"
  ok "klipper $KLIPPER_TAG"
fi
if [ -f moonraker/moonraker/moonraker.py ]; then
  ok "moonraker уже есть ($(git -C moonraker describe --tags 2>/dev/null || echo 'без тега'))"
else
  git clone --depth 1 --branch "$MOONRAKER_TAG" "$MOONRAKER_REPO" moonraker || die "не удалось клонировать Moonraker"
  ok "moonraker $MOONRAKER_TAG"
fi

echo "=== 3. Окружения (venv) ==="
check_venv() {
  local dir="$1"
  [ -x "$dir/bin/python" ] || return 1
  "$dir/bin/python" -c 'import sys' >/dev/null 2>&1 || {
    warn "$dir создан на другой машине/пути — пересоздаю"
    rm -rf "$dir"
    return 1
  }
  return 0
}
check_venv klipper-host || true
check_venv moonraker-env || true
check_venv .venv || true
if [ -x klipper-host/bin/python ]; then
  ok "klipper-host уже есть"
else
  "$PY_KLP" -m venv klipper-host || die "не удалось создать klipper-host"
  klipper-host/bin/python -m pip install -q --upgrade pip >/dev/null 2>&1 || true
  klipper-host/bin/python -m pip install -q -r klipper/scripts/klippy-requirements.txt \
    || die "не удалось поставить зависимости klippy"
  ok "klipper-host создан"
fi

if [ -x moonraker-env/bin/python ]; then
  ok "moonraker-env уже есть"
else
  "$PY_KLP" -m venv moonraker-env || die "не удалось создать moonraker-env"
  moonraker-env/bin/python -m pip install -q --upgrade pip >/dev/null 2>&1 || true
  moonraker-env/bin/python -m pip install -q -r moonraker/scripts/moonraker-requirements.txt \
    || die "не удалось поставить зависимости Moonraker"
  ok "moonraker-env создан"
fi

if [ -x .venv/bin/python ]; then
  ok ".venv уже есть — обновляю зависимости пульта"
else
  python3 -m venv .venv || die "не удалось создать .venv"
  ok ".venv создан"
fi
.venv/bin/python -m pip install -q --upgrade pip >/dev/null 2>&1 || true
.venv/bin/python -m pip install -q -r requirements.txt \
  || die "не удалось поставить requirements.txt (попробуй пересоздать .venv: rm -rf .venv)"
ok "зависимости пульта установлены"

echo "=== 4. Проверка ==="
[ -f config/printer.cfg ] || warn "нет config/printer.cfg"
SERIAL="$(sed -n 's/^serial: *//p' config/printer.cfg 2>/dev/null | head -1)"
if [ -n "$SERIAL" ]; then
  if [ -e "$SERIAL" ]; then ok "плата видна: $SERIAL"; else warn "плата не видна: $SERIAL — подключи Monster8 и проверь by-id"; fi
fi
echo
echo "Готово. Дальше:"
echo "  ./scripts/2_pult_start.sh     # klippy → Moonraker → пульт (8081)"
echo "  ./scripts/5_board_status.sh   # проверить, что живо"
