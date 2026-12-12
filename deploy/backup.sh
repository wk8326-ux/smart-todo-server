#!/usr/bin/env bash
# Zero-downtime online backup for JSON, uploads, and SQLite WAL databases.
set -euo pipefail
umask 077
APP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
exec 9>"$APP_DIR/backups/.backup.lock"
flock -n 9 || exit 0
"$APP_DIR/.venv/bin/python" "$APP_DIR/server/store/hot_backup.py" \
    --data-dir "$APP_DIR/data" \
    --backups-dir "$APP_DIR/backups" \
    --keep-days 14
