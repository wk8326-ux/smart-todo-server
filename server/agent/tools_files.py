"""File export, Monty sandbox script execution & attachment reader tool registrations."""
from __future__ import annotations

import csv
import json
from pathlib import Path
import re
import secrets
import time
from typing import Any, Literal

from agent.attachments import (
    _collect_thread_attachments,
    _list_project_reference_tables,
    _prep_attachment_tool,
    _read_chat_attachment_tool_impl,
)
from agent.shared import (
    WorkdeskAgentDeps,
    _check_read_dedup,
    _now_as_of,
    _prep_sandbox_tool,
    _raise_recoverable_retry,
    _resolve_project_id,
)
from agent.tools_read import _lookup_transport_schedule_impl, _search_transport_routes_impl
from agent_sandbox import execute_sandbox_data_script
from domains.web_search import execute_web_search

try:
    from pydantic_ai import Agent, RunContext
except ImportError:  # pragma: no cover
    Agent = Any  # type: ignore[misc,assignment]
    RunContext = Any  # type: ignore[misc,assignment]


def _generate_chat_file_impl(
    deps: WorkdeskAgentDeps,
    *,
    filename: str,
    fmt: str = "xlsx",
    headers: list[str] | None = None,
    rows: list[list[Any]] | None = None,
    sheets: list[dict[str, Any]] | None = None,
    content: str = "",
    title: str = "",
    preset: str = "",
    project_id: str = "",
) -> dict[str, Any]:
    preset_key = str(preset or "").strip().lower()
    ext = "xlsx" if preset_key == "room_demand_nightly" else str(fmt or "").strip().lower().lstrip(".")
    if not ext and "." in str(filename or ""):
        ext = str(filename).rsplit(".", 1)[-1].lower()
    if ext not in {"xlsx", "csv", "md", "txt"}:
        return {"ok": False, "error": f"不支持的文件格式 '{ext}'，仅支持 xlsx / csv / md / txt", "as_of": _now_as_of()}

    raw_name = str(filename or "").strip() or f"导出文件.{ext}"
    safe_base = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", Path(raw_name).name).strip(" .")
    if not safe_base:
        safe_base = f"导出文件.{ext}"
    if not safe_base.lower().endswith(f".{ext}"):
        safe_base = f"{Path(safe_base).stem}.{ext}"

    base_dir = Path(getattr(deps.storage, "data_dir", Path.cwd() / "data")) / "chat_exports"
    base_dir.mkdir(parents=True, exist_ok=True)

    try:
        cutoff = time.time() - 7 * 86400
        for old_f in base_dir.iterdir():
            if old_f.is_file() and old_f.stat().st_mtime < cutoff:
                old_f.unlink(missing_ok=True)
    except Exception:
        pass

    file_id = secrets.token_hex(12)
    out_path = base_dir / f"{file_id}.{ext}"
    row_count = 0
    preset_extra: dict[str, Any] = {}

    try:
        if preset_key == "room_demand_nightly":
            pid, err = _resolve_project_id(deps, project_id)
            if err:
                return {"ok": False, "error": err, "as_of": _now_as_of()}
            from domains.excel import build_room_demand_nightly_xlsx

            board = deps.storage.get_logistics_board(pid)
            windows, timeline_days = deps.storage.logistics._compute_guest_trip_windows(
                board.get("guests") or [],
                board.get("trips") or [],
                board.get("room_stays") or [],
            )
            preset_res = build_room_demand_nightly_xlsx(board, windows, timeline_days, out_path)
            row_count = int(preset_res.get("row_count") or 0)
            preset_extra = {
                "preset": "room_demand_nightly",
                "sheets": preset_res.get("sheets") or [],
                "summary": preset_res.get("summary") or {},
            }
            mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

        elif ext == "xlsx":
            import openpyxl
            from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
            from openpyxl.utils import get_column_letter

            wb = openpyxl.Workbook()
            sheet_specs: list[dict[str, Any]] = []
            if isinstance(sheets, list) and sheets:
                for idx_s, sp in enumerate(sheets[:10], 1):
                    if isinstance(sp, dict):
                        sheet_specs.append({
                            "name": str(sp.get("name") or f"Sheet{idx_s}")[:31],
                            "headers": list(sp.get("headers") or []),
                            "rows": list(sp.get("rows") or []),
                        })
            else:
                sheet_specs.append({
                    "name": str(title or "数据表")[:31] or "数据表",
                    "headers": list(headers or []),
                    "rows": list(rows or []),
                })

            header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
            header_font = Font(name="Microsoft YaHei", size=11, bold=True, color="FFFFFF")
            body_font = Font(name="Microsoft YaHei", size=10, color="111827")
            thin = Side(border_style="thin", color="CBD5E1")
            cell_border = Border(left=thin, right=thin, top=thin, bottom=thin)

            for s_idx, spec in enumerate(sheet_specs):
                ws = wb.active if s_idx == 0 else wb.create_sheet()
                ws.title = re.sub(r"[\\/*?:\[\]]+", "_", spec["name"])[:31] or f"Sheet{s_idx + 1}"
                s_headers = [str(h) for h in spec["headers"]]
                s_rows = spec["rows"][:5000]
                col_widths: dict[int, int] = {}

                start_row = 1
                if s_headers:
                    for c_idx, h_val in enumerate(s_headers, 1):
                        cell = ws.cell(row=1, column=c_idx, value=h_val)
                        cell.fill = header_fill
                        cell.font = header_font
                        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                        cell.border = cell_border
                        col_widths[c_idx] = max(col_widths.get(c_idx, 10), min(38, len(h_val) * 2 + 4))
                    ws.row_dimensions[1].height = 24
                    ws.freeze_panes = "A2"
                    start_row = 2

                for r_off, r_item in enumerate(s_rows):
                    row_vals = list(r_item) if isinstance(r_item, (list, tuple)) else [r_item]
                    r_num = start_row + r_off
                    for c_idx, val in enumerate(row_vals, 1):
                        s_val = "" if val is None else (json.dumps(val, ensure_ascii=False) if isinstance(val, (dict, list)) else val)
                        cell = ws.cell(row=r_num, column=c_idx, value=s_val)
                        cell.font = body_font
                        cell.alignment = Alignment(vertical="center", wrap_text=True)
                        cell.border = cell_border
                        disp_len = len(str(s_val))
                        col_widths[c_idx] = max(col_widths.get(c_idx, 10), min(42, disp_len + 4))
                    row_count += 1

                for c_idx, w in col_widths.items():
                    ws.column_dimensions[get_column_letter(c_idx)].width = max(10, min(42, w))

            wb.save(out_path)
            mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

        elif ext == "csv":
            import io
            buf = io.StringIO()
            writer = csv.writer(buf)
            if headers:
                writer.writerow([str(h) for h in headers])
            for r_item in (rows or [])[:10000]:
                row_vals = list(r_item) if isinstance(r_item, (list, tuple)) else [r_item]
                writer.writerow(["" if v is None else str(v) for v in row_vals])
                row_count += 1
            out_path.write_text(buf.getvalue(), encoding="utf-8-sig")
            mime = "text/csv; charset=utf-8"

        else:
            text_body = str(content or "")
            if not text_body and (headers or rows):
                lines_md: list[str] = []
                if headers:
                    lines_md.append("| " + " | ".join(str(h) for h in headers) + " |")
                    lines_md.append("| " + " | ".join("---" for _ in headers) + " |")
                for r_item in (rows or [])[:2000]:
                    row_vals = list(r_item) if isinstance(r_item, (list, tuple)) else [r_item]
                    lines_md.append("| " + " | ".join(str(v if v is not None else "") for v in row_vals) + " |")
                    row_count += 1
                text_body = "\n".join(lines_md)
            if len(text_body.encode("utf-8")) > 2 * 1024 * 1024:
                return {"ok": False, "error": "文件内容超过 2MB 上限", "as_of": _now_as_of()}
            out_path.write_text(text_body, encoding="utf-8")
            mime = "text/markdown; charset=utf-8" if ext == "md" else "text/plain; charset=utf-8"

        f_size = out_path.stat().st_size
        meta = {
            "file_id": file_id,
            "filename": safe_base,
            "ext": ext,
            "mime": mime,
            "size": f_size,
            "owner_account_id": str(deps.account_id or ""),
            "project_id": str(deps.project_id or ""),
            "created_at": int(time.time()),
        }
        (base_dir / f"{file_id}.meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        download_url = f"/api/chat/download/{file_id}"
        file_result = {
            "ok": True,
            "as_of": _now_as_of(),
            "file_id": file_id,
            "filename": safe_base,
            "format": ext,
            "size": f_size,
            "row_count": row_count,
            "download_url": download_url,
            "tip": f"文件已生成。前端会自动渲染底部下载卡片；如需在正文中展示链接，请严格使用真实路径 [{safe_base}]({download_url})。",
            **preset_extra,
        }
        deps.tool_events.append({
            "kind": "tool_call",
            "tool": "generate_chat_file",
            "status": "done",
            "result": {
                "file_id": file_id,
                "filename": safe_base,
                "format": ext,
                "size": f_size,
                "row_count": row_count,
                "download_url": download_url,
            },
        })
        return file_result
    except Exception as exc:
        out_path.unlink(missing_ok=True)
        return {"ok": False, "as_of": _now_as_of(), "error": f"文件生成失败：{exc}"}


def _web_search_enabled(deps: WorkdeskAgentDeps) -> bool:
    try:
        getter = getattr(deps.storage, "get_web_search_runtime_config", None)
        if not callable(getter):
            return False
        cfg = getter() or {}
        mode = str(cfg.get("mode") or "auto").strip().lower()
        if mode == "off":
            return False
        has_tv = bool(str(cfg.get("tavily_api_key") or "").strip())
        has_sx = bool(str(cfg.get("searxng_url") or "").strip())
        if mode == "tavily":
            return has_tv
        if mode == "searxng":
            return has_sx
        return has_tv or has_sx
    except Exception:
        return False


async def _prep_web_search_tool(
    ctx: RunContext[WorkdeskAgentDeps], tool_def: Any
) -> Any:
    if not _web_search_enabled(ctx.deps):
        return None
    return tool_def


def _web_search_tool_impl(
    deps: WorkdeskAgentDeps,
    *,
    query: str,
    time_range: str = "",
    max_results: int = 6,
) -> dict[str, Any]:
    q = str(query or "").strip()
    if not q:
        return {"ok": False, "error": "请提供搜索关键词", "as_of": _now_as_of()}
    tr = str(time_range or "").strip().lower()
    cap = max(1, min(int(max_results or 6), 10))
    dedup_hit = _check_read_dedup(deps, "web_search", {"query": q.lower(), "time_range": tr, "max_results": cap})
    if dedup_hit is not None:
        return dedup_hit
    getter = getattr(deps.storage, "get_web_search_runtime_config", None)
    cfg = getter() if callable(getter) else {}
    res = execute_web_search(
        query=q,
        mode=str(cfg.get("mode") or "auto"),
        tavily_api_key=str(cfg.get("tavily_api_key") or ""),
        searxng_url=str(cfg.get("searxng_url") or ""),
        time_range=tr,
        max_results=cap,
    )
    res["as_of"] = _now_as_of()
    return res


def register_file_tools(agent: Agent[WorkdeskAgentDeps, str]) -> None:
    @agent.tool
    def generate_chat_file(
        ctx: RunContext[WorkdeskAgentDeps],
        filename: str,
        fmt: str = "xlsx",
        headers: list[str] | None = None,
        rows: list[list[Any]] | None = None,
        sheets: list[dict[str, Any]] | None = None,
        content: str = "",
        title: str = "",
    ) -> dict[str, Any]:
        """生成短文本或 ≤20 行简单小表并返回可供用户一键下载的链接（纯导出，不修改任何业务数据库）。
        - 凡按用户上传表格模板填数、按夜在住统计、多维汇总或自定义样式/合并单元格 Excel 导出，一律改用 `run_data_script`（沙箱内先 `read_attachment_table` 读取附件原表头与工作表结构，再严格按原表头填数并调 `save_excel` 导出）。
        - filename: 文件名（如 '通知话术.md' 或 '简表.xlsx'）
        - fmt: 格式，仅支持 'xlsx'、'csv'、'md'、'txt'
        - 常规小表导出（xlsx/csv）：传 headers 与 rows，或 xlsx 多工作表 sheets=[{"name":"Sheet1","headers":[...],"rows":[[...]]}]
        - 文本导出（md/txt）：传 content
        - 工具返回的 `download_url` 字段为真实路径（如 `/api/chat/download/xxxx`）；前端会自动渲染底部下载卡片，若在正文附上链接请务必使用返回的真实路径，切勿写字面量占位符。"""
        return _generate_chat_file_impl(
            ctx.deps,
            filename=filename,
            fmt=fmt,
            headers=headers,
            rows=rows,
            sheets=sheets,
            content=content,
            title=title,
            preset="",
            project_id="",
        )

    @agent.tool(prepare=_prep_sandbox_tool)
    def run_data_script(
        ctx: RunContext[WorkdeskAgentDeps],
        code: str,
    ) -> dict[str, Any]:
        """在 Monty 安全只读沙箱中执行 Python 数据分析、多维交叉核对与自定义报表导出（不修改业务库，限时 8 秒）。
        【何时优先用】凡需要按多维度分组统计（如按部门统计有效人数/缺航班/缺手机）、跨表核对、读附件/参考表或导出复杂 Excel，直接一次调用本工具算全；严禁先单独跑一次脚本打印字段再重跑，也严禁算完后再调 `search_guests` 逐项复核！
        【语法红线】仅支持标准 `import collections, math, datetime, json, re`（亦内置 `json_dumps`/`json_loads` 无需 import）；严禁使用 `traceback`、`__import__`、`open`、`os`、`sys`、`pathlib`；取首项请用 `[x for x in ...][:1]` 或 `for` 循环，勿对 list 调 `next()`。
        【内置外部函数与精确字段（已自动 RBAC 鉴权与 PII 脱敏）】
        - `get_guests(include_cancelled=False) -> list[dict]`，每条记录已直接包含完整字段：
          `guest_id, name, dept, gender, is_staff(0/1), role('客户'/'工作人员'), vip_level, status('active'/'archived'), attendance_status('confirmed'/'cancelled'), has_mobile(bool), has_id_card(bool), self_travel(bool), has_arr_trip(bool), source_note, extra_fields(dict), assigned_hotel_id, assigned_hotel_name, room_pref_mode, room_group_id, room_type_pref, diet_note, check_in, check_out, nights, has_trip_dates(bool), arr_date, arr_flight, arr_time, arr_route, dep_date, dep_flight, dep_time, dep_route`。
        - `get_rooms_data() -> dict`：`hotels / rooms / room_stays`（每条已含 `guest_name / guest_dept`）`/ windows / timeline_days`。
        - `get_transfers_and_meals() -> dict`：`transfers / meals`（每个 `slot` 已实时注入最新 `guest_name / guest_dept / vip_level / is_staff`；`guest_id` 为无语义主键，严禁拆分 `guest_id` 当姓名）。
        - `read_attachment_table(filename="", sheet="", limit=2000) -> dict`：读取本对话（含历史消息）上传的表格附件，返回 `headers / rows / records / sheets`。
        - `read_reference_table(table_name="", sheet="", limit=2000) -> dict`：读取项目参考表（自动脱敏），返回 `headers / rows / records / available_tables`。
        - `save_excel(filename, sheets) -> dict`：生成带样式 .xlsx 并推送下载卡片；`sheets` 元素为 `{"name": "表名", "headers": [...], "rows": [[...]], "merge_same_cols": {"group_col": 2, "cols": [2,3,4]} 或 [2,3], "merges": ["B3:B4"], "highlight_col": 2}`。
        - `save_text(filename, content, fmt="md") -> dict`：导出 md/txt/csv 并推送下载卡片。
        【一步到位范例（按部门统计有效人数/缺去程航班/缺手机）】
        ```python
        import collections
        gs = get_guests(include_cancelled=False)
        stat = collections.defaultdict(lambda: {"total": 0, "no_trip": 0, "no_mobile": 0})
        for g in gs:
            d = g["dept"] or "未填部门"
            stat[d]["total"] += 1
            stat[d]["no_trip"] += int(not g["has_arr_trip"])
            stat[d]["no_mobile"] += int(not g["has_mobile"])
        {"active_total": len(gs), "by_dept": dict(stat)}
        ```
        脚本最后一个表达式的值作为 `result` 返回（仅返回精简聚合结果与 `download_url`，勿直接返回数百行原始明细）。"""
        deps = ctx.deps
        pid, err = _resolve_project_id(deps, "")
        if err and not _collect_thread_attachments(deps):
            return {"ok": False, "error": err}
        out = execute_sandbox_data_script(
            deps=deps,
            project_id=pid or "",
            code=code,
            collect_attachments_fn=_collect_thread_attachments,
            list_ref_tables_fn=_list_project_reference_tables,
            now_as_of_fn=_now_as_of,
        )
        if not out.get("ok") and out.get("error_type") == "syntax_error":
            return _raise_recoverable_retry(f"{out.get('error')}。请修正 Python 语法后重试。")
        return out

    @agent.tool(prepare=_prep_web_search_tool)
    def web_search(
        ctx: RunContext[WorkdeskAgentDeps],
        query: str,
        time_range: str = "",
        max_results: int = 6,
    ) -> dict[str, Any]:
        """全网实时联网搜索（后端自动按管理员配置走 Tavily 优先 + 自建 SearXNG 兜底，纯只读不改库）。
        - 适用场景：查询机票参考票价/班期规律、黑河等城市天气、酒店位置/车程/评价、政务新闻、政策资料、发言稿背景素材等公开互联网信息。
        - 与交通工具分工：查精准航班时刻/经停航段/12306 实时余票请先调 `lookup_transport_schedule`；查参考票价、中转口碑、天气与周边资讯再调本工具补充。
        - 参数：`query`（简洁精准搜索词）；`time_range` 可选 `'' | 'day' | 'week' | 'month' | 'year'`（查近期动态/天气/价格可用 `'week'` 或 `'month'`）；`max_results` 默认 6（1–10）。
        - 【引用链接规范】回复中引用搜到的外部网页信息时，务必附上真实可点击的 Markdown 链接 `[来源标题](url)`（仅使用本工具返回的真实 `url`，严禁编造链接），方便用户一键点击打开查看原文。"""
        return _web_search_tool_impl(
            ctx.deps,
            query=query,
            time_range=time_range,
            max_results=max_results,
        )

    @agent.tool(prepare=_prep_attachment_tool)
    def read_chat_attachment(
        ctx: RunContext[WorkdeskAgentDeps],
        filename: str = "",
        query: str = "",
        sheet: str = "",
        mode: str = "rows",
        columns: list[str] | None = None,
        offset: int = 0,
        limit: int = 30,
    ) -> dict[str, Any]:
        """读取本对话上传的附件（.xls/.xlsx/.csv/.docx/.pdf/.txt等）。建议先传 mode='schema' 获取表头、样本行与低基数列分布统计；读明细时传 columns=['列1','列2'] 做列投影以大幅节省上下文。"""
        dedup_hit = _check_read_dedup(ctx.deps, "read_chat_attachment", {
            "filename": str(filename or "").strip(),
            "query": str(query or "").strip(),
            "sheet": str(sheet or "").strip(),
            "mode": str(mode or "rows").strip().lower(),
            "columns": list(columns or []),
            "offset": int(offset or 0),
            "limit": int(limit or 30),
        })
        if dedup_hit is not None:
            return dedup_hit
        return _read_chat_attachment_tool_impl(
            ctx.deps,
            filename=filename,
            query=query,
            sheet=sheet,
            mode=mode,
            columns=columns,
            offset=offset,
            limit=limit,
        )


def register_ephemeral_tools(agent: Agent[WorkdeskAgentDeps, str]) -> None:
    """Register project-free general office tools for ephemeral chats."""

    @agent.tool(prepare=_prep_attachment_tool)
    def read_chat_attachment(
        ctx: RunContext[WorkdeskAgentDeps],
        filename: str = "",
        query: str = "",
        sheet: str = "",
        mode: str = "rows",
        columns: list[str] | None = None,
        offset: int = 0,
        limit: int = 30,
    ) -> dict[str, Any]:
        """读取或检索本对话上传的附件（.xls/.xlsx/.csv/.docx/.pdf/.txt/.md/.json）。
        建议处理表格前先传 mode='schema' 查看表头、总行数与样本行；只查部分列时传 columns=['列1','列2'] 节省上下文。"""
        dedup_hit = _check_read_dedup(ctx.deps, "read_chat_attachment", {
            "filename": str(filename or "").strip(),
            "query": str(query or "").strip(),
            "sheet": str(sheet or "").strip(),
            "mode": str(mode or "rows").strip().lower(),
            "columns": list(columns or []),
            "offset": int(offset or 0),
            "limit": int(limit or 30),
        })
        if dedup_hit is not None:
            return dedup_hit
        return _read_chat_attachment_tool_impl(
            ctx.deps,
            filename=filename,
            query=query,
            sheet=sheet,
            mode=mode,
            columns=columns,
            offset=offset,
            limit=limit,
        )

    @agent.tool(prepare=_prep_sandbox_tool)
    def run_data_script(
        ctx: RunContext[WorkdeskAgentDeps],
        code: str,
    ) -> dict[str, Any]:
        """在 Monty 安全只读沙箱中执行 Python 数据清洗、统计汇总、多表对比与自定义样式 Excel 导出（限时 8 秒，无项目上下文）。
        【何时使用】凡需对上传的表格附件做分组聚合、去重、两表对比差异、金额核算、数据透视，或需要生成多 Sheet / 合并单元格 / 大行数 Excel 时，直接一次调用本工具算完并导出。
        【语法红线】仅支持标准 `import collections, math, datetime, json, re`（亦内置 `json_dumps`/`json_loads` 无需 import）；严禁使用 `traceback`、`__import__`、`open`、`os`、`sys`、`pathlib`；取首项请用 `[x for x in ...][:1]` 或 `for` 循环，勿对 list 调 `next()`。
        【内置函数】
        - `read_attachment_table(filename="", sheet="", limit=2000) -> dict`：读取本对话（含历史消息）上传的表格附件，返回 `filename / sheet / sheets / total_rows / headers / rows / records`。
        - `save_excel(filename, sheets) -> dict`：生成带样式 .xlsx 并自动推送前端下载卡片；`sheets` 元素为 `{"name": "表名", "headers": [...], "rows": [[...]], "merge_same_cols": {"group_col": 2, "cols": [2,3]} 或 [2], "merges": ["A2:A4"], "highlight_col": 1}`。
        - `save_text(filename, content, fmt="md") -> dict`：导出 md / txt / csv 并推送下载卡片。
        【范例】
        ```python
        import collections
        tbl = read_attachment_table()
        cnt = collections.Counter(r.get("部门", "未填") for r in tbl["records"])
        rows = [[k, v] for k, v in cnt.most_common()]
        f = save_excel("部门汇总.xlsx", [{"name": "汇总", "headers": ["部门", "人数"], "rows": rows}])
        {"total": tbl["total_rows"], "summary": rows, "file": f}
        ```
        脚本最后一个表达式的值作为 `result` 返回（请只返回精简聚合结果与 `download_url`，勿把数百行原始明细直接作为 `result`）。"""
        out = execute_sandbox_data_script(
            deps=ctx.deps,
            project_id="",
            code=code,
            collect_attachments_fn=_collect_thread_attachments,
            list_ref_tables_fn=None,
            now_as_of_fn=_now_as_of,
        )
        if not out.get("ok") and out.get("error_type") == "syntax_error":
            return _raise_recoverable_retry(f"{out.get('error')}。请修正 Python 语法后重试。")
        return out

    @agent.tool
    def generate_chat_file(
        ctx: RunContext[WorkdeskAgentDeps],
        filename: str,
        fmt: Literal["xlsx", "csv", "md", "txt"] = "md",
        headers: list[str] | None = None,
        rows: list[list[Any]] | None = None,
        sheets: list[dict[str, Any]] | None = None,
        content: str = "",
        title: str = "",
    ) -> dict[str, Any]:
        """将撰写好的发言稿、会议纪要、方案文案或整理好的小表格生成可供用户一键下载的文件卡片。
        - filename: 文件名（如 '领导致辞发言稿.md'、'活动流程表.xlsx'）
        - fmt: 仅支持 'md'、'txt'、'xlsx'、'csv'
        - 文本导出（md/txt）：传 content；小表格导出（xlsx/csv）：传 headers 与 rows，或 xlsx 多工作表 sheets
        - 大规模数据加工、统计汇总或需合并单元格的复杂 Excel 请改用 `run_data_script` 内调 `save_excel`。
        - 若在正文中展示链接，务必使用工具返回的真实 `download_url` 路径，切勿写字面量占位符。"""
        return _generate_chat_file_impl(
            ctx.deps,
            filename=filename,
            fmt=fmt,
            headers=headers,
            rows=rows,
            sheets=sheets,
            content=content,
            title=title,
            preset="",
            project_id="",
        )

    @agent.tool
    def lookup_transport_schedule(
        ctx: RunContext[WorkdeskAgentDeps],
        transport_no: str = "",
        trip_date: str = "",
        mode: str = "",
        origin: str = "",
        destination: str = "",
        dep_after: str = "",
        dep_before: str = "",
        carrier: str = "",
        train_types: str = "",
        only_available: bool = False,
        board_type: str = "departures",
        limit: int = 80,
    ) -> dict[str, Any]:
        """一站式查询航班与 12306 高铁/火车时刻及实时余票（今/明两天航班自动实时穿透缓存，后天及以后自动复用缓存；12306 余票始终实时；代码共享航班已自动过滤；默认最多返回 80 班）：
        - 已知航班号/车次号：传 `transport_no`（如 'CZ6257'、'G123'）+ `trip_date`（支持 'YYYY-MM-DD' 或 '12-24'/'24号'）；
        - 按起终点查全天航班（含直飞与同航班号经停）：传 `mode='flight_route'` + `origin` + `destination` + `trip_date`（支持中文城市如 '北京'/'上海'/'黑河'，可选 `dep_after`/`dep_before`/`carrier`；若结果带 `is_stopover=True` 请注明 `stopover_stations` 经停地与全程时刻）；
        - 按单机场查进出港：传 `mode='flight_airport'` + `origin` + `board_type='arrivals'|'departures'` + `trip_date`；
        - 查 12306 车次与实时余票：传 `mode='train_tickets'` + `origin` + `destination` + `trip_date`（可选 `dep_after`/`dep_before`/`train_types='G,D'`/`only_available=True`）。"""
        if str(transport_no or "").strip() and not str(mode or "").strip():
            return _lookup_transport_schedule_impl(
                ctx.deps,
                transport_no=transport_no,
                trip_date=trip_date,
            )
        eff_mode = str(mode or "").strip().lower()
        if not eff_mode:
            if train_types or only_available:
                eff_mode = "train_tickets"
            else:
                eff_mode = "flight_route" if (origin and destination) else "flight_airport"
        if eff_mode in ("flight", "route", "flights"):
            eff_mode = "flight_route"
        elif eff_mode in ("airport", "arrivals", "departures"):
            if eff_mode in ("arrivals", "departures"):
                board_type = eff_mode
            eff_mode = "flight_airport"
        elif eff_mode in ("train", "trains", "12306", "ticket", "tickets"):
            eff_mode = "train_tickets"
        return _search_transport_routes_impl(
            ctx.deps,
            mode=eff_mode,
            origin=origin,
            destination=destination,
            trip_date=trip_date,
            dep_after=dep_after,
            dep_before=dep_before,
            carrier=carrier,
            train_types=train_types,
            only_available=only_available,
            board_type=board_type,
            include_codeshare=False,
            limit=limit,
        )

    @agent.tool(prepare=_prep_web_search_tool)
    def web_search(
        ctx: RunContext[WorkdeskAgentDeps],
        query: str,
        time_range: str = "",
        max_results: int = 6,
    ) -> dict[str, Any]:
        """全网实时联网搜索（Tavily 优先 + 自建 SearXNG 自动兜底），用于查询参考票价、天气、酒店口碑、最新资讯与发言稿素材。
        - 参数：`query`（搜索词）；`time_range` 可选 `'' | 'day' | 'week' | 'month' | 'year'`；`max_results` 默认 6（1–10）。
        - 引用外部网页信息时务必附上本工具返回的真实 Markdown 链接 `[来源标题](url)`，方便用户一键点击打开核实，严禁编造链接。"""
        return _web_search_tool_impl(
            ctx.deps,
            query=query,
            time_range=time_range,
            max_results=max_results,
        )
