#!/usr/bin/env bash
# Briefly stop writers for a consistent JSON/SQLite/uploads snapshot.
set -euo pipefail
umask 077
APP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
exec 9>"$APP_DIR/backups/.backup.lock"
flock -n 9 || exit 0
archive="$APP_DIR/backups/workdesk_data_$(date -u +%Y%m%dT%H%M%SZ).tar.gz"
was_active=0
if systemctl is-active --quiet zywoo-workdesk; then
    was_active=1
    trap 'systemctl start zywoo-workdesk' EXIT
    systemctl stop zywoo-workdesk
fi
tar -czf "$archive.part" -C "$APP_DIR" data
mv "$archive.part" "$archive"
if [ "$was_active" = 1 ]; then
    systemctl start zywoo-workdesk
    trap - EXIT
fi
find "$APP_DIR/backups" -maxdepth 1 -type f -name 'workdesk_data_*.tar.gz' -mtime +14 -delete
echo "Backup created: $archive"
