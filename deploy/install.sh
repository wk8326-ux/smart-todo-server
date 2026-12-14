#!/usr/bin/env bash
set -euo pipefail
umask 027
APP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${WORKDESK_PORT:-8765}"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends python3 python3-venv ca-certificates curl
id workdesk >/dev/null 2>&1 || useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin workdesk
mkdir -p "$APP_DIR"/{data,backups,logs,tmp}
python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install --no-cache-dir -r "$APP_DIR/requirements.lock"
chown -R root:workdesk "$APP_DIR"
chmod 750 "$APP_DIR"
chown -R workdesk:workdesk "$APP_DIR"/{data,backups,logs,tmp}
cat > /etc/systemd/system/zywoo-workdesk.service <<EOF
[Unit]
Description=zywoo Workdesk
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=workdesk
Group=workdesk
WorkingDirectory=$APP_DIR
Environment=WORKDESK_SERVER_MODE=1
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
EnvironmentFile=-/etc/zywoo-workdesk.env
ExecStart=$APP_DIR/.venv/bin/python $APP_DIR/server/web_server.py --host 127.0.0.1 --port $PORT --data-dir $APP_DIR/data
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
PrivateDevices=true
ProtectSystem=strict
ProtectHome=true
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
RestrictRealtime=true
LockPersonality=true
CapabilityBoundingSet=
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
ReadWritePaths=$APP_DIR/data $APP_DIR/backups $APP_DIR/logs $APP_DIR/tmp
MemoryHigh=220M
MemoryMax=280M
TasksMax=48
LimitNOFILE=1024
StandardOutput=append:$APP_DIR/logs/app.log
StandardError=append:$APP_DIR/logs/app.log
[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/zywoo-workdesk-backup.service <<EOF
[Unit]
Description=Consistent Workdesk data backup
[Service]
Type=oneshot
User=workdesk
Group=workdesk
UMask=0077
ExecStart=/bin/bash $APP_DIR/deploy/backup.sh
EOF
cat > /etc/systemd/system/zywoo-workdesk-backup.timer <<'EOF'
[Unit]
Description=Daily Workdesk backup (Asia/Shanghai)
[Timer]
OnCalendar=*-*-* 03:30:00 Asia/Shanghai
Persistent=true
[Install]
WantedBy=timers.target
EOF
cat > /etc/logrotate.d/zywoo-workdesk <<EOF
$APP_DIR/logs/*.log {
    daily
    maxsize 5M
    rotate 7
    compress
    missingok
    notifempty
    copytruncate
    su workdesk workdesk
}
EOF
systemctl daemon-reload
systemctl enable --now zywoo-workdesk zywoo-workdesk-backup.timer
sleep 2
curl --fail --silent "http://127.0.0.1:$PORT/healthz"
