# Скрипты стенда

Все скрипты лежат в `scripts/` и запускаются из корня проекта:

```bash
cd ~/projects/35_Dsh_Chipscale/food-transport-board
./scripts/2_pult_start.sh
```

Каждый скрипт сам определяет корень проекта (`ROOT=.../..`), так что запускать
можно и из другого каталога. Логи — в `logs/`, pid-файлы — в `run/`.

## Что где слушает

| Порт | Что |
|---|---|
| 8080 | HMI цикла (`app/`) |
| 8081 | пульт наладки (jog, FastAPI) |
| 7125 | Moonraker (HTTP/WS над klippy) |
| 8096 | супервизор (аренда serial) |
| — | klippy, UDS `/tmp/klippy_uds` |

## 0 / 1 — супервизор

```bash
./scripts/1_supervisor_start.sh      # 127.0.0.1:8096
./scripts/0_supervisor_stop.sh       # TERM → /api/shutdown → KILL
SUP_PORT=8097 ./scripts/1_supervisor_start.sh
```

Супервизор держит последовательный порт и выдаёт его арендатору. Останавливается
через HTTP (`/api/shutdown`), потому что процесс может жить в другом PID-namespace
и `kill` по pid его не видит.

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

## Типичные сценарии

**Холодный старт стенда**

```bash
./scripts/1_supervisor_start.sh
./scripts/2_pult_start.sh
./scripts/run.sh
```

**Правка `printer.cfg` / `endstops.cfg`**

```bash
./scripts/3_pult_stop.sh && ./scripts/2_pult_start.sh
# либо кнопка «Перезапуск прошивки» (быстрее, без перезапуска пульта)
```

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
