#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get install -y --no-install-recommends debian-keyring debian-archive-keyring apt-transport-https gnupg curl
curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/gpg.key -o /root/caddy-repository.key
gpg --batch --yes --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg /root/caddy-repository.key
curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
apt-get update -qq
apt-get install -y --only-upgrade caddy
caddy version
caddy validate --config /etc/caddy/Caddyfile
systemctl restart caddy
