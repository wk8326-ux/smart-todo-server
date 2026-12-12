# HK 部署与运维

入口：https://work.holdzywoo.com
主机：142.248.148.61，Debian 12；SSH 22。
生产路径：/opt/zywoo-workdesk-server。
运行用户：workdesk（不可交互登录），代码 root 所有，仅 data/backups/logs/tmp 可写。
反代：Caddy 2.11.9 → 127.0.0.1:8765；Let's Encrypt 自动签发和续期。
域名 A 记录已生效；当前无 AAAA 记录，因此公网域名通过 IPv4 访问。

## 重建

通过 ssh-skill 上传 server、dist、deploy、requirements.txt、requirements.lock 到生产目录。
先初始化管理员，再公开反代。管理员口令使用环境变量或受限交互输入，避免命令行参数泄露。

```bash
bash /opt/zywoo-workdesk-server/deploy/harden.sh
bash /opt/zywoo-workdesk-server/deploy/install.sh
# WORKDESK_ADMIN_PASSWORD 以安全方式设置后：
/opt/zywoo-workdesk-server/.venv/bin/python /opt/zywoo-workdesk-server/server/web_server.py --init-admin admin
bash /opt/zywoo-workdesk-server/deploy/update_caddy.sh
bash /opt/zywoo-workdesk-server/deploy/setup_caddy.sh work.holdzywoo.com
```

install.sh 安装锁定版本依赖、低权限 systemd 服务、日志轮转和备份 timer。
harden.sh 建立独立 nftables 表，只允许 22/80/443（IPv4/IPv6），保留现有连接，部署 fail2ban、512MiB swap、自动安全更新。不要手工 flush 整套防火墙规则。
update_caddy.sh 使用 Caddy 官方 APT 源，避免 Debian 12 自带旧版反代长期滞留。

## 常用命令

```bash
systemctl status zywoo-workdesk caddy --no-pager
systemctl restart zywoo-workdesk
tail -n 100 /opt/zywoo-workdesk-server/logs/app.log
journalctl -u caddy -n 50 --no-pager
curl -fsS http://127.0.0.1:8765/healthz
systemctl list-timers zywoo-workdesk-backup.timer
systemctl start zywoo-workdesk-backup.service
fail2ban-client status sshd
```

应用日志每日或超过 5MiB 轮转，保留 7 份。Caddy 访问日志位于 /var/log/caddy/，5MiB 轮转、保留 7 份。journald 限制 50MiB 持久化、20MiB 内存日志。

生产端口固定为 8765，端口冲突时启动失败并交由 systemd 重试，禁止自动换端口使反代失效。服务重启会使所有网页登录会话失效，需重新登录。

## 管理员

账号：admin。凭据保存在本地工作区 secret/smart-todo-server/admin.json，不在项目或部署包里。
可在工作台设置的账号管理内修改口令，或通过上面的初始化命令重置。修改口令后旧会话失效。
生产数据 settings.json 含口令哈希而非明文，但备份同样含敏感配置，应按凭据保护。

## 备份与恢复

北京时间每天 03:30 执行，保留约 14 天；脚本停止应用数秒，保证 JSON、SQLite WAL 和附件处于一致状态，再自动启动。
目录：/opt/zywoo-workdesk-server/backups。已完成独立目录解包、JSON 解析、管理员恢复验证。
备份仅存同一服务器，尚未配置异地存储。

恢复时先停止服务，将当前 data 另存一份，然后将选中的 workdesk_data_*.tar.gz 解包到独立目录，检查内容，再替换 data，修正所有者为 workdesk:workdesk 后启动。不要直接覆盖运行中的数据，也不要把解包结果暴露在网站目录。

## 更新

v1.1.62-accounts 将设置入口改为「账号及权限配置」，移除局域网开关、地址与防火墙提示；管理员和协作者均有退出入口。增加至少保留一个启用管理员的保护。无需数据库迁移。

v1.1.61-cloud 增加二进制上传（15MiB）、关联表更新、参考表 / 附件 / 母版上传、项目 ZIP 下载、完整多文件导出和中文 CSV 读取。详见 docs/CLOUD_FILES.md。无需新增依赖或数据库迁移，已有账号保持不变。

更新前手动触发备份并保留上一版源码包。停止服务后同步源码/新 dist/锁文件，安装依赖，检查 root:workdesk 所有权与组可读权限，再启动并验证 HTTPS 登录、状态和读写。
不要上传本地 data、.venv、node_modules、secret 或旧 zip。新增依赖后重新审计并更新 requirements.lock。

## 仍需配置

AI runner / Antigravity 执行端和第三方 API 凭据尚未接入。服务器内存仅约 422MiB，不适合直接运行大型模型或重型浏览器。
SSH 当前保留原密码登录；已启用 fail2ban 和认证限制，后续可在确认用户持有可用私钥后改为仅密钥登录。
