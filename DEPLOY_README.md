# 部署与运维指南

本文提供通用部署步骤。实际访问地址、服务器信息、账号及凭据由部署者自行配置，并保存在仓库外。

## 准备

部署脚本适用于使用 APT 和 systemd 的 Linux 系统。将源码、构建产物和依赖锁文件放入独立应用目录。

部署前准备自己的域名及解析记录，通过受限环境变量或交互输入设置管理员口令。首次部署应先初始化管理员，再启用公网反向代理。

```bash
# 在应用目录执行；执行前阅读脚本并核对本机环境。
bash deploy/harden.sh
bash deploy/install.sh
# 安全设置 WORKDESK_ADMIN_PASSWORD 后初始化自己的管理员账号。
.venv/bin/python server/web_server.py --init-admin YOUR_ADMIN_USERNAME
bash deploy/update_caddy.sh
# WORKDESK_DOMAIN 由部署者在本机设置。
bash deploy/setup_caddy.sh "$WORKDESK_DOMAIN"
```

`install.sh` 按锁文件安装依赖，创建独立服务用户、systemd 服务、日志轮转和备份定时器。`harden.sh` 配置防火墙、登录防护、交换空间和自动安全更新；应用前确认规则适合当前主机。`setup_caddy.sh` 配置 HTTPS 反代和安全响应头。

`backup.sh` 与 `update_cloud.sh` 使用约定的应用路径。使用其他目录时，应先修改脚本并核对路径。实际主机清单及部署参数不要提交到源码仓库。

## 服务与日志

```bash
systemctl status zywoo-workdesk caddy --no-pager
systemctl restart zywoo-workdesk
journalctl -u zywoo-workdesk -n 100 --no-pager
systemctl list-timers zywoo-workdesk-backup.timer
systemctl start zywoo-workdesk-backup.service
```

应用数据、日志、备份和临时文件分别位于应用目录内的 `data/`、`logs/`、`backups/` 和 `tmp/`。这些运行目录不应提交到 Git。

应用只应监听回环接口，通过 HTTPS 反代访问。端口冲突时应修复冲突，不能静默换端口。服务重启会使现有网页登录会话失效。

## 账号与凭据

部署时自行创建管理员账号，仓库不提供默认密码。通过「账号及权限配置」管理账号或修改口令，也可使用初始化命令重置管理员。系统要求至少保留一个启用管理员；修改口令后旧会话失效。

运行配置和备份可能包含口令哈希、API 密钥及业务数据，应限制访问并加密保存。SSH 私钥、环境配置和其他访问凭据必须保存在仓库外。

## 备份与恢复

配置备份保留周期，并将加密备份复制到独立存储。定期在隔离目录测试 JSON、SQLite 和附件的恢复。

恢复时停止服务，保留当前数据副本，将选定备份解包到隔离目录检查后再替换 `data/`，核对服务用户权限后启动。不要直接覆盖运行中的数据，也不要公开备份目录。

## 更新

更新前备份业务数据和旧版代码。核对上传内容、依赖锁文件和构建产物，停服务更新后检查文件权限，再验证登录、权限、上传下载和业务读写。`update_cloud.sh` 提供备份、更新、健康检查及失败回滚流程，使用前需核对固定路径与包名。

不要上传本地数据、虚拟环境、依赖目录、凭据或压缩包。新增依赖时重新审计并更新锁文件。

版本功能与文件操作说明见 `README.md` 和 `docs/CLOUD_FILES.md`，安全机制及边界见 `docs/SECURITY_REVIEW_2026-12-11.md`。

## 可选组件

AI runner、Antigravity 执行端及第三方 API 需单独配置。按任务负载评估内存、磁盘和网络容量；浏览器或模型运行等重任务适合使用独立执行节点。
