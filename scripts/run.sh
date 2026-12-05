#!/usr/bin/env bash
# Запуск пульта: ./scripts/run.sh [--speed 3] [--backend hardware]
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -d .venv ]; then
  echo "Создаю venv и ставлю зависимости…"
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
fi

exec .venv/bin/python -m app "$@"
