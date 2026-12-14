"""Lightweight PydanticAI agent runtime for zywoo Workdesk.

Design constraints:
- On-demand invocation only (zero heartbeats, zero background polling, zero vector DB).
- Strict RBAC + PII masking injected via RunContext[WorkdeskAgentDeps].
- Deterministic SQL/Python logic for counts, conflicts, and queries; LLM only interprets,
  summarizes, and proposes structured L0/L1 change requests (never mutates business tables directly).
- OpenAI-compatible provider support (SiliconFlow, DeepSeek, custom relays) with fast/strong
  model tiering, SQLite FTS5 rule lookup, conversation compaction, and token usage accounting.
"""
from __future__ import annotations

import asyncio
import csv
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import queue
import re
import sqlite3
import threading
import time
from typing import Any, Callable, Iterator

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
os.environ.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")

import httpx
from pydantic_ai import Agent, RunContext
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    UserPromptPart,
)
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import RunUsage, UsageLimits

from domains.dashboard_stats import build_project_dashboard
from store.chat_store import VALID_MODULES as CHAT_VALID_MODULES
from store.net_guard import validate_outbound_url

COMPACT_TRIGGER_MSGS = 10
COMPACT_KEEP_RECENT = 6
COMPACT_TRIGGER_CHARS = 6000

_STATIC_SYSTEM_PROMPT = (
    "你是 zywoo 项目协同工作台的 AI 业务执行助手，服务于多人协作的活动履约管理"
    "（汇总表、航班行程、接送机、酒店分房、餐食安排与变更协同流）。\n"
    "核心工作纪律：\n"
    "1. 回答简洁、结构清晰、直接给出执行结果或可执行结论；严禁编造未查到的嘉宾、航班、参考表或房间数据。\n"
    "2. 涉及项目统计、名单查询、参考表核验、异常排查或项目规范时，必须先调用对应工具获取实时确定性数据。\n"
    "3. 人员新增/修改/删除铁律（汇总表最高权威直写原则）：\n"
    "   - 收到新增、修改或删除人员指令时，先调用 search_guests 查汇总表，必要时调用 search_reference_tables 查项目参考表（如工作人员信息表）；\n"
    "   - 若当前操作者拥有【汇总表直写执行】权限（管理员/总表负责人）：\n"
    "     * 新增或修改人员：核实无歧义后，必须直接调用 upsert_master_guest_tool 真实落库（服务端会自动从参考表安全补齐性别/手机号/证件号，用户显式指定的部门/字段优先覆盖参考表，落库后自动向右侧「变更协同流」广播知会）；\n"
    "     * 删除或移出人员：在汇总表精确查到唯一人员后，必须直接调用 remove_master_guest_tool 真实归档移出并自动释放未封账排房、接送机与行程，同时广播知会下游模块；\n"
    "     * 严禁把管理员明确的新增/修改/删除指令甩给 propose_change_request 生成待审批草案让用户自己手动改表！\n"
    "     * 只有当两张表均查不到新增对象、存在重名无法区分、或删人遇到已封账房态时，才停下来向用户如实汇报并请示确认，绝不擅自盲写。\n"
    "   - 若当前操作者无汇总表直写权限（普通协作者），才调用 propose_change_request 向负责人提交协同建议。\n"
    "4. 尊重权限边界与隐私脱敏，切勿尝试索取、拼接或还原已脱敏的手机号与证件号。"
)


@dataclass
class WorkdeskAgentDeps:
    storage: Any
    chat_store: Any
    account_id: str
    username: str
    is_admin: bool
    account: dict[str, Any]
    project_id: str = ""
    thread_id: str = ""
    ai_access: str = "read"  # none | read | propose
    tool_events: list[dict[str, Any]] = field(default_factory=list)


def mask_phone(raw: Any) -> str:
    s = re.sub(r"\s+", "", str(raw or ""))
    if len(s) >= 7:
        return f"{s[:3]}****{s[-4:]}"
    if len(s) >= 4:
        return f"***{s[-2:]}"
    return s


def mask_id_card(raw: Any) -> str:
    s = re.sub(r"\s+", "", str(raw or ""))
    if len(s) >= 8:
        return f"{s[:3]}********{s[-4:]}"
    return "***" if s else ""


def _resolve_openai_base_url(raw_url: str) -> str:
    raw = str(raw_url or "").strip().rstrip("/")
    if not raw:
        return ""
    if raw.endswith("/chat/completions"):
        raw = raw[: -len("/chat/completions")].rstrip("/")
    if not (raw.endswith("/v1") or re.search(r"/v\d+$", raw)):
        raw = f"{raw}/v1"
    validate_outbound_url(raw)
    return raw


def _perm_level(deps: WorkdeskAgentDeps, subtab: str) -> str:
    if deps.is_admin:
        return "edit"
    perms = deps.account.get("permissions") or {}
    val = str(perms.get(subtab) or "none").strip().lower()
    return val if val in {"none", "read", "edit"} else "none"


def _allowed_hotel_set(deps: WorkdeskAgentDeps) -> set[str]:
    if deps.is_admin:
        return set()
    return {str(x).strip() for x in (deps.account.get("allowed_hotels") or []) if str(x).strip()}


def _resolve_project_id(deps: WorkdeskAgentDeps, requested_pid: str) -> tuple[str, str | None]:
    pid = str(requested_pid or deps.project_id or "").strip()
    if not pid:
        return "", "未指定项目 ID（请在项目对话中提问，或说明具体项目）"
    if not deps.is_admin:
        allowed = {str(x).strip() for x in (deps.account.get("allowed_projects") or []) if str(x).strip()}
        if pid not in allowed:
            return "", "权限不足：当前账号无权访问该项目"
    return pid, None


def _filter_board_for_deps(board: dict[str, Any], deps: WorkdeskAgentDeps) -> dict[str, Any]:
    """Filter board data by account hotel/module scope before passing to tools."""
    allowed_hotels = _allowed_hotel_set(deps)
    guests = list(board.get("guests") or [])
    rooms = list(board.get("rooms") or [])
    if allowed_hotels:
        rooms = [
            r for r in rooms
            if str(r.get("hotel_id") or "") in allowed_hotels or str(r.get("hotel_name") or "") in allowed_hotels
        ]
        allowed_room_ids = {str(r.get("room_id") or "") for r in rooms}
        allowed_gids: set[str] = set()
        for r in rooms:
            for slot in r.get("slots") or []:
                gid = str(slot.get("guest_id") or "").strip() if isinstance(slot, dict) else ""
                if gid:
                    allowed_gids.add(gid)
        for st in board.get("room_stays") or []:
            if str(st.get("room_id") or "") in allowed_room_ids:
                gid = str(st.get("guest_id") or "").strip()
                if gid:
                    allowed_gids.add(gid)
        guests = [
            g for g in guests
            if str(g.get("guest_id") or g.get("id") or "") in allowed_gids
            or str(g.get("hotel_id") or "") in allowed_hotels
            or str(g.get("hotel_name") or "") in allowed_hotels
        ]
    out = dict(board)
    out["guests"] = guests
    out["rooms"] = rooms
    return out


_REF_PHONE_RE = re.compile(r"(手机|电话|mobile|phone|tel|联系方式)", re.IGNORECASE)
_REF_IDCARD_RE = re.compile(r"(身份证|证件|id_?card)", re.IGNORECASE)
_REF_NAME_RE = re.compile(r"^(姓名|名字|name|人员|员工姓名)$", re.IGNORECASE)
_REF_DEPT_RE = re.compile(r"(部门|单位|机构|dept|组织)", re.IGNORECASE)
_REF_GENDER_RE = re.compile(r"(性别|gender|sex)", re.IGNORECASE)
_BARE_MOBILE_RE = re.compile(r"^1[3-9]\d{9}$")
_BARE_IDCARD_RE = re.compile(r"^\d{17}[\dXx]$")


def _get_project_task(storage: Any, project_id: str) -> dict[str, Any] | None:
    if storage is None or not project_id:
        return None
    if hasattr(storage, "get_task"):
        try:
            t = storage.get_task(project_id)
            if isinstance(t, dict):
                return t
        except Exception:
            pass
    if hasattr(storage, "get_full_state"):
        try:
            st = storage.get_full_state() or {}
            for t in st.get("tasks") or []:
                if isinstance(t, dict) and str(t.get("id") or "") == project_id:
                    return t
        except Exception:
            pass
    return None


def _resolve_safe_reference_path(storage: Any, raw_path: str) -> Path | None:
    raw = str(raw_path or "").strip()
    if not raw:
        return None
    try:
        p = Path(raw).resolve()
    except Exception:
        return None
    if not p.is_file():
        return None
    data_dir = getattr(storage, "data_dir", None)
    if data_dir is not None:
        try:
            base = Path(data_dir).resolve()
            p.relative_to(base)
        except Exception:
            return None
    return p


def _list_project_reference_tables(storage: Any, project_id: str) -> list[dict[str, Any]]:
    task = _get_project_task(storage, project_id)
    if not isinstance(task, dict):
        return []
    out: list[dict[str, Any]] = []
    for tbl in task.get("linked_tables") or []:
        if not isinstance(tbl, dict):
            continue
        role = str(tbl.get("role") or "").strip().lower()
        if role == "master":
            continue
        raw_path = str(tbl.get("path") or "").strip()
        resolved = _resolve_safe_reference_path(storage, raw_path)
        out.append({
            "id": str(tbl.get("id") or ""),
            "name": str(tbl.get("name") or (Path(raw_path).name if raw_path else "")),
            "role": role or "reference",
            "usage": str(tbl.get("usage") or "").strip(),
            "path": resolved,
        })
    return out


def _read_tabular_rows(file_path: Path, *, max_rows: int = 2000) -> tuple[list[str], list[dict[str, str]]]:
    ext = file_path.suffix.lower()
    raw_rows: list[list[str]] = []
    if ext in {".xlsx", ".xlsm"}:
        import openpyxl
        wb = openpyxl.load_workbook(str(file_path), read_only=True, data_only=True)
        try:
            ws = wb.active
            for idx, row in enumerate(ws.iter_rows(values_only=True)):
                if idx >= max_rows + 15:
                    break
                vals = [str(v).strip() if v is not None else "" for v in row]
                if any(vals):
                    raw_rows.append(vals)
        finally:
            wb.close()
    elif ext == ".csv":
        text = ""
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                text = file_path.read_text(encoding=enc)
                break
            except Exception:
                continue
        if text:
            for idx, row in enumerate(csv.reader(text.splitlines())):
                if idx >= max_rows + 15:
                    break
                vals = [str(v).strip() for v in row]
                if any(vals):
                    raw_rows.append(vals)
    if not raw_rows:
        return [], []
    # Pick first row with >= 2 non-empty cells (or row containing '姓名') as header
    hdr_idx = 0
    for i, r in enumerate(raw_rows[:10]):
        non_empty = [c for c in r if c]
        if any("姓名" in c or c.lower() == "name" for c in non_empty):
            hdr_idx = i
            break
        if len(non_empty) >= 2 and hdr_idx == 0:
            hdr_idx = i
    raw_hdr = raw_rows[hdr_idx]
    headers: list[str] = []
    used: dict[str, int] = {}
    for ci, h in enumerate(raw_hdr):
        base = h.strip() or f"列{ci + 1}"
        cnt = used.get(base, 0)
        used[base] = cnt + 1
        headers.append(base if cnt == 0 else f"{base}_{cnt + 1}")
    records: list[dict[str, str]] = []
    for r in raw_rows[hdr_idx + 1 : hdr_idx + 1 + max_rows]:
        rec: dict[str, str] = {}
        has_any = False
        for ci, h in enumerate(headers):
            val = r[ci].strip() if ci < len(r) else ""
            if val:
                has_any = True
            rec[h] = val
        if has_any:
            records.append(rec)
    return headers, records


def _extract_standard_fields_from_ref_row(rec: dict[str, str], table_meta: dict[str, Any]) -> dict[str, Any]:
    name = ""
    dept = ""
    gender = ""
    mobile = ""
    id_card = ""
    for k, v in rec.items():
        val = str(v or "").strip()
        if not val:
            continue
        kl = str(k or "").strip()
        if not name and (_REF_NAME_RE.match(kl) or "姓名" in kl):
            name = val
        elif not dept and _REF_DEPT_RE.search(kl):
            dept = val
        elif not gender and _REF_GENDER_RE.search(kl):
            gender = val
        elif not mobile and _REF_PHONE_RE.search(kl):
            mobile = re.sub(r"\s+", "", val)
        elif not id_card and _REF_IDCARD_RE.search(kl):
            id_card = re.sub(r"\s+", "", val)
    tbl_text = f"{table_meta.get('name') or ''} {table_meta.get('usage') or ''}"
    is_staff_table = any(tok in tbl_text for tok in ("工作人员", "员工", "内部", "staff"))
    return {
        "name": name,
        "dept": dept,
        "gender": gender,
        "mobile": mobile,
        "id_card": id_card,
        "is_staff_table": is_staff_table,
    }


def _mask_ref_row(rec: dict[str, str]) -> tuple[dict[str, str], bool, bool]:
    masked: dict[str, str] = {}
    has_mobile = False
    has_id_card = False
    for k, v in rec.items():
        val = str(v or "").strip()
        if not val:
            continue
        compact = re.sub(r"\s+", "", val)
        if _REF_PHONE_RE.search(k) or _BARE_MOBILE_RE.match(compact):
            has_mobile = True
            masked[k] = mask_phone(compact)
        elif _REF_IDCARD_RE.search(k) or _BARE_IDCARD_RE.match(compact):
            has_id_card = True
            masked[k] = mask_id_card(compact)
        else:
            masked[k] = val
    return masked, has_mobile, has_id_card


def _search_reference_table_rows(
    storage: Any,
    project_id: str,
    *,
    query: str = "",
    table_name: str = "",
    limit: int = 15,
    mask_pii: bool = True,
    exact_name: bool = False,
) -> dict[str, Any]:
    ref_tables = _list_project_reference_tables(storage, project_id)
    if not ref_tables:
        return {
            "tables": [],
            "total_matched": 0,
            "matches": [],
            "note": "当前项目尚未关联任何参考表。",
        }
    t_filter = str(table_name or "").strip().lower()
    selected = [
        t for t in ref_tables
        if not t_filter or t_filter in str(t.get("name") or "").lower() or t_filter in str(t.get("usage") or "").lower()
    ]
    if not selected:
        selected = ref_tables
    q = str(query or "").strip().lower()
    lim = max(1, min(int(limit or 15), 30))

    table_summaries: list[dict[str, Any]] = []
    matches: list[dict[str, Any]] = []
    for tbl in selected:
        fpath: Path | None = tbl.get("path")
        info: dict[str, Any] = {
            "name": tbl["name"],
            "usage": tbl["usage"],
            "available": bool(fpath is not None),
        }
        if fpath is None:
            table_summaries.append(info)
            continue
        try:
            headers, records = _read_tabular_rows(fpath)
        except Exception as exc:
            info["error"] = f"读取失败: {exc}"
            table_summaries.append(info)
            continue
        info["columns"] = headers
        info["row_count"] = len(records)
        table_summaries.append(info)
        for rec in records:
            std = _extract_standard_fields_from_ref_row(rec, tbl)
            if exact_name:
                if not q or str(std.get("name") or "").strip().lower() != q:
                    continue
            elif q:
                hay = " ".join(str(v) for v in rec.values() if v).lower()
                if q not in hay:
                    continue
            if mask_pii:
                masked_fields, has_mobile, has_id_card = _mask_ref_row(rec)
                matches.append({
                    "table_name": tbl["name"],
                    "fields": masked_fields,
                    "has_mobile": has_mobile,
                    "has_id_card": has_id_card,
                })
            else:
                matches.append({
                    "table_name": tbl["name"],
                    "table_usage": tbl["usage"],
                    "raw_fields": std,
                })
    return {
        "tables": table_summaries,
        "total_matched": len(matches),
        "showing": min(len(matches), lim),
        "matches": matches[:lim],
    }


def _build_agent() -> Agent[WorkdeskAgentDeps, str]:
    agent: Agent[WorkdeskAgentDeps, str] = Agent(
        deps_type=WorkdeskAgentDeps,
        instructions=_STATIC_SYSTEM_PROMPT,
        retries=1,
    )

    @agent.tool
    def get_project_overview(ctx: RunContext[WorkdeskAgentDeps], project_id: str = "") -> dict[str, Any]:
        """获取当前项目的确定性态势总览（总人数、航班就绪率、分房率、餐食、冲突与待审批数）。"""
        deps = ctx.deps
        pid, err = _resolve_project_id(deps, project_id)
        if err:
            return {"error": err}
        if not deps.is_admin and _perm_level(deps, "overview") == "none" and _perm_level(deps, "trips") == "none" and _perm_level(deps, "rooms") == "none":
            return {"error": "权限不足：当前账号无权查看该项目总览"}
        board = deps.storage.get_logistics_board(pid)
        if not isinstance(board, dict):
            return {"error": "未找到项目业务数据"}
        filtered = _filter_board_for_deps(board, deps)
        pending_cr = 0
        if deps.chat_store is not None:
            try:
                pending_cr = len(deps.chat_store.list_change_requests(project_id=pid, status="pending", limit=200))
            except Exception:
                pending_cr = 0
        dash = build_project_dashboard(filtered, project_id=pid, pending_collab_count=pending_cr)
        task = _get_project_task(deps.storage, pid)
        ref_tables = [
            {"name": rt["name"], "usage": rt["usage"], "available": bool(rt.get("path"))}
            for rt in _list_project_reference_tables(deps.storage, pid)
        ] if not _allowed_hotel_set(deps) else []
        return {
            "project_id": pid,
            "project_title": str((task or {}).get("title") or pid),
            "kpi": dash.get("kpi") or {},
            "hotels": (dash.get("hotels") or [])[:12],
            "diet_summary": (dash.get("diet_summary") or [])[:12],
            "reference_tables": ref_tables,
            "hotel_scoped": bool(_allowed_hotel_set(deps)),
        }

    @agent.tool
    def search_guests(
        ctx: RunContext[WorkdeskAgentDeps],
        query: str = "",
        filter_issue: str = "all",
        project_id: str = "",
        limit: int = 15,
    ) -> dict[str, Any]:
        """按关键词或维度检索汇总表嘉宾/工作人员名单（已脱敏手机号与证件号）。filter_issue 可选: all, staff, client, missing_trip, missing_room, missing_phone, diet, vip, conflict。"""
        deps = ctx.deps
        pid, err = _resolve_project_id(deps, project_id)
        if err:
            return {"error": err}
        if not deps.is_admin and all(_perm_level(deps, m) == "none" for m in ("overview", "master", "trips", "rooms", "transfers", "meals")):
            return {"error": "权限不足：当前账号无权检索嘉宾名单"}
        board = deps.storage.get_logistics_board(pid)
        if not isinstance(board, dict):
            return {"error": "未找到项目业务数据"}
        filtered = _filter_board_for_deps(board, deps)
        guests = filtered.get("guests") or []
        trips = filtered.get("trips") or []
        rooms = filtered.get("rooms") or []
        conflicts = filtered.get("conflicts") or []

        trip_by_gid: dict[str, list[dict[str, Any]]] = {}
        for tr in trips:
            gid = str(tr.get("guest_id") or "")
            if gid:
                trip_by_gid.setdefault(gid, []).append(tr)
        room_by_gid: dict[str, str] = {}
        for rm in rooms:
            label = f"{rm.get('hotel_name') or ''} {rm.get('room_no') or rm.get('room_type') or ''}".strip()
            for sl in rm.get("slots") or []:
                if isinstance(sl, dict) and sl.get("guest_id"):
                    room_by_gid[str(sl["guest_id"])] = label
        conflict_gids = {str(c.get("guest_id") or "") for c in conflicts if isinstance(c, dict) and c.get("guest_id")}

        q = str(query or "").strip().lower()
        fi = str(filter_issue or "all").strip().lower()
        lim = max(1, min(int(limit or 15), 30))
        can_trips = _perm_level(deps, "trips") != "none" or _perm_level(deps, "overview") != "none"
        can_rooms = _perm_level(deps, "rooms") != "none" or _perm_level(deps, "overview") != "none"
        can_meals = _perm_level(deps, "meals") != "none" or _perm_level(deps, "overview") != "none"

        matched: list[dict[str, Any]] = []
        for g in guests:
            gid = str(g.get("guest_id") or g.get("id") or "")
            name = str(g.get("name") or "")
            dept = str(g.get("dept") or "")
            diet = str(g.get("diet_note") or "").strip()
            vip_lvl = str(g.get("vip_level") or "").strip()
            phone_raw = str(g.get("mobile") or g.get("phone") or "").strip()
            is_staff_flag = int(g.get("is_staff") or 0) == 1
            has_trip = bool(trip_by_gid.get(gid))
            has_room = bool(room_by_gid.get(gid))
            has_conflict = gid in conflict_gids

            if fi == "staff" and not is_staff_flag:
                continue
            if fi == "client" and is_staff_flag:
                continue
            if fi == "missing_trip" and has_trip:
                continue
            if fi == "missing_room" and has_room:
                continue
            if fi == "missing_phone" and phone_raw:
                continue
            if fi == "diet" and (not diet or diet in {"无", "正常", "正常饮食", "-"}):
                continue
            if fi == "vip" and (not vip_lvl or vip_lvl.lower() in {"无", "否", "普通", "normal", "none", "-", "0", "false"}):
                continue
            if fi == "conflict" and not has_conflict:
                continue

            if q:
                role_kw = "工作人员 员工 staff" if is_staff_flag else "客户 嘉宾 client"
                hay = f"{name} {dept} {diet} {vip_lvl} {role_kw} {room_by_gid.get(gid, '')}".lower()
                if q not in hay:
                    continue

            item: dict[str, Any] = {
                "guest_id": gid,
                "name": name,
                "dept": dept,
                "gender": str(g.get("gender") or ""),
                "is_staff": is_staff_flag,
                "vip_level": vip_lvl,
                "phone_masked": mask_phone(phone_raw),
                "has_conflict": has_conflict,
            }
            if g.get("id_card"):
                item["id_card_masked"] = mask_id_card(g.get("id_card"))
            if can_trips:
                tlist = trip_by_gid.get(gid) or []
                item["trips"] = [
                    {
                        "direction": t.get("direction"),
                        "no": t.get("transport_no"),
                        "date": t.get("trip_date"),
                        "eta": t.get("eta"),
                        "terminal": t.get("terminal"),
                    }
                    for t in tlist[:2]
                ]
            if can_rooms:
                item["room"] = room_by_gid.get(gid) or "待分房"
            if can_meals:
                item["diet_note"] = diet
            matched.append(item)

        return {
            "total_matched": len(matched),
            "showing": min(len(matched), lim),
            "guests": matched[:lim],
        }

    @agent.tool
    def search_reference_tables(
        ctx: RunContext[WorkdeskAgentDeps],
        query: str = "",
        table_name: str = "",
        project_id: str = "",
        limit: int = 15,
    ) -> dict[str, Any]:
        """只读检索本项目关联的参考表（例如工作人员信息表.xlsx）。返回前自动对手机号与身份证号脱敏，绝不泄露明文隐私。"""
        deps = ctx.deps
        pid, err = _resolve_project_id(deps, project_id)
        if err:
            return {"error": err}
        if not deps.is_admin:
            if _allowed_hotel_set(deps) or (
                _perm_level(deps, "master") == "none" and _perm_level(deps, "overview") == "none"
            ):
                return {"error": "权限不足：仅管理员或具备汇总表/总览权限的成员可检索项目参考表"}
        return _search_reference_table_rows(
            deps.storage,
            pid,
            query=query,
            table_name=table_name,
            limit=limit,
            mask_pii=True,
            exact_name=False,
        )

    @agent.tool
    def list_logistics_exceptions(
        ctx: RunContext[WorkdeskAgentDeps],
        category: str = "all",
        project_id: str = "",
        limit: int = 15,
    ) -> dict[str, Any]:
        """确定性列出项目异常项（冲突、现场异动上报、待审批协同提案）。category 可选: all, conflicts, field_reports, pending_approvals。"""
        deps = ctx.deps
        pid, err = _resolve_project_id(deps, project_id)
        if err:
            return {"error": err}
        board = deps.storage.get_logistics_board(pid)
        if not isinstance(board, dict):
            return {"error": "未找到项目业务数据"}
        filtered = _filter_board_for_deps(board, deps)
        cat = str(category or "all").strip().lower()
        lim = max(1, min(int(limit or 15), 30))
        res: dict[str, Any] = {"project_id": pid}
        if cat in {"all", "conflicts"}:
            cfs = filtered.get("conflicts") or []
            res["conflicts_total"] = len(cfs)
            res["conflicts"] = [
                {
                    "type": c.get("type") or c.get("kind"),
                    "severity": c.get("severity"),
                    "guest": c.get("guest_name") or c.get("name"),
                    "desc": c.get("desc") or c.get("message"),
                }
                for c in cfs[:lim]
                if isinstance(c, dict)
            ]
        if cat in {"all", "field_reports"}:
            reps = [r for r in (filtered.get("field_reports") or []) if isinstance(r, dict) and r.get("status") == "pending"]
            res["field_reports_pending"] = len(reps)
            res["field_reports"] = [
                {
                    "guest": r.get("guest_name"),
                    "category": r.get("category"),
                    "note": str(r.get("note") or "")[:160],
                }
                for r in reps[:lim]
            ]
        if cat in {"all", "pending_approvals"} and deps.chat_store is not None:
            reqs = deps.chat_store.list_change_requests(project_id=pid, status="pending", limit=lim)
            res["pending_approvals_total"] = len(reqs)
            res["pending_approvals"] = [
                {
                    "req_id": r.get("req_id"),
                    "target_entity": r.get("target_entity"),
                    "summary": r.get("summary"),
                    "impact_level": r.get("impact_level"),
                    "affected_modules": r.get("affected_modules"),
                }
                for r in reqs
            ]
        return res

    @agent.tool
    def search_project_rules(
        ctx: RunContext[WorkdeskAgentDeps],
        query: str,
        project_id: str = "",
        limit: int = 5,
    ) -> dict[str, Any]:
        """使用轻量 SQLite FTS5 按需检索项目规则、经验规范与历史变更说明（不引入向量库）。"""
        deps = ctx.deps
        pid = str(project_id or deps.project_id or "").strip()
        if pid:
            _, err = _resolve_project_id(deps, pid)
            if err:
                return {"error": err}
        q = str(query or "").strip()
        if not q:
            return {"error": "检索关键词不能为空"}
        lim = max(1, min(int(limit or 5), 10))

        docs: list[tuple[str, str, str]] = []
        try:
            snap = deps.storage.get_snapshot()
            for pb in snap.get("playbooks") or []:
                if isinstance(pb, dict):
                    title = str(pb.get("name") or pb.get("title") or "经验规范")
                    steps_val = pb.get("steps")
                    steps_txt = "\n".join(str(x) for x in steps_val) if isinstance(steps_val, list) else str(steps_val or "")
                    kw_val = pb.get("keywords")
                    kw_txt = " ".join(str(x) for x in kw_val) if isinstance(kw_val, list) else str(kw_val or "")
                    body = "\n".join(
                        str(x) for x in [
                            pb.get("description") or "",
                            pb.get("guardrail") or pb.get("redlines") or "",
                            pb.get("input_spec") or "",
                            steps_txt,
                            pb.get("verify_spec") or pb.get("acceptance") or "",
                            kw_txt,
                        ]
                        if x
                    ).strip()
                    if body:
                        docs.append(("playbook", title, body))
            if pid:
                for t in snap.get("tasks") or []:
                    if isinstance(t, dict) and str(t.get("id") or "") == pid:
                        for nd in (t.get("timeline") or [])[-30:]:
                            if isinstance(nd, dict) and nd.get("kind") == "note" and nd.get("text"):
                                docs.append(("project_note", f"项目备注 {nd.get('time_label') or ''}", str(nd.get("text"))))
                        if t.get("ai_summary"):
                            docs.append(("project_summary", "最新项目纪要", str(t.get("ai_summary"))))
        except Exception:
            pass

        if not docs:
            return {"matches": [], "note": "当前暂无可检索的项目规则或经验规范"}

        matches: list[dict[str, str]] = []
        # Use in-memory SQLite FTS5 for zero-dependency full-text search, with substring fallback for CJK
        try:
            conn = sqlite3.connect(":memory:")
            conn.execute("CREATE VIRTUAL TABLE rules_fts USING fts5(kind, title, body, tokenize='unicode61')")
            conn.executemany("INSERT INTO rules_fts (kind, title, body) VALUES (?, ?, ?)", docs)
            tokens = [t for t in re.findall(r"[\w\u4e00-\u9fff]+", q) if t]
            if tokens:
                fts_q = " OR ".join(f'"{t}"' for t in tokens[:8])
                rows = conn.execute(
                    "SELECT kind, title, snippet(rules_fts, 2, '[', ']', '…', 32) FROM rules_fts WHERE rules_fts MATCH ? LIMIT ?",
                    (fts_q, lim),
                ).fetchall()
                for kind, title, snip in rows:
                    matches.append({"kind": kind, "title": title, "excerpt": snip})
            conn.close()
        except Exception:
            pass

        if not matches:
            ql = q.lower()
            for kind, title, body in docs:
                if ql in title.lower() or ql in body.lower():
                    matches.append({"kind": kind, "title": title, "excerpt": body[:240]})
                    if len(matches) >= lim:
                        break
        return {"query": q, "matches": matches[:lim]}

    @agent.tool
    def upsert_master_guest_tool(
        ctx: RunContext[WorkdeskAgentDeps],
        name: str,
        dept: str = "",
        is_staff: bool | None = None,
        gender: str = "",
        vip_level: str = "",
        diet_note: str = "",
        arr_date: str = "",
        arr_flight: str = "",
        arr_time: str = "",
        dep_date: str = "",
        dep_flight: str = "",
        dep_time: str = "",
        attendance_status: str = "confirmed",
        extra_fields: dict[str, str] | None = None,
        autofill_from_reference: bool = True,
        notify_modules: list[str] | None = None,
        change_summary: str = "",
        guest_id: str = "",
        project_id: str = "",
    ) -> dict[str, Any]:
        """【仅限管理员/汇总表编辑权限】权威新增或更新汇总表人员，并自动从项目参考表安全补齐性别/手机号/身份证号（隐私不外泄），落库后自动向右侧「变更协同流」广播知会下游模块。"""
        deps = ctx.deps
        can_master = deps.is_admin or (
            not _allowed_hotel_set(deps) and _perm_level(deps, "master") == "edit"
        )
        if not can_master or deps.ai_access != "propose":
            return {"error": "权限不足：仅管理员或汇总表可编辑负责人可直接写入汇总表，请改用 propose_change_request 提交协同建议。"}
        pid, err = _resolve_project_id(deps, project_id)
        if err:
            return {"error": err}
        clean_name = str(name or "").strip()
        if not clean_name:
            return {"error": "姓名不能为空"}
        if not hasattr(deps.storage, "logistics"):
            return {"error": "保障台账存储未就绪"}

        # Check existing master guests to preserve untouched fields on update and prevent accidental duplicate overwrite
        board = deps.storage.get_logistics_board(pid) or {}
        existing_guests = board.get("guests") or []
        existing_row: dict[str, Any] | None = None
        req_gid = str(guest_id or "").strip()
        if req_gid:
            existing_row = next((g for g in existing_guests if str(g.get("guest_id") or "") == req_gid), None)
        else:
            same_name = [g for g in existing_guests if str(g.get("name") or "").strip() == clean_name]
            if len(same_name) == 1:
                existing_row = same_name[0]
            elif len(same_name) > 1:
                if dept.strip():
                    by_dept = [g for g in same_name if str(g.get("dept") or "").strip() == dept.strip()]
                    if len(by_dept) == 1:
                        existing_row = by_dept[0]
                if existing_row is None:
                    return {
                        "error": f"汇总表中存在 {len(same_name)} 位同名人员「{clean_name}」，请先向用户确认部门或具体人员后再操作。",
                        "needs_confirmation": True,
                    }

        # Server-side private autofill from reference tables (PII never sent to external LLM)
        autofilled_fields: list[str] = []
        ref_source_name = ""
        ref_fields: dict[str, Any] = {}
        if autofill_from_reference:
            ref_res = _search_reference_table_rows(
                deps.storage,
                pid,
                query=clean_name,
                limit=10,
                mask_pii=False,
                exact_name=True,
            )
            ref_hits = ref_res.get("matches") or []
            chosen_ref = None
            if len(ref_hits) == 1:
                chosen_ref = ref_hits[0]
            elif len(ref_hits) > 1:
                if dept.strip():
                    by_d = [h for h in ref_hits if str((h.get("raw_fields") or {}).get("dept") or "").strip() == dept.strip()]
                    if len(by_d) == 1:
                        chosen_ref = by_d[0]
                if chosen_ref is None:
                    return {
                        "error": f"参考表中存在 {len(ref_hits)} 位同名人员「{clean_name}」，请先向用户核实部门或手机号末四位后再写入。",
                        "needs_confirmation": True,
                    }
            if chosen_ref:
                ref_source_name = str(chosen_ref.get("table_name") or "")
                ref_fields = dict(chosen_ref.get("raw_fields") or {})

        # Merge priority: explicit user args > existing master row > reference table autofill
        ex = existing_row or {}
        final_dept = str(dept or "").strip() or str(ex.get("dept") or "").strip()
        if not final_dept and ref_fields.get("dept"):
            final_dept = str(ref_fields["dept"]).strip()
            autofilled_fields.append("部门")

        final_gender = str(gender or "").strip() or str(ex.get("gender") or "").strip()
        if not final_gender and ref_fields.get("gender"):
            final_gender = str(ref_fields["gender"]).strip()
            autofilled_fields.append("性别")

        final_mobile = str(ex.get("mobile") or ex.get("phone") or "").strip()
        if not final_mobile and ref_fields.get("mobile"):
            final_mobile = str(ref_fields["mobile"]).strip()
            autofilled_fields.append("手机号")

        final_id_card = str(ex.get("id_card") or "").strip()
        if not final_id_card and ref_fields.get("id_card"):
            final_id_card = str(ref_fields["id_card"]).strip()
            autofilled_fields.append("身份证号")

        if is_staff is not None:
            final_is_staff = 1 if bool(is_staff) else 0
        elif existing_row is not None:
            final_is_staff = int(ex.get("is_staff") or 0)
        elif ref_fields.get("is_staff_table"):
            final_is_staff = 1
            autofilled_fields.append("人员类型(工作人员)")
        else:
            final_is_staff = 0

        payload: dict[str, Any] = {
            "name": clean_name,
            "dept": final_dept,
            "gender": final_gender,
            "mobile": final_mobile,
            "id_card": final_id_card,
            "is_staff": final_is_staff,
            "vip_level": str(vip_level or "").strip() or str(ex.get("vip_level") or "").strip(),
            "diet_note": str(diet_note or "").strip() or str(ex.get("diet_note") or "").strip(),
            "inviter": str(ex.get("inviter") or "").strip(),
            "inviter_phone": str(ex.get("inviter_phone") or "").strip(),
            "attendance_status": str(attendance_status or "").strip() or str(ex.get("attendance_status") or "confirmed"),
        }
        if existing_row is not None:
            payload["guest_id"] = str(existing_row.get("guest_id") or "")
        if any((arr_date, arr_flight, arr_time)):
            payload["arr_date"] = str(arr_date or "").strip()
            payload["arr_flight"] = str(arr_flight or "").strip()
            payload["arr_time"] = str(arr_time or "").strip()
        if any((dep_date, dep_flight, dep_time)):
            payload["dep_date"] = str(dep_date or "").strip()
            payload["dep_flight"] = str(dep_flight or "").strip()
            payload["dep_time"] = str(dep_time or "").strip()
        if isinstance(extra_fields, dict) and extra_fields:
            payload["extra_fields"] = {
                str(k).strip(): str(v or "").strip()
                for k, v in extra_fields.items()
                if str(k).strip()
            }

        try:
            res = deps.storage.logistics.upsert_master_guest(
                pid,
                payload,
                actor=f"AI 协同({deps.username})",
            )
        except Exception as exc:
            return {"error": f"写入汇总表失败：{exc}"}

        created = bool(res.get("created"))
        role_txt = "工作人员" if final_is_staff == 1 else "客户/嘉宾"
        target_label = f"{clean_name}（{role_txt}{f' / {final_dept}' if final_dept else ''}）"
        action_verb = "新增" if created else "更新"

        # Determine downstream modules to notify (exclude master since master is already updated)
        valid_downstream = {"trips", "transfers", "rooms", "meals"}
        if notify_modules is not None:
            downstream = [str(m).strip().lower() for m in notify_modules if str(m).strip().lower() in valid_downstream]
        elif created:
            downstream = ["trips", "transfers", "rooms", "meals"]
        else:
            downstream = []
            if any((arr_date, arr_flight, arr_time, dep_date, dep_flight, dep_time)):
                downstream.extend(["trips", "transfers", "rooms"])
            if diet_note:
                downstream.append("meals")
            if not downstream:
                downstream = ["trips", "rooms"]
        # Deduplicate while preserving order
        seen_m: set[str] = set()
        clean_downstream: list[str] = []
        for m in downstream:
            if m not in seen_m:
                seen_m.add(m)
                clean_downstream.append(m)

        auto_note_parts = [f"汇总表已{action_verb}{role_txt}「{clean_name}」"]
        if final_dept:
            auto_note_parts.append(f"部门：{final_dept}")
        if autofilled_fields:
            auto_note_parts.append(f"已从参考表({ref_source_name})自动补齐：{'、'.join(autofilled_fields)}")
        if arr_flight or arr_date:
            auto_note_parts.append(f"去程：{arr_date} {arr_flight} {arr_time}".strip())
        if dep_flight or dep_date:
            auto_note_parts.append(f"返程：{dep_date} {dep_flight} {dep_time}".strip())
        summary_text = str(change_summary or "").strip() or "；".join(auto_note_parts) + "。请相关模块负责人跟进安排。"

        notify_req_id = ""
        if deps.chat_store is not None and clean_downstream:
            cr = deps.chat_store.create_change_request(
                project_id=pid,
                thread_id=deps.thread_id,
                proposer_id=deps.account_id,
                proposer_name=f"{deps.username}（汇总表变更）",
                target_entity=target_label,
                summary=summary_text[:500],
                impact_level="NOTIFY",
                affected_modules=clean_downstream,
            )
            notify_req_id = str(cr.get("req_id") or "")

        deps.tool_events.append({
            "kind": "master_upsert",
            "project_id": pid,
            "guest_id": res.get("guest_id"),
            "created": created,
            "target_entity": target_label,
            "summary": summary_text[:240],
            "autofilled_fields": autofilled_fields,
            "notify_req_id": notify_req_id,
            "notified_modules": clean_downstream,
        })

        return {
            "ok": True,
            "created": created,
            "guest_id": res.get("guest_id"),
            "name": clean_name,
            "dept": final_dept,
            "gender": final_gender,
            "is_staff": bool(final_is_staff == 1),
            "mobile_masked": mask_phone(final_mobile),
            "id_card_masked": mask_id_card(final_id_card),
            "autofilled_from_reference": bool(autofilled_fields),
            "reference_table": ref_source_name,
            "autofilled_fields": autofilled_fields,
            "notify_req_id": notify_req_id,
            "notified_modules": clean_downstream,
            "message": f"已权威{action_verb}至汇总表并向右侧变更协同流广播知会。",
        }

    @agent.tool
    def remove_master_guest_tool(
        ctx: RunContext[WorkdeskAgentDeps],
        name: str,
        dept: str = "",
        guest_id: str = "",
        reason: str = "",
        notify_modules: list[str] | None = None,
        project_id: str = "",
    ) -> dict[str, Any]:
        """【仅限管理员/汇总表编辑权限】直接从汇总表归档移出指定人员，并自动释放其未封账的酒店房态、接送机、餐食与行程，同时向右侧「变更协同流」广播知会下游模块。"""
        deps = ctx.deps
        can_master = deps.is_admin or (
            not _allowed_hotel_set(deps) and _perm_level(deps, "master") == "edit"
        )
        if not can_master or deps.ai_access != "propose":
            return {"error": "权限不足：仅管理员或汇总表可编辑负责人可直接从汇总表移出人员，请改用 propose_change_request 提交协同建议。"}
        pid, err = _resolve_project_id(deps, project_id)
        if err:
            return {"error": err}
        clean_name = str(name or "").strip()
        req_gid = str(guest_id or "").strip()
        if not clean_name and not req_gid:
            return {"error": "请提供要移出的人员姓名或 guest_id"}
        if not hasattr(deps.storage, "logistics"):
            return {"error": "保障台账存储未就绪"}

        board = deps.storage.get_logistics_board(pid) or {}
        existing_guests = board.get("guests") or []
        target_g: dict[str, Any] | None = None
        if req_gid:
            target_g = next((g for g in existing_guests if str(g.get("guest_id") or "") == req_gid), None)
        if target_g is None and clean_name:
            same_name = [g for g in existing_guests if str(g.get("name") or "").strip() == clean_name]
            if len(same_name) == 1:
                target_g = same_name[0]
            elif len(same_name) > 1:
                if dept.strip():
                    by_d = [g for g in same_name if str(g.get("dept") or "").strip() == dept.strip()]
                    if len(by_d) == 1:
                        target_g = by_d[0]
                if target_g is None:
                    return {
                        "error": f"汇总表中存在 {len(same_name)} 位同名人员「{clean_name}」，请先向用户确认部门后再执行移出。",
                        "needs_confirmation": True,
                        "candidates": [{"guest_id": g.get("guest_id"), "name": g.get("name"), "dept": g.get("dept")} for g in same_name],
                    }
        if target_g is None:
            return {"error": f"汇总表中未找到在册人员「{clean_name or req_gid}」，无需删除。"}

        gid = str(target_g["guest_id"])
        g_name = str(target_g.get("name") or clean_name)
        g_dept = str(target_g.get("dept") or "")
        role_txt = "工作人员" if int(target_g.get("is_staff") or 0) == 1 else "客户/嘉宾"
        try:
            res = deps.storage.logistics.archive_orphan_guests(pid, [gid])
        except ValueError as ve:
            return {"error": str(ve), "needs_confirmation": True}
        except Exception as exc:
            return {"error": f"从汇总表移出失败：{exc}"}

        valid_downstream = {"trips", "transfers", "rooms", "meals"}
        if notify_modules is not None:
            downstream = [str(m).strip().lower() for m in notify_modules if str(m).strip().lower() in valid_downstream]
        else:
            downstream = ["trips", "transfers", "rooms", "meals"]
        clean_downstream: list[str] = []
        for m in downstream:
            if m not in clean_downstream:
                clean_downstream.append(m)

        rel_rooms = int(res.get("released_rooms") or 0)
        rel_trf = int(res.get("released_transfers") or 0)
        target_label = f"{g_name}（{role_txt}{f' / {g_dept}' if g_dept else ''}）"
        summary_parts = [f"汇总表已移除{role_txt}「{g_name}」"]
        if g_dept:
            summary_parts.append(f"原部门：{g_dept}")
        if reason.strip():
            summary_parts.append(f"说明：{reason.strip()}")
        if rel_rooms or rel_trf:
            summary_parts.append(f"已自动释放未封账排房 {rel_rooms} 间、接送机 {rel_trf} 处")
        summary_text = "；".join(summary_parts) + "。请相关模块负责人核实并同步释放剩余保障名额。"

        notify_req_id = ""
        if deps.chat_store is not None and clean_downstream:
            cr = deps.chat_store.create_change_request(
                project_id=pid,
                thread_id=deps.thread_id,
                proposer_id=deps.account_id,
                proposer_name=f"{deps.username}（汇总表移出）",
                target_entity=target_label,
                summary=summary_text[:500],
                impact_level="NOTIFY",
                affected_modules=clean_downstream,
            )
            notify_req_id = str(cr.get("req_id") or "")

        deps.tool_events.append({
            "kind": "master_remove",
            "project_id": pid,
            "guest_id": gid,
            "target_entity": target_label,
            "summary": summary_text[:240],
            "released_rooms": rel_rooms,
            "released_transfers": rel_trf,
            "notify_req_id": notify_req_id,
            "notified_modules": clean_downstream,
        })

        return {
            "ok": True,
            "archived": True,
            "guest_id": gid,
            "name": g_name,
            "dept": g_dept,
            "is_staff": bool(int(target_g.get("is_staff") or 0) == 1),
            "released_rooms": rel_rooms,
            "released_transfers": rel_trf,
            "total_active": int(res.get("total_active") or 0),
            "notify_req_id": notify_req_id,
            "notified_modules": clean_downstream,
            "message": "已直接从汇总表归档移出，并向右侧变更协同流广播知会。",
        }

    @agent.tool
    def propose_change_request(
        ctx: RunContext[WorkdeskAgentDeps],
        summary: str,
        target_entity: str,
        affected_modules: list[str],
        impact_level: str = "L1",
        project_id: str = "",
    ) -> dict[str, Any]:
        """向右侧「变更协同流」发送一条变更知会（NOTIFY）或协同建议（L1，适用于无汇总表编辑权的协作者）。不会直接修改业务数据。affected_modules 可选: master, trips, transfers, rooms, meals。"""
        deps = ctx.deps
        if deps.ai_access != "propose":
            return {"error": "当前账号仅具 AI 只读问答权限，无权发起变更草案（如需开通请联系管理员在账号权限中调整）"}
        pid, err = _resolve_project_id(deps, project_id)
        if err:
            return {"error": err}
        if deps.chat_store is None:
            return {"error": "变更协同存储未就绪"}
        clean_mods = [str(m).strip().lower() for m in (affected_modules or []) if str(m).strip().lower() in (CHAT_VALID_MODULES - {"overview"})]
        if not clean_mods:
            clean_mods = ["master"]
        raw_lvl = str(impact_level or "").strip().upper()
        if raw_lvl == "L0":
            lvl = "L0"
        elif raw_lvl == "NOTIFY":
            lvl = "NOTIFY"
        else:
            lvl = "L1"
        clean_sum = str(summary or "").strip()[:500]
        clean_target = str(target_entity or "").strip()[:120]
        if not clean_sum:
            return {"error": "变更说明不能为空"}
        cr = deps.chat_store.create_change_request(
            project_id=pid,
            thread_id=deps.thread_id,
            proposer_id=deps.account_id,
            proposer_name=f"{deps.username}（AI 协同）",
            target_entity=clean_target or "项目变更",
            summary=clean_sum,
            impact_level=lvl,
            affected_modules=clean_mods,
        )
        deps.tool_events.append({
            "kind": "change_request",
            "req_id": cr["req_id"],
            "project_id": pid,
            "target_entity": cr["target_entity"],
            "summary": cr["summary"],
            "impact_level": cr["impact_level"],
            "affected_modules": cr["affected_modules"],
            "status": cr["status"],
        })
        return {
            "ok": True,
            "req_id": cr["req_id"],
            "status": cr["status"],
            "affected_modules": cr["affected_modules"],
            "message": "已发布至右侧变更协同流，相关模块负责人可一键标记跟进。",
        }

    return agent


_WORKDESK_AGENT = _build_agent()

_EPHEMERAL_AGENT: Agent[WorkdeskAgentDeps, str] = Agent(
    deps_type=WorkdeskAgentDeps,
    instructions="你是「zywoo工作节点」轻量助手，请使用简体中文直接、准确、简洁地回答用户问题。",
    retries=1,
)


def _usage_to_dict(usage: RunUsage | None) -> dict[str, int]:
    if usage is None:
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "cached_tokens": 0,
            "total_tokens": 0,
            "requests": 0,
            "tool_calls": 0,
        }
    in_tok = int(getattr(usage, "input_tokens", 0) or 0)
    out_tok = int(getattr(usage, "output_tokens", 0) or 0)
    cache_tok = int(getattr(usage, "cache_read_tokens", 0) or 0)
    return {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cached_tokens": cache_tok,
        "total_tokens": in_tok + out_tok,
        "requests": int(getattr(usage, "requests", 0) or 0),
        "tool_calls": int(getattr(usage, "tool_calls", 0) or 0),
    }


def _history_to_model_messages(
    history_rows: list[dict[str, Any]],
    *,
    summary_text: str = "",
) -> list[ModelMessage]:
    msgs: list[ModelMessage] = []
    if summary_text.strip():
        msgs.append(ModelRequest(parts=[UserPromptPart(content=f"【早期对话压缩摘要】\n{summary_text.strip()}")]))
        msgs.append(ModelResponse(parts=[TextPart(content="收到，已了解前期对话背景。")]))
    for hm in history_rows:
        role = hm.get("role")
        txt = str(hm.get("content") or "").strip()
        if hm.get("attachments"):
            anames = [str(a.get("name") or "") for a in hm["attachments"] if isinstance(a, dict) and a.get("name")]
            if anames:
                txt = f"{txt}\n[附件: {', '.join(anames)}]".strip()
        if not txt:
            continue
        if role == "assistant":
            msgs.append(ModelResponse(parts=[TextPart(content=txt)]))
        else:
            msgs.append(ModelRequest(parts=[UserPromptPart(content=txt)]))
    return msgs


def _build_runtime_instructions(
    deps: WorkdeskAgentDeps,
    *,
    effort: str,
    project_context: str,
) -> str:
    lines = [_STATIC_SYSTEM_PROMPT]
    if effort == "deep":
        lines.append("当前推理强度：深度。请仔细核对跨模块影响、依赖风险与边界条件。")
    elif effort == "fast":
        lines.append("当前推理强度：快速。请直接给出核心结论与简明步骤。")
    can_direct_master = (
        deps.ai_access == "propose"
        and (deps.is_admin or (not _allowed_hotel_set(deps) and _perm_level(deps, "master") == "edit"))
    )
    if can_direct_master:
        ai_perm_desc = "汇总表全权直写执行（可直接调用 upsert_master_guest_tool 新增/修改、remove_master_guest_tool 删除移出，落库后自动向协同流广播知会；严禁把明确指令推成待审批草案）"
    elif deps.ai_access == "propose":
        ai_perm_desc = "协同建议（只读查询 + 提交协同建议给负责人）"
    else:
        ai_perm_desc = "只读问答"
    lines.append(
        f"当前操作者：{deps.username}（{'管理员' if deps.is_admin else '协作者'}，AI 执行权限：{ai_perm_desc}）。"
    )
    if deps.project_id:
        lines.append(f"当前绑定项目 ID：{deps.project_id}")
    if project_context.strip():
        lines.append("【当前项目静态概览】\n" + project_context.strip())
    return "\n\n".join(lines)


def _create_openai_model(base_url: str, api_key: str, model_name: str, timeout: float = 45.0) -> OpenAIChatModel:
    resolved_url = _resolve_openai_base_url(base_url)
    http_client = httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10.0))
    provider = OpenAIProvider(
        base_url=resolved_url,
        api_key=api_key,
        http_client=http_client,
    )
    base_prof = provider.model_profile(model_name)
    merged_prof = dict(base_prof) if isinstance(base_prof, dict) else {}
    # SiliconFlow and many OpenAI-compatible gateways repeat cumulative usage on every SSE chunk;
    # setting this flag replaces (not adds) usage per chunk and remains exact for standard OpenAI/DeepSeek.
    merged_prof["openai_chat_streaming_repeats_usage_totals"] = True
    return OpenAIChatModel(model_name, provider=provider, profile=merged_prof)


async def _compact_if_needed(
    *,
    deps: WorkdeskAgentDeps,
    thread: dict[str, Any],
    prior_history: list[dict[str, Any]],
    base_url: str,
    api_key: str,
    fast_model_name: str,
    model_override: Any = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Compress early conversation history with the fast model when long, persisting to chat_threads."""
    existing_summary = str(thread.get("summary_text") or "").strip()
    compacted_count = int(thread.get("summary_msg_count") or 0)
    total_chars = sum(len(str(m.get("content") or "")) for m in prior_history)

    if len(prior_history) <= COMPACT_TRIGGER_MSGS and total_chars <= COMPACT_TRIGGER_CHARS:
        return existing_summary, prior_history[-COMPACT_KEEP_RECENT:] if existing_summary else prior_history

    cutoff = max(0, len(prior_history) - COMPACT_KEEP_RECENT)
    recent_slice = prior_history[cutoff:]
    if cutoff <= compacted_count or (cutoff - compacted_count) < 4:
        return existing_summary, recent_slice

    to_fold = prior_history[compacted_count:cutoff]
    fold_lines: list[str] = []
    if existing_summary:
        fold_lines.append(f"【既有摘要】\n{existing_summary}")
    fold_lines.append("【新增待压缩对话】")
    for m in to_fold:
        role_lbl = "用户" if m.get("role") == "user" else "助手"
        fold_lines.append(f"{role_lbl}：{str(m.get('content') or '')[:600]}")
    prompt = (
        "请将以下历史对话压缩为不超过 450 字的简体中文结构化摘要，保留已确认的事实、项目约束、"
        "待处理问题与用户偏好，省略寒暄和重复内容：\n\n" + "\n".join(fold_lines)
    )

    t0 = time.monotonic()
    try:
        comp_model = model_override or _create_openai_model(base_url, api_key, fast_model_name, timeout=25.0)
        comp_agent: Agent[None, str] = Agent(model=comp_model, instructions="你是严谨的对话摘要压缩助手。")
        res = await comp_agent.run(
            prompt,
            usage_limits=UsageLimits(request_limit=2, tool_calls_limit=0),
        )
        new_summary = str(res.output or "").strip()[:2000]
        if new_summary and deps.chat_store is not None and deps.thread_id:
            deps.chat_store.update_thread_summary(
                deps.thread_id,
                summary_text=new_summary,
                summary_msg_count=cutoff,
            )
            u = _usage_to_dict(res.usage)
            deps.chat_store.record_token_usage(
                account_id=deps.account_id,
                username=deps.username,
                project_id=deps.project_id,
                thread_id=deps.thread_id,
                model=fast_model_name,
                effort="fast",
                call_kind="compact",
                input_tokens=u["input_tokens"],
                output_tokens=u["output_tokens"],
                cached_tokens=u["cached_tokens"],
                total_tokens=u["total_tokens"],
                requests=u["requests"],
                tool_calls=0,
                latency_ms=int((time.monotonic() - t0) * 1000),
                status="ok",
            )
            return new_summary, recent_slice
    except Exception:
        pass
    return existing_summary, recent_slice


def resolve_agent_llm_config(storage: Any, *, requested_model: str = "", effort: str = "balanced") -> dict[str, Any]:
    cfg = {}
    if storage is not None:
        try:
            cfg = storage._load_settings().get("prompt_optimizer") or {}
        except Exception:
            cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}
    base_url = str(cfg.get("base_url") or "").strip()
    api_key = str(cfg.get("api_key") or "").strip()
    main_model = str(requested_model or cfg.get("model") or "gpt-4o-mini").strip()
    fast_model = str(cfg.get("fast_model") or "").strip() or main_model
    chosen_model = fast_model if effort == "fast" else main_model
    try:
        max_steps = max(1, min(20, int(cfg.get("max_tool_steps") or 8)))
    except (TypeError, ValueError):
        max_steps = 8
    return {
        "configured": bool(base_url and api_key),
        "base_url": base_url,
        "api_key": api_key,
        "model": chosen_model,
        "main_model": main_model,
        "fast_model": fast_model,
        "max_tool_steps": max_steps,
    }


def stream_workdesk_agent(
    *,
    deps: WorkdeskAgentDeps,
    thread: dict[str, Any],
    prior_history: list[dict[str, Any]],
    user_prompt: str,
    effort: str = "balanced",
    requested_model: str = "",
    project_context: str = "",
    model_override: Any = None,
) -> Iterator[dict[str, Any]]:
    """Bridge async PydanticAI streaming into a synchronous event iterator for ThreadingHTTPServer SSE."""
    llm_cfg = resolve_agent_llm_config(deps.storage, requested_model=requested_model, effort=effort)
    if model_override is None and not llm_cfg["configured"]:
        yield {"type": "not_configured", "model": llm_cfg["model"]}
        return

    ev_q: queue.Queue[dict[str, Any] | None] = queue.Queue()

    async def _runner() -> None:
        t0 = time.monotonic()
        chosen_model = llm_cfg["model"]
        usage_dict = _usage_to_dict(None)
        status = "ok"
        try:
            summary_txt, trimmed_history = await _compact_if_needed(
                deps=deps,
                thread=thread,
                prior_history=prior_history,
                base_url=llm_cfg["base_url"],
                api_key=llm_cfg["api_key"],
                fast_model_name=llm_cfg["fast_model"],
                model_override=model_override,
            )
            msg_history = _history_to_model_messages(trimmed_history, summary_text=summary_txt)
            instructions = _build_runtime_instructions(deps, effort=effort, project_context=project_context)
            model = model_override or _create_openai_model(
                llm_cfg["base_url"],
                llm_cfg["api_key"],
                chosen_model,
                timeout=60.0 if effort == "deep" else 40.0,
            )
            max_steps = llm_cfg["max_tool_steps"]
            limits = UsageLimits(
                request_limit=max_steps + 2,
                tool_calls_limit=max_steps,
            )

            chunks: list[str] = []
            had_text_before_tool = False
            needs_sep_before_next_text = False
            active_agent = _WORKDESK_AGENT if deps.project_id else _EPHEMERAL_AGENT
            run_instructions = instructions if deps.project_id else (
                "你是「zywoo工作节点」轻量助手，请使用简体中文直接、准确、简洁地回答用户问题。"
                + (" 请仔细思考并核对边界条件。" if effort == "deep" else (" 请尽量精炼回答。" if effort == "fast" else ""))
            )
            async with active_agent.iter(
                user_prompt,
                deps=deps,
                model=model,
                instructions=run_instructions,
                message_history=msg_history,
                usage_limits=limits,
            ) as agent_run:
                async for node in agent_run:
                    if Agent.is_model_request_node(node):
                        async with node.stream(agent_run.ctx) as req_stream:
                            async for ev in req_stream:
                                delta_txt = ""
                                if isinstance(ev, PartStartEvent) and isinstance(ev.part, TextPart):
                                    delta_txt = str(ev.part.content or "")
                                elif isinstance(ev, PartDeltaEvent) and isinstance(ev.delta, TextPartDelta):
                                    delta_txt = str(ev.delta.content_delta or "")
                                if delta_txt:
                                    if needs_sep_before_next_text:
                                        chunks.append("\n\n")
                                        ev_q.put({"type": "delta", "text": "\n\n"})
                                        needs_sep_before_next_text = False
                                    chunks.append(delta_txt)
                                    had_text_before_tool = True
                                    ev_q.put({"type": "delta", "text": delta_txt})
                    elif Agent.is_call_tools_node(node):
                        if had_text_before_tool:
                            needs_sep_before_next_text = True
                        async with node.stream(agent_run.ctx) as tool_stream:
                            async for ev in tool_stream:
                                if isinstance(ev, FunctionToolCallEvent):
                                    tname = str(getattr(ev.part, "tool_name", "") or "tool")
                                    ev_q.put({"type": "tool_start", "tool": tname})
                                elif isinstance(ev, FunctionToolResultEvent):
                                    part = getattr(ev, "part", None) or getattr(ev, "result", None)
                                    tname = str(getattr(part, "tool_name", "") or "tool")
                                    deps.tool_events.append({"kind": "tool_call", "tool": tname, "status": "done"})
                                    ev_q.put({"type": "tool_done", "tool": tname})

                res_out = str(getattr(agent_run.result, "output", "") or "") if agent_run.result is not None else ""
                final_text = "".join(chunks).strip() or res_out
                usage_dict = _usage_to_dict(agent_run.usage)

            latency_ms = int((time.monotonic() - t0) * 1000)
            if deps.chat_store is not None:
                deps.chat_store.record_token_usage(
                    account_id=deps.account_id,
                    username=deps.username,
                    project_id=deps.project_id,
                    thread_id=deps.thread_id,
                    model=chosen_model,
                    effort=effort,
                    call_kind="chat",
                    input_tokens=usage_dict["input_tokens"],
                    output_tokens=usage_dict["output_tokens"],
                    cached_tokens=usage_dict["cached_tokens"],
                    total_tokens=usage_dict["total_tokens"],
                    requests=usage_dict["requests"],
                    tool_calls=usage_dict["tool_calls"],
                    latency_ms=latency_ms,
                    status="ok",
                )
            ev_q.put({
                "type": "done",
                "text": final_text,
                "tool_calls": list(deps.tool_events),
                "usage": {**usage_dict, "latency_ms": latency_ms, "model": chosen_model},
            })
        except UsageLimitExceeded:
            status = "limit_exceeded"
            latency_ms = int((time.monotonic() - t0) * 1000)
            if deps.chat_store is not None:
                deps.chat_store.record_token_usage(
                    account_id=deps.account_id,
                    username=deps.username,
                    project_id=deps.project_id,
                    thread_id=deps.thread_id,
                    model=chosen_model,
                    effort=effort,
                    call_kind="chat",
                    latency_ms=latency_ms,
                    status=status,
                )
            ev_q.put({
                "type": "error",
                "code": "usage_limit",
                "error": "本轮工具调用次数已达防循环上限，已自动中止以防无效消耗。请缩小问题范围后重试。",
            })
        except Exception as exc:
            status = "error"
            latency_ms = int((time.monotonic() - t0) * 1000)
            if deps.chat_store is not None:
                deps.chat_store.record_token_usage(
                    account_id=deps.account_id,
                    username=deps.username,
                    project_id=deps.project_id,
                    thread_id=deps.thread_id,
                    model=chosen_model,
                    effort=effort,
                    call_kind="chat",
                    latency_ms=latency_ms,
                    status=status,
                )
            ev_q.put({"type": "error", "code": "upstream_error", "error": str(exc)[:300]})
        finally:
            ev_q.put(None)

    def _thread_target() -> None:
        asyncio.run(_runner())

    worker = threading.Thread(target=_thread_target, daemon=True)
    worker.start()
    while True:
        item = ev_q.get()
        if item is None:
            break
        yield item
    worker.join(timeout=2.0)


def run_workdesk_agent_sync(
    *,
    deps: WorkdeskAgentDeps,
    thread: dict[str, Any],
    prior_history: list[dict[str, Any]],
    user_prompt: str,
    effort: str = "balanced",
    requested_model: str = "",
    project_context: str = "",
    model_override: Any = None,
) -> dict[str, Any]:
    """Synchronous helper returning final text, tool_calls, usage, and status."""
    final_ev: dict[str, Any] = {"type": "error", "error": "未收到模型响应"}
    for ev in stream_workdesk_agent(
        deps=deps,
        thread=thread,
        prior_history=prior_history,
        user_prompt=user_prompt,
        effort=effort,
        requested_model=requested_model,
        project_context=project_context,
        model_override=model_override,
    ):
        if ev.get("type") in {"done", "error", "not_configured"}:
            final_ev = ev
    return final_ev
