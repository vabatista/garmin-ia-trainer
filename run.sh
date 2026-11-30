#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
mkdir -p data

echo "Iniciando Garmin AI Running Coach em http://127.0.0.1:8000 ..."
exec uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
