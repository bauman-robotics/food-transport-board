# Food Transport Board — конвейер + вилка-манипулятор

Стенд «конвейер → вилка → стол»: лента с DC-линейным приводом подачи, 4 коробки
(усечённые пирамиды 120×120×120 мм, 200–300 г), шаговые оси X/Y (Klipper, MKS Monster8),
вилка с клиновым захватом. Два интерфейса на FastAPI: **HMI** цикла (Human-Machine
Interface, человеко-машинный интерфейс; 8080) и пульт наладки (8081).

![Пульт наладки](docs/pult.png)

![HMI цикла](docs/hmi.png)

## Структура

```
app/            HMI (человеко-машинный интерфейс) цикла: стейт-машина, параметры, двойник (8080)
jog/            пульт наладки Klipper (FastAPI, 8081)
supervisor/     аренда последовательного порта (8096)
config/         printer.cfg, endstops.yaml, jog.yaml, moonraker.conf
scripts/        0…5 + run.sh
klipper/        клон Klipper v0.14.0 и собранная прошивка
firmware/       .bin прошивки и SD-образы для отката
docs/           документация: компоненты, таблицы драйверов, скриншоты
tests/          pytest
```

## Документация

| Документ | Что внутри |
|---|---|
| [docs/Список_компонентов/README.md](docs/Список_компонентов/README.md) | спецификация стенда: платы, драйверы, концевики, приводы |
| [Vref_A4988.md](docs/Список_компонентов/02_Stepper_Drivers/Vref_A4988.md) | таблица Vref → ток для A4988/HR4988 (R100), что выставлено по осям |
| [notes_A4988.md](docs/Список_компонентов/02_Stepper_Drivers/notes_A4988.md) | распиновка модуля A4988, микрошаг, наблюдения |
| [docs/Kicad/REVIEW.md](docs/Kicad/REVIEW.md) | ревью схемы переходной платы: находки и что проверить |
| [docs/AGENTS.md](docs/AGENTS.md) | памятка агенту: где что лежит, как запускать, грабли, открытые вопросы |
| [docs/ТЗ.md](docs/ТЗ.md) | **исходная задача**: механизм, датчики, что снимать и куда ставить |
| [docs/ЦИКЛ.md](docs/ЦИКЛ.md) | **основной цикл**: шаги, датчики, проверки, параметры, ошибки |
| [docs/State.md](docs/State.md) | актуальное состояние стенда: пины, лимиты, что проверено |
| [docs/Changelog.md](docs/Changelog.md) | журнал доработок |
| [docs/USB_serial.md](docs/USB_serial.md) | плата не открывается (`Errno 5`): диагностика и скрипты 7/8/9 |
| [scripts/README.md](scripts/README.md) | скрипты и памятка по перезапускам |
| [supervisor/README.md](supervisor/README.md) | супервизор порта (8096): аренда serial, API, тесты |

## Быстрый старт

```bash
./scripts/6_setup_env.sh           # клоны Klipper/Moonraker + три venv (нужно один раз)

./scripts/1_supervisor_start.sh    # 8096, если нужен serial
./scripts/2_pult_start.sh          # klippy → Moonraker → пульт (8081)
.venv/bin/python -m app --speed 3  # HMI цикла (8080), можно отдельно
```

**Перенос на другую машину:** `klipper/`, `moonraker/`, `klipper-host/`,
`moonraker-env/`, `.venv/` в git не хранятся — после `git clone` запусти
`./scripts/6_setup_env.sh`, он всё поставит (нужен `python3` и `python3.12-venv`).

Пульт: <http://127.0.0.1:8081> · HMI: <http://127.0.0.1:8080> · Moonraker: <http://127.0.0.1:7125>

## Пульт на Windows (только пульт, без Klipper)

Klipper и Moonraker работают **только на Linux-стенде** (там плата). На Windows
можно поднять **только пульт наладки** — он подключается к Moonraker по сети.
Подробная инструкция: **[docs/Установка_Windows.md](docs/Установка_Windows.md)**.

```powershell
.\scripts\setup_windows.cmd -Moon http://192.168.1.50:7125   # один раз: venv + зависимости
.\scripts\start_pult_windows.cmd                             # пульт на 8081
```

- адрес Moonraker берётся из `.env.windows` (его пишет `setup_windows.cmd`);
- доступ с других машин: `start_pult_windows.cmd -Bind 0.0.0.0`;
- для правок `config/*.yaml` Windows-пульт пишет в **локальную** копию проекта —
  изменения на стенд нужно переносить отдельно (git или копирование файла);
- «Перезапуск стека» на Windows недоступен (это shell-скрипты стенда) — кнопка
  вернёт понятную ошибку;
- адрес Moonraker также можно задать переменной `JOG_MOON_URL`.

### Скрипты для Windows

| Файл | Что делает |
|---|---|
| `scripts/setup_windows.ps1` / `.cmd` | проверяет Python 3.10+, создаёт `.venv`, ставит `requirements.txt`, сохраняет адрес Moonraker |
| `scripts/start_pult_windows.ps1` / `.cmd` | запускает пульт (uvicorn) на нужном порту/адресе |

## Скрипты

| Скрипт | Что делает |
|---|---|
| `scripts/0_supervisor_stop.sh` | остановить супервизор |
| `scripts/1_supervisor_start.sh` | запустить супервизор (8096) |
| `scripts/6_setup_env.sh` | подготовить машину: клоны Klipper/Moonraker + `klipper-host`, `moonraker-env`, `.venv` |
| `scripts/2_pult_start.sh` | klippy + Moonraker + пульт; ждёт `Configured MCU` |
| `scripts/3_pult_stop.sh` | остановить пульт/Moonraker/klippy по pid-файлам |
| `scripts/4_kill_board.sh` | жёстко убить процессы платы (супервизор не трогает) |
| `scripts/5_board_status.sh` | процессы, здоровье, MCU, состояние Klipper |
| `scripts/run.sh` | HMI цикла (по умолчанию sim) |

## Стек Klipper: klippy и Moonraker

Пульт не общается с платой напрямую — он ходит в Moonraker, а тот в klippy:

```
пульт (8081)  ──HTTP──▶  Moonraker (7125)  ──UDS /tmp/klippy_uds──▶  klippy  ──USB──▶  MCU (Monster8)
```

**klippy** — хостовый демон Klipper (`klipper/klippy/klippy.py`). Читает
`config/printer.cfg`, исполняет G-code, считает кинематику/шаги и держит связь с
MCU по USB (плата ищется по by-id, не по `ttyACM0`, чтобы переезд USB-порта не
ломал соединение). Наружу отдаёт статус через Unix-сокет `/tmp/klippy_uds`, пишет
`logs/klippy.log`. `G28`, `G1`, `M18`, `QUERY_ENDSTOPS`, `SET_STEPPER_ENABLE` —
всё это исполняет он.

**Moonraker** — HTTP/WebSocket-обёртка над этим сокетом: `config/moonraker.conf`,
слушает `127.0.0.1:7125`, данные — в `moonraker-data/`, лог — `logs/moonraker.out`.
Пульт использует его эндпоинты:

| эндпоинт | зачем |
|---|---|
| `GET /printer/info` | состояние klippy (`ready`/`shutdown`/`error`) |
| `GET /printer/objects/query` | позиция, `homed_axes`, `stepper_enable`, `live_velocity`, `configfile.settings` |
| `POST /printer/gcode/script` | отправить G-code (`G1`, `G28`, `M18`, `SET_STEPPER_ENABLE`) |
| `GET /server/gcode_store` | последние ответы, включая `QUERY_ENDSTOPS` |
| `GET /server/files` | файлы/логи (диагностика) |

Скрипт `scripts/2_pult_start.sh` поднимает цепочку **klippy → Moonraker → пульт**,
складывает PID в `run/` и ждёт `Configured MCU`. `scripts/3_pult_stop.sh` гасит по
PID, `scripts/4_kill_board.sh` — жёстко (включая хвосты от прежнего пути и
процессы, держащие порты 7125/8081/8080).

Что важно помнить:

- **«Перезапуск прошивки»** в пульте — это `FIRMWARE_RESTART`: перезапуск klippy
  (перечитывает `printer.cfg`, `endstops.cfg`, `actuators.cfg`) + **ресет MCU**
  командой по serial (`restart_method: command`). Прошивка во флеше не
  перезаписывается, Moonraker и пульт продолжают работать. После ресета теряются
  `homed_axes`, позиция и включённые шаговики — пульт восстанавливает их сам
  (`SET_KINEMATIC_POSITION` + `SET_STEPPER_ENABLE`).

  | Действие | klippy (host) | MCU | Конфиг |
  |---|---|---|---|
  | `RESTART` (G-code) | перезапуск | не трогается | перечитывается |
  | `FIRMWARE_RESTART` | перезапуск | **ресет** | перечитывается |
  | «Перезапуск стека» (3+2) | klippy + Moonraker + пульт | ресет при старте | перечитывается |
  | прошивка (`make flash`) | — | **перепрошивка флеша** | — |
- **«Перезапуск стека»** — полный рестарт klippy + Moonraker + пульта (нужен после
  правок `jog/app.py` или если klippy завис).
- **«Стоп (M112)»** — аварийный shutdown klippy; после него обязателен
  `FIRMWARE_RESTART`.
- `Lost communication with MCU` — klippy потерял USB; лечится `FIRMWARE_RESTART`
  или перезапуском стека, плата подключена по by-id.
- Супервизор (8096) — отдельный сервис аренды serial; klippy его не использует и
  скрипты пульта его не трогают.

## HMI цикла (8080)

**HMI** — Human-Machine Interface, «человеко-машинный интерфейс»: панель,
через которую оператор запускает цикл, видит состояние стенда и правит параметры.
Здесь это веб-приложение `app/` на FastAPI (порт 8080) с цифровым двойником.

Ожидание коробки → подход → ввод вилки → подъём/захват → перенос → опускание →
освобождение → возврат; пауза, останов, E-STOP. Подробная спецификация шагов,
проверок по датчикам и параметров — в [docs/ЦИКЛ.md](docs/ЦИКЛ.md). Параметры (геометрия, точки,
скорости, тайминги, лимиты) хранятся в YAML, проверяются pydantic, считается окно
захвата. Цифровой двойник моделирует ленту/клин/зависание/выкладку; «Рестарт стенда»
возвращает 4 коробки. API — `/api/state`, `/api/params`, `/api/cycle/*`, `/api/jog`,
`/api/move`, `/api/belt`, `/api/actuator`, `/api/sim`, WebSocket `/ws`.

## Пульт наладки (8081)

Четыре вкладки: **Пульт**, **Конфиг**, **Настройка**, **Сценарий**.

- X и Y крупно, рядом — текущие софт-лимиты (`position_min…position_max`);
- шаг 1/5/10/50 мм, перемещение **X −N / X +N / Y −N / Y +N**;
- «Произвольно»: поля X и Y, кнопки «Переместить X», «Переместить Y» и «Переместить XY»
  (одновременный `G1 X… Y…`, диагональ);
- **«Домой X»**, **«Домой Y»**, **«Домой XY»** — реальные `G28 X`, `G28 Y`, `G28 X Y`;
- **скорости по X и по Y отдельно** (слайдеры, дефолты в `config/jog.yaml`);
- «Разрешить движение по X,Y» — `SET_KINEMATIC_POSITION` в середину хода
  (зелёная, когда движение разрешено);
- удержание: `SET_STEPPER_ENABLE` / `M18`;
- «Перезапуск прошивки» (`FIRMWARE_RESTART`), «Перезапуск стека» (`3_pult_stop` + `2_pult_start`), «Стоп (M112)».

- приводы: **конвейер** и **захват** — Вперёд/Назад/Стоп, EN, «До датчика вперёд»
  (стоп по своему датчику, после освобождения — ехать или ждать, настраивается),
  лог с копированием.

**Конфиг** — полярность концевиков (высокий / низкий / низкий+pull-up) и X max / Y max:
сохранение в `config/endstops.yaml`, применение в `config/endstops.cfg` и `config/printer.cfg`
(старые файлы — `.bak`), выбор драйвера приводов и поведение «после датчика».

**Настройка** — чтение концевиков, поиск X+, значения по умолчанию для X/Y
(позиция и скорость, `config/jog.yaml`), скорости приводов (%), сценарий по
умолчанию, **пересчёт единиц X/Y** (`rotation_distance` по «задано / измерено»).

**Сценарий** — нумерованный список шагов цикла: домой, скорости, движение по
X/Y/XY, флаги датчиков, приводы, «Ждать датчик», пауза, цикл, NOP, «Завершить
сценарий», произвольный G-code. Комментарии к шагам, вставка «+» и перенос «↑»,
копирование шага, библиотека `config/scenarios/` (10 слотов + копии файлов),
«Пуск/Стоп», лог выполнения с номерами шагов. Рабочий сценарий —
`config/scenarios/scenario_4.yaml` («Демо: полный цикл», 39 шагов).

### API пульта

```
GET  /api/status            состояние, позиция, homed, концевики, лимиты
GET  /api/endstops          снимок концевиков (QUERY_ENDSTOPS + X+)
POST /api/jog               {axis, distance, speed} — относительное перемещение
POST /api/move_xy           {dx, dy, speed} — одновременное X/Y
POST /api/home              {axis: "x"|"y"|"z"|"xy"} — G28
POST /api/hold              {enabled} — SET_STEPPER_ENABLE / M18
POST /api/enable            фиктивное разрешение движения
POST /api/restart           FIRMWARE_RESTART
POST /api/restart_stack     3_pult_stop.sh + 2_pult_start.sh
POST /api/stop              M112
GET/PUT /api/config         YAML полярности/лимитов
POST /api/config/apply      пересборка endstops.cfg и printer.cfg
GET/PUT /api/jog/settings   значения по умолчанию X/Y (config/jog.yaml)
GET  /api/calibration       текущие rotation_distance осей
POST /api/calibration/preview|apply  пересчёт единиц X/Y
GET/PUT /api/scenario       сценарий: шаги, библиотека, лог
POST /api/scenario/load|save_as|run|stop|settings  слоты и запуск
POST /api/find_xplus        поиск X+ шагами по 2 мм
```

## Железо и конфиги

- плата **MKS Monster8** (STM32F407), прошивка **Klipper v0.14.0** из исходников;
- A4988/HR4988, 1/16, Vref 0.5 В (≈0.63 А, R100);
- концевики: X− (PA14), X+ (PA13, `[gcode_button]`), Y− (PA15), Z+ (PB12);
- X — 0…68 мм, Y — 0…19 мм (софт-лимиты в `printer.cfg`).

`config/printer.cfg` — MCU по by-id, stepper_x/y/z, дисплей MKS Mini12864 V3, `[force_move]`,
`[include endstops.cfg]`. `config/endstops.yaml` — источник истины по полярности и лимитам.
`config/jog.yaml` — значения «Произвольно». `config/moonraker.conf` — Moonraker
(127.0.0.1:7125, UDS `/tmp/klippy_uds`).

## Тесты

```bash
.venv/bin/python -m pytest -q
```

## Заметки

- X−, Y−, Z+ — `endstop_pin` осей; X+ — `[gcode_button]`, состояние читается через
  переменную макроса `x_plus.state` (0/1), в интерфейсе — «сработал / не сработал»;
- активный высокий: замыкание на + (4 В) → пин без `^`/`!`; активный низкий → `!` или `^!`;
- после смены `printer.cfg` нужен «Перезапуск прошивки», после изменений `app.py` — «Перезапуск стека»;
- супервизор (8096) не трогается скриптами пульта — только своими `0_/1_`;
- скриншоты лежат в `docs/screenshots/`, в корне их не держим;
- веб-пульты без авторизации — слушать на `127.0.0.1` или доверенной сети.
