"""Sandboxed Python data-processing & spreadsheet-export runtime powered by pydantic-monty.

Design principles:
- Uses pydantic-monty (Rust-based language-level Python sandbox, MIT) for sub-millisecond
  isolated execution with strict wall-clock, memory, recursion, and suspension limits.
- Zero direct OS/filesystem/network access inside the sandbox.
- All host data access is mediated through RBAC-checked, PII-masked external functions:
    * get_guests(include_cancelled=False)
    * get_rooms_data()
    * get_transfers_and_meals()
    * read_attachment_table(filename="", sheet="", limit=2000)
    * save_excel(filename, sheets)
    * save_text(filename, content, fmt="md")
"""
from __future__ import annotations

import atexit
import csv
import io
import json
import logging
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any

from business_policy import capabilities
from domains.schemas import (
    extract_hotel_list,
    extract_hotel_name_map,
    is_active_guest,
    summarize_guest_trips,
)
from tabular_reader import read_tables

try:
    from pydantic_monty import (
        CollectString,
        Monty,
        MontyError,
        MontyRuntimeError,
        MontySyntaxError,
        ResourceLimits,
    )
    HAS_MONTY = True
except ImportError:  # pragma: no cover
    HAS_MONTY = False
    CollectString = None  # type: ignore[assignment]
    Monty = None  # type: ignore[assignment]
    MontyError = Exception  # type: ignore[assignment,misc]
    MontyRuntimeError = Exception  # type: ignore[assignment,misc]
    MontySyntaxError = SyntaxError  # type: ignore[assignment,misc]
    ResourceLimits = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_POOL_LOCK = threading.Lock()
_MONTY_POOL: Any = None

_SANDBOX_MAX_FEED_SECS = 8.0
_SANDBOX_MAX_TURN_SECS = 10.0
_SANDBOX_MAX_MEMORY = 96 * 1024 * 1024
_SANDBOX_MAX_STDOUT = 64 * 1024
_SANDBOX_MAX_FILES_PER_RUN = 5
_SANDBOX_MAX_ROWS_PER_SHEET = 5000


def _get_monty_pool() -> Any:
    global _MONTY_POOL
    if not HAS_MONTY:
        raise RuntimeError("pydantic-monty 未安装，无法启用沙箱脚本执行")
    with _POOL_LOCK:
        if _MONTY_POOL is None:
            pool = Monty()
            pool.__enter__()
            _MONTY_POOL = pool
            atexit.register(_close_monty_pool)
        return _MONTY_POOL


def _close_monty_pool() -> None:
    global _MONTY_POOL
    with _POOL_LOCK:
        pool = _MONTY_POOL
        _MONTY_POOL = None
    if pool is not None:
        try:
            pool.__exit__(None, None, None)
        except Exception:
            pass


def _mask_pii_str(val: Any) -> str:
    s = str(val or "")
    if not s:
        return ""
    # Mask 18-digit/15-digit Chinese ID numbers and 11-digit mainland mobile numbers
    s = re.sub(r"(?<!\d)(\d{6})\d{8}(\d{3}[\dXx])(?!\d)", r"\1********\2", s)
    s = re.sub(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)", r"\1****\2", s)
    return s


def _mask_guest_dict(
    g: dict[str, Any],
    *,
    window: dict[str, Any] | None = None,
    trips_by_dir: dict[str, list[dict[str, Any]]] | None = None,
    hotel_name_map: dict[str, str] | None = None,
    can_rooms: bool = True,
    can_meals: bool = True,
) -> dict[str, Any]:
    raw_extra = g.get("extra_fields")
    if not isinstance(raw_extra, dict):
        try:
            raw_extra = json.loads(g.get("extra_fields_json") or "{}")
        except Exception:
            raw_extra = {}
    safe_extra = {str(k): _mask_pii_str(v) for k, v in (raw_extra or {}).items()}
    item: dict[str, Any] = {
        "guest_id": str(g.get("guest_id") or ""),
        "name": str(g.get("name") or ""),
        "dept": str(g.get("dept") or ""),
        "gender": str(g.get("gender") or ""),
        "is_staff": int(g.get("is_staff") or 0),
        "role": "工作人员" if int(g.get("is_staff") or 0) == 1 else "客户",
        "vip_level": str(g.get("vip_level") or ""),
        "status": str(g.get("status") or "active"),
        "attendance_status": str(g.get("attendance_status") or "confirmed"),
        "has_mobile": bool(str(g.get("mobile") or g.get("phone") or "").strip()),
        "has_id_card": bool(str(g.get("id_card") or "").strip()),
        "self_travel": bool(g.get("self_travel")),
        "source_note": _mask_pii_str(g.get("source_note") or ""),
        "extra_fields": safe_extra,
        "check_in": "",
        "check_out": "",
        "nights": 0,
        "has_trip_dates": False,
        "arr_date": "",
        "arr_flight": "",
        "arr_time": "",
        "arr_route": "",
        "dep_date": "",
        "dep_flight": "",
        "dep_time": "",
        "dep_route": "",
    }
    if can_rooms:
        hid = str(g.get("assigned_hotel_id") or "")
        item.update({
            "assigned_hotel_id": hid,
            "assigned_hotel_name": (hotel_name_map or {}).get(hid, ""),
            "room_pref_mode": str(g.get("room_pref_mode") or ""),
            "room_group_id": str(g.get("room_group_id") or ""),
            "room_type_pref": str(g.get("room_type_pref") or ""),
        })
    if can_meals:
        item["diet_note"] = str(g.get("diet_note") or "")
    if window:
        item.update({
            "check_in": str(window.get("check_in") or ""),
            "check_out": str(window.get("check_out") or ""),
            "nights": int(window.get("nights") or 0),
            "has_trip_dates": bool(window.get("has_trip_dates")),
        })
    if trips_by_dir:
        raw_legs = list(trips_by_dir.get("arrival") or []) + list(trips_by_dir.get("departure") or [])
        item.update(summarize_guest_trips(raw_legs))
    arr_fl = str(item.get("arr_flight") or "").strip()
    dep_fl = str(item.get("dep_flight") or "").strip()
    is_self = bool(item["self_travel"]) or any(kw in f"{arr_fl} {dep_fl}" for kw in ("自理", "自行", "自驾"))
    item["self_travel"] = is_self
    item["has_arr_trip"] = bool(arr_fl or is_self)
    return item


def _write_styled_workbook(out_path: Path, sheets: list[dict[str, Any]]) -> int:
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(name="Microsoft YaHei", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Microsoft YaHei", size=10, color="111827")
    bold_font = Font(name="Microsoft YaHei", size=10, bold=True, color="111827")
    total_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    palette = [
        PatternFill(start_color="F5F3FF", end_color="F5F3FF", fill_type="solid"),
        PatternFill(start_color="EFF6FF", end_color="EFF6FF", fill_type="solid"),
        PatternFill(start_color="ECFDF5", end_color="ECFDF5", fill_type="solid"),
        PatternFill(start_color="FFFBEB", end_color="FFFBEB", fill_type="solid"),
    ]
    thin = Side(border_style="thin", color="CBD5E1")
    cell_border = Border(left=thin, right=thin, top=thin, bottom=thin)

    total_rows = 0
    valid_specs = [sp for sp in (sheets or [])[:10] if isinstance(sp, dict)]
    if not valid_specs:
        raise ValueError("sheets 不能为空，至少需要 1 个工作表字典")

    for s_idx, spec in enumerate(valid_specs):
        ws = wb.active if s_idx == 0 else wb.create_sheet()
        raw_name = str(spec.get("name") or f"Sheet{s_idx + 1}")
        ws.title = re.sub(r"[\\/*?:\[\]]+", "_", raw_name)[:31] or f"Sheet{s_idx + 1}"
        s_headers = [str(h) for h in (spec.get("headers") or [])]
        s_rows = list(spec.get("rows") or [])[:_SANDBOX_MAX_ROWS_PER_SHEET]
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
            ws.row_dimensions[1].height = 25
            ws.freeze_panes = "A2"
            start_row = 2

        hl_col = int(spec.get("highlight_col") or 0)
        hl_map: dict[str, PatternFill] = {}

        for r_off, r_item in enumerate(s_rows):
            row_vals = list(r_item) if isinstance(r_item, (list, tuple)) else [r_item]
            r_num = start_row + r_off
            first_str = str(row_vals[0]) if row_vals else ""
            is_total = bool(re.match(r"^(合计|总计|小计|单夜峰值|总间夜合计|汇总)", first_str))
            row_fill: PatternFill | None = total_fill if is_total else None
            if not is_total and hl_col > 0 and hl_col <= len(row_vals):
                key_v = str(row_vals[hl_col - 1] or "").strip()
                if key_v and not key_v.startswith("待"):
                    key_prefix = re.sub(r"\d+$", "", key_v)
                    if key_prefix not in hl_map:
                        hl_map[key_prefix] = palette[len(hl_map) % len(palette)]
                    row_fill = hl_map[key_prefix]

            for c_idx, val in enumerate(row_vals, 1):
                s_val = (
                    ""
                    if val is None
                    else (json.dumps(val, ensure_ascii=False) if isinstance(val, (dict, list)) else val)
                )
                cell = ws.cell(row=r_num, column=c_idx, value=s_val)
                cell.font = bold_font if is_total else body_font
                is_num = isinstance(s_val, (int, float))
                cell.alignment = Alignment(
                    horizontal="center" if (is_num or len(str(s_val)) <= 12) else "left",
                    vertical="center",
                    wrap_text=True,
                )
                cell.border = cell_border
                if row_fill is not None:
                    cell.fill = row_fill
                disp_len = len(str(s_val))
                col_widths[c_idx] = max(col_widths.get(c_idx, 10), min(42, disp_len + 4))
            ws.row_dimensions[r_num].height = 21
            total_rows += 1

        # Optional auto-merge:
        # 1) merge_same_cols: list[int] (1-based columns) OR dict {"group_col": int, "cols": list[int]}
        msc = spec.get("merge_same_cols")
        if msc and s_rows:
            end_data_row = start_row + len(s_rows) - 1
            if isinstance(msc, dict):
                g_col = int(msc.get("group_col") or 1)
                m_cols = [int(c) for c in (msc.get("cols") or [g_col]) if int(c) >= 1]
                ignore_vals = {str(x) for x in (msc.get("ignore_values") or ["", "待拼标间", "-"])}
                r_ptr = start_row
                while r_ptr <= end_data_row:
                    gv = str(ws.cell(r_ptr, g_col).value or "").strip()
                    r_end = r_ptr
                    if gv and gv not in ignore_vals:
                        while r_end + 1 <= end_data_row and str(ws.cell(r_end + 1, g_col).value or "").strip() == gv:
                            r_end += 1
                    if r_end > r_ptr:
                        for mc in m_cols:
                            ws.merge_cells(start_row=r_ptr, start_column=mc, end_row=r_end, end_column=mc)
                            ws.cell(r_ptr, mc).alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                    r_ptr = r_end + 1
            elif isinstance(msc, list):
                for mc_raw in msc:
                    mc = int(mc_raw)
                    if mc < 1:
                        continue
                    r_ptr = start_row
                    while r_ptr <= end_data_row:
                        gv = str(ws.cell(r_ptr, mc).value or "").strip()
                        r_end = r_ptr
                        if gv and gv not in ("待拼标间", "-"):
                            while r_end + 1 <= end_data_row and str(ws.cell(r_end + 1, mc).value or "").strip() == gv:
                                r_end += 1
                        if r_end > r_ptr:
                            ws.merge_cells(start_row=r_ptr, start_column=mc, end_row=r_end, end_column=mc)
                            ws.cell(r_ptr, mc).alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                        r_ptr = r_end + 1

        # 2) Explicit Excel range merges like ["B3:B4", "C3:C4"]
        for m_rng in (spec.get("merges") or [])[:500]:
            if isinstance(m_rng, str) and ":" in m_rng:
                try:
                    ws.merge_cells(m_rng.strip())
                    top_left = m_rng.strip().split(":")[0]
                    ws[top_left].alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                except Exception:
                    pass

        for c_idx, w in col_widths.items():
            ws.column_dimensions[get_column_letter(c_idx)].width = max(10, min(42, w))

    wb.save(out_path)
    return total_rows


def execute_sandbox_data_script(
    *,
    deps: Any,
    project_id: str,
    code: str,
    collect_attachments_fn: Any,
    list_ref_tables_fn: Any = None,
    now_as_of_fn: Any,
) -> dict[str, Any]:
    """Run LLM-authored Python script inside pydantic-monty with RBAC-scoped host functions."""
    if not HAS_MONTY:
        return {"ok": False, "error": "服务端未安装 pydantic-monty，沙箱暂不可用", "as_of": now_as_of_fn()}

    src = str(code or "").strip()
    if not src:
        return {"ok": False, "error": "code 不能为空", "as_of": now_as_of_fn()}
    if len(src) > 24000:
        return {"ok": False, "error": "脚本长度超过 24KB 上限，请精简逻辑", "as_of": now_as_of_fn()}

    caps = set(capabilities(deps.account, is_admin=deps.is_admin)["actions"])
    can_rooms = deps.is_admin or ("rooms.read" in caps)
    can_transfers = deps.is_admin or ("transfers.read" in caps)
    can_meals = deps.is_admin or ("meals.read" in caps)

    # Lazy cache per execution
    board_cache: dict[str, Any] = {}
    exported_files: list[dict[str, Any]] = []

    def _get_board() -> dict[str, Any]:
        if "board" not in board_cache:
            if not project_id:
                raise ValueError("未指定项目，请先进入具体活动项目后再读取项目业务数据")
            board_cache["board"] = deps.storage.get_logistics_board(project_id)
        return board_cache["board"]

    def _get_windows() -> tuple[dict[str, dict[str, Any]], list[str]]:
        if "windows" not in board_cache:
            b = _get_board()
            w, days = deps.storage.logistics._compute_guest_trip_windows(
                b.get("guests") or [],
                b.get("trips") or [],
                b.get("room_stays") or [],
            )
            board_cache["windows"] = (w, days)
        return board_cache["windows"]

    def get_guests(include_cancelled: bool = False) -> list[dict[str, Any]]:
        b = _get_board()
        windows, _ = _get_windows()
        hmap = extract_hotel_name_map(b)
        trips_map: dict[str, dict[str, list[dict[str, Any]]]] = {}
        for tr in (b.get("trips") or []):
            gid = str(tr.get("guest_id") or "").strip()
            if not gid:
                continue
            d_key = "departure" if tr.get("direction") == "departure" else "arrival"
            trips_map.setdefault(gid, {}).setdefault(d_key, []).append(tr)
        out: list[dict[str, Any]] = []
        for g in (b.get("guests") or []):
            if not is_active_guest(g, include_cancelled=include_cancelled):
                continue
            gid = str(g.get("guest_id") or "")
            out.append(
                _mask_guest_dict(
                    g,
                    window=windows.get(gid),
                    trips_by_dir=trips_map.get(gid),
                    hotel_name_map=hmap,
                    can_rooms=can_rooms,
                    can_meals=can_meals,
                )
            )
        return out

    def get_rooms_data() -> dict[str, Any]:
        if not can_rooms:
            raise PermissionError("当前账号无权读取住宿数据（缺少 rooms.read）")
        b = _get_board()
        windows, timeline_days = _get_windows()
        guests_by_id = {
            str(g.get("guest_id") or ""): g
            for g in (b.get("guests") or [])
            if isinstance(g, dict) and g.get("guest_id")
        }
        return {
            "hotels": extract_hotel_list(b),
            "rooms": [
                {
                    "room_id": r.get("room_id"),
                    "hotel_id": r.get("hotel_id"),
                    "hotel_name": r.get("hotel_name"),
                    "room_no": r.get("room_no"),
                    "room_type": r.get("room_type"),
                    "capacity": r.get("capacity"),
                }
                for r in (b.get("rooms") or [])
            ],
            "room_stays": [
                {
                    "stay_id": s.get("stay_id"),
                    "room_id": s.get("room_id"),
                    "guest_id": s.get("guest_id"),
                    "guest_name": str((guests_by_id.get(str(s.get("guest_id") or "")) or {}).get("name") or ""),
                    "guest_dept": str((guests_by_id.get(str(s.get("guest_id") or "")) or {}).get("dept") or ""),
                    "check_in": s.get("check_in"),
                    "check_out": s.get("check_out"),
                }
                for s in (b.get("room_stays") or [])
            ],
            "windows": windows,
            "timeline_days": timeline_days,
        }

    def get_transfers_and_meals() -> dict[str, Any]:
        b = _get_board()
        guests_by_id = {
            str(g.get("guest_id") or ""): g
            for g in (b.get("guests") or [])
            if isinstance(g, dict) and g.get("guest_id")
        }

        def _enrich_slots(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
            enriched_list: list[dict[str, Any]] = []
            for it in items:
                if not isinstance(it, dict):
                    continue
                copy_it = dict(it)
                raw_slots = it.get("slots")
                if isinstance(raw_slots, list):
                    new_slots = []
                    for sl in raw_slots:
                        if isinstance(sl, dict):
                            sl_c = dict(sl)
                            gid = str(sl_c.get("guest_id") or "").strip()
                            if gid and gid in guests_by_id:
                                g_obj = guests_by_id[gid]
                                sl_c["guest_name"] = str(g_obj.get("name") or "")
                                sl_c["guest_dept"] = str(g_obj.get("dept") or "")
                                sl_c["vip_level"] = str(g_obj.get("vip_level") or "")
                                sl_c["is_staff"] = bool(g_obj.get("is_staff"))
                            new_slots.append(sl_c)
                        else:
                            new_slots.append(sl)
                    copy_it["slots"] = new_slots
                enriched_list.append(copy_it)
            return enriched_list

        res: dict[str, Any] = {}
        if can_transfers:
            res["transfers"] = _enrich_slots(b.get("transfers") or [])
        if can_meals:
            res["meals"] = _enrich_slots(b.get("meals") or [])
        return res

    def _read_tabular_safe(fpath: Path, display_name: str, sheet: str = "", limit: int = 2000) -> dict[str, Any]:
        cap = max(1, min(int(limit or 2000), 5000))
        headers, records = read_tables(fpath, filename=display_name, max_rows=cap)
        all_sheets = list(dict.fromkeys(str(r.get("__sheet__") or "") for r in records if r.get("__sheet__")))
        want_sheet = str(sheet or "").strip()
        if want_sheet:
            filtered = [r for r in records if str(r.get("__sheet__") or "") == want_sheet]
            active_sheet = want_sheet
        else:
            active_sheet = all_sheets[0] if all_sheets else ""
            filtered = [r for r in records if not active_sheet or str(r.get("__sheet__") or "") == active_sheet]
        active_headers = [h for h in headers if any(h in r for r in filtered)] or list(headers)
        safe_records = [
            {h: _mask_pii_str(r.get(h, "")) for h in active_headers}
            for r in filtered[:cap]
        ]
        safe_rows = [[rec.get(h, "") for h in active_headers] for rec in safe_records]
        return {
            "filename": display_name,
            "sheet": active_sheet,
            "sheets": all_sheets,
            "total_rows": len(filtered),
            "headers": active_headers,
            "rows": safe_rows,
            "records": safe_records,
        }

    def read_attachment_table(filename: str = "", sheet: str = "", limit: int = 2000) -> dict[str, Any]:
        atts = collect_attachments_fn(deps)
        if not atts:
            raise ValueError("当前对话中没有已上传的附件")
        target = None
        fn_q = str(filename or "").strip().lower()
        if fn_q:
            for a in atts:
                if fn_q in str(a.get("name") or "").lower():
                    target = a
                    break
        if target is None:
            target = atts[0]
        raw_p = target.get("path")
        fpath = raw_p if isinstance(raw_p, Path) else (Path(str(raw_p)) if raw_p else None)
        if fpath is None or not fpath.is_file():
            raise ValueError(f"附件文件不存在或已清理：{target.get('name') or filename}")
        return _read_tabular_safe(fpath, str(target.get("name") or fpath.name), sheet=sheet, limit=limit)

    def read_reference_table(table_name: str = "", sheet: str = "", limit: int = 2000) -> dict[str, Any]:
        if list_ref_tables_fn is None or not project_id:
            raise ValueError("当前项目暂无可用的参考表")
        ref_tables = list_ref_tables_fn(deps.storage, project_id) or []
        if not ref_tables:
            raise ValueError("当前项目尚未关联任何参考表")
        tq = str(table_name or "").strip().lower()
        target = None
        if tq:
            for t in ref_tables:
                if tq in str(t.get("name") or "").lower() or tq in str(t.get("usage") or "").lower():
                    target = t
                    break
        if target is None:
            target = ref_tables[0]
        raw_p = target.get("path")
        fpath = raw_p if isinstance(raw_p, Path) else (Path(str(raw_p)) if raw_p else None)
        if fpath is None or not fpath.is_file():
            raise ValueError(f"参考表文件不可用：{target.get('name') or table_name}")
        res = _read_tabular_safe(fpath, str(target.get("name") or fpath.name), sheet=sheet, limit=limit)
        res["available_tables"] = [str(t.get("name") or "") for t in ref_tables]
        return res

    def _register_export(
        *,
        safe_base: str,
        ext: str,
        mime: str,
        file_id: str,
        out_path: Path,
        row_count: int,
    ) -> dict[str, Any]:
        f_size = out_path.stat().st_size
        base_dir = out_path.parent
        meta = {
            "file_id": file_id,
            "filename": safe_base,
            "ext": ext,
            "mime": mime,
            "size": f_size,
            "owner_account_id": str(deps.account_id or ""),
            "project_id": str(project_id or deps.project_id or ""),
            "created_at": int(time.time()),
        }
        (base_dir / f"{file_id}.meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        download_url = f"/api/chat/download/{file_id}"
        info = {
            "file_id": file_id,
            "filename": safe_base,
            "format": ext,
            "size": f_size,
            "row_count": row_count,
            "download_url": download_url,
        }
        exported_files.append(info)
        # Emit tool_event matching chat.js download card schema
        deps.tool_events.append({
            "kind": "tool_call",
            "tool": "generate_chat_file",
            "status": "done",
            "result": info,
        })
        return info

    def save_excel(filename: str, sheets: list[dict[str, Any]]) -> dict[str, Any]:
        if len(exported_files) >= _SANDBOX_MAX_FILES_PER_RUN:
            raise ValueError(f"单次脚本最多导出 {_SANDBOX_MAX_FILES_PER_RUN} 个文件")
        raw_name = str(filename or "").strip() or "导出报表.xlsx"
        safe_base = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", Path(raw_name).name).strip(" .") or "导出报表.xlsx"
        if not safe_base.lower().endswith(".xlsx"):
            safe_base = f"{Path(safe_base).stem}.xlsx"
        base_dir = Path(getattr(deps.storage, "data_dir", Path.cwd() / "data")) / "chat_exports"
        base_dir.mkdir(parents=True, exist_ok=True)
        file_id = secrets.token_hex(12)
        out_path = base_dir / f"{file_id}.xlsx"
        try:
            row_count = _write_styled_workbook(out_path, sheets)
            return _register_export(
                safe_base=safe_base,
                ext="xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                file_id=file_id,
                out_path=out_path,
                row_count=row_count,
            )
        except Exception:
            out_path.unlink(missing_ok=True)
            raise

    def save_text(filename: str, content: str, fmt: str = "md") -> dict[str, Any]:
        if len(exported_files) >= _SANDBOX_MAX_FILES_PER_RUN:
            raise ValueError(f"单次脚本最多导出 {_SANDBOX_MAX_FILES_PER_RUN} 个文件")
        ext = str(fmt or "md").strip().lower().lstrip(".")
        if ext not in {"md", "txt", "csv"}:
            raise ValueError("save_text 仅支持 md / txt / csv")
        raw_name = str(filename or "").strip() or f"导出文件.{ext}"
        safe_base = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", Path(raw_name).name).strip(" .") or f"导出文件.{ext}"
        if not safe_base.lower().endswith(f".{ext}"):
            safe_base = f"{Path(safe_base).stem}.{ext}"
        body = str(content or "")
        if len(body.encode("utf-8")) > 2 * 1024 * 1024:
            raise ValueError("导出文本超过 2MB 上限")
        base_dir = Path(getattr(deps.storage, "data_dir", Path.cwd() / "data")) / "chat_exports"
        base_dir.mkdir(parents=True, exist_ok=True)
        file_id = secrets.token_hex(12)
        out_path = base_dir / f"{file_id}.{ext}"
        out_path.write_text(body, encoding="utf-8-sig" if ext == "csv" else "utf-8")
        mime_map = {
            "md": "text/markdown; charset=utf-8",
            "txt": "text/plain; charset=utf-8",
            "csv": "text/csv; charset=utf-8",
        }
        return _register_export(
            safe_base=safe_base,
            ext=ext,
            mime=mime_map[ext],
            file_id=file_id,
            out_path=out_path,
            row_count=body.count("\n") + (1 if body else 0),
        )

    def json_dumps(obj: Any) -> str:
        return json.dumps(obj, ensure_ascii=False, default=str)

    def json_loads(text: str) -> Any:
        return json.loads(str(text or ""))

    external_lookup = {
        "get_guests": get_guests,
        "get_rooms_data": get_rooms_data,
        "get_transfers_and_meals": get_transfers_and_meals,
        "read_attachment_table": read_attachment_table,
        "read_reference_table": read_reference_table,
        "save_excel": save_excel,
        "save_text": save_text,
        "json_dumps": json_dumps,
        "json_loads": json_loads,
    }

    t0 = time.monotonic()
    stdout_buf = CollectString(max_bytes=_SANDBOX_MAX_STDOUT)
    try:
        pool = _get_monty_pool()
        limits = ResourceLimits(
            max_feed_duration_secs=_SANDBOX_MAX_FEED_SECS,
            max_turn_duration_secs=_SANDBOX_MAX_TURN_SECS,
            max_memory=_SANDBOX_MAX_MEMORY,
            max_recursion_depth=300,
            max_suspensions=200,
        )
        with pool.checkout(limits=limits) as session:
            result_val = session.feed_run(
                src,
                external_lookup=external_lookup,
                print_callback=stdout_buf,
            )
    except MontySyntaxError as exc:
        return {
            "ok": False,
            "error_type": "syntax_error",
            "error": f"Python 语法错误：{exc}",
            "stdout": stdout_buf.output[:2000],
            "as_of": now_as_of_fn(),
        }
    except (MontyRuntimeError, MontyError) as exc:
        err_s = str(exc)
        hint = ""
        if "name 'json' is not defined" in err_s:
            hint = "（提示：请先写 `import json`，或直接调用内置 `json_dumps(obj)` / `json_loads(text)`，或直接返回 dict/list）"
        elif "is not an iterator" in err_s:
            hint = "（提示：Monty 沙箱中请改用 `for` 循环或列表推导 `[x for x in ...][:1]`，勿对 list/dict 直接调用 `next()`）"
        elif "No module named" in err_s or "__import__" in err_s:
            hint = "（提示：沙箱仅支持 `collections, math, datetime, json, re`，严禁 import traceback/os/sys/openpyxl 等模块）"
        return {
            "ok": False,
            "error_type": "runtime_error",
            "error": f"沙箱执行失败：{err_s}{hint}",
            "stdout": stdout_buf.output[:2000],
            "exported_files": exported_files,
            "as_of": now_as_of_fn(),
        }
    except Exception as exc:
        logger.warning("Monty sandbox execution failed: %s", exc)
        return {
            "ok": False,
            "error_type": "sandbox_error",
            "error": f"沙箱调用异常：{exc}",
            "stdout": stdout_buf.output[:2000],
            "exported_files": exported_files,
            "as_of": now_as_of_fn(),
        }

    # Ensure result is JSON-serializable and compact
    try:
        ser = json.dumps(result_val, ensure_ascii=False, default=str)
        if len(ser) > 24000:
            result_out: Any = ser[:24000] + "...(truncated)"
        else:
            result_out = json.loads(ser)
    except Exception:
        result_out = str(result_val)[:4000]

    return {
        "ok": True,
        "as_of": now_as_of_fn(),
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
        "result": result_out,
        "stdout": stdout_buf.output[:4000],
        "exported_files": exported_files,
    }
