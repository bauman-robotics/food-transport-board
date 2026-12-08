#!/usr/bin/env bash
# Почему klippy не открывает плату: диагностика USB/serial.
#
#   ./scripts/7_usb_diag.sh
#
# Проверяет устройство из config/printer.cfg, кто его держит, группы, dmesg,
# мешающие службы (brltty/ModemManager) и пробует открыть порт напрямую.
# Без аргументов ничего не меняет — только читает.
#
#   ./scripts/7_usb_diag.sh --fix    # дополнительно остановить brltty/ModemManager
#                                    # (нужен sudo; они перехватывают CDC-ACM)
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

FIX=0
[ "${1:-}" = "--fix" ] && FIX=1

SERIAL="$(sed -n 's/^serial: *//p' config/printer.cfg 2>/dev/null | head -1)"

echo "=== 1. Устройство из printer.cfg ==="
if [ -z "$SERIAL" ]; then
  echo "  нет строки serial: в config/printer.cfg"
else
  echo "  serial: $SERIAL"
  if [ -e "$SERIAL" ]; then
    echo "  ok  устройство существует"
    if [ -L "$SERIAL" ]; then echo "  → $(readlink -f "$SERIAL")"; fi
    ls -l "$(readlink -f "$SERIAL" 2>/dev/null || echo "$SERIAL")" 2>/dev/null | sed 's/^/     /'
  else
    echo "  ОШИБКА: устройства нет — плата не подключена или by-id другой"
  fi
fi

echo
echo "=== 2. Что вообще есть в /dev ==="
found_dev=$(ls -l /dev/ttyACM* /dev/ttyUSB* 2>/dev/null || true)
if [ -n "$found_dev" ]; then
  echo "$found_dev" | sed 's/^/  /'
else
  echo "  нет ни /dev/ttyACM*, ни /dev/ttyUSB*"
fi
if [ -d /dev/serial/by-id ]; then
  echo "  /dev/serial/by-id:"
  ls -l /dev/serial/by-id | sed 's/^/    /'
else
  echo "  нет каталога /dev/serial/by-id"
fi

echo
echo "=== 3. Кто держит порт ==="
DEV="$(readlink -f "$SERIAL" 2>/dev/null || true)"
if [ -n "${DEV:-}" ] && [ -e "$DEV" ]; then
  if command -v fuser >/dev/null 2>&1; then
    fuser -v "$DEV" 2>&1 | sed 's/^/  /' || true
    fuser "$DEV" 2>/dev/null | sed 's/^/  занят pid:/' || echo "  свободен (fuser)"
  fi
  if command -v lsof >/dev/null 2>&1; then
    lsof "$DEV" 2>/dev/null | sed 's/^/  /' || true
  fi
  if command -v ss >/dev/null 2>&1; then
    ss -ltnp 2>/dev/null | grep -E ":7125|:8081" | sed 's/^/  порт: /' || echo "  порты 7125/8081 не слушаются"
  fi
fi

echo
echo "=== 4. Процессы стенда (хвосты от прежних запусков) ==="
pgrep -af "klippy.py|moonraker.py|uvicorn jog.app" 2>/dev/null | sed 's/^/  /' || echo "  ничего не запущено"

echo
echo "=== 5. Права пользователя ==="
echo "  пользователь: $(whoami)"
if id -nG "$(whoami)" 2>/dev/null | tr ' ' '\n' | grep -qx dialout; then
  echo "  ok  в группе dialout"
else
  echo "  нет в группе dialout → sudo usermod -aG dialout $(whoami)  (и перелогиниться)"
fi

echo
echo "=== 6. Мешающие службы ==="
for svc in brltty ModemManager; do
  if systemctl list-unit-files "$svc.service" >/dev/null 2>&1 && systemctl is-active --quiet "$svc" 2>/dev/null; then
    echo "  !   $svc активна — она может перехватывать CDC-ACM (CH340/STM32)"
  else
    echo "  ok  $svc не активна"
  fi
done

if [ "$FIX" = "1" ]; then
  echo
  echo "=== Мешающие службы: останавливаю (--fix) ==="
  for svc in brltty ModemManager; do
    if systemctl is-active --quiet "$svc" 2>/dev/null; then
      sudo systemctl stop "$svc" 2>/dev/null && echo "  остановлена $svc"
      sudo systemctl disable "$svc" 2>/dev/null && echo "  отключена в автозапуске $svc"
    fi
  done
  echo "  теперь переподключи USB-кабель платы и запусти скрипт снова"
fi

echo
echo "=== 7. Последние события USB в dmesg ==="
if dmesg >/dev/null 2>&1; then
  dmesg 2>/dev/null | grep -iE "usb|ttyACM|ttyUSB|ch34|stm32|cdc_acm" | tail -12 | sed 's/^/  /'
else
  echo "  dmesg требует sudo: sudo dmesg | grep -iE 'usb|ttyACM|cdc_acm' | tail -20"
fi

echo
echo "=== 8. Пробная попытка открыть порт ==="
if [ -n "$SERIAL" ] && [ -x .venv/bin/python ]; then
  .venv/bin/python - "$SERIAL" <<'PY'
import sys
try:
    import serial
except Exception as exc:  # noqa: BLE001
    print("  pyserial не установлен:", exc)
    raise SystemExit(0)
path = sys.argv[1]
import os
errs = []
for label, open_kw in (("обычное открытие", {}), ("exclusive", {"exclusive": True})):
    exists_before = os.path.exists(path)
    try:
        port = serial.Serial(path, 115200, timeout=1, **open_kw)
        port.close()
        print(f"  ok  {label}: порт открылся и закрылся")
    except Exception as exc:  # noqa: BLE001
        errs.append((label, exc))
        print(f"  ошибка ({label}): {exc}")
        if exists_before and not os.path.exists(path):
            print("  !!! устройство ИСЧЕЗЛО при попытке открытия — это USB-сбой")
            print("      (кабель/питание/порт) либо порт перехватывает ModemManager")
if errs and any("Errno 5" in str(e) for _, e in errs):
    print()
    print("  ВЕРДИКТ: Errno 5 при живом /dev/ttyACM* — плата отваливается по USB.")
    print("  Проверь по порядку: ModemManager/brltty, кабель без hub, 24 В на плату,")
    print("  затем: sudo dmesg -w  и переподключить разъём (ищи error -71/reset).")
PY
else
  echo "  пропущено (нет устройства или .venv)"
fi

echo
echo "=== Что делать ==="
cat <<'TXT'
  Errno 5 / Input-output error
    · плата пропала с USB — переподключить кабель (лучше без hub), другой кабель;
    · устройство держит прошлый klippy: ./scripts/3_pult_stop.sh  или  ./scripts/4_kill_board.sh;
    · brltty/ModemManager перехватили порт:
        sudo systemctl stop brltty ModemManager && sudo systemctl disable brltty
    · проверить кабель по dmesg (выше): "device descriptor read/64, error -71" = плохой USB.
  Errno 13 / Permission denied
    · sudo usermod -aG dialout $USER, затем перелогиниться.
  Устройства нет совсем (/dev/serial/by-id пуст)
    · плата без питания/кабеля; на Monster8 при питании только от USB прошивка
      может не подняться — подать 24 В на плату.
TXT
