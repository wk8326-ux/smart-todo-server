# 项目结构与 CodeGraph

索引位于 `.codegraph/`，使用 `codegraph sync .` 更新。

```mermaid
flowchart TD
  Browser[浏览器：ui/src/app.js 与 views] --> Proxy[Caddy HTTPS]
  Proxy --> Bridge[server/web_bridge.py 认证与权限]
  Bridge --> Transfer[server/cloud_files.py 上传下载校验]
  Transfer --> Store[server/storage.py 业务存储]
  Bridge --> Policy[业务动作权限 business_policy.py]
  Bridge --> Plans[BusinessService 预检 / 人工复核 / 执行]
  Plans --> Logistics
  Plans --> Events[项目 SQLite：计划 / 差异 / 跟进]
  Agent[agent_runtime.py 模型工具] --> Policy
  Agent --> Plans
  Bridge --> Registry[server/main.py MCP 工具注册表]
  Registry --> Store
  Store --> Excel[domains/excel.py 表格读取与附件]
  Store --> Audit[domains/table_audit.py 列识别与校验]
  Store --> Logistics[domains/logistics.py 名单与保障]
  Store --> JSON[data 下 JSON：任务、设置与账号]
  Logistics --> SQLite[data 下 SQLite：各项目保障数据]
  Excel --> Files[data 下附件、表格、快照]
  Store --> Dispatch[dispatch / doorbell / gemini_runner：需配置执行端]
```

主要文件入口：

| 关注点 | 入口 |
|---|---|
| 网页启动 | server/web_server.py → main.create_server → LocalWebBridge |
| 主表与参考表上传 | app.js uploadBrowserFile → web_bridge do_POST → cloud_files.save_table |
| 名单与行程同步 | main.app_sync_master_live → storage.check_and_sync_master → logistics |
| 附件提交 | upload/stage → storage._stage_raw_bytes → append_to_task / _commit_staged_to_task |
| 文件下载 | download/file → resolve_download；download/master 有项目与板块检查 |
| 导出 | download/export → storage.export_logistics_excel；多文件打包 ZIP |
| 项目归档下载 | download/project → cloud_files.project_archive |
| 页面构建 | ui/build.mjs → dist/app.html |
| 项目态势 | dashboard_stats → dashboard_details 聚合与权限过滤 → views/dashboard.js；详见 DASHBOARD_V2.md |

查询示例：`codegraph explore "save_table check_and_sync_master"`、`codegraph node server/cloud_files.py`。
