# Установка пульта на Windows

Пульт наладки (вкладки «Пульт», «Конфиг», «Настройка», «Сценарий») можно
запускать **на Windows**, но только сам пульт: Klipper и Moonraker остаются на
Linux-стенде, где подключена плата. Windows-пульт общается с Moonraker по сети.

```
[Windows] пульт 8081  ──── HTTP ────►  [Linux-стенд] Moonraker 7125 ── klippy ── MCU
```

Что **не** работает на Windows (и не должно):

| Не работает | Почему |
|---|---|
| klippy (Klipper host) | нужен POSIX, прямой доступ к `/dev/serial/by-id/…` |
| Moonraker | рассчитан на Linux-хост, системные сервисы |
| «Перезапуск стека», «Перезапуск прошивки» | это shell-скрипты стенда; кнопка вернёт ошибку |
| Сборка прошивки MCU | `make`, toolchain — только на Linux |

Всё остальное (движение, приводы, датчики, сценарии, калибровка, лог) работает:
пульт просто отдаёт g-code через Moonraker.

---

## 1. Что нужно

| Требование | Детали |
|---|---|
| Windows 10/11 | x64 |
| Python | **3.10+**, рекомендуется **3.12** (есть готовые колёса для всех зависимостей) |
| Git | для `git clone`/`git pull` (можно и ZIP-архив) |
| Сеть | доступ к Linux-стенду по TCP 7125 (Moonraker) |
| Стенд | запущен: `./scripts/2_pult_start.sh` на Linux-машине |

Проверить Moonraker со стенда:

```bash
curl http://<ip-стенда>:7125/printer/info
```

`{"result": {"state": "ready", ...}}` — значит доступен.

Moonraker должен слушать **не только localhost**: в `config/moonraker.conf`
параметр `host: 0.0.0.0` (в репозитории уже так). Проверить на стенде:

```bash
ss -ltnp | grep 7125          # ждём 0.0.0.0:7125, а не 127.0.0.1:7125
sudo ufw allow 7125/tcp       # если включён файрвол
```

Если стоит `127.0.0.1:7125` — с другой машины пульт не подключится.

---

## 2. Установить Python

Вариант A (проще) — из Microsoft Store / python.org:

1. Скачать <https://www.python.org/downloads/windows/> → Python 3.12.x.
2. При установке **обязательно** отметить **«Add python.exe to PATH»**.
3. Проверить в новом окне PowerShell:

```powershell
py -3.12 --version
```

Вариант B — через `winget`:

```powershell
winget install Python.Python.3.12
```

---

## 3. Получить проект

```powershell
git clone https://github.com/bauman-robotics/food-transport-board.git
cd food-transport-board
```

Без git — скачать ZIP с GitHub, распаковать, зайти в папку проекта в PowerShell.

> В репозитории **нет** `klipper/`, `moonraker/`, `klipper-host/`,
> `moonraker-env/`, `.venv/` — на Windows они и не нужны, нужен только `.venv`.

---

## 4. Установка окружения

```powershell
.\scripts\setup_windows.cmd -Moon http://192.168.1.50:7125
```

`192.168.1.50` замени на адрес Linux-стенда.

Что делает скрипт:

1. ищет Python (`py -3.12` → `py -3.11` → `py -3.10` → `python`), проверяет ≥ 3.10;
2. создаёт `.venv\` (если папка осталась от другой машины — пересоздаёт);
3. ставит `requirements.txt` (FastAPI, uvicorn, pydantic, PyYAML, httpx, pyserial);
4. сохраняет адрес Moonraker в `.env.windows`;
5. проверяет, отвечает ли Moonraker, и что на месте `config\printer.cfg`.

Ожидаемый вывод:

```
=== 1. Python ===        ok  Python 3.12.7 (py -3.12)
=== 2. Окружение .venv ===  ok  .venv создан
                            ok  зависимости пульта установлены
=== 3. Адрес Moonraker ===  ok  сохранён http://192.168.1.50:7125 (в .env.windows)
=== 4. Проверка ===        ok  config\printer.cfg на месте
                            ok  Moonraker отвечает: ready
```

### Если PowerShell блокирует скрипты

`.cmd`-обёртка уже запускает PowerShell с `-ExecutionPolicy Bypass`, но если
хочется запускать `.ps1` напрямую:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\scripts\setup_windows.ps1 -Moon http://192.168.1.50:7125
```

---

## 5. Запуск пульта

```powershell
.\scripts\start_pult_windows.cmd
```

Скрипт читает адрес из `.env.windows`, проверяет `printer/info`, открывает
браузер и запускает uvicorn:

```
Moonraker: http://192.168.1.50:7125
  klipper: ready
Пульт: http://127.0.0.1:8081
```

Полезные ключи:

| Ключ | Что делает |
|---|---|
| `-Moon http://…:7125` | адрес Moonraker на этот запуск (переопределяет `.env.windows`) |
| `-Port 8082` | другой порт |
| `-Bind 0.0.0.0` | доступ к пульту с других машин (открыть порт в брандмауэре) |
| `-NoBrowser` | не открывать браузер |

Остановить — `Ctrl+C` в окне PowerShell.

---

## 6. Где задаётся адрес Moonraker

Порядок приоритета:

1. параметр `-Moon http://…:7125` в командной строке;
2. файл `.env.windows` в корне проекта (его пишет `setup_windows.cmd`):

```
JOG_MOON_URL=http://192.168.1.50:7125
```

3. переменная окружения `JOG_MOON_URL` (можно задать в PowerShell):

```powershell
$env:JOG_MOON_URL = "http://192.168.1.50:7125"
```

4. по умолчанию — `http://127.0.0.1:7125` (если стенд на этой же машине).

Постоянная переменная для пользователя:

```powershell
[Environment]::SetEnvironmentVariable("JOG_MOON_URL", "http://192.168.1.50:7125", "User")
```

---

## 7. Проверка, что всё связано

В браузере: <http://127.0.0.1:8081> — в шапке справа должно быть **«готов»**,
координаты X/Y — живые.

Через PowerShell:

```powershell
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8081/api/status
```

Ожидаемо: `state: ready`, `position` с числами, `endstops` с состояниями.
Если `state: error` и «Moonraker недоступен» — см. раздел 9.

---

## 8. Обновление и удаление

Обновить код:

```powershell
git pull
.\scripts\setup_windows.cmd          # доберёт новые зависимости
```

Пересоздать окружение с нуля:

```powershell
Remove-Item -Recurse -Force .venv
.\scripts\setup_windows.cmd -Moon http://192.168.1.50:7125
```

Полностью удалить с машины — удалить папку проекта (`.venv` и `.env.windows`
внутри неё; в системе ничего не регистрируется).

---

## 9. Частые проблемы

| Симптом | Причина и решение |
|---|---|
| `ОШИБКА: нужен Python 3.10+` | Python не в PATH или версия старая. Переустановить с галочкой «Add python.exe to PATH», проверить `py -3.12 --version` |
| `cannot be loaded because running scripts is disabled` | Запускать `.cmd`-обёртку или `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` |
| `ОШИБКА: нет .venv` при старте | Сначала `setup_windows.cmd` |
| `не удалось поставить requirements.txt` | Нет интернета/proxy; `.venv` битый — удалить папку и повторить. Для старых Python может понадобиться 3.12 вместо 3.13+ |
| В шапке «нет ответа Moonraker» | Неверный адрес, стенд не запущен, порт 7125 закрыт брандмауэром Linux-машины (`sudo ufw allow 7125/tcp`), проверь `curl http://<ip>:7125/printer/info` с Windows: `Invoke-WebRequest http://<ip>:7125/printer/info` |
| Кнопка «Перезапуск стека» → ошибка | Так и должно быть на Windows: стек перезапускается на Linux-машине скриптом `3_pult_stop.sh` + `2_pult_start.sh` |
| Правки в «Конфиге»/«Настройке» не влияют на стенд | Пульт пишет в **локальную** копию проекта. Файл нужно перенести на стенд (git или копирование), затем «Перезапуск прошивки» на стенде |
| Порт 8081 занят | `start_pult_windows.cmd -Port 8082` |
| Координаты «замирают» | Пульт пингует Moonraker ~1 раз в секунду; при сетевых задержках (>200 мс) обновление медленнее — это нормально |
| Кириллица в консоли кракозябрами | В PowerShell: `chcp 65001` (на работу пульта не влияет) |

---

## 10. Ограничения Windows-варианта

- **Один пульт.** Можно открыть Windows-пульт и держать одновременно
  Linux-пульт — но две копии с опросом нагружают Moonraker (задержка g-code
  растёт до ~1 с, движение идёт рывками). Оставь один.
- **Конфиги и сценарии — локальные файлы.** `config/printer.cfg`,
  `config/endstops.yaml`, `config/actuators.yaml`, `config/jog.yaml`,
  `config/scenarios/*.yaml` на Windows — своя копия. Чтобы изменения попали на
  стенд: `git commit` + `git pull` на стенде, либо скопировать файл вручную,
  затем «Перезапуск прошивки» на стенде (для `config/*`).
- **Проверка платы** (`/dev/serial/by-id/…`) на Windows недоступна — статус
  берётся из Moonraker.
- **Сборка/заливка прошивки** — только на Linux-машине.

---

## 11. Альтернатива: WSL2

Если нужен Linux-инструментарий (git, скрипты, сборка прошивки) без второй
машины, можно поставить WSL2 (`wsl --install Ubuntu`). Но:

- плата через USB в WSL2 пробрасывается через `usbipd-win` — нестабильно;
- проще держать Klipper на отдельной Linux-машине (Raspberry Pi / мини-ПК),
  а на Windows запускать только пульт, как описано выше.

---

## Краткая шпаргалка

```powershell
# один раз
git clone https://github.com/bauman-robotics/food-transport-board.git
cd food-transport-board
.\scripts\setup_windows.cmd -Moon http://192.168.1.50:7125

# каждый раз
.\scripts\start_pult_windows.cmd
```
