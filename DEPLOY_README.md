# 部署与运维（前后端分离架构）

入口：`https://work.holdzywoo.com`

## 架构拓扑（v1.6.2+）

- **前端节点（边缘静态托管 + HTTPS 反代）**：仅运行 Caddy（禁用本机 Python 后端，显著节省小内存节点资源）。
  - `/`、`/index.html` → 静态直出 `dist/web.html`（`Cache-Control: no-cache`）
  - `/assets/*` → 静态直出 `dist/assets/*`（内容哈希文件名，`Cache-Control: public, max-age=31536000, immutable`）
  - `/api/*`、`/healthz` → 通过 TLS 加密回源反代至后端节点（校验证书 + 携带 `X-Workdesk-Origin-Secret` 共享回源密钥头）
- **后端节点（API + SQLite/JSON 持久化 + 定时备份）**：
  - 生产路径：`/opt/zywoo-workdesk-server`
  - 运行用户：`workdesk`（不可交互登录），代码 `root:workdesk` 只读，仅 `data/backups/logs/tmp` 可写
  - 服务监听：`127.0.0.1:8765`（不直接对外暴露）
  - 上游网关：Nginx 监听 443 独立内部 SNI（`work-origin.internal`，自签 Origin 证书），开启三层隔离：
    1. 源 IP 白名单（仅放行前端节点出口 IP）
    2. `X-Workdesk-Origin-Secret` 密钥头校验
    3. `set_real_ip_from` 真实客户端 IP 提取并通过 `X-Real-IP` / `X-Forwarded-For` 透传给后端，避免双层反代下限流误封与审计 IP 失真

## 三端同步更新

本地完成修改、构建与测试并推送 GitHub `main` 后：

```bash
# 本地验证
npm run build --prefix ui
node ui/smoke.mjs
python -m pytest tests -q

# 后端节点更新
sudo bash /opt/zywoo-workdesk-server/deploy/deploy_split.sh backend

# 前端节点更新
sudo bash /opt/zywoo-workdesk-server/deploy/deploy_split.sh frontend
```

## 常用运维命令

后端节点：
```bash
systemctl status zywoo-workdesk --no-pager
systemctl restart zywoo-workdesk
tail -n 100 /opt/zywoo-workdesk-server/logs/app.log
curl -fsS http://127.0.0.1:8765/healthz
systemctl list-timers zywoo-workdesk-backup.timer
systemctl start zywoo-workdesk-backup.service
```

前端节点：
```bash
systemctl status caddy --no-pager
caddy validate --config /etc/caddy/Caddyfile
systemctl reload caddy
journalctl -u caddy -n 50 --no-pager
```

## 管理员与凭据

- 账号：`admin`。凭据不存放在源码仓库或部署包中。
- 生产环境变量位于后端节点 `/etc/zywoo-workdesk.env`（权限 `600`），至少包含 `WORKDESK_PUBLIC_ORIGIN=https://work.holdzywoo.com`。
- 修改口令后旧会话失效；服务重启后旧登录会话会重新校验或失效。

## 备份与恢复

- 北京时间每天 03:30 自动在后端节点执行一致性备份（`zywoo-workdesk-backup.timer`），保留 14 天，存于 `/opt/zywoo-workdesk-server/backups`。
- 恢复时先停止 `zywoo-workdesk`，备份当前 `data`，解包目标 `workdesk_data_*.tar.gz` 到临时目录核验后替换 `data`，执行 `chown -R workdesk:workdesk /opt/zywoo-workdesk-server/data` 后启动服务。
