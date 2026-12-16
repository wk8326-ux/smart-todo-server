#!/usr/bin/env bash
set -euo pipefail
DOMAIN="${1:-}"
PORT="${WORKDESK_PORT:-8765}"
[[ "$DOMAIN" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$ ]] || { echo 'Valid domain required'; exit 1; }
apt-get install -y --no-install-recommends caddy
mkdir -p /etc/caddy/sites
if ! grep -qF 'import /etc/caddy/sites/*.caddy' /etc/caddy/Caddyfile; then
    if grep -qE '^[[:space:]]*[^#[:space:]]' /etc/caddy/Caddyfile && ! grep -q '^:80 {' /etc/caddy/Caddyfile; then
        echo 'Custom Caddyfile exists: add import /etc/caddy/sites/*.caddy manually'; exit 1
    fi
    cp -a /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.before-workdesk-$(date -u +%s)"
    printf '%s\n' 'import /etc/caddy/sites/*.caddy' > /etc/caddy/Caddyfile
fi
cat > "/etc/caddy/sites/$DOMAIN.caddy" <<EOF
$DOMAIN {
    encode gzip
    request_body {
        max_size 20MB
    }
    header {
        -Server
        Strict-Transport-Security "max-age=31536000"
        X-Content-Type-Options nosniff
        X-Frame-Options DENY
        Referrer-Policy same-origin
        Permissions-Policy "camera=(), microphone=(), geolocation=()"
        Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'"
    }
    reverse_proxy 127.0.0.1:$PORT {
        flush_interval -1
        transport http {
            dial_timeout 5s
            response_header_timeout 120s
            keepalive off
        }
    }
    log {
        output file /var/log/caddy/workdesk-access.log {
            roll_size 5MiB
            roll_keep 7
            roll_keep_for 168h
        }
    }
}
EOF
ENV_FILE=/etc/zywoo-workdesk.env
touch "$ENV_FILE"
chmod 600 "$ENV_FILE"
if grep -q '^WORKDESK_PUBLIC_ORIGIN=' "$ENV_FILE"; then
    sed -i "s|^WORKDESK_PUBLIC_ORIGIN=.*|WORKDESK_PUBLIC_ORIGIN=https://$DOMAIN|" "$ENV_FILE"
else
    printf 'WORKDESK_PUBLIC_ORIGIN=https://%s\n' "$DOMAIN" >> "$ENV_FILE"
fi
caddy validate --config /etc/caddy/Caddyfile
systemctl enable --now caddy
systemctl reload caddy
systemctl restart zywoo-workdesk
