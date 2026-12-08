# Скрипты стенда

## Локальные адреса после запуска

| Адрес | Что |
|---|---|
| **<http://127.0.0.1:8081>** | **пульт наладки** (jog, FastAPI) — основная работа |
| <http://127.0.0.1:8080> | HMI цикла (`app/`) |
| <http://127.0.0.1:7125> | Moonraker (HTTP/WS над klippy), <http://127.0.0.1:7125/printer/info> — проверка |
| <http://127.0.0.1:8096> | супервизор порта (аренда serial), `/api/status` |
| — | klippy, UDS `/tmp/klippy_uds` |

Пульт проверяется быстрее всего:

```bash
curl -s http://127.0.0.1:8081/api/status | head -c 200
xdg-open http://127.0.0.1:8081      # открыть в браузере
```

Если пульт на другой машине (Windows), меняется только адрес пульта, Moonraker
остаётся на стенде: `JOG_MOON_URL=http://<ip-стенда>:7125`, см.
[../docs/Установка_Windows.md](../docs/Установка_Windows.md).

## Как запускать

Все скрипты лежат в `scripts/` и запускаются из корня проекта:

```bash
cd ~/projects/35_Dsh_Chipscale/food-transport-board
./scripts/2_pult_start.sh
```

Каждый скрипт сам определяет корень проекта (`ROOT=.../..`), так что запускать
можно и из другого каталога. Логи — в `logs/`, pid-файлы — в `run/`.

## 6 — подготовка машины (после переноса проекта)

```bash
./scripts/6_setup_env.sh
```

Клонирует `klipper` (v0.14.0) и `moonraker` (v0.11.0), если их нет, и создаёт
три окружения:

| Каталог | Что |
|---|---|
| `klipper-host/` | venv klippy (Python 3.12), `klippy-requirements.txt` |
| `moonraker-env/` | venv Moonraker, `moonraker-requirements.txt` |
| `.venv/` | пульт и HMI, `requirements.txt` |

Без этих папок `2_pult_start.sh` падает с «нет klipper-host/bin/python».
Повторный запуск безопасен; venv с другого пути пересоздаётся автоматически
(проверка живасти интерпретатора).

## Windows — только пульт

Полная инструкция: [../docs/Установка_Windows.md](../docs/Установка_Windows.md).

```powershell
.\scripts\setup_windows.cmd -Moon http://192.168.1.50:7125
.\scripts\start_pult_windows.cmd              # 8081, адрес из .env.windows
.\scripts\start_pult_windows.cmd -Bind 0.0.0.0 -Port 8081
```

| Файл | Что делает |
|---|---|
| `setup_windows.ps1` / `.cmd` | Python 3.10+, `.venv`, `requirements.txt`, адрес Moonraker в `.env.windows` |
| `start_pult_windows.ps1` / `.cmd` | uvicorn `jog.app:app`, открывает браузер |

Klipper и Moonraker на Windows не запускаются — они остаются на Linux-стенде,
пульт ходит к ним по `JOG_MOON_URL`. Кнопка «Перезапуск стека» на Windows вернёт
ошибку (это shell-скрипты стенда).

Разбор проблемы целиком: [../docs/USB_serial.md](../docs/USB_serial.md).

## 7 — диагностика USB/serial

```bash
./scripts/7_usb_diag.sh          # только читает
./scripts/7_usb_diag.sh --fix    # + остановить brltty/ModemManager (нужен sudo)
```

Когда klippy пишет `Unable to open serial port: [Errno 5]`:
показывает устройство из `printer.cfg`, что вообще есть в `/dev`, кто держит
порт (`fuser`/`lsof`), хвосты процессов, группу `dialout`, службы
`brltty`/`ModemManager`, последние строки `dmesg` и пробует открыть порт
напрямую (обычным и exclusive-режимом). В конце — список действий по каждой
ошибке (`5 / 13 / нет устройства`).

## 8 — питание USB (автоприостановка)

```bash
./scripts/8_usb_power.sh            # показать режим питания платы 1d50:614e
./scripts/8_usb_power.sh --apply    # udev-правило + control=on сейчас
```

Нужен, когда `7_usb_diag.sh` показывает «порт свободен, права в порядке, но
открытие → `Errno 5`, повторное → `Errno 2`». Автоприостановка USB (частая на
ноутбуках) усыпляет порт, и открытие падает. Скрипт ставит
`/etc/udev/rules.d/99-klipper-usb.rules` (для `1d50:614e`) и подсказывает флаг
ядра `usbcore.autosuspend=-1`.

## 9 — флаг ядра против автоприостановки USB

```bash
./scripts/9_grub_autosuspend.sh                    # только показать (флаг в /proc/cmdline)
./scripts/9_grub_autosuspend.sh --apply            # добавить usbcore.autosuspend=-1 в GRUB
./scripts/9_grub_autosuspend.sh --apply --reboot   # и сразу перезагрузить
./scripts/9_grub_autosuspend.sh --revert           # убрать флаг
```

Правит `/etc/default/grub` (с бэкапом `grub.bak.<дата>`), идемпотентно: флаг
добавляется в `GRUB_CMDLINE_LINUX` и `GRUB_CMDLINE_LINUX_DEFAULT`, дублей не
делает; запускает `update-grub` (`grub-mkconfig`, если нет). Действует после
перезагрузки. Дополняет `8_usb_power.sh`: тот снимает приостановку для одной
платы, этот — для всех USB навсегда.

**В реальном случае (2025-12-08) помог именно этот скрипт** + перезагрузка:
после ребута порт открылся (`7_usb_diag.sh` → «ok обычное открытие»). См.
[../docs/USB_serial.md](../docs/USB_serial.md).

## 0 / 1 — супервизор

```bash
./scripts/1_supervisor_start.sh      # 127.0.0.1:8096
./scripts/0_supervisor_stop.sh       # TERM → /api/shutdown → KILL
SUP_PORT=8097 ./scripts/1_supervisor_start.sh
```

Супервизор держит последовательный порт и выдаёт его арендатору. Останавливается
через HTTP (`/api/shutdown`), потому что процесс может жить в другом PID-namespace
и `kill` по pid его не видит.

`2_pult_start.sh` перед стартом klippy **пробует открыть порт** платы: если
не получается, подсказывает `7/8/9` вместо 40-секундного ожидания MCU.

## 2 / 3 — стек пульта

```bash
./scripts/2_pult_start.sh            # klippy → Moonraker → пульт (8081)
./scripts/3_pult_stop.sh             # пульт → Moonraker → klippy
./scripts/3_pult_stop.sh --quiet
```

`2_pult_start.sh`:

- берёт `serial` из `config/printer.cfg` (by-id) и проверяет, что плата видна;
- поднимает klippy и ждёт в логе `Configured MCU`;
- поднимает Moonraker и ждёт `klippy_connected:true`;
- поднимает пульт на 8081 и ждёт `/api/status`;
- при ошибке гасит уже запущенное и печатает хвост лога.

Если стек уже поднят — только печатает статус и выходит.

`3_pult_stop.sh` останавливает по pid-файлам, а затем **добивает всё, что осталось
на портах 8081 и 7125** (например, пульт, запущенный вручную). Супервизор 8096 не
трогает.

> В пульте кнопки: **«Перезапуск прошивки»** — `FIRMWARE_RESTART` (только
> `printer.cfg`), **«Перезапуск стека (3 + 2)»** — эти два скрипта (нужно после
> правок `jog/app.py`).

## 4 — жёсткая зачистка стенда

```bash
./scripts/4_kill_board.sh             # TERM всем, через 5 с — KILL
./scripts/4_kill_board.sh --dry-run   # показать, кого убьёт
./scripts/4_kill_board.sh --no-hmi    # не трогать HMI (8080)
./scripts/4_kill_board.sh -q
```

Находит klippy, Moonraker, пульт и HMI по pid-файлам, по cwd проекта и по
командной строке, включая процессы от прежнего пути проекта, а также всех, кто
держит порты 7125/8081/8080. **Супервизор 8096 не трогает** — для него 0/1.

## 5 — статус

```bash
./scripts/5_board_status.sh
```

Ничего не убивает. Показывает процессы, USB-устройство MCU, состояние Klipper
(`klippy_connected`, `state`), ответы 7125/8081/8096/8080.

## run.sh — HMI цикла

```bash
./scripts/run.sh
./scripts/run.sh --speed 3 --backend hardware
```

Создаёт `.venv` при первом запуске и поднимает HMI на 8080 (`python -m app`).

## Памятка: какой перезапуск выбрать

| Что нужно | Действие | klippy (host) | MCU | Конфиг |
|---|---|---|---|---|
| Применить правки `printer.cfg` / `endstops.cfg` / `actuators.cfg` | кнопка **«Перезапуск прошивки»** (`FIRMWARE_RESTART`) | перезапуск | **ресет** | перечитывается |
| Перезапустить только логику Klipper (G-code) | `RESTART` | перезапуск | не трогается | перечитывается |
| Применить правки `jog/app.py` или пульт завис | **«Перезапуск стека (3 + 2)»** = `3_pult_stop.sh` + `2_pult_start.sh` | перезапуск | ресет при старте | перечитывается |
| Правки `jog/static/*` (html/js/css) | ничего, **Ctrl+Shift+R** | — | — | — |
| Жёстко погасить всё, что держит порты | `4_kill_board.sh` | — | — | — |
| Перепрошить флеш MCU | `make flash` / SD-карта | — | **перепрошивка** | — |

**`FIRMWARE_RESTART` — это не «просто reset MCU».** Перезапускается и klippy:
он заново читает конфиги и пересоздаёт кинематику. MCU при этом сбрасывается
командой по serial (`restart_method: command` в `printer.cfg`), прошивка во флеше
**не перезаписывается**.

**Что теряется после ресета MCU:**

- `homed_axes` очищается → `G1` без `G28`/«Разрешить движение» отклоняется
  (`Must home axis first`);
- позиция обнуляется (MCU её не помнит);
- шаговики выключены (`hold=false` → джог заблокирован, пока не «Взять ток»);
- выходы приводов встают по конфигу: `z_en=0`, `conveyor_en=0`, ШИМ=0.

**Пульт возвращает это сам.** Кнопка «Перезапуск прошивки» после `ready`
отправляет `SET_KINEMATIC_POSITION` с прежней позицией и, если ток был подан,
`SET_STEPPER_ENABLE` для x/y/z — в логе видно
`Прошивка перезапущена, Klipper готов · движение разрешено, ток подан`.

**После `M112`** (аварийный стоп) порядок такой: «Перезапуск прошивки» → пульт
сам разрешит движение и подаст ток → можно работать. Перезапуск стека не нужен.

**Почему перезапуск стека не лечит «не хоумлено»:** он поднимает klippy заново,
но `homed_axes` всё равно пустой. Нужен `G28` или «Разрешить движение», а не
рестарт процесса.

## Типичные сценарии

**Холодный старт стенда**

```bash
./scripts/1_supervisor_start.sh
./scripts/2_pult_start.sh
./scripts/run.sh
```

**Правка `printer.cfg` / `endstops.cfg` / `actuators.cfg`**

Достаточно кнопки **«Перезапуск прошивки»** в пульте (`FIRMWARE_RESTART`):
klippy перечитает конфиги, MCU сбросится, Moonraker и пульт останутся живы.
Перезапуск стека для этого не нужен (он медленнее и рвёт оба сервиса).

**Правка `jog/app.py`**

```bash
./scripts/3_pult_stop.sh && ./scripts/2_pult_start.sh
# в пульте — кнопка «Перезапуск стека (3 + 2)»
```

**Правка только `jog/static/*`** (html/js/css)

Перезапуск не нужен — достаточно **Ctrl+Shift+R** в браузере.

**Всё зависло**

```bash
./scripts/5_board_status.sh
./scripts/4_kill_board.sh --dry-run
./scripts/4_kill_board.sh
```

## Замечания

- Запускать в обычном терминале: klippy и супервизору нужен `/dev/ttyACM*`
  (в песочнице агента `/dev` изолирован).
- Скрипты идемпотентны: повторный `start` при живом стеке ничего не ломает.
- После `4_kill_board.sh` порты свободны, `2_pult_start.sh` поднимется с нуля.
- `run/jog.pid` — пульт, `run/moonraker.pid` — Moonraker, `run/klippy.pid` — klippy.
