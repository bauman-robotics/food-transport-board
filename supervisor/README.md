# Супервизор порта (35_Dsh_Chipscale)

> **Роль в этом проекте.** Стек Klipper (klippy → Moonraker → пульт) **не
> использует супервизор**: последовательный порт платы открывает сам klippy.
> Пока стек запущен, `POST /api/uart/lease` вернёт 409 — порт занят.
> Супервизор нужен, когда klippy остановлен, для ручного доступа к UART
> (отладка, чужая прошивка, снятие логов). Скрипты `0_/1_` его не смешивают с
> пультом, а `4_kill_board.sh` его не трогает.


Локальный HTTP-сервис на `127.0.0.1:8096`. Он делает за агента то, что агенту
в песочнице недоступно: открывает последовательный порт (Marlin на MKS
Monster8 через `/dev/ttyACM0`, переходники `/dev/ttyUSB*`) и отдаёт его по HTTP.

Зачем отдельный сервис, а не прямой доступ: у агента `/dev` изолирован, а у
супервизора — нет. (В этом проекте так же поступает klippy — ему `/dev` виден,
поэтому в обычной работе супервизор простаивает.) Плюс одна точка сериализации: кто-то один держит порт, и
никто второй не читает тот же поток (иначе ответы рвутся — это мы уже ловили
на старом супервизоре с «висящим» tap'ом).

## Запуск

```bash
cd 35_Dsh_Chipscale
./scripts/1_supervisor_start.sh          # http://127.0.0.1:8096
SUP_PORT=8097 ./scripts/1_supervisor_start.sh
./scripts/0_supervisor_stop.sh
```

Запускать **в обычном терминале**: в песочнице агента `/dev/ttyACM*` не видно,
и стартовый отчёт честно скажет «UART: нет». Скрипт сам берёт `.venv/bin/python`
(там есть pyserial), иначе системный `python3`.

Скрипты:
- `scripts/1_supervisor_start.sh` — pidfile `supervisor/run/supervisor.pid`, лог
  `supervisor/logs/supervisor.log`, отчёт: порты, признак MARLIN, Moonraker, HMI;
- `scripts/0_supervisor_stop.sh` — TERM → `/api/shutdown` → KILL, как в соседнем проекте.

## Модель доступа: аренда (lease)

1. `POST /api/uart/lease {port, baud?, ttl?, force?}` — открывает порт одним
   `Serial`-объектом, запускает читатель, возвращает `lease` и текущее смещение.
   Если порт уже занят — `409` с держателем; `force: true` забирает.
2. `POST /api/uart/write {lease, text|hex}` — запись.
3. `POST /api/uart/pull {lease, from?}` — всё, что пришло с `from` (без `from` —
   с курсора прошлого чтения; курсор сдвигается). Смещения абсолютные, байты
   не теряются.
4. `POST /api/uart/release {lease}` — закрыть порт.
5. Аренда истекает сама: `ttl` (по умолчанию 300 с) обновляется при каждом запросе;
   просроченные и «умершие» аренды снимает фоновый репер раз в секунду.

Открытие порта дёргает DTR, и плата может перезагрузиться — после аренды
подождите 2–3 с (в ответе есть `hint`). Заодно супервизор отправляет
прогревочный `\n`: первый пакет после открытия CDC иногда теряется
(наблюдали на этой плате), и без прогрева первая команда приходит обрезанной.

## API

| Метод | Путь | Тело | Что делает |
|---|---|---|---|
| GET | `/` | — | список маршрутов |
| GET | `/api/ping` | — | `{ok, pid, version, uptime_s}` |
| GET | `/api/status` | — | pid, порты, аренды, Moonraker, HMI, журнал |
| GET | `/api/ports` | — | `/dev/ttyACM*`, `/dev/ttyUSB*` + `by-id` + занятость |
| POST | `/api/uart/lease` | `{port,baud,ttl,force}` | аренда порта |
| POST | `/api/uart/release` | `{lease}` | освободить |
| POST | `/api/uart/write` | `{lease,text\|hex}` | записать байты |
| POST | `/api/uart/pull` | `{lease,from?}` | забрать новые байты |
| POST | `/api/uart/command` | `{lease,cmd,wait_s?}` | записать `cmd\n` и дождаться `ok` |
| POST | `/api/uart/capture` | `{port\|lease,sec}` | снимок за интервал |
| POST | `/api/uart/reset` | `{port?}` | аварийно снять аренды |
| GET | `/api/log` | `?tail=N` | хвост `audit.log` |
| POST | `/api/shutdown` | — | остановить сервис |

Адрес/тело — JSON; ответ тоже JSON, ошибки `{ok:false, detail}` с HTTP-кодом.

## Пример: M115 у Marlin

```bash
S=http://127.0.0.1:8096

# 1) аренда (плата может перезагрузиться, подождать 2–3 с)
LEASE=$(curl -s -X POST $S/api/uart/lease -H 'Content-Type: application/json' \
        -d '{"port":"/dev/ttyACM0","baud":115200}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["lease"])')

# 2) команда с ожиданием ответа
curl -s -X POST $S/api/uart/command -H 'Content-Type: application/json' \
     -d "{\"lease\":\"$LEASE\",\"cmd\":\"M115\",\"wait_s\":2}"

# 3) если нужен поток — pull с курсором
curl -s -X POST $S/api/uart/pull -H 'Content-Type: application/json' \
     -d "{\"lease\":\"$LEASE\"}"

# 4) освободить
curl -s -X POST $S/api/uart/release -H 'Content-Type: application/json' \
     -d "{\"lease\":\"$LEASE\"}"
```

Быстрый снимок без аренды (если порт свободен):

```bash
curl -s -X POST $S/api/uart/capture -H 'Content-Type: application/json' \
     -d '{"port":"/dev/ttyACM0","sec":3}'
```

## Важно перед первым запуском

В соседнем проекте (`31_Dsh_ili9341_stm32f411`) на 8095 всё ещё крутится его
супервизор, и у него остался старый читатель `/dev/ttyACM0` на 512000. Пока он
жив, два читателя будут делить поток и ответы снова начнут рваться. Перед
работой с нашей платой остановите старый супервизор:

```bash
cd ../31_Dsh_ili9341_stm32f411 && ./0_supervisor_stop.sh
```

## Тесты

`tests/test_supervisor.py` поднимает сервис на случайном порту, подменяет
`pyserial.Serial` фейком и проверяет аренду, запись/чтение, конфликт, `force`,
истечение TTL, `command`, `capture`, `reset`. Для валидного пути используется
pty (`/dev/pts/N`), реальный порт не нужен.

```bash
.venv/bin/python -m pytest -q tests/test_supervisor.py
```

## Безопасность

Сервис слушает только loopback, без аутентификации (как и соседний). Не
выставляйте его наружу: аренда — это не авторизация, а просто сериализация
доступа. CORS разрешён для удобства отладки из браузера.
