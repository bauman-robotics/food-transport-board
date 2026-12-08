#!/usr/bin/env bash
# Отключить автоприостановку USB через флаг ядра — для платы Klipper (STM32).
#
#   ./scripts/8_autosuspend.sh                     # показать, включён ли флаг
#   ./scripts/8_autosuspend.sh --apply             # добавить usbcore.autosuspend=-1
#   ./scripts/8_autosuspend.sh --apply --reboot    # и сразу перезагрузить
#   ./scripts/8_autosuspend.sh --revert            # убрать флаг
#
# Это РАБОЧЕЕ решение проблемы «Errno 5»: klippy не открывает /dev/ttyACM*,
# хотя порт свободен и права в порядке (устройство исчезает при обращении).
# Проверено на стенде 2025-12-08: после --apply + перезагрузки порт открылся.
#
# Диагностика до/после — ./scripts/7_usb_diag.sh, разбор — docs/USB_serial.md.
#
# Скрипт: делает бэкап /etc/default/grub, правит GRUB_CMDLINE_LINUX
# (и ..._DEFAULT, если он есть, — идемпотентно), запускает update-grub.
# Изменения вступят в силу после перезагрузки.
set -uo pipefail

GRUB_FILE="/etc/default/grub"
FLAG="usbcore.autosuspend=-1"
APPLY=0
REVERT=0
DO_REBOOT=0

for arg in "$@"; do
  case "$arg" in
    --apply)  APPLY=1 ;;
    --revert) REVERT=1 ;;
    --reboot) DO_REBOOT=1 ;;
    -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "неизвестный ключ: $arg (см. --help)" >&2; exit 1 ;;
  esac
done

die() { echo "ОШИБКА: $*" >&2; exit 1; }

[ "$APPLY" = 1 ] && [ "$REVERT" = 1 ] && die "нельзя одновременно --apply и --revert"

echo "=== Текущее состояние ==="
if [ -r /proc/cmdline ]; then
  if grep -qw -- "usbcore.autosuspend=-1" /proc/cmdline; then
    echo "  ok  ядро загружено с usbcore.autosuspend=-1 (флаг действует)"
    ACTIVE=1
  else
    echo "  флага в /proc/cmdline нет (ядро загружено без него)"
    ACTIVE=0
  fi
  echo "  /proc/cmdline: $(cut -c1-160 /proc/cmdline)"
fi
echo "  usbcore.autosuspend (runtime) = $(cat /sys/module/usbcore/parameters/autosuspend 2>/dev/null || echo '?')"

if [ ! -f "$GRUB_FILE" ]; then
  die "нет $GRUB_FILE — это не GRUB-система (systemd-boot?). Флаг можно добавить вручную в конфиг загрузчика."
fi

echo
echo "=== Строки в $GRUB_FILE ==="
grep -nE '^\s*GRUB_CMDLINE_LINUX' "$GRUB_FILE" | sed 's/^/  /' || echo "  строк GRUB_CMDLINE_LINUX нет"

if [ "$APPLY" = 0 ] && [ "$REVERT" = 0 ]; then
  echo
  echo "Ничего не менял. Применить:"
  echo "  ./scripts/8_autosuspend.sh --apply"
  echo "  ./scripts/8_autosuspend.sh --apply --reboot"
  exit 0
fi

MODE="add"
[ "$REVERT" = 1 ] && MODE="remove"

BACKUP="${GRUB_FILE}.bak.$(date +%Y%m%d-%H%M%S)"
sudo cp -a "$GRUB_FILE" "$BACKUP" || die "не удалось сделать бэкап"
echo
echo "=== Правка $GRUB_FILE ($MODE) ==="
echo "  бэкап: $BACKUP"

sudo python3 - "$GRUB_FILE" "$FLAG" "$MODE" <<'PY'
import re
import sys

path, flag, mode = sys.argv[1], sys.argv[2], sys.argv[3]
text = open(path, encoding="utf-8").read()
lines = text.splitlines()
changed = False
pattern = re.compile(r'^(GRUB_CMDLINE_LINUX(?:_DEFAULT)?=)(["\'])(.*?)(\2)\s*$')

for i, line in enumerate(lines):
    m = pattern.match(line)
    if not m:
        continue
    key, quote, value, _ = m.groups()
    parts = value.split()
    if mode == "add" and flag not in parts:
        parts.append(flag)
        changed = True
    elif mode == "remove" and flag in parts:
        parts = [p for p in parts if p != flag]
        changed = True
    else:
        continue
    lines[i] = f"{key}{quote}{' '.join(parts)}{quote}"

if changed:
    open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("  изменено")
else:
    print("  без изменений (флаг уже в нужном состоянии)")
PY

echo
echo "=== Обновляю конфиг загрузчика ==="
if command -v update-grub >/dev/null 2>&1; then
  sudo update-grub 2>&1 | tail -3 | sed 's/^/  /'
elif command -v grub-mkconfig >/dev/null 2>&1; then
  sudo grub-mkconfig -o /boot/grub/grub.cfg 2>&1 | tail -3 | sed 's/^/  /'
else
  echo "  не нашёл update-grub/grub-mkconfig — обнови конфиг загрузчика вручную"
fi

echo
echo "=== Проверка ==="
grep -nE '^\s*GRUB_CMDLINE_LINUX' "$GRUB_FILE" | sed 's/^/  /'
echo "  флаг вступит в силу после перезагрузки"

if [ "$DO_REBOOT" = 1 ]; then
  echo "  перезагружаю..."
  sudo reboot
else
  echo "  перезагрузить сейчас: sudo reboot"
fi
