#!/usr/bin/env bash
set -euo pipefail
umask 027
APP=/opt/zywoo-workdesk-server
RELEASE="$APP/tmp/cloud-release"
PACKAGE="$APP/tmp/workdesk-cloud-release.tar.gz"
rm -rf "$RELEASE"
mkdir -p "$RELEASE"
tar -xzf "$PACKAGE" -C "$RELEASE"
"$APP/.venv/bin/python" -m compileall -q "$RELEASE/server"
systemctl start zywoo-workdesk-backup.service
PREVIOUS="$APP/backups/code-before-cloud-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"
tar -czf "$PREVIOUS" -C "$APP" server dist
rollback() {
    systemctl stop zywoo-workdesk
    rm -rf "$APP/dist/assets"
    tar -xzf "$PREVIOUS" -C "$APP"
    chown -R root:workdesk "$APP/server" "$APP/dist"
    find "$APP/server" "$APP/dist" -type d -exec chmod 750 {} +
    find "$APP/server" "$APP/dist" -type f -exec chmod 640 {} +
    systemctl start zywoo-workdesk
}
systemctl stop zywoo-workdesk
trap rollback ERR
[ -d "$RELEASE/server" ] && cp -a "$RELEASE/server/." "$APP/server/"
if [ -d "$RELEASE/dist" ]; then
    rm -rf "$APP/dist/assets"
    cp -a "$RELEASE/dist/." "$APP/dist/"
fi
[ -d "$RELEASE/docs" ] && cp -a "$RELEASE/docs/." "$APP/docs/"
[ -f "$RELEASE/README.md" ] && cp "$RELEASE/README.md" "$APP/"
[ -f "$RELEASE/DEPLOY_README.md" ] && cp "$RELEASE/DEPLOY_README.md" "$APP/"
if [ -f "$RELEASE/requirements.lock" ]; then
    cp "$RELEASE/requirements.lock" "$APP/requirements.lock"
    "$APP/.venv/bin/pip" install -q -r "$APP/requirements.lock"
fi
chown -R root:workdesk "$APP/server" "$APP/dist" "$APP/docs"
find "$APP/server" "$APP/dist" "$APP/docs" -type d -exec chmod 750 {} +
find "$APP/server" "$APP/dist" "$APP/docs" -type f -exec chmod 640 {} +
systemctl start zywoo-workdesk
for attempt in $(seq 1 20); do
    if curl -fsS http://127.0.0.1:8765/healthz > "$APP/tmp/cloud-health.json"; then
        cat "$APP/tmp/cloud-health.json"
        trap - ERR
        echo " Previous code: $PREVIOUS"
        exit 0
    fi
    sleep 1
done
false
