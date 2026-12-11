#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get install -y --no-install-recommends nftables fail2ban python3-systemd unattended-upgrades
if ! swapon --show --noheadings | grep -q .; then
    if [ ! -e /swapfile-workdesk ]; then
        fallocate -l 512M /swapfile-workdesk
        chmod 600 /swapfile-workdesk
        mkswap /swapfile-workdesk
    fi
    swapon /swapfile-workdesk
    grep -qF '/swapfile-workdesk' /etc/fstab || printf '/swapfile-workdesk none swap sw 0 0\n' >> /etc/fstab
fi
cat > /etc/sysctl.d/90-workdesk.conf <<'EOF'
vm.swappiness=20
net.ipv4.tcp_syncookies=1
EOF
sysctl --system >/dev/null
# Dedicated table: never flush other services' rules.
cat > /etc/workdesk-firewall.nft <<'EOF'
table inet workdesk_filter {
    chain input {
        type filter hook input priority 0; policy drop;
        ct state established,related accept
        iifname "lo" accept
        ct state invalid drop
        ip protocol icmp accept
        meta l4proto ipv6-icmp accept
        tcp dport {22,80,443} ct state new accept
        udp dport 443 accept
    }
    chain forward {
        type filter hook forward priority 0; policy drop;
    }
    chain output {
        type filter hook output priority 0; policy accept;
    }
}
EOF
nft --check --file /etc/workdesk-firewall.nft
if ! nft list table inet workdesk_filter >/dev/null 2>&1; then
    nft --file /etc/workdesk-firewall.nft
fi
cat > /etc/systemd/system/workdesk-firewall.service <<'EOF'
[Unit]
Description=Workdesk IPv4 and IPv6 firewall
After=network-pre.target nftables.service
Before=network.target
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c '/usr/sbin/nft list table inet workdesk_filter >/dev/null 2>&1 || /usr/sbin/nft -f /etc/workdesk-firewall.nft'
[Install]
WantedBy=multi-user.target
EOF
mkdir -p /etc/fail2ban/jail.d /etc/ssh/sshd_config.d /etc/systemd/journald.conf.d
cat > /etc/fail2ban/jail.d/workdesk.local <<'EOF'
[sshd]
enabled = true
backend = systemd
banaction = nftables-multiport
maxretry = 5
findtime = 600
bantime = 3600
EOF
cat > /etc/ssh/sshd_config.d/50-workdesk.conf <<'EOF'
MaxAuthTries 3
LoginGraceTime 30
MaxStartups 10:30:30
X11Forwarding no
EOF
/usr/sbin/sshd -t
systemctl reload ssh
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
cat > /etc/systemd/journald.conf.d/workdesk.conf <<'EOF'
[Journal]
SystemMaxUse=50M
RuntimeMaxUse=20M
MaxRetentionSec=14day
EOF
systemctl daemon-reload
systemctl enable --now workdesk-firewall fail2ban apt-daily-upgrade.timer
systemctl restart fail2ban systemd-journald
