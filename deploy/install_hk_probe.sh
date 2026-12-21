#!/usr/bin/env bash
# 在 HK-YUN 前端节点安装超轻量安全心跳探针（纯 sh + awk + curl，常驻内存 < 2MiB，不开放任何公网端口）
# 需预先准备好 /etc/zywoo-probe.env (权限 600)，包含：
#   PROBE_TOKEN=<与后端 /etc/zywoo-workdesk.env 中 WORKDESK_PROBE_TOKEN 一致>
#   ORIGIN_SECRET=<与 Caddyfile 中 X-Workdesk-Origin-Secret 一致>
#   BACKEND_IP=161.33.71.63
#   NODE_ID=frontend-hk
#   NODE_NAME=HK-YUN
#   NODE_REGION=HK
#   NODE_IP_MASK=142.248.***.61
set -euo pipefail

cat > /usr/local/bin/zywoo-node-probe.sh <<'EOF'
#!/bin/sh
set -u
ENV_FILE="/etc/zywoo-probe.env"
[ -f "$ENV_FILE" ] && . "$ENV_FILE"

BACKEND_IP="${BACKEND_IP:-161.33.71.63}"
ORIGIN_HOST="${ORIGIN_HOST:-work-origin.internal}"
ORIGIN_CERT="${ORIGIN_CERT:-/etc/caddy/origin-tls/workdesk-origin.crt}"
NODE_ID="${NODE_ID:-frontend-hk}"
NODE_NAME="${NODE_NAME:-HK-YUN}"
NODE_REGION="${NODE_REGION:-HK}"
NODE_IP_MASK="${NODE_IP_MASK:-142.248.***.61}"
INTERVAL="${PROBE_INTERVAL:-15}"

read_cpu() {
  awk '/^cpu / {idle=$5+$6; total=$2+$3+$4+$5+$6+$7+$8+$9; printf "%d %d", total, idle; exit}' /proc/stat
}

prev="$(read_cpu)"
prev_total="$(echo "$prev" | awk '{print $1}')"
prev_idle="$(echo "$prev" | awk '{print $2}')"
first_run=1

while true; do
  if [ "$first_run" -eq 1 ]; then
    sleep 1
    first_run=0
  else
    sleep "$INTERVAL"
  fi
  cur="$(read_cpu)"
  cur_total="$(echo "$cur" | awk '{print $1}')"
  cur_idle="$(echo "$cur" | awk '{print $2}')"

  cpu_pct="$(awk -v pt="$prev_total" -v pi="$prev_idle" -v ct="$cur_total" -v ci="$cur_idle" 'BEGIN {
    dt = ct - pt; di = ci - pi;
    if (dt <= 0) { printf "0.0"; exit }
    v = (1.0 - (di / dt)) * 100.0;
    if (v < 0) v = 0; if (v > 100) v = 100;
    printf "%.1f", v;
  }')"
  prev_total="$cur_total"
  prev_idle="$cur_idle"

  mem_vals="$(awk '
    /^MemTotal:/ {t=$2}
    /^MemAvailable:/ {a=$2; ha=1}
    /^MemFree:/ {f=$2}
    END {
      if (!ha) a=f;
      if (t <= 0) { printf "0.0 0.0 0.0"; exit }
      u = t - a; if (u < 0) u = 0;
      printf "%.1f %.1f %.1f", (u / t) * 100.0, u / 1024.0, t / 1024.0;
    }' /proc/meminfo)"
  mem_pct="$(echo "$mem_vals" | awk '{print $1}')"
  mem_used="$(echo "$mem_vals" | awk '{print $2}')"
  mem_total="$(echo "$mem_vals" | awk '{print $3}')"
  load1="$(awk '{printf "%.2f", $1}' /proc/loadavg 2>/dev/null || echo "0.00")"

  payload="$(printf '{"node_id":"%s","name":"%s","role":"frontend","region":"%s","ip_masked":"%s","cpu_pct":%s,"mem_pct":%s,"mem_used_mb":%s,"mem_total_mb":%s,"load1":%s}' \
    "$NODE_ID" "$NODE_NAME" "$NODE_REGION" "$NODE_IP_MASK" "$cpu_pct" "$mem_pct" "$mem_used" "$mem_total" "$load1")"

  curl -fsS --max-time 5 \
    --resolve "${ORIGIN_HOST}:443:${BACKEND_IP}" \
    --cacert "$ORIGIN_CERT" \
    -X POST "https://${ORIGIN_HOST}/api/ops/node-heartbeat" \
    -H "Content-Type: application/json" \
    -H "X-Workdesk-Origin-Secret: ${ORIGIN_SECRET:-}" \
    -H "X-Workdesk-Probe-Token: ${PROBE_TOKEN:-}" \
    -d "$payload" >/dev/null 2>&1 || true
done
EOF
chmod 750 /usr/local/bin/zywoo-node-probe.sh

cat > /etc/systemd/system/zywoo-node-probe.service <<'EOF'
[Unit]
Description=zywoo Lightweight Node Heartbeat Probe
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/local/bin/zywoo-node-probe.sh
Restart=always
RestartSec=10
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
MemoryMax=16M
TasksMax=8

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now zywoo-node-probe.service
systemctl is-active zywoo-node-probe.service
