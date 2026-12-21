#!/usr/bin/env bash
# 前后端分离一键更新脚本（需在已部署好的前后端节点分别执行对应模式）
# 用法：
#   后端机: sudo bash deploy/deploy_split.sh backend
#   前端机:       sudo bash deploy/deploy_split.sh frontend
set -euo pipefail
MODE="${1:-}"
APP="/opt/zywoo-workdesk-server"

case "$MODE" in
  backend)
    cd "$APP"
    git fetch origin main
    git checkout -B main origin/main
    "$APP/.venv/bin/python" -m compileall -q "$APP/server"
    systemctl start zywoo-workdesk-backup.service || true
    "$APP/.venv/bin/pip" install --no-cache-dir -q -r "$APP/requirements.lock"
    chown -R root:workdesk "$APP/server" "$APP/dist" "$APP/deploy" "$APP/docs"
    find "$APP/server" "$APP/dist" "$APP/docs" -type d -exec chmod 750 {} +
    find "$APP/server" "$APP/dist" "$APP/docs" -type f -exec chmod 640 {} +
    systemctl restart zywoo-workdesk
    for _ in $(seq 1 20); do
      if curl -fsS http://127.0.0.1:8765/healthz; then
        echo ""
        echo "[deploy_split] backend updated to $(git rev-parse --short HEAD)"
        exit 0
      fi
      sleep 1
    done
    echo "[deploy_split] backend healthz failed" >&2
    exit 1
    ;;
  frontend)
    cd "$APP"
    git fetch origin main
    git reset --hard HEAD
    git clean -fd dist/
    git checkout -B main origin/main
    test -f "$APP/dist/v2/index.html" || { echo "[deploy_split] missing dist/v2/index.html" >&2; exit 1; }
    chown -R root:caddy "$APP/dist" 2>/dev/null || chown -R root:workdesk "$APP/dist"
    find "$APP/dist" -type d -exec chmod 755 {} +
    find "$APP/dist" -type f -exec chmod 644 {} +
    caddy validate --config /etc/caddy/Caddyfile
    systemctl reload caddy
    echo "[deploy_split] frontend updated to $(git rev-parse --short HEAD)"
    ;;
  *)
    echo "Usage: $0 <backend|frontend>" >&2
    exit 2
    ;;
esac
