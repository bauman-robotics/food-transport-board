# USB / serial: плата не открывается (`Errno 5`) — разбор и скрипты

Документ про одну конкретную проблему: klippy не может открыть
`/dev/serial/by-id/usb-Klipper_...`, в логе `Unable to open serial port:
[Errno 5] could not open port`. Здесь: как быстро диагностировать, что делают
скрипты `7`/`8`/`9`, и журнал текущего случая (что уже проверено и что ждём).

Смежное: [State.md](State.md) — пины и железо, [scripts/README.md](../scripts/README.md) —
все скрипты, [AGENTS.md](AGENTS.md) — грабли №10 (короткая версия).

---

## 1. Симптомы и что они значат

| Сообщение | Что это значит |
|---|---|
| `[Errno 2] No such file or directory` | устройства нет: плата не подключена, кабель только для питания, другой `by-id` |
| `[Errno 13] Permission denied` | нет прав: пользователь не в группе `dialout` |
| `Could not exclusively lock port` | порт уже открыт другим процессом (хвост klippy) |
| **`[Errno 5] Input/output error`** | устройство есть, но **связь рвётся при обращении** — USB-сбой, питание или перехват порта службой |
| открытие даёт `Errno 5`, повторное — `Errno 2` | устройство **исчезает при попытке открытия**: кабель/питание/автоприостановка USB |

`Errno 5` — не про права и не про «порт занят». Если `fuser` говорит «свободен»,
а права `root:dialout` и пользователь в `dialout` — проблема физическая или
энергосбережение.

---

## 2. Скрипты

### `scripts/7_usb_diag.sh` — диагностика (ничего не меняет)

```bash
./scripts/7_usb_diag.sh
./scripts/7_usb_diag.sh --fix     # + остановить/отключить brltty и ModemManager (sudo)
```

Что проверяет:

1. устройство из `config/printer.cfg`, его наличие и на что указывает `by-id`;
2. всё, что есть в `/dev` (`ttyACM*`, `ttyUSB*`, `/dev/serial/by-id`);
3. кто держит порт (`fuser`, `lsof`), слушаются ли 7125/8081;
4. хвосты процессов `klippy/moonraker/uvicorn` (после переноса проекта их бывает
   по два);
5. группа `dialout`;
6. службы `brltty` / `ModemManager` — они перехватывают CDC-ACM (STM32 выглядит
   как «модем»);
7. `dmesg` по USB (если разрешено);
8. **пробное открытие порта** двумя способами (обычное и `exclusive`) —
   и вердикт: «`Errno 5` при живом устройстве» / «устройство исчезло».

`--fix` останавливает и убирает из автозапуска `brltty` и `ModemManager`.

### `scripts/8_usb_power.sh` — питание/энергосбережение одной платы

```bash
./scripts/8_usb_power.sh            # показать power/control, autosuspend_delay_ms, runtime_status
./scripts/8_usb_power.sh --apply    # udev-правило для 1d50:614e + control=on сейчас
```

Ставит `/etc/udev/rules.d/99-klipper-usb.rules`:

```
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="1d50", ATTR{idProduct}=="614e",
  TEST=="power/control", ATTR{power/control}="on"
```

Действует сразу и после переподключения кабеля. Перезагрузка не нужна.
Минус: касается только платы Klipper, не всех USB.

### `scripts/9_grub_autosuspend.sh` — флаг ядра (глобально)

```bash
./scripts/9_grub_autosuspend.sh                    # только посмотреть
./scripts/9_grub_autosuspend.sh --apply            # + usbcore.autosuspend=-1 в GRUB
./scripts/9_grub_autosuspend.sh --apply --reboot   # и перезагрузить
./scripts/9_grub_autosuspend.sh --revert           # убрать флаг
```

- бэкап `/etc/default/grub.bak.<дата>`;
- правит `GRUB_CMDLINE_LINUX` и `GRUB_CMDLINE_LINUX_DEFAULT`, дублей не делает;
- запускает `update-grub` (или `grub-mkconfig`);
- **действует только после перезагрузки**; проверка — `cat /proc/cmdline`.

Разница: `8` — точечно и сразу, `9` — глобально и после ребута. Логично делать
сначала `8`, потом (если не помогло) `9`.

---

## 3. Порядок действий (алгоритм)

```bash
# 1. Кто виноват и есть ли устройство
./scripts/7_usb_diag.sh

# 2. Службы-перехватчики
./scripts/7_usb_diag.sh --fix
#    → переподключить USB-кабель платы

# 3. Энергосбережение порта
./scripts/8_usb_power.sh --apply
#    → снова ./scripts/7_usb_diag.sh (раздел 8: открытие порта)

# 4. Глобально, с перезагрузкой
./scripts/9_grub_autosuspend.sh --apply
sudo reboot
#    после ребута: cat /proc/cmdline | grep autosuspend  → ./scripts/7_usb_diag.sh

# 5. Железо
#    другой кабель (не зарядный), порт без hub, 24 В на Monster8,
#    sudo dmesg -w в момент подключения
```

Признаки по `dmesg`:

| Строка | Причина |
|---|---|
| `device descriptor read/64, error -71` | кабель/контакт/разъём |
| `reset high-speed USB device`, повторные `USB disconnect` | питание, просадка |
| `cdc_acm ... registered` и сразу `disconnect` | плата перезагружается (нет 24 В) |

---

## 4. Случай 2025-12-08 (машина `andrey`) — РЕШЕНО: автоприостановка USB

**Где:** `/home/andrey/projects/03 food transport/food-transport-board`
(путь с пробелом — на работу скриптов не влияет, все `$ROOT` в кавычках).

**Устройство:**

```
serial: /dev/serial/by-id/usb-Klipper_stm32f407xx_40004A001550335330363820-if00
→ /dev/ttyACM0
crw-rw---- 1 root dialout 166, 0   (права в порядке)
пользователь andrey в группе dialout
```

**Что проверено и не помогло:**

| Проверка | Результат |
|---|---|
| klippy стартует, MCU не открывается | `Unable to open serial port: [Errno 5]` |
| устройство в `/dev` | есть, `valid` symlink на `ttyACM0` |
| права / группа | `root:dialout`, пользователь в `dialout` — ок |
| кто держит порт (`fuser`) | «свободен» |
| хвосты процессов (`pgrep`) | нет (после `4_kill_board.sh` / `3_pult_stop.sh`) |
| `brltty` | не активна |
| `ModemManager` | **была активна** → отключена через `7_usb_diag.sh --fix`; ошибка сохранилась |
| пробное открытие порта | `[Errno 5] Input/output error` |
| вторая попытка (exclusive) | `[Errno 2]` — **устройство исчезло при открытии** |
| `usbcore.autosuspend` (runtime) | `2` (приостановка разрешена) |

**Вывод:** это не права, не занятый порт и не служба-перехватчик. Устройство
отваливается при обращении → USB-автоприостановка или питание/кабель.

**Сделано:** `git pull`, `6_setup_env.sh`, выключены `ModemManager`/`brltty`,
подготовлены скрипты `7`/`8`/`9`.

**Решение:** `./scripts/9_grub_autosuspend.sh --apply` + перезагрузка.
После ребута диагностика показала:

```
=== 8. Пробная попытка открыть порт ===
ok обычное открытие: порт открылся и закрылся
ok exclusive: порт открылся и закрылся
```

То есть причина — **USB-автоприостановка** (ядро усыпляло порт: открытие давало
`Errno 5`, повторное — `Errno 2`, плата «исчезала»). Флаг
`usbcore.autosuspend=-1` её отключает; udev-правило из `8_usb_power.sh` в этом
случае само по себе не помогло, потому что ядро уже применяло общую политику
автоприостановки к порту до срабатывания правила.

Выводы, которые стоит помнить:

- `Errno 5` при живом устройстве и свободном порте — это **энергосбережение или
  кабель/питание**, а не права;
- отключать `ModemManager`/`brltty` всё равно полезно (делает `7_usb_diag.sh --fix`),
  но это не замена флагу ядра;
- порядок, который сработал: `7 --fix` → `9 --apply` → перезагрузка.

**Что проверять после перезагрузки (пригодится и в следующий раз):**

```bash
cat /proc/cmdline | grep -o 'usbcore.autosuspend=-1'   # должен быть флаг
cat /sys/module/usbcore/parameters/autosuspend         # ожидаем -1
./scripts/7_usb_diag.sh                                # раздел 8: открытие порта
./scripts/2_pult_start.sh
./scripts/5_board_status.sh
```

**Если `Errno 5` остался и после флага ядра** — переходим к железу, в таком порядке:

1. другой USB-кабель (зарядные не подходят) и порт **без hub**, желательно USB 2.0;
2. **24 В** на Monster8 (при питании только от USB плата проседает и
   перезагружается ровно в момент обращения);
3. `sudo dmesg -w` + переподключение разъёма — искать `error -71` / `reset`;
4. проверить плату на другом компьютере: если и там `Errno 5` — виновата плата
   или кабель, а не ноутбук.

---

## 5. Полезные мелочи

```bash
lsusb | grep -i 1d50                       # видит ли систему плата Klipper
ls -l /dev/serial/by-id/                   # какие by-id есть сейчас
sudo dmesg | grep -iE 'usb|cdc_acm' | tail -20
fuser -v /dev/ttyACM0                      # кто держит
sudo lsof /dev/ttyACM0                     # альтернатива
```

Плата Klipper на STM32 — это `1d50:614e`. Если `lsusb` её не показывает,
проблема точно в кабеле/питании: софт её уже не увидит.
