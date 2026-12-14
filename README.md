# Smart Todo Server / zywoo 工作节点

用于项目协作、表格管理和任务处理的网页工作台。当前版本：v1.7.0。

## 项目结构

| 路径 | 作用 |
|---|---|
| server/web_server.py | 独立网页服务入口、管理员初始化、信号退出 |
| server/main.py | MCP 工具注册，将同一组工具提供给网页桥接层 |
| server/web_bridge.py | HTTP、账号会话、项目/酒店权限、上传下载、安全边界 |
| server/storage.py | 工作任务、配置、账号、调度状态等持久化与业务编排 |
| server/domains/logistics.py | 行程、住宿、接送、用餐、现场异动；按项目 SQLite 数据库 |
| server/domains/excel.py / table_audit.py / guardrails.py | Excel 导入导出、表格核验、批量变更保护 |
| server/dispatch / doorbell.py / gemini_runner.py | 本机 Antigravity / AI runner 派发与回执 |
| server/store/file_lock.py | 跨进程锁、原子 JSON 写入 |
| ui/src | 原生 JavaScript 页面、状态、视图、CSS |
| ui/build.mjs → dist/app.html | esbuild 打包为单文件网页 |
| tests | 业务及公网安全回归测试 |
| deploy | systemd、Caddy、备份、主机加固脚本 |

请求链路：浏览器 → HTTPS 反向代理 → LocalWebBridge 认证/授权 → MCP 工具注册表 → WorkdeskStorage → JSON/SQLite/上传文件。

数据统一在 data/；日志 logs/；中间产物 tmp/；备份 backups/。代码默认路径基于模块位置解析，不依赖当前目录。

## 本地运行

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.lock
npm ci --prefix ui
npm run build --prefix ui
# 先设置 WORKDESK_ADMIN_PASSWORD 环境变量，执行后清除；勿把口令写入源码
.venv/Scripts/python.exe server/web_server.py --init-admin YOUR_ADMIN_USERNAME
.venv/Scripts/python.exe server/web_server.py
```

服务器模式 Cookie 强制 Secure，日常使用必须经过 HTTPS；直接 HTTP 适合健康检查，不适合浏览器登录。

## 验证与 CodeGraph

```powershell
python -m pytest tests -q
codegraph sync .
codegraph explore "LocalWebBridge create_server WorkdeskStorage"
codegraph status
```

本机已建立 .codegraph/ 索引。索引不提交；首次克隆执行 `codegraph index .`，修改代码后执行 `codegraph sync .`。结构图见 docs/CODEGRAPH.md。

业务授权、人工复核与 Agent 的执行规则见 docs/BUSINESS_WORKFLOW.md。

## 账号与文件

管理员在左下角设置 →「账号及权限配置」新增或编辑账号，配置项目、板块和酒店访问范围。管理员管理全部项目；系统禁止删除、停用或降级最后一个启用管理员。左下角账号区和手机顶部均提供退出登录，退出会撤销当前会话。

主表、参考表、附件、母版通过浏览器上传；文件存入服务器 data/，在页面中下载文件或项目 ZIP。已有本地路径不会自动上传，请从对应入口重新选择本地文件，详见 docs/CLOUD_FILES.md。

源码仓库不含管理员密码、SSH 凭据、业务数据、上传文件或备份。新部署需要单独初始化管理员，第三方 API 与 AI 执行端也需单独配置。

## 部署与运维

详见 DEPLOY_README.md 和 docs/SECURITY_REVIEW_2026-12-11.md。
服务：zywoo-workdesk、caddy；备份 timer：zywoo-workdesk-backup.timer。
网页版任务/项目、协作、表格等功能独立运行。主表、参考表、附件和经验规范母版通过浏览器上传，文件与导出通过浏览器下载；浏览器通知需授权且页面保持打开。Antigravity/AI 派发需要另行配置执行端。

文件迁移与使用方法见 docs/CLOUD_FILES.md；结构图与查询入口见 docs/CODEGRAPH.md。
