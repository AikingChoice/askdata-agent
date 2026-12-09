#!/bin/sh
set -eu

DB_PATH="${ASK_DATA_DB:-/app/data/askdata.db}"
mkdir -p "$(dirname "$DB_PATH")" "${BACKUP_DIR:-/app/data/backups}"

if [ ! -s "$DB_PATH" ]; then
  echo "[entrypoint] 未检测到数据库，初始化演示数据：$DB_PATH"
  python scripts/load_db.py --fresh
fi

exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips="*"
