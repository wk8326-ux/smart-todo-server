#!/usr/bin/env bash
# Safe one-click restore for zywoo-workdesk data backups.
# Usage: sudo bash deploy/restore.sh /opt/zywoo-workdesk-server/backups/<archive>.tar.gz
set -euo pipefail
umask 077

if [ $# -lt 1 ] || [ ! -f "$1" ]; then
    echo "Usage: sudo bash deploy/restore.sh <backup-archive.tar.gz>" >&2
    exit 1
fi

ARCHIVE="$(realpath "$1")"
APP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="$APP_DIR/data"
STAGE_DIR="$(mktemp -d "$APP_DIR/tmp/restore.XXXXXX")"
trap 'rm -rf "$STAGE_DIR"' EXIT

echo "[1/5] Extracting archive to staging directory..."
tar -xzf "$ARCHIVE" -C "$STAGE_DIR"
if [ -d "$STAGE_DIR/data" ]; then
    SRC_DATA="$STAGE_DIR/data"
else
    SRC_DATA="$STAGE_DIR"
fi

echo "[2/5] Running SQLite integrity_check on extracted databases..."
"$APP_DIR/.venv/bin/python" - "$SRC_DATA" << 'PY'
import sqlite3, sys
from pathlib import Path
root = Path(sys.argv[1])
dbs = list(root.rglob("*.db"))
for db in dbs:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    res = conn.execute("PRAGMA integrity_check;").fetchone()
    conn.close()
    if not res or res[0] != "ok":
        raise SystemExit(f"Integrity check failed for {db}: {res}")
print(f"Verified {len(dbs)} SQLite database(s): OK")
PY

echo "[3/5] Stopping service and taking pre-restore safety snapshot..."
systemctl stop zywoo-workdesk || true
TS="$(date +%Y%m%d_%H%M%S)"
if [ -d "$DATA_DIR" ]; then
    tar -czf "$APP_DIR/backups/pre_restore_${TS}.tar.gz" -C "$APP_DIR" data
    mv "$DATA_DIR" "${DATA_DIR}.old.${TS}"
fi

echo "[4/5] Promoting restored data and fixing permissions..."
mv "$SRC_DATA" "$DATA_DIR"
chown -R workdesk:workdesk "$DATA_DIR"
chmod -R u=rwX,g=rX,o= "$DATA_DIR"

echo "[5/5] Restarting zywoo-workdesk and verifying /healthz..."
systemctl start zywoo-workdesk
ok=0
for i in $(seq 1 20); do
    if curl -fsS http://127.0.0.1:8765/healthz >/dev/null 2>&1; then
        ok=1
        break
    fi
    sleep 1
done
test "$ok" -eq 1
echo "RESTORE_OK (previous data preserved at ${DATA_DIR}.old.${TS})"
