# AGENTS.md — входная точка для агента

Проект: **food-transport-board** (стенд «конвейер + вилка»), Klipper на MKS Monster8.
Всё дальше — по ссылкам, здесь только «что читать и чего не делать».

## Что читать первым

| Документ | Зачем |
|---|---|
| [docs/HANDOVER.md](docs/HANDOVER.md) | **главная памятка**: где что лежит, как запускать, грабли, открытые вопросы |
| [supervisor/README.md](supervisor/README.md) | супервизор порта (8096): аренда serial, API. В стеке Klipper **не участвует** — порт держит klippy, при живом стеке `lease` вернёт 409 |
| [README.md](README.md) | обзор проекта, структура, быстрый старт |
| [docs/State.md](docs/State.md) | актуальное железо: пины, лимиты, что проверено |
| [docs/Changelog.md](docs/Changelog.md) | что и зачем менялось |
| [scripts/README.md](scripts/README.md) | скрипты и памятка «какой перезапуск выбрать» |
| [docs/Список_компонентов/README.md](docs/Список_компонентов/README.md) | спецификация стенда; [Vref_A4988.md](docs/Список_компонентов/02_Stepper_Drivers/Vref_A4988.md) — таблица токов |
| [docs/Kicad/REVIEW.md](docs/Kicad/REVIEW.md) | ревью схемы переходной платы |

## Минимум, чтобы не сломать

- **Из песочницы агента не видно `/dev`** → klippy не поднять. Запуск стека: просьба
  к человеку или `POST /api/restart_stack` (если пульт уже жив).
- Правки `jog/app.py` → «Перезапуск стека (3 + 2)»; правки `config/*` →
  «Перезапуск прошивки»; правки `jog/static/*` → Ctrl+Shift+R.
- Коммиты: короткие русские сообщения с префиксом (`Пульт:`, `Конфиг:`, `docs:`,
  `git:`), тело — «зачем». Агент коммитит и пушит сам.
- Push: `GIT_SSH_COMMAND="ssh -F /dev/null -o StrictHostKeyChecking=accept-new" git push origin main`
  (в системе битые права на `/etc/ssh/ssh_config.d/...`).
- Не коммитить: `.venv/`, `klipper/`, `moonraker*`, `logs/`, `run/`,
  `docs/screenshots/`, бэкапы KiCad (`.lck`, `.prl`, `*-backups/`) — см. `.gitignore`.

## Где что менять

| Задача | Файлы |
|---|---|
| пульт: логика и API | `jog/app.py` |
| пульт: UI | `jog/static/{index.html,app.js,style.css}` |
| Klipper: пины осей, концевиков | `config/printer.cfg`, `config/endstops.yaml` (генерирует `endstops.cfg`) |
| драйверы приводов (BTS7960/VNH3ASP30), скорости | `config/actuators.yaml` → `actuators.cfg` |
| HMI цикла (8080) | `app/` — отдельная подсистема, без задачи не трогать |
