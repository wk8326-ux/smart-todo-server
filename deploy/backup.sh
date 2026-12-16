#!/usr/bin/env bash
# Zero-downtime online backup for JSON, uploads, and SQLite WAL databases,
# with optional off-site sync via rsync or rclone.
set -euo pipefail
umask 077
APP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
[ -f /etc/default/zywoo-workdesk-backup ] && source /etc/default/zywoo-workdesk-backup

mkdir -p "$APP_DIR/backups"
exec 9>"$APP_DIR/backups/.backup.lock"
flock -n 9 || exit 0

"$APP_DIR/.venv/bin/python" "$APP_DIR/server/store/hot_backup.py" \
    --data-dir "$APP_DIR/data" \
    --backups-dir "$APP_DIR/backups" \
    --keep-days "${WORKDESK_BACKUP_KEEP_DAYS:-14}"

# Optional off-site replication (configure in /etc/default/zywoo-workdesk-backup):
#   WORKDESK_BACKUP_RSYNC_TARGET="user@remote-host:/opt/zywoo-backups/"
#   WORKDESK_BACKUP_RCLONE_REMOTE="r2:zywoo-backups"
if [ -n "${WORKDESK_BACKUP_RSYNC_TARGET:-}" ] && command -v rsync >/dev/null 2>&1; then
    rsync -az --timeout=60 "$APP_DIR/backups/"*.tar.gz "$WORKDESK_BACKUP_RSYNC_TARGET"
fi
if [ -n "${WORKDESK_BACKUP_RCLONE_REMOTE:-}" ] && command -v rclone >/dev/null 2>&1; then
    rclone copy "$APP_DIR/backups" "$WORKDESK_BACKUP_RCLONE_REMOTE" --include "*.tar.gz" --max-age 2d
fi
