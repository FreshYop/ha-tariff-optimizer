#!/usr/bin/env sh
set -eu

export PORT="${PORT:-8099}"
export DATA_DIR="${DATA_DIR:-/data}"
mkdir -p "${DATA_DIR}"

echo "[tariff-optimizer] Starting server on port ${PORT}..."
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT}" --proxy-headers --forwarded-allow-ips="*"
