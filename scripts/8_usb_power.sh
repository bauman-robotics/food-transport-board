#!/usr/bin/env bash
# Питание/энергосбережение USB у платы Klipper (STM32, 1d50:614e).
#
#   ./scripts/8_usb_power.sh            # только показать состояние
#   ./scripts/8_usb_power.sh --apply    # udev-правило от автоприостановки + применить сейчас
#
# Симптом, ради которого это сделано: /dev/ttyACM0 существует, права в порядке,
# никто порт не держит, ModemManager/brltty выключены, но открытие порта даёт
# [Errno 5] Input/output error, а повторное — [Errno 2] (устройство исчезло).
# Причина — USB-автоприостановка (ноутбуки Lenovo/Dell) или просадка питания.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

VIDPID="1d50:614e"          # Klipper USB (STM32F4)
RULE="/etc/udev/rules.d/99-klipper-usb.rules"
APPLY=0
[ "${1:-}" = "--apply" ] && APPLY=1

echo "=== Плата Klipper (VID:PID $VIDPID) ==="
if command -v lsusb >/dev/null 2>&1; then
  if lsusb | grep -qi "$VIDPID"; then
    lsusb | grep -i "$VIDPID" | sed 's/^/  /'
  else
    echo "  не найдена в lsusb (плата выключена или кабель только для питания)"
  fi
else
  echo "  нет lsusb (sudo apt install usbutils)"
fi

echo
echo "=== Путь в sysfs и режим питания ==="
found=0
for dev in /sys/bus/usb/devices/*; do
  [ -r "$dev/idVendor" ] || continue
  [ "$(cat "$dev/idVendor" 2>/dev/null)" = "1d50" ] || continue
  [ "$(cat "$dev/idProduct" 2>/dev/null)" = "614e" ] || continue
  found=1
  echo "  $dev"
  for f in power/control power/autosuspend_delay_ms power/runtime_status power/runtime_enabled; do
    [ -r "$dev/$f" ] && echo "    $f = $(cat "$dev/$f" 2>/dev/null)"
  done
  if [ "$(cat "$dev/power/control" 2>/dev/null)" = "auto" ]; then
    echo "    ! автоприостановка включена (auto) — частая причина Errno 5"
  fi
done
[ "$found" = 0 ] && echo "  устройство 1d50:614e не найдено в sysfs"

echo
echo "=== Общие настройки ядра ==="
echo "  /sys/module/usbcore/parameters/autosuspend = $(cat /sys/module/usbcore/parameters/autosuspend 2>/dev/null || echo '?')"
if command -v usb-devices >/dev/null 2>&1; then
  usb-devices 2>/dev/null | grep -A4 "Vendor=$VIDPID" | sed 's/^/  /' | head -12
fi

echo
echo "=== udev-правило ==="
if [ -f "$RULE" ]; then
  echo "  ok  $RULE уже есть:"
  sed 's/^/    /' "$RULE"
else
  echo "  нет $RULE"
fi

if [ "$APPLY" = "1" ]; then
  echo
  echo "=== Применяю (--apply) ==="
  sudo tee "$RULE" >/dev/null <<'EOF'
# Klipper MCU (STM32, 1d50:614e): запретить автоприостановку USB-порта.
# Без этого открытие /dev/ttyACM* может падать с [Errno 5] Input/output error.
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="1d50", ATTR{idProduct}=="614e", TEST=="power/control", ATTR{power/control}="on"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="1d50", ATTR{idProduct}=="614e", TEST=="power/autosuspend_delay_ms", ATTR{power/autosuspend_delay_ms}="-1"
EOF
  sudo udevadm control --reload-rules >/dev/null 2>&1 || true
  for dev in /sys/bus/usb/devices/*; do
    [ -r "$dev/idVendor" ] || continue
    [ "$(cat "$dev/idVendor" 2>/dev/null)" = "1d50" ] || continue
    [ "$(cat "$dev/idProduct" 2>/dev/null)" = "614e" ] || continue
    echo on | sudo tee "$dev/power/control" >/dev/null 2>&1 && echo "  control=on для $dev"
  done
  echo "  переподключи кабель платы, затем: ./scripts/7_usb_diag.sh"
fi

echo
echo "=== Если всё ещё Errno 5 ==="
cat <<'TXT'
  · постоянный флаг ядра: в /etc/default/grub добавить в GRUB_CMDLINE_LINUX
        usbcore.autosuspend=-1
    затем: sudo update-grub && перезагрузка;
  · другой кабель (не «зарядный») и порт без hub, лучше USB2 на материнке;
  · подать 24 В на плату Monster8 — при питании только от USB она просаживается;
  · смотреть в момент подключения: sudo dmesg -w
        "device descriptor read/64, error -71" → кабель/контакт;
        "reset high-speed USB device"/повторный "USB disconnect" → питание;
  · проверить плату на другом компьютере: если и там ошибка — плата/кабель.
TXT
