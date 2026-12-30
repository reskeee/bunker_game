#!/usr/bin/env bash
# Запуск сервера «Бункер 3.0» с доступом из локальной сети.
set -euo pipefail
cd "$(dirname "$0")"

PORT="${BUNKER_PORT:-8000}"
if [ -z "${PYTHON_BIN:-}" ]; then
  if command -v python3.12 >/dev/null 2>&1; then PYTHON_BIN="python3.12"; else PYTHON_BIN="python3"; fi
fi

# Если окружение неполное или перенесено с другого пути — пересоздаём его.
if [ -d ".venv" ] && ! .venv/bin/python -c "import fastapi, uvicorn, websockets" >/dev/null 2>&1; then
  echo "Виртуальное окружение .venv неполное — пересоздаю..."
  rm -rf .venv
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "Создаю виртуальное окружение .venv..."
  "$PYTHON_BIN" -m venv .venv
  .venv/bin/python -m pip install --upgrade pip >/dev/null
  .venv/bin/python -m pip install -r requirements.txt
fi

exec .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
