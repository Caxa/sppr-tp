#!/usr/bin/env bash
# ./scripts/run_docker.sh [порт]
set -euo pipefail

cd "$(dirname "$0")/.."

PORT="${1:-8002}"
mkdir -p data

if docker compose version >/dev/null 2>&1; then
    echo "Собираю и запускаю (порт ${PORT})..."
    PORT="${PORT}" docker compose up --build -d
    echo "Готово: http://localhost:${PORT}"
else
    docker build -t tp_priority:latest .
    docker rm -f tp_priority >/dev/null 2>&1 || true
    docker run -d --name tp_priority -p "${PORT}:8000" \
        -v "$(pwd)/data:/app/data" --restart unless-stopped tp_priority:latest
    echo "Готово: http://localhost:${PORT}"
fi
