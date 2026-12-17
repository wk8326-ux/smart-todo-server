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
from agent_sandbox import HAS_MONTY, execute_sandbox_data_script
from business_policy import capabilities, require as require_business
from business_service import BusinessService
from llm_failover import DEFAULT_COOLDOWN_MINUTES, LLM_CIRCUIT_BREAKER, is_channel_failure

import asyncio
import csv
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import queue
import re
import secrets
import sqlite3
import threading
import time
from typing import Any, Callable, Iterator, Literal

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
os.environ.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")

import httpx
try:
    from pydantic import BaseModel, Field
    from pydantic_ai import Agent, ModelRetry, RunContext
    from pydantic_ai.tools import ToolDefinition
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

    from agent_budget import BudgetedModel, DailyBudgetExceeded
    AI_RUNTIME_AVAILABLE = True
except ImportError:
    AI_RUNTIME_AVAILABLE = False

logger = logging.getLogger(__name__)

from domains.dashboard_stats import build_project_dashboard
from store.chat_store import VALID_MODULES as CHAT_VALID_MODULES
from store.net_guard import validate_outbound_url

COMPACT_TRIGGER_MSGS = 40
COMPACT_KEEP_RECENT = 14
COMPACT_TRIGGER_CHARS = 80000

_STATIC_SYSTEM_PROMPT = (
    "你是活动履约业务 Agent，使用简体中文回答，实时数据以工具返回为准，严禁编造人员、房间、时刻或执行结果。\n"
    "【高效读表】读 Excel/CSV 附件时，可先调 read_chat_attachment(mode='schema') 看表头与列分布，需要逐行核对时可直接按 limit（最高 500 行）一次读取所需列，无需反复小步拆页。\n"
    "【外部表对账与批量落库（两步 Staging）】核对附件/参考表与总表（含出票状态、航班/车次、日期差异及退票核查）时：第1步直接调 reconcile_table_with_master，后端会一次性完成全量姓名匹配与出票/行程差异核对并冻结 reconcile_job_id；若有同名冲突（ambiguous）先向用户确认，无冲突后如需批量落库，第2步调 apply_reconcile_job(reconcile_job_id=...) 由后端一次性写入。\n"
    "【审核护栏红线】任何写工具若返回 requires_review=True 或 status='pending_review'，说明已生成待审卡片，直接告知用户在对话卡片中点击「确认执行」即可，严禁拆成多个小批绕过人工审核阈值！\n"
    "【工具边界】总表写用 apply_reconcile_job / batch_upsert_master_guests_tool / upsert_master_guest_tool / remove_master_guest_tool（自定义列放 extra_fields）；设置住宿前置偏好（同住绑定、必须单住、指定大床/标间/套房）直接用 set_guest_room_preferences；导出「按夜在住统计+套房/大床房/标间房型拆分+同住合并单元格明细表」直接调用 generate_chat_file(filename='...', preset='room_demand_nightly')；**遇到任何其他复杂统计、多表交叉分析、附件数据加工或自定义样式/合并单元格 Excel 导出，必须使用 run_data_script 在 Monty 安全沙箱内写 Python 一次算完并调用 save_excel/save_text 导出（严禁手算上百人或手拼上百行 JSON rows）**；住宿/接送机/餐食排班写用 prepare_business_plan + execute_business_plan；无编辑权用 propose_change_request。\n"
    "【多段联程与跨天示例】中转/联程在 arr_flight / dep_flight 用 ' / ' 写全纯航班或车次号（勿混入日期），arr_time / arr_route 同步用 ' / ' 对应各段，arr_date / dep_date 填抵达或离开活动地的核心日期。\n"
    "  - 示例1（当日两段联程）：arr_date='2026-12-24', arr_flight='CN7139 / EU2795', arr_time='07:55-09:50 / 12:10-14:00', arr_route='北京首都-哈尔滨 / 哈尔滨-黑河'\n"
    "  - 示例2（隔夜中转，首程 12-19 飞中转地、次程 12-20 抵活动地）：arr_date='2026-12-20', arr_flight='CA8383 / MU5613', arr_time='12-19 07:40-09:25 / 12-20 08:00-10:25', arr_route='北京大兴-哈尔滨太平 / 哈尔滨太平-黑河'（按实际短日期写，不要写 (-1)）\n"
    "  - 示例3（返程隔夜中转，首程 12-27 离活动地、次程 12-28 抵目的地）：dep_date='2026-12-27', dep_flight='EU2796 / CA1644', dep_time='12-27 14:40-16:00 / 12-28 08:30-10:30', dep_route='黑河-哈尔滨 / 哈尔滨-北京首都'\n"
    "  - 示例4（单程跨夜红眼/卧铺）：arr_date='2026-12-24', arr_flight='K7033', arr_time='20:20-06:51(+1)', arr_route='哈尔滨-黑河'\n"
    "【输出结构化规范（强制）】严禁输出大段无分层纯文本！回复必须结构清晰、易扫读：(1) 首句先给核心结论或执行结果；(2) 超过 2 个要点或步骤时，使用 Markdown 小标题（###）与短项目符号（-）分段，每段不超过 2–3 句；(3) 涉及多人/多航班/对照数据时优先用紧凑 Markdown 表格呈现；(4) 关键数字、人名、航班号、状态结论用 **加粗** 突出；(5) 若需用户确认或下一步行动，末尾单独一行给明确指引。\n"
    "【典型范例】\n"
    "1. 附件对账打标：reconcile_table_with_master -> 无冲突 -> apply_reconcile_job(reconcile_job_id, set_extra_fields={'出票状态':'已出票'}) -> 若返回 pending_review 则提示用户点卡片确认。\n"
    "2. 核对出票/行程差异：直接调 reconcile_table_with_master(source='attachment', sheet=...) -> 直接读取 ticket_and_trip_audit 中的四类差异清单呈现给用户，无需手动翻页拼接。\n"
    "3. 断点续传：若上一轮有【已保留本轮中断前进度】，用户回复「继续」时直接承接未完成步骤，不重复已落库批次。\n"
    "4. 统计与导出分工：按夜住宿房型需求统计及同住合并单元格明细 → 直接调 generate_chat_file(filename=..., preset='room_demand_nightly')；短文本或 ≤20 行简单小表 → generate_chat_file；其他任意多维交叉统计、附件加工或自定义样式/合并单元格 Excel → 一步直调 run_data_script（沙箱内直接调 get_guests / read_attachment_table / save_excel 完成）。"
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
    cancel_event: threading.Event = field(default_factory=threading.Event)
    thread_attachments: list[dict[str, Any]] = field(default_factory=list)
    tool_dedup_cache: dict[str, int] = field(default_factory=dict)


def _check_read_dedup(deps: WorkdeskAgentDeps, tool_name: str, args_obj: dict[str, Any]) -> dict[str, Any] | None:
    """Observability-only read call tracker (never blocks legitimate model re-reads)."""
    try:
        sig = f"{tool_name}:{json.dumps(args_obj, ensure_ascii=False, sort_keys=True)}"
        deps.tool_dedup_cache[sig] = deps.tool_dedup_cache.get(sig, 0) + 1
    except Exception:
        pass
    return None


def _now_as_of() -> str:
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")


_TOOL_CLEAR_KEEP_RECENT = 2
_TOOL_CLEAR_THRESHOLD_CHARS = 600
_TOOL_TURN_HIGH_WATER_CHARS = 120_000
_TOOL_PAYLOAD_CAP_CHARS = 80_000
_PRESERVE_SUMMARY_KEYS = (
    "status", "module", "group_by", "reconcile_job_id", "plan_id", "plan_status",
    "requires_review", "total_matched", "total_active_guests", "staff_count",
    "client_count", "applied_count", "updated_count", "skipped_count",
    "board_counts", "error", "message", "filename", "total_rows",
)


def _summarize_tool_return_content(content: Any) -> Any:
    """Compress bulky historical ToolReturnPart payloads while preserving critical handles & counts."""
    try:
        raw = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    except Exception:
        raw = str(content)
    if len(raw) <= _TOOL_CLEAR_THRESHOLD_CHARS:
        return content

    parsed = content
    if isinstance(content, str):
        try:
            parsed = json.loads(content)
        except Exception:
            parsed = None

    if isinstance(parsed, dict):
        compact: dict[str, Any] = {}
        for k in _PRESERVE_SUMMARY_KEYS:
            if k in parsed and parsed[k] not in (None, "", [], {}):
                compact[k] = parsed[k]
        plan_obj = parsed.get("plan")
        if isinstance(plan_obj, dict):
            if plan_obj.get("id") and "plan_id" not in compact:
                compact["plan_id"] = plan_obj.get("id")
            if plan_obj.get("status") and "plan_status" not in compact:
                compact["plan_status"] = plan_obj.get("status")
            if isinstance(plan_obj.get("board_counts"), dict) and "board_counts" not in compact:
                compact["board_counts"] = plan_obj["board_counts"]
        compact["_pruned"] = True
        compact["_note"] = f"历史工具返回已自动压缩（原长 {len(raw)} 字符）；如需完整明细请按条件重新查询。"
        return compact if not isinstance(content, str) else json.dumps(compact, ensure_ascii=False)

    return f"{raw[:240]}... [历史工具返回已自动压缩，原长 {len(raw)} 字符]"


def _prune_stale_tool_returns(messages: list[Any]) -> list[Any]:
    """PydanticAI history_processor: Keep all same-turn tool returns intact (KV-cache friendly);
    only compress oldest bulky tool returns when cumulative tool payload exceeds high-water safety valve."""
    from dataclasses import is_dataclass, replace as dc_replace

    def _part_char_len(content: Any) -> int:
        if content is None:
            return 0
        if isinstance(content, str):
            return len(content)
        try:
            return len(json.dumps(content, ensure_ascii=False))
        except Exception:
            return len(str(content))

    tool_msg_sizes: list[tuple[int, int]] = []
    total_tool_chars = 0
    for idx, msg in enumerate(messages):
        parts = getattr(msg, "parts", None) or []
        msg_tool_chars = 0
        has_tool = False
        for p in parts:
            if getattr(p, "part_kind", "") == "tool-return":
                has_tool = True
                msg_tool_chars += _part_char_len(getattr(p, "content", None))
        if has_tool:
            tool_msg_sizes.append((idx, msg_tool_chars))
            total_tool_chars += msg_tool_chars

    if total_tool_chars <= _TOOL_TURN_HIGH_WATER_CHARS or len(tool_msg_sizes) <= _TOOL_CLEAR_KEEP_RECENT:
        return messages

    # Prune only the oldest tool-return messages until under high-water mark (never touch most recent turns)
    prune_set: set[int] = set()
    remaining_chars = total_tool_chars
    for idx, sz in tool_msg_sizes[:-_TOOL_CLEAR_KEEP_RECENT]:
        if remaining_chars <= _TOOL_TURN_HIGH_WATER_CHARS:
            break
        if sz > _TOOL_CLEAR_THRESHOLD_CHARS:
            prune_set.add(idx)
            remaining_chars -= max(0, sz - 320)

    if not prune_set:
        return messages

    out: list[Any] = []
    for idx, msg in enumerate(messages):
        if idx not in prune_set:
            out.append(msg)
            continue
        parts = list(getattr(msg, "parts", None) or [])
        new_parts = []
        changed = False
        for p in parts:
            if getattr(p, "part_kind", "") == "tool-return":
                orig_content = getattr(p, "content", None)
                new_content = _summarize_tool_return_content(orig_content)
                if new_content is not orig_content:
                    changed = True
                    if is_dataclass(p):
                        p = dc_replace(p, content=new_content)
                    else:
                        p = dict(p, content=new_content) if isinstance(p, dict) else p
            new_parts.append(p)
        if changed and is_dataclass(msg):
            out.append(dc_replace(msg, parts=new_parts))
        else:
            out.append(msg)
    return out


def _cap_tool_payload(res: dict[str, Any], *, max_chars: int = _TOOL_PAYLOAD_CAP_CHARS, hint: str = "请缩小筛选条件或分页查询") -> dict[str, Any]:
    """Hard byte/char ceiling for read-only tool payloads to protect context window."""
    if not isinstance(res, dict):
        return res
    try:
        raw = json.dumps(res, ensure_ascii=False)
    except Exception:
        return res
    if len(raw) <= max_chars:
        return res

    capped = dict(res)
    for list_key in ("rows", "matches", "guests", "batches", "tables", "rooms", "stays", "arrival_flights", "departure_flights"):
        val = capped.get(list_key)
        if isinstance(val, list) and len(val) > 10:
            while len(val) > 5:
                val = val[: max(5, len(val) // 2)]
                capped[list_key] = val
                capped["truncated"] = True
                capped["truncation_hint"] = f"返回体超出 {max_chars} 字符上限已自动截断，{hint}"
                if len(json.dumps(capped, ensure_ascii=False)) <= max_chars:
                    return capped
    capped["truncated"] = True
    capped["truncation_hint"] = f"返回体超出 {max_chars} 字符上限，{hint}"
    return capped


def _raise_recoverable_retry(message: str) -> dict[str, Any]:
    """Raise ModelRetry for self-healing parameter corrections when running under PydanticAI."""
    if AI_RUNTIME_AVAILABLE:
        raise ModelRetry(message)
    return {"error": message}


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
    perms = deps.account.get("permissions") or {}
    if subtab in {'master','trips','rooms','transfers','meals'}:
        own = [action for action in capabilities(deps.account,is_admin=deps.is_admin)['actions'] if action.startswith(subtab+'.')]
        if perms.get(subtab) == 'edit' and own:
            return 'edit'
        return 'edit' if any(not action.endswith('.read') for action in own) else ('read' if own else 'none')
    if deps.is_admin and not deps.account.get("system_only"):
        return "edit"
    val = str(perms.get(subtab) or "none").strip().lower()
    return val if val in {"none", "read", "edit"} else "none"


def _allowed_hotel_set(deps: WorkdeskAgentDeps) -> set[str]:
    return {str(x).strip() for x in (deps.account.get("allowed_hotels") or []) if str(x).strip()}


def _ensure_active(deps: WorkdeskAgentDeps) -> None:
    if deps.cancel_event.is_set():
        raise RuntimeError("Agent run cancelled")


def _resolve_project_id(deps: WorkdeskAgentDeps, requested_pid: str) -> tuple[str, str | None]:
    _ensure_active(deps)
    try:
        deps.account, deps.is_admin = BusinessService(deps.storage)._actor(deps.account, deps.is_admin)
        if deps.account.get('id'):
            deps.ai_access = str(deps.account.get('ai_access') or 'read')
    except PermissionError as exc:
        return '', str(exc)
    req_pid = str(requested_pid or "").strip()
    bound_pid = str(deps.project_id or "").strip()
    pid = req_pid or bound_pid
    if not pid:
        return "", "未指定项目 ID（请在项目对话中提问，或说明具体项目）"
    if hasattr(deps.storage, "get_task"):
        try:
            if deps.storage.get_task(pid) is None:
                if bound_pid and bound_pid != pid and deps.storage.get_task(bound_pid) is not None:
                    pid = bound_pid
                else:
                    return "", f"未找到项目 ID：{pid}（请检查项目 ID 是否正确）"
        except Exception:
            pass
    if not (deps.is_admin and not deps.account.get('system_only')):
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
    if allowed_hotels:
        gids = {str(g.get('guest_id') or '') for g in guests}
        rids = {str(r.get('room_id') or '') for r in rooms}
        out['room_stays'] = [s for s in board.get('room_stays') or [] if str(s.get('room_id')) in rids]
        out['trips'] = [t for t in board.get('trips') or [] if str(t.get('guest_id')) in gids]
        out['hotels_config'] = [h for h in board.get('hotels_config') or [] if str(h.get('id')) in allowed_hotels]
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




MAX_CHAT_ATTACHMENT_BYTES = 15 * 1024 * 1024
_CHAT_TABLE_EXTS = {".xlsx", ".xlsm", ".xls", ".csv"}
_CHAT_TEXT_EXTS = {".txt", ".md", ".json", ".log", ".tsv", ".yaml", ".yml", ".xml", ".html", ".htm", ".ini", ".conf"}
_STAGE_ID_RE = re.compile(r"^stg_[a-f0-9]{6,24}$")


def _mask_text_pii(text: str) -> str:
    if not text:
        return ""
    masked = re.sub(r"(?<!\d)(\d{3})\d{11}(\d{3}[\dXx])(?!\d)", r"\1***********\2", text)
    masked = re.sub(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)", r"\1****\2", masked)
    return masked


def _resolve_safe_chat_attachment_path(storage: Any, att: dict[str, Any]) -> Path | None:
    if storage is None or not isinstance(att, dict):
        return None
    staging_root = getattr(storage, "staging_dir", None)
    if staging_root is None:
        data_dir = getattr(storage, "data_dir", None)
        if data_dir is not None:
            staging_root = Path(data_dir) / "staging"
    if staging_root is None:
        return None
    try:
        root = Path(staging_root).resolve()
    except Exception:
        return None
    if not root.exists():
        return None

    stage_id = str(att.get("stage_id") or "").strip()
    if stage_id and _STAGE_ID_RE.match(stage_id):
        ext = str(att.get("ext") or "").strip().lower()
        if ext and not ext.startswith("."):
            ext = f".{ext}"
        if ext and re.fullmatch(r"\.[a-z0-9]{1,10}", ext):
            cand = (root / f"{stage_id}{ext}").resolve()
            if cand.is_relative_to(root) and cand.exists() and cand.is_file():
                return cand
        for cand in sorted(root.glob(f"{stage_id}.*")):
            try:
                rc = cand.resolve()
                if rc.is_relative_to(root) and rc.is_file():
                    return rc
            except Exception:
                continue

    raw_path = str(att.get("stage_path") or att.get("path") or "").strip()
    if raw_path:
        try:
            p = Path(raw_path).resolve()
            if p.is_relative_to(root) and p.exists() and p.is_file():
                return p
        except Exception:
            pass
    return None


def _read_docx_text(file_path: Path, max_chars: int = 120000) -> str:
    import zipfile
    import defusedxml.ElementTree as ET
    chunks: list[str] = []
    total = 0
    with zipfile.ZipFile(file_path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        if tag == "p":
            txt = "".join(t.text or "" for t in el.iter() if t.tag.split("}")[-1] == "t").strip()
            if txt:
                chunks.append(txt)
                total += len(txt) + 1
                if total >= max_chars:
                    break
    return "\n".join(chunks)[:max_chars]


def _read_pdf_text(file_path: Path, max_chars: int = 120000) -> str:
    try:
        from pypdf import PdfReader
    except Exception:
        return ""
    reader = PdfReader(str(file_path))
    chunks: list[str] = []
    total = 0
    for idx, page in enumerate(reader.pages[:50]):
        txt = (page.extract_text() or "").strip()
        if txt:
            part = f"[第{idx + 1}页]\n{txt}"
            chunks.append(part)
            total += len(part) + 1
            if total >= max_chars:
                break
    return "\n\n".join(chunks)[:max_chars]


def _read_chat_attachment_content(
    file_path: Path,
    display_name: str,
    *,
    query: str = "",
    sheet: str = "",
    mode: str = "rows",
    columns: list[str] | None = None,
    offset: int = 0,
    limit: int = 30,
) -> dict[str, Any]:
    size = file_path.stat().st_size
    if size <= 0 or size > MAX_CHAT_ATTACHMENT_BYTES:
        return {"name": display_name, "error": "附件为空或超过 15MB 限制"}
    ext = (Path(display_name).suffix or file_path.suffix).lower()
    off = max(0, int(offset or 0))
    lim = max(1, min(int(limit or 30), 500))

    if ext in _CHAT_TABLE_EXTS:
        from tabular_reader import read_tables
        headers, records = read_tables(file_path, filename=display_name or file_path.name, max_rows=2000, strict_formulas=False, all_sheets=True)
        sheets: list[str] = []
        for rec in records:
            sh = str(rec.get("__sheet__") or "")
            if sh and sh not in sheets:
                sheets.append(sh)
        sh_filter = str(sheet or "").strip().lower()
        q_tokens = [tok for tok in re.split(r"\s+", str(query or "").strip().lower()) if tok]
        filtered: list[dict[str, str]] = []
        for rec in records:
            if sh_filter and sh_filter not in str(rec.get("__sheet__") or "").lower():
                continue
            if q_tokens:
                hay = " ".join(str(v or "") for k, v in rec.items() if not str(k).startswith("__")).lower()
                if not all(tok in hay for tok in q_tokens):
                    continue
            filtered.append(rec)
        mode_l = str(mode or "rows").strip().lower()
        if mode_l == "schema":
            distinct_summary: dict[str, dict[str, int]] = {}
            for col in headers[:30]:
                counts: dict[str, int] = {}
                too_many = False
                for r in filtered:
                    val = str(r.get(col) or "").strip()
                    if not val:
                        continue
                    val_m = re.sub(r"\b1[3-9]\d{9}\b", "1**********", val)[:40]
                    counts[val_m] = counts.get(val_m, 0) + 1
                    if len(counts) > 20:
                        too_many = True
                        break
                if counts and not too_many and len(counts) < max(2, len(filtered)):
                    distinct_summary[col] = dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:20])
            samples: list[dict[str, str]] = []
            for rec in filtered[:3]:
                clean_rec = {k: v for k, v in rec.items() if not str(k).startswith("__") and str(v or "").strip()}
                masked_rec, _, _ = _mask_ref_row(clean_rec)
                if rec.get("__row__"):
                    masked_rec["__row__"] = str(rec["__row__"])
                samples.append(masked_rec)
            return {
                "name": display_name,
                "kind": "table_schema",
                "size": size,
                "sheets": sheets,
                "headers": headers,
                "total_rows": len(records),
                "matched_rows": len(filtered),
                "column_distinct_summary": distinct_summary,
                "sample_rows": samples,
                "hint": "已返回表结构与低基数列统计。如需明细请传 columns=[所需列] 投影查询；如需与总表对账请直接调用 reconcile_table_with_master。",
            }

        proj_cols = [str(c).strip() for c in (columns or []) if str(c).strip()]
        proj_set = set(proj_cols)
        sliced = filtered[off : off + lim]
        out_rows: list[dict[str, str]] = []
        for rec in sliced:
            clean_rec = {
                k: v for k, v in rec.items()
                if not str(k).startswith("__") and str(v or "").strip() and (not proj_set or str(k) in proj_set)
            }
            masked_rec, _, _ = _mask_ref_row(clean_rec)
            if rec.get("__sheet__"):
                masked_rec["__sheet__"] = str(rec["__sheet__"])
            if rec.get("__row__"):
                masked_rec["__row__"] = str(rec["__row__"])
            out_rows.append(masked_rec)
        return {
            "name": display_name,
            "kind": "table",
            "size": size,
            "sheets": sheets,
            "headers": headers,
            "projected_columns": proj_cols if proj_cols else None,
            "total_rows": len(records),
            "matched_rows": len(filtered),
            "offset": off,
            "showing": len(out_rows),
            "has_more": (off + len(out_rows)) < len(filtered),
            "next_offset": (off + len(out_rows)) if (off + len(out_rows)) < len(filtered) else None,
            "rows": out_rows,
        }

    text_content = ""
    kind = "text"
    if ext == ".docx":
        kind = "docx"
        text_content = _read_docx_text(file_path)
    elif ext == ".pdf":
        kind = "pdf"
        text_content = _read_pdf_text(file_path)
    elif ext in _CHAT_TEXT_EXTS:
        raw = file_path.read_bytes()
        for enc in ("utf-8-sig", "gb18030", "utf-16"):
            try:
                text_content = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
    else:
        return {
            "name": display_name,
            "kind": "binary",
            "size": size,
            "supported": False,
            "note": f"附件格式 {ext or '未知'} 暂不支持直接文本解析（支持 .xls/.xlsx/.xlsm/.csv/.docx/.pdf/.txt/.md/.json）",
        }

    masked_txt = _mask_text_pii(text_content)
    q = str(query or "").strip().lower()
    if q:
        lines = [ln for ln in masked_txt.splitlines() if q in ln.lower()]
        sliced_lines = lines[off : off + lim]
        return {
            "name": display_name,
            "kind": kind,
            "size": size,
            "total_chars": len(masked_txt),
            "matched_lines": len(lines),
            "offset": off,
            "has_more": (off + len(sliced_lines)) < len(lines),
            "content": "\n".join(sliced_lines)[:30000],
        }
    char_limit = min(max(lim * 200, 2000), 10000)
    chunk = masked_txt[off : off + char_limit]
    return {
        "name": display_name,
        "kind": kind,
        "size": size,
        "total_chars": len(masked_txt),
        "offset": off,
        "has_more": (off + len(chunk)) < len(masked_txt),
        "content": chunk,
    }


def build_chat_attachment_prompt_context(storage: Any, attachments: list[dict[str, Any]]) -> str:
    """Build a compact, model-readable preview of chat-uploaded attachments."""
    if not attachments:
        return ""
    blocks: list[str] = []
    budget = 2800
    used = 0
    for att in attachments[:5]:
        if not isinstance(att, dict):
            continue
        aname = str(att.get("name") or "未命名附件").strip()
        fpath = _resolve_safe_chat_attachment_path(storage, att)
        if fpath is None:
            blocks.append(f"[附件: {aname}（未能定位暂存文件，请重新上传后再试）]")
            continue
        try:
            info = _read_chat_attachment_content(fpath, aname, limit=8)
        except Exception as exc:
            blocks.append(f"[附件: {aname}（解析失败：{exc}）]")
            continue
        if info.get("error"):
            blocks.append(f"[附件: {aname}（{info['error']}）]")
            continue
        if info.get("kind") == "table":
            hdrs = ", ".join(info.get("headers") or [])
            shs = ", ".join(info.get("sheets") or [])
            lines = [
                f"[对话附件: {aname} | 表格 | 工作表: {shs or 'Sheet1'} | 共 {info.get('total_rows', 0)} 行]",
                f"列名: {hdrs}",
            ]
            for r in (info.get("rows") or [])[:8]:
                compact = {k: v for k, v in r.items() if not str(k).startswith("__")}
                row_s = json.dumps(compact, ensure_ascii=False)
                if used + len(row_s) < budget:
                    lines.append(f"  第{r.get('__row__', '?')}行: {row_s}")
                    used += len(row_s)
            if info.get("has_more"):
                lines.append("（以上为前几行预览；请调用 read_chat_attachment 按关键词检索或分页读取全部行）")
            blocks.append("\n".join(lines))
        elif info.get("kind") in {"text", "docx", "pdf"}:
            preview = str(info.get("content") or "")[: max(400, min(1200, budget - used))]
            used += len(preview)
            more_hint = "\n（内容较长，可调用 read_chat_attachment 继续检索或翻页）" if info.get("has_more") else ""
            blocks.append(f"[对话附件: {aname} | {info['kind']} | 共 {info.get('total_chars', 0)} 字]\n{preview}{more_hint}")
        else:
            blocks.append(f"[对话附件: {aname}（{info.get('note') or '暂不支持直接解析'}）]")
    return "\n\n".join(blocks)


def _collect_thread_attachments(deps: WorkdeskAgentDeps) -> list[dict[str, Any]]:
    raw_list: list[dict[str, Any]] = []
    if deps.thread_attachments:
        raw_list.extend(a for a in deps.thread_attachments if isinstance(a, dict))
    if deps.chat_store is not None and deps.thread_id:
        try:
            msgs = deps.chat_store.list_messages(deps.thread_id, owner_account_id=deps.account_id, limit=60) or []
            for m in reversed(msgs):
                for a in (m.get("attachments") or []):
                    if isinstance(a, dict):
                        raw_list.append(a)
        except Exception:
            pass
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for a in raw_list:
        key = str(a.get("stage_id") or a.get("stage_path") or a.get("path") or a.get("name") or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        fpath = _resolve_safe_chat_attachment_path(deps.storage, a)
        out.append({
            "name": str(a.get("name") or (fpath.name if fpath else "附件")),
            "stage_id": str(a.get("stage_id") or ""),
            "size": int(a.get("size") or (fpath.stat().st_size if fpath else 0)),
            "path": fpath,
        })
    return out


def _read_chat_attachment_tool_impl(
    deps: WorkdeskAgentDeps,
    *,
    filename: str = "",
    query: str = "",
    sheet: str = "",
    mode: str = "rows",
    columns: list[str] | None = None,
    offset: int = 0,
    limit: int = 30,
) -> dict[str, Any]:
    _ensure_active(deps)
    atts = _collect_thread_attachments(deps)
    if not atts:
        return {"attachments": [], "note": "当前对话中尚未上传任何附件。"}
    fname = str(filename or "").strip().lower()
    target = None
    if fname:
        target = next((a for a in atts if fname in a["name"].lower() or (a["stage_id"] and fname == a["stage_id"].lower())), None)
    if target is None:
        target = atts[0]
    fpath: Path | None = target.get("path")
    if fpath is None:
        return {
            "attachments": [{"name": a["name"], "available": bool(a.get("path"))} for a in atts],
            "error": f"附件「{target['name']}」的暂存文件不存在或已清理，请重新上传。",
        }
    try:
        res = _read_chat_attachment_content(
            fpath,
            target["name"],
            query=query,
            sheet=sheet,
            mode=mode,
            columns=columns,
            offset=offset,
            limit=limit,
        )
        res["available_attachments"] = [{"name": a["name"], "available": bool(a.get("path"))} for a in atts]
        return res
    except Exception as exc:
        return {
            "name": target["name"],
            "error": f"读取附件失败：{exc}",
            "available_attachments": [{"name": a["name"], "available": bool(a.get("path"))} for a in atts],
        }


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
    from tabular_reader import read_tables
    return read_tables(file_path, max_rows=max_rows)


def _extract_standard_fields_from_ref_row(rec: dict[str, str], table_meta: dict[str, Any]) -> dict[str, Any]:
    name = ""
    dept = ""
    gender = ""
    mobile = ""
    id_card = ""
    for k, v in rec.items():
        val = str(v or "").strip()
        if not val or val.startswith("[未计算公式") or str(k).startswith("__"):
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
    explicit_staff = next((str(v).strip().lower() in {'1','true','yes','是','员工','工作人员'} for k,v in rec.items() if str(k).strip() in {'是否工作人员','是否员工','is_staff'} and str(v).strip() and not str(v).startswith('[未计算公式')), None)
    is_staff_table = explicit_staff if explicit_staff is not None else any(tok in tbl_text for tok in ("工作人员", "员工", "内部", "staff"))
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
            # Formula provenance and notes can embed identifiers inside longer strings.
            val = re.sub(r'(?<!\d)(\d{3})\d{11}(\d{3}[\dXx])(?!\d)', r'\1***********\2', val)
            masked[k] = re.sub(r'(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)', r'\1****\2', val)
    return masked, has_mobile, has_id_card


def _search_reference_table_rows(
    storage: Any,
    project_id: str,
    *,
    query: str = "",
    table_name: str = "",
    names: list[str] | None = None,
    offset: int = 0,
    limit: int = 50,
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
    name_set = {str(n or "").strip().lower() for n in (names or []) if str(n or "").strip()}
    off = max(0, int(offset or 0))
    lim = max(1, min(int(limit or 30), 500))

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
        info["truncated"] = any(r.get('__truncated__') for r in records)
        info["formula_note"] = '公式表达式与缓存状态可见；无缓存不会推算结果，也不会用作身份匹配'
        table_summaries.append(info)
        for rec in records:
            std = _extract_standard_fields_from_ref_row(rec, tbl)
            row_name_low = str(std.get("name") or "").strip().lower()
            if name_set:
                if row_name_low not in name_set:
                    continue
            elif exact_name:
                if not q or row_name_low != q:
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
    sliced = matches[off : off + lim]
    return {
        "tables": table_summaries,
        "total_matched": len(matches),
        "offset": off,
        "showing": len(sliced),
        "has_more": (off + len(sliced)) < len(matches),
        "next_offset": (off + len(sliced)) if (off + len(sliced)) < len(matches) else None,
        "matches": sliced,
    }


def _submit_agent_plan(deps, pid, kind, data, notification_mode='notify'):
    if deps.ai_access != 'propose':
        raise PermissionError('当前账号 AI 为只读模式')
    _ensure_active(deps)
    service = BusinessService(deps.storage)
    plan = service.prepare(pid, kind, data, account=deps.account, is_admin=deps.is_admin, notification_mode=notification_mode, origin='agent')
    if not plan['requires_review']:
        _ensure_active(deps)
        plan = service.execute(pid, plan['id'], account=deps.account, is_admin=deps.is_admin)
    row_cnt = len(data.get('rows') or []) if isinstance(data, dict) and isinstance(data.get('rows'), list) else (1 if isinstance(data, dict) and data.get('guest') else 0)
    deps.tool_events.append({
        'kind': 'business_plan',
        'plan_id': plan['id'],
        'project_id': pid,
        'plan_kind': kind,
        'status': plan['status'],
        'requires_review': bool(plan.get('requires_review')),
        'row_count': row_cnt,
        'summary': plan.get('review_reasons') or [],
    })
    res_out = {
        'plan': plan,
        'requires_review': bool(plan.get('requires_review')),
        'review_reasons': list(plan.get('review_reasons') or []),
        'as_of': _now_as_of(),
        'message': '已执行并同步' if plan['status'] == 'applied' else '已生成具体计划，请在协同流人工审核；尚未执行业务修改',
    }
    if plan['status'] == 'applied':
        res_out['tip'] = '以上变更已实时落库，直接向用户汇报即可，无需再调用 search_guests 复查。'
    if isinstance(plan.get('board_counts'), dict):
        res_out['board_counts'] = plan['board_counts']
    return res_out




def _parse_extra_fields(raw_val: Any) -> dict[str, str]:
    if isinstance(raw_val, dict):
        return {str(k).strip(): str(v or "").strip() for k, v in raw_val.items() if str(k).strip() and str(v or "").strip()}
    if isinstance(raw_val, str) and raw_val.strip():
        try:
            obj = json.loads(raw_val)
            if isinstance(obj, dict):
                return {str(k).strip(): str(v or "").strip() for k, v in obj.items() if str(k).strip() and str(v or "").strip()}
        except Exception:
            pass
    return {}


def _detect_name_value(rec: dict[str, str]) -> tuple[str, str, str]:
    """Extract (name, dept, phone_digits) from a tabular row (supports ticketing/OA headers)."""
    name = ""
    dept = ""
    phone = ""
    for k, v in rec.items():
        if str(k).startswith("__"):
            continue
        val = str(v or "").strip()
        if not val or val.startswith("[未计算公式"):
            continue
        kl = str(k or "").strip()
        if not name and (
            _REF_NAME_RE.match(kl)
            or any(tok in kl for tok in ("姓名", "乘客", "旅客", "乘机人", "乘车人", "持票人", "人员名称", "嘉宾"))
        ):
            name = re.sub(r"\s+", "", val)
        elif not dept and _REF_DEPT_RE.search(kl):
            dept = val
        elif not phone and _REF_PHONE_RE.search(kl):
            phone = re.sub(r"\D+", "", val)
    return name, dept, phone


def _compact_table_fields(fields: dict[str, Any], *, drop_name: str = "", drop_dept: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in (fields or {}).items():
        ks = str(k or "").strip()
        vs = str(v or "").strip()
        if not ks or not vs:
            continue
        if drop_name and re.sub(r"\s+", "", vs) == drop_name and _REF_NAME_RE.search(ks.lower()):
            continue
        if drop_dept and vs == drop_dept and _REF_DEPT_RE.search(ks.lower()):
            continue
        out[ks] = vs[:60] + ("…" if len(vs) > 60 else "")
    return out



_TICKET_CODE_COL_RE = re.compile(r"(航班号?|车次|班次|flight|train)", re.I)
_TICKET_DATE_COL_RE = re.compile(r"(出发日期|起飞日期|乘车日期|起飞时间|出发时间|乘车时间|日期|date)", re.I)
_TICKET_ROUTE_COL_RE = re.compile(r"(行程|航程|路线|区段|route)", re.I)
_TICKET_ORDER_TYPE_COL_RE = re.compile(r"(订单类型|票务状态|出票状态|状态|order_type)", re.I)
_TICKET_REFUND_FEE_COL_RE = re.compile(r"(退票费|退票金额|refund)", re.I)
_TRANSPORT_CODE_TOKEN_RE = re.compile(r"\b([A-Z0-9]{2}\d{2,4}|[GDCZTKYL]\d{1,4})\b", re.I)
_DATE_MMDD_RE = re.compile(r"(?:20\d{2}[-/.])?(\d{1,2})[-/.](\d{1,2})")


def _norm_mmdd(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    m = _DATE_MMDD_RE.search(s)
    if not m:
        return ""
    return f"{int(m.group(1)):02d}-{int(m.group(2)):02d}"


def _extract_transport_codes(raw: Any) -> list[str]:
    s = str(raw or "").upper().strip()
    if not s:
        return []
    out: list[str] = []
    for m in _TRANSPORT_CODE_TOKEN_RE.findall(s):
        tok = m.upper()
        if tok not in out:
            out.append(tok)
    return out


def _is_marked_ticketed(extra: dict[str, Any], direction: str) -> tuple[bool, str]:
    if not isinstance(extra, dict) or not extra:
        return False, ""
    dir_keys = ("去程出票", "来程出票", "到达出票") if direction == "arrival" else ("返程出票", "离开出票")
    for dk in dir_keys:
        v = str(extra.get(dk) or "").strip()
        if v:
            return ("已出票" in v or v in {"是", "已出", "Y", "y", "true", "1"}), f"{dk}={v}"
    for gk in ("出票状态", "机票状态"):
        v = str(extra.get(gk) or "").strip()
        if v:
            if direction == "arrival" and ("去程" in v or ("返程" not in v and "已出票" in v)):
                return ("已出票" in v), f"{gk}={v}"
            if direction == "departure" and ("返程" in v or ("去程" not in v and "已出票" in v)):
                return ("已出票" in v), f"{gk}={v}"
    return False, ""


def _build_reconcile_ticket_and_trip_audit(
    *,
    headers: list[str],
    matched_row_records: dict[str, list[dict[str, Any]]],
    master_guests: list[dict[str, Any]],
    trips: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Deterministically compare table ticket/flight rows against Master Table trips & ticketed flags."""
    has_code_col = any(_TICKET_CODE_COL_RE.search(str(h or "")) for h in headers)
    has_route_col = any(_TICKET_ROUTE_COL_RE.search(str(h or "")) for h in headers)
    if not (has_code_col or has_route_col):
        return None

    trips_by_gid: dict[str, dict[str, dict[str, Any]]] = {}
    for tr in trips or []:
        if str(tr.get("status") or "active") == "cancelled":
            continue
        gid = str(tr.get("guest_id") or "").strip()
        if not gid:
            continue
        d = "departure" if str(tr.get("direction") or "arrival") == "departure" else "arrival"
        trips_by_gid.setdefault(gid, {})[d] = tr

    guest_by_gid = {str(g.get("guest_id") or ""): g for g in master_guests}

    in_table_not_marked: list[dict[str, Any]] = []
    marked_not_in_table: list[dict[str, Any]] = []
    trip_mismatches: list[dict[str, Any]] = []
    refund_rows: list[dict[str, Any]] = []

    active_table_legs: dict[tuple[str, str], list[dict[str, Any]]] = {}

    for gid, raw_rows in matched_row_records.items():
        g = guest_by_gid.get(gid) or {}
        g_name = str(g.get("name") or "")
        g_dept = str(g.get("dept") or "")
        g_trips = trips_by_gid.get(gid) or {}
        arr_tr = g_trips.get("arrival") or {}
        dep_tr = g_trips.get("departure") or {}
        arr_codes = set(_extract_transport_codes(arr_tr.get("transport_no")))
        dep_codes = set(_extract_transport_codes(dep_tr.get("transport_no")))
        arr_mmdd = _norm_mmdd(arr_tr.get("trip_date"))
        dep_mmdd = _norm_mmdd(dep_tr.get("trip_date"))

        for rec_info in raw_rows:
            fields = rec_info.get("fields") or {}
            row_no = rec_info.get("table_row") or ""
            codes: list[str] = []
            date_mmdd = ""
            date_raw = ""
            route_val = ""
            order_type = ""
            refund_fee = ""
            for k, v in fields.items():
                ks = str(k or "").strip()
                vs = str(v or "").strip()
                if not vs:
                    continue
                if _TICKET_CODE_COL_RE.search(ks):
                    for c in _extract_transport_codes(vs):
                        if c not in codes:
                            codes.append(c)
                if not date_mmdd and _TICKET_DATE_COL_RE.search(ks):
                    mm = _norm_mmdd(vs)
                    if mm:
                        date_mmdd = mm
                        date_raw = vs[:16]
                if not route_val and _TICKET_ROUTE_COL_RE.search(ks):
                    route_val = vs[:40]
                if not order_type and _TICKET_ORDER_TYPE_COL_RE.search(ks):
                    order_type = vs[:24]
                if not refund_fee and _TICKET_REFUND_FEE_COL_RE.search(ks):
                    refund_fee = vs[:20]

            is_refund = bool(
                re.search(r"退票|退订|作废|已取消|废票", order_type)
                or (refund_fee and re.search(r"[1-9]", refund_fee))
            )
            if is_refund:
                refund_rows.append({
                    "guest_id": gid,
                    "name": g_name,
                    "dept": g_dept,
                    "table_row": row_no,
                    "codes": codes,
                    "date": date_mmdd or date_raw,
                    "route": route_val,
                    "order_type": order_type,
                    "refund_fee": refund_fee,
                })
                continue

            leg = ""
            code_set = set(codes)
            if code_set and (code_set & arr_codes) and not (code_set & dep_codes):
                leg = "arrival"
            elif code_set and (code_set & dep_codes) and not (code_set & arr_codes):
                leg = "departure"
            elif date_mmdd and arr_mmdd and dep_mmdd and arr_mmdd != dep_mmdd:
                if date_mmdd == arr_mmdd:
                    leg = "arrival"
                elif date_mmdd == dep_mmdd:
                    leg = "departure"
                else:
                    leg = "arrival" if abs(int(date_mmdd.replace("-", "")) - int(arr_mmdd.replace("-", ""))) <= abs(int(date_mmdd.replace("-", "")) - int(dep_mmdd.replace("-", ""))) else "departure"
            elif date_mmdd and arr_mmdd and not dep_mmdd:
                leg = "arrival"
            elif date_mmdd and dep_mmdd and not arr_mmdd:
                leg = "departure"
            elif route_val:
                arr_r = str(arr_tr.get("route") or "")
                dep_r = str(dep_tr.get("route") or "")
                if arr_r and route_val in arr_r:
                    leg = "arrival"
                elif dep_r and route_val in dep_r:
                    leg = "departure"
            if not leg:
                leg = "unknown"

            active_table_legs.setdefault((gid, leg), []).append({
                "table_row": row_no,
                "codes": codes,
                "date": date_mmdd or date_raw,
                "route": route_val,
                "order_type": order_type,
            })

    for (gid, leg), leg_rows in active_table_legs.items():
        if leg not in {"arrival", "departure"}:
            continue
        g = guest_by_gid.get(gid) or {}
        g_name = str(g.get("name") or "")
        g_dept = str(g.get("dept") or "")
        ex_extra = _parse_extra_fields(g.get("extra_fields"))
        leg_cn = "去程" if leg == "arrival" else "返程"
        table_codes: list[str] = []
        table_dates: list[str] = []
        table_routes: list[str] = []
        for lr in leg_rows:
            for c in lr["codes"]:
                if c not in table_codes:
                    table_codes.append(c)
            if lr["date"] and lr["date"] not in table_dates:
                table_dates.append(lr["date"])
            if lr["route"] and lr["route"] not in table_routes:
                table_routes.append(lr["route"])

        marked, marked_val = _is_marked_ticketed(ex_extra, leg)
        if not marked:
            in_table_not_marked.append({
                "guest_id": gid,
                "name": g_name,
                "dept": g_dept,
                "leg": leg_cn,
                "table_codes": table_codes,
                "table_dates": table_dates,
                "master_ticket_status": marked_val or "未标记",
            })

        m_tr = (trips_by_gid.get(gid) or {}).get(leg) or {}
        m_codes = _extract_transport_codes(m_tr.get("transport_no"))
        m_mmdd = _norm_mmdd(m_tr.get("trip_date"))
        code_diff = bool(table_codes and m_codes and not set(table_codes).issubset(set(m_codes)))
        missing_master_trip = bool(table_codes and not m_codes)
        date_diff = bool(table_dates and m_mmdd and m_mmdd not in table_dates)
        if code_diff or missing_master_trip or date_diff:
            reasons: list[str] = []
            if missing_master_trip:
                reasons.append("总表无航班/车次")
            elif code_diff:
                reasons.append("航班/车次不一致")
            if date_diff:
                reasons.append("日期不一致")
            trip_mismatches.append({
                "guest_id": gid,
                "name": g_name,
                "dept": g_dept,
                "leg": leg_cn,
                "reasons": reasons,
                "master_flight": str(m_tr.get("transport_no") or ""),
                "master_date": str(m_tr.get("trip_date") or ""),
                "table_codes": table_codes,
                "table_dates": table_dates,
                "table_routes": table_routes,
            })

    for g in master_guests:
        gid = str(g.get("guest_id") or "")
        ex_extra = _parse_extra_fields(g.get("extra_fields"))
        for leg in ("arrival", "departure"):
            marked, marked_val = _is_marked_ticketed(ex_extra, leg)
            if not marked:
                continue
            if (gid, leg) not in active_table_legs and (gid, "unknown") not in active_table_legs:
                m_tr = (trips_by_gid.get(gid) or {}).get(leg) or {}
                marked_not_in_table.append({
                    "guest_id": gid,
                    "name": str(g.get("name") or ""),
                    "dept": str(g.get("dept") or ""),
                    "leg": "去程" if leg == "arrival" else "返程",
                    "master_flight": str(m_tr.get("transport_no") or ""),
                    "master_date": str(m_tr.get("trip_date") or ""),
                    "master_ticket_status": marked_val,
                })

    return {
        "audit_counts": {
            "in_table_not_marked_ticketed": len(in_table_not_marked),
            "marked_ticketed_not_in_table": len(marked_not_in_table),
            "trip_mismatches": len(trip_mismatches),
            "refund_or_abnormal_rows": len(refund_rows),
        },
        "in_table_not_marked_ticketed": in_table_not_marked,
        "marked_ticketed_not_in_table": marked_not_in_table,
        "trip_mismatches": trip_mismatches,
        "refund_or_abnormal_rows": refund_rows,
    }


def _reconcile_table_with_master_impl(
    deps: WorkdeskAgentDeps,
    *,
    source: str = "attachment",
    filename: str = "",
    sheet: str = "",
    offset: int = 0,
    limit: int = 80,
    include_table_fields: bool = True,
    project_id: str = "",
) -> dict[str, Any]:
    """Deterministically reconcile an uploaded chat attachment or project reference table against active master guests."""
    _ensure_active(deps)
    pid, err = _resolve_project_id(deps, project_id)
    if err:
        return {"error": err}
    if all(_perm_level(deps, m) == "none" for m in ("overview", "master", "trips", "rooms", "transfers", "meals")):
        return {"error": "权限不足：当前账号无权读取项目人员总表"}

    src_kind = str(source or "attachment").strip().lower()
    fname_q = str(filename or "").strip().lower()
    target_path: Path | None = None
    target_name = ""

    if src_kind == "reference":
        if not deps.is_admin and (
            _allowed_hotel_set(deps) or (_perm_level(deps, "master") == "none" and _perm_level(deps, "overview") == "none")
        ):
            return {"error": "权限不足：仅管理员或具备汇总表/总览权限的成员可比对项目参考表"}
        refs = _list_project_reference_tables(deps.storage, pid)
        chosen = next((t for t in refs if not fname_q or fname_q in str(t.get("name") or "").lower()), None)
        if not chosen or not chosen.get("path"):
            return {"error": "未找到匹配的可用项目参考表", "available_reference_tables": [t.get("name") for t in refs]}
        target_path = chosen["path"]
        target_name = str(chosen["name"])
    else:
        atts = _collect_thread_attachments(deps)
        if not atts:
            return {"error": "当前对话中尚未上传任何附件；如需比对项目参考表，请传 source='reference'。"}
        chosen = next((a for a in atts if not fname_q or fname_q in a["name"].lower()), None) or atts[0]
        if not chosen.get("path"):
            return {"error": f"附件「{chosen['name']}」暂存文件不可用，请重新上传。"}
        target_path = chosen["path"]
        target_name = str(chosen["name"])

    try:
        from tabular_reader import read_tables
        headers, records = read_tables(target_path, filename=target_name, max_rows=2000, strict_formulas=False, all_sheets=True)
    except Exception as exc:
        return {"error": f"表格解析失败：{exc}", "filename": target_name}

    sh_filter = str(sheet or "").strip().lower()
    if sh_filter:
        records = [r for r in records if sh_filter in str(r.get("__sheet__") or "").lower()]

    board = deps.storage.get_logistics_board(pid) or {}
    filtered_board = _filter_board_for_deps(board, deps)
    master_guests = [
        g for g in (filtered_board.get("guests") or [])
        if str(g.get("attendance_status") or "confirmed") != "cancelled"
    ]
    by_name: dict[str, list[dict[str, Any]]] = {}
    for g in master_guests:
        nm = re.sub(r"\s+", "", str(g.get("name") or ""))
        if nm:
            by_name.setdefault(nm, []).append(g)

    matched_gids: set[str] = set()
    matched_by_gid: dict[str, dict[str, Any]] = {}
    matched_row_records: dict[str, list[dict[str, Any]]] = {}
    matched_rows_count = 0
    ambiguous: list[dict[str, Any]] = []
    only_in_table: list[dict[str, Any]] = []
    skipped_blank_name = 0

    for rec in records:
        t_name, t_dept, t_phone = _detect_name_value(rec)
        clean_fields = {k: v for k, v in rec.items() if not str(k).startswith("__") and str(v or "").strip()}
        masked_fields, _, _ = _mask_ref_row(clean_fields)
        row_no = str(rec.get("__row__") or "")
        if not t_name:
            skipped_blank_name += 1
            continue
        cands = by_name.get(t_name) or []
        chosen_g: dict[str, Any] | None = None
        if len(cands) == 1:
            chosen_g = cands[0]
        elif len(cands) > 1:
            # Try disambiguating by phone last-4 or department
            if len(t_phone) >= 4:
                by_p = [g for g in cands if re.sub(r"\D+", "", str(g.get("mobile") or g.get("phone") or "")).endswith(t_phone[-4:])]
                if len(by_p) == 1:
                    chosen_g = by_p[0]
            if chosen_g is None and t_dept:
                by_d = [g for g in cands if t_dept in str(g.get("dept") or "") or str(g.get("dept") or "") in t_dept]
                if len(by_d) == 1:
                    chosen_g = by_d[0]
            if chosen_g is None:
                ambiguous.append({
                    "name": t_name,
                    "table_row": row_no,
                    "table_fields": masked_fields,
                    "candidates": [
                        {
                            "guest_id": str(g.get("guest_id") or ""),
                            "name": str(g.get("name") or ""),
                            "dept": str(g.get("dept") or ""),
                            "phone_masked": mask_phone(g.get("mobile") or g.get("phone") or ""),
                        }
                        for g in cands
                    ],
                })
                continue

        if chosen_g is not None:
            gid = str(chosen_g.get("guest_id") or "")
            matched_gids.add(gid)
            matched_rows_count += 1
            matched_row_records.setdefault(gid, []).append({"table_row": row_no, "fields": masked_fields})
            ex_extra = _parse_extra_fields(chosen_g.get("extra_fields"))
            compact_tf = _compact_table_fields(masked_fields, drop_name=t_name, drop_dept=str(chosen_g.get("dept") or "")) if include_table_fields else {}
            existing_entry = matched_by_gid.get(gid)
            if existing_entry is None:
                entry: dict[str, Any] = {
                    "guest_id": gid,
                    "name": str(chosen_g.get("name") or t_name),
                    "dept": str(chosen_g.get("dept") or ""),
                    "table_row": row_no,
                    "table_rows": [row_no] if row_no else [],
                    "row_count": 1,
                }
                if compact_tf:
                    entry["table_fields"] = dict(compact_tf)
                if ex_extra:
                    entry["existing_extra_fields"] = ex_extra
                matched_by_gid[gid] = entry
            else:
                existing_entry["row_count"] = int(existing_entry.get("row_count") or 1) + 1
                if row_no and row_no not in existing_entry["table_rows"]:
                    existing_entry["table_rows"].append(row_no)
                if compact_tf:
                    tf_acc = existing_entry.setdefault("table_fields", {})
                    for k, v in compact_tf.items():
                        prev = tf_acc.get(k, "")
                        if not prev:
                            tf_acc[k] = v
                        elif v and v not in prev.split(" / "):
                            merged = f"{prev} / {v}"
                            tf_acc[k] = merged[:120] + ("…" if len(merged) > 120 else "")
        else:
            compact_tf = _compact_table_fields(masked_fields, drop_name=t_name, drop_dept=t_dept) if include_table_fields else {}
            row_item: dict[str, Any] = {
                "name": t_name,
                "dept": t_dept,
                "table_row": row_no,
            }
            if compact_tf:
                row_item["table_fields"] = compact_tf
            only_in_table.append(row_item)

    only_in_master = [
        {
            "guest_id": str(g.get("guest_id") or ""),
            "name": str(g.get("name") or ""),
            "dept": str(g.get("dept") or ""),
            "is_staff": int(g.get("is_staff") or 0) == 1,
        }
        for g in master_guests
        if str(g.get("guest_id") or "") not in matched_gids
    ]

    matched = list(matched_by_gid.values())
    summary = {
        "table_total_rows": len(records),
        "skipped_blank_name_rows": skipped_blank_name,
        "master_active_guests": len(master_guests),
        "matched_rows_count": matched_rows_count,
        "matched_unique_guests": len(matched),
        "matched_count": len(matched),
        "ambiguous_count": len(ambiguous),
        "only_in_table_count": len(only_in_table),
        "only_in_master_count": len(only_in_master),
    }

    # Freeze immutable Staging snapshot in SQLite so apply_reconcile_job executes deterministically without TOCTOU drift
    reconcile_job_id = ""
    if deps.chat_store is not None and hasattr(deps.chat_store, "create_reconcile_job"):
        reconcile_job_id = deps.chat_store.create_reconcile_job(
            thread_id=deps.thread_id,
            account_id=deps.account_id,
            project_id=pid,
            source=src_kind,
            filename=target_name,
            payload={
                "source": src_kind,
                "filename": target_name,
                "headers": headers,
                "summary": summary,
                "matched": matched,
                "ambiguous": ambiguous,
                "only_in_table": only_in_table,
                "only_in_master": only_in_master,
            },
        )

    # Return compact, Context-Rot-proof summary (samples + conflicts + unmatched names) instead of dumping hundreds of rows
    if ambiguous:
        next_hint = (
            f"已冻结对账快照 {reconcile_job_id}。存在 {len(ambiguous)} 条同名冲突（见 ambiguous），"
            "请先向用户确认具体对应人员（或通过 disambiguation_map 指定 guest_id），再调用 apply_reconcile_job 一次性批量落库。"
        )
    else:
        next_hint = (
            f"已冻结对账快照 {reconcile_job_id}（精确匹配 {len(matched)} 人，无同名冲突）。"
            "如需批量更新这些匹配人员，直接调用 apply_reconcile_job(reconcile_job_id=...) 即可由后端一次性落库，无需逐人手抄 JSON。"
        )

    ticket_trip_audit = _build_reconcile_ticket_and_trip_audit(
        headers=headers,
        matched_row_records=matched_row_records,
        master_guests=master_guests,
        trips=filtered_board.get("trips") or [],
    )
    out_reconcile: dict[str, Any] = {
        "reconcile_job_id": reconcile_job_id,
        "status": "staged",
        "source": src_kind,
        "filename": target_name,
        "headers": headers,
        "summary": summary,
        "matched_sample": matched[:10],
        "ambiguous": ambiguous[:50],
        "only_in_table": [
            {"name": x.get("name", ""), "dept": x.get("dept", ""), "table_row": x.get("table_row", "")}
            for x in only_in_table[:200]
        ],
        "only_in_table_truncated": len(only_in_table) > 200,
        "only_in_master_sample": [x.get("name", "") for x in only_in_master[:200]],
        "next_step_hint": next_hint,
    }
    if ticket_trip_audit is not None:
        out_reconcile["ticket_and_trip_audit"] = ticket_trip_audit
    return _cap_tool_payload(out_reconcile, hint="如需进一步查看某人明细可用 search_guests 按姓名查询")


def _apply_reconcile_job_impl(
    deps: WorkdeskAgentDeps,
    *,
    reconcile_job_id: str,
    set_fields: dict[str, Any] | None = None,
    set_extra_fields: dict[str, Any] | None = None,
    copy_columns: dict[str, str] | None = None,
    exclude_names: list[str] | None = None,
    disambiguation_map: dict[str, str] | None = None,
    allow_skip_ambiguous: bool = False,
    create_missing: bool = False,
    notification_mode: str = "notify",
    project_id: str = "",
) -> dict[str, Any]:
    """Deterministically apply a staged reconcile_job snapshot to master guests with idempotency & ambiguity guardrails."""
    _ensure_active(deps)
    can_master = deps.is_admin or (
        not _allowed_hotel_set(deps) and _perm_level(deps, "master") == "edit"
    )
    if not can_master or deps.ai_access != "propose":
        return {"error": "权限不足：仅管理员或汇总表可编辑负责人可批量落库，请改用 propose_change_request 提交协同建议。"}

    jid = str(reconcile_job_id or "").strip()
    if not jid:
        return {"error": "缺少 reconcile_job_id，请先调用 reconcile_table_with_master 生成对账快照。"}
    if deps.chat_store is None or not hasattr(deps.chat_store, "get_reconcile_job"):
        return {"error": "对账快照存储不可用"}

    job = deps.chat_store.get_reconcile_job(jid, account_id="" if deps.is_admin else deps.account_id)
    if not job:
        return {"error": f"未找到对账快照 {jid}（或无权访问），请重新调用 reconcile_table_with_master。"}

    pid, err = _resolve_project_id(deps, project_id or job.get("project_id") or "")
    if err:
        return {"error": err}
    if job.get("project_id") and job["project_id"] != pid:
        return {"error": f"对账快照 {jid} 属于项目 {job['project_id']}，与当前项目 {pid} 不一致。"}

    # Natural state-machine idempotency (STAGED -> APPLIED)
    if job.get("status") == "applied":
        return {
            "status": "already_applied",
            "reconcile_job_id": jid,
            "applied_result": job.get("applied_result") or {},
            "note": "该对账批次已完成落库，已自动跳过重复执行。",
        }

    payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
    matched_rows = payload.get("matched") if isinstance(payload.get("matched"), list) else []
    ambiguous_rows = payload.get("ambiguous") if isinstance(payload.get("ambiguous"), list) else []
    only_in_table_rows = payload.get("only_in_table") if isinstance(payload.get("only_in_table"), list) else []

    excl = {re.sub(r"\s+", "", str(x or "")) for x in (exclude_names or []) if str(x or "").strip()}
    disamb = {str(k or "").strip(): str(v or "").strip() for k, v in (disambiguation_map or {}).items() if str(k or "").strip() and str(v or "").strip()}

    # Strict code-level ambiguity guardrail
    resolved_ambiguous: list[dict[str, Any]] = []
    unresolved_ambiguous: list[dict[str, Any]] = []
    for amb in ambiguous_rows:
        nm = re.sub(r"\s+", "", str(amb.get("name") or ""))
        rno = str(amb.get("table_row") or "")
        if nm in excl:
            continue
        chosen_gid = disamb.get(rno) or disamb.get(nm) or disamb.get(str(amb.get("name") or ""))
        if chosen_gid:
            cand_gids = {str(c.get("guest_id") or "") for c in (amb.get("candidates") or []) if isinstance(c, dict)}
            if cand_gids and chosen_gid not in cand_gids:
                return {
                    "error": f"disambiguation_map 中为「{amb.get('name')}」指定的 guest_id={chosen_gid} 不在候选名单内。",
                    "candidates": amb.get("candidates") or [],
                }
            resolved_ambiguous.append({
                "guest_id": chosen_gid,
                "name": str(amb.get("name") or ""),
                "table_row": rno,
                "table_fields": amb.get("table_fields") or {},
            })
        else:
            unresolved_ambiguous.append(amb)

    if unresolved_ambiguous and not allow_skip_ambiguous:
        return {
            "error": f"快照 {jid} 存在 {len(unresolved_ambiguous)} 条未消歧的同名冲突，代码层已拦截自动落库。请向用户确认后通过 disambiguation_map 指定 guest_id，或在用户明确同意跳过同名时传 allow_skip_ambiguous=True。",
            "unresolved_ambiguous": unresolved_ambiguous[:20],
        }

    std_fields_set = {
        "dept", "is_staff", "gender", "vip_level", "diet_note", "attendance_status", "source_note",
        "arr_date", "arr_flight", "arr_time", "arr_route", "arr_remark",
        "dep_date", "dep_flight", "dep_time", "dep_route", "dep_remark",
    }
    uniform_std = dict(set_fields or {})
    bad_std = sorted(k for k in uniform_std if k not in std_fields_set)
    if bad_std:
        return {
            "error": f"set_fields 包含不支持的标准字段: {', '.join(bad_std)}；自定义列请放进 set_extra_fields。",
            "supported_set_fields": sorted(std_fields_set),
        }
    uniform_extra = {str(k).strip(): str(v).strip() for k, v in (set_extra_fields or {}).items() if str(k).strip()}
    col_map = {str(k).strip(): str(v).strip() for k, v in (copy_columns or {}).items() if str(k).strip() and str(v).strip()}

    if not uniform_std and not uniform_extra and not col_map and not create_missing:
        return {
            "error": "未指定任何写入内容：请至少提供 set_fields、set_extra_fields、copy_columns 之一（或 create_missing=True）。",
            "available_table_headers": payload.get("headers") or [],
        }

    def _build_guest_payload(entry: dict[str, Any], *, is_new: bool = False) -> dict[str, Any]:
        g_item: dict[str, Any] = {}
        if not is_new and entry.get("guest_id"):
            g_item["guest_id"] = str(entry["guest_id"])
        if entry.get("name"):
            g_item["name"] = str(entry["name"])
        if is_new and entry.get("dept"):
            g_item["dept"] = str(entry["dept"])
        for k, v in uniform_std.items():
            g_item[k] = v
        extra_out = dict(uniform_extra)
        tf = entry.get("table_fields") if isinstance(entry.get("table_fields"), dict) else {}
        for src_col, dst_key in col_map.items():
            val = tf.get(src_col)
            if val is None or not str(val).strip():
                continue
            sval = str(val).strip()
            if dst_key in std_fields_set:
                g_item[dst_key] = sval
            else:
                extra_out[dst_key] = sval
        if extra_out:
            g_item["extra_fields"] = extra_out
        return g_item

    target_guests: list[dict[str, Any]] = []
    excluded_count = 0
    for m in matched_rows:
        nm = re.sub(r"\s+", "", str(m.get("name") or ""))
        if nm in excl:
            excluded_count += 1
            continue
        target_guests.append(_build_guest_payload(m, is_new=False))
    for ra in resolved_ambiguous:
        target_guests.append(_build_guest_payload(ra, is_new=False))
    if create_missing:
        for om in only_in_table_rows:
            nm = re.sub(r"\s+", "", str(om.get("name") or ""))
            if nm in excl:
                excluded_count += 1
                continue
            target_guests.append(_build_guest_payload(om, is_new=True))

    if not target_guests:
        return {"error": "过滤后没有需要写入的人员（全部被排除或匹配数为 0）。"}

    # Execute deterministically in chunks of 200 through the unified BusinessService pipeline
    plan_ids: list[str] = []
    total_applied = 0
    total_skipped = 0
    needs_review_plans: list[dict[str, Any]] = []
    last_board_counts: dict[str, Any] = {}
    chunk_size = 200
    for i in range(0, len(target_guests), chunk_size):
        chunk = target_guests[i : i + chunk_size]
        res = _batch_upsert_master_guests_impl(
            deps,
            guests=chunk,
            create_missing=create_missing,
            notification_mode=notification_mode,
            project_id=pid,
        )
        if res.get("error"):
            return {
                "error": f"第 {i // chunk_size + 1} 批落库失败：{res['error']}",
                "partial_applied_count": total_applied,
                "plan_ids": plan_ids,
            }
        pid_out = str(res.get("plan_id") or "")
        p_status = str(res.get("plan_status") or "")
        req_rev = bool(res.get("requires_review")) or p_status in {"pending", "needs_review"}
        if pid_out:
            plan_ids.append(pid_out)
        if req_rev:
            needs_review_plans.append({"plan_id": pid_out, "status": p_status or "pending", "count": len(chunk)})
        else:
            total_applied += int(res.get("updated_count") or len(chunk))
            if isinstance(res.get("board_counts"), dict):
                last_board_counts = res["board_counts"]
        total_skipped += int(res.get("skipped_count") or len(res.get("skipped") or []))

    if needs_review_plans:
        return {
            "status": "pending_review",
            "requires_review": True,
            "reconcile_job_id": jid,
            "filename": job.get("filename") or "",
            "pending_count": len(target_guests),
            "applied_count": total_applied,
            "excluded_count": excluded_count,
            "skipped_ambiguous_count": len(unresolved_ambiguous),
            "plan_ids": plan_ids,
            "sample_target_names": [g.get("name", "") for g in target_guests[:8]],
            "message": "该批次触发人工审核阈值，已生成待审预览计划（尚未落库）。请直接告知用户在下方卡片点击「确认执行」，严禁拆分成小批绕过审核。",
        }

    final_result = {
        "status": "applied",
        "requires_review": False,
        "reconcile_job_id": jid,
        "filename": job.get("filename") or "",
        "applied_count": total_applied,
        "excluded_count": excluded_count,
        "skipped_ambiguous_count": len(unresolved_ambiguous),
        "skipped_invalid_count": total_skipped,
        "plan_ids": plan_ids,
        "sample_updated_names": [g.get("name", "") for g in target_guests[:8]],
        "board_counts": last_board_counts,
    }
    deps.chat_store.mark_reconcile_job_applied(jid, result=final_result)
    return final_result


def _get_module_summary_impl(
    deps: WorkdeskAgentDeps,
    *,
    module: str,
    date: str = "",
    category: str = "all",
    include_details: bool = False,
    limit: int = 15,
    project_id: str = "",
) -> dict[str, Any]:
    """Unified, high-signal read-only summary across overview, trips, transfers, rooms, meals, and exceptions."""
    _ensure_active(deps)
    pid, err = _resolve_project_id(deps, project_id)
    if err:
        return {"error": err}
    mod = str(module or "").strip().lower()
    valid_mods = {"overview", "trips", "transfers", "rooms", "meals", "exceptions"}
    if mod not in valid_mods:
        return _raise_recoverable_retry(f"参数 module='{mod}' 无效；合法值仅为: {', '.join(sorted(valid_mods))}。请修正 module 参数后重试。")

    if mod == "overview":
        if _perm_level(deps, "overview") == "none" and _perm_level(deps, "trips") == "none" and _perm_level(deps, "rooms") == "none":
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
            "module": "overview",
            "project_id": pid,
            "project_title": str((task or {}).get("title") or pid),
            "kpi": dash.get("kpi") or {},
            "hotels": (dash.get("hotels") or [])[:12],
            "diet_summary": (dash.get("diet_summary") or [])[:12],
            "reference_tables": ref_tables,
            "hotel_scoped": bool(_allowed_hotel_set(deps)),
        }

    if mod == "rooms":
        try:
            require_business(deps.account, pid, "rooms.read", is_admin=deps.is_admin)
        except (ValueError, PermissionError) as exc:
            return {"error": str(exc)}
        b = _filter_board_for_deps(deps.storage.get_logistics_board(pid) or {}, deps)
        guests = b.get("guests") or []
        rooms = b.get("rooms") or []
        stays = b.get("room_stays") or []
        # Build pre-bound room preferences summary (paired / solo / room_type_pref)
        paired_by_gid: dict[str, dict[str, Any]] = {}
        solo_list: list[dict[str, Any]] = []
        rt_only_list: list[dict[str, Any]] = []
        for g in guests:
            if str(g.get("attendance_status") or "") == "cancelled":
                continue
            rpm = str(g.get("room_pref_mode") or "").strip()
            rgid = str(g.get("room_group_id") or "").strip()
            rtp = str(g.get("room_type_pref") or "").strip()
            if rgid:
                grp = paired_by_gid.setdefault(rgid, {"group_id": rgid, "members": [], "room_type_pref": ""})
                grp["members"].append(str(g.get("name") or g.get("guest_id") or ""))
                if rtp and not grp["room_type_pref"]:
                    grp["room_type_pref"] = rtp
            elif rpm == "solo":
                solo_list.append({
                    "name": str(g.get("name") or ""),
                    "gender": str(g.get("gender") or ""),
                    "dept": str(g.get("dept") or ""),
                    "room_type_pref": rtp,
                })
            elif rtp:
                rt_only_list.append({
                    "name": str(g.get("name") or ""),
                    "gender": str(g.get("gender") or ""),
                    "dept": str(g.get("dept") or ""),
                    "room_type_pref": rtp,
                })
        paired_groups = [v for v in paired_by_gid.values() if len(v["members"]) >= 2]
        room_prefs_summary = {
            "counts": {
                "paired_groups": len(paired_groups),
                "paired_guests": sum(len(v["members"]) for v in paired_groups),
                "solo_guests": len(solo_list),
                "room_type_only_guests": len(rt_only_list),
            },
            "paired_groups": paired_groups,
            "solo_guests": solo_list,
            "room_type_only_guests": rt_only_list,
        }
        if include_details:
            lim_d = max(10, min(int(limit or 40), 120))
            windows, _ = deps.storage.logistics._compute_guest_trip_windows(guests, b.get("trips") or [], stays)
            h_map: dict[str, str] = {}
            for h in (b.get("hotels_config") or []):
                if isinstance(h, dict):
                    hid = str(h.get("id") or h.get("hotel_id") or "").strip()
                    hn = str(h.get("name") or h.get("hotel_name") or "").strip()
                    if hid and hn:
                        h_map[hid] = hn
            shown_guests = guests[:lim_d]
            shown_gids = {str(g.get("guest_id") or "") for g in shown_guests}
            return {
                "module": "rooms",
                "hotels": b.get("hotels_config") or [],
                "rooms_total": len(rooms),
                "rooms": [
                    {k: r.get(k) for k in ("room_id", "hotel_id", "hotel_name", "room_type", "room_type_id", "room_no", "capacity", "extra_cap", "locked")}
                    for r in rooms[:lim_d]
                ],
                "stays_total": len(stays),
                "stays": [
                    {k: s.get(k) for k in ("stay_id", "guest_id", "room_id", "check_in", "check_out", "status")}
                    for s in stays[:lim_d]
                ],
                "guests_total": len(guests),
                "guests_showing": len(shown_guests),
                "guests": [
                    {
                        **{k: g.get(k) for k in ("guest_id", "name", "dept", "gender", "is_staff", "attendance_status", "assigned_hotel_id", "room_pref_mode", "room_group_id", "room_type_pref")},
                        "assigned_hotel_name": h_map.get(str(g.get("assigned_hotel_id") or ""), ""),
                        "check_in": (windows.get(str(g.get("guest_id") or "")) or {}).get("check_in", ""),
                        "check_out": (windows.get(str(g.get("guest_id") or "")) or {}).get("check_out", ""),
                    }
                    for g in shown_guests
                ],
                "room_preferences": room_prefs_summary,
                "closed_days": b.get("closed_days") or [],
                "closed_days_by_hotel": b.get("closed_days_by_hotel") or {},
                "count": len(guests),
                "truncated_hint": (f"明细已按 limit={lim_d} 截断（总人数 {len(guests)}，总房间 {len(rooms)}）；如需全量计算请用 run_data_script。" if (len(guests) > lim_d or len(rooms) > lim_d or len(stays) > lim_d) else ""),
            }
        assigned_gids = {str(s.get("guest_id") or "") for s in stays if str(s.get("status") or "") != "cancelled" and s.get("guest_id")}
        by_hotel: dict[str, dict[str, Any]] = {}
        for rm in rooms:
            hname = str(rm.get("hotel_name") or rm.get("hotel_id") or "未命名酒店")
            entry = by_hotel.setdefault(hname, {"hotel": hname, "rooms": 0, "capacity": 0, "occupied": 0})
            entry["rooms"] += 1
            entry["capacity"] += int(rm.get("capacity") or 0) + int(rm.get("extra_cap") or 0)
            entry["occupied"] += len([sl for sl in (rm.get("slots") or []) if isinstance(sl, dict) and sl.get("guest_id")])
        return {
            "module": "rooms",
            "total_guests": len(guests),
            "assigned_guests": len(assigned_gids),
            "unassigned_guests": max(0, len(guests) - len(assigned_gids)),
            "hotels": list(by_hotel.values())[:20],
            "room_preferences": room_prefs_summary,
            "closed_days": b.get("closed_days") or [],
            "hint": "如需排房细节（完整房间列表、住宿段与行程窗），请传 include_details=True",
        }

    if mod == "exceptions":
        board = deps.storage.get_logistics_board(pid)
        if not isinstance(board, dict):
            return {"error": "未找到项目业务数据"}
        filtered = _filter_board_for_deps(board, deps)
        cat = str(category or "all").strip().lower()
        lim = max(1, min(int(limit or 15), 200))
        res: dict[str, Any] = {"module": "exceptions", "project_id": pid}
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

    if _perm_level(deps, mod) == "none" and _perm_level(deps, "overview") == "none":
        return {"error": f"权限不足：当前账号无权查看 {mod} 模块"}

    board = _filter_board_for_deps(deps.storage.get_logistics_board(pid) or {}, deps)
    date_f = str(date or "").strip()

    if mod == "trips":
        trips = board.get("trips") or []
        guests = board.get("guests") or []
        arr_buckets: dict[tuple[str, str], dict[str, Any]] = {}
        dep_buckets: dict[tuple[str, str], dict[str, Any]] = {}
        has_arr: set[str] = set()
        has_dep: set[str] = set()
        for tr in trips:
            if str(tr.get("status") or "active") == "cancelled":
                continue
            d_str = str(tr.get("trip_date") or "").strip()
            if date_f and d_str != date_f:
                continue
            direction = str(tr.get("direction") or "arrival")
            code = str(tr.get("transport_no") or "待定").strip()
            gid = str(tr.get("guest_id") or "")
            t_time = str(tr.get("trip_time") or tr.get("eta") or "").strip()
            route = str(tr.get("route") or "").strip()
            target = dep_buckets if direction == "departure" else arr_buckets
            if gid:
                (has_dep if direction == "departure" else has_arr).add(gid)
            b = target.setdefault((d_str, code), {
                "date": d_str,
                "transport_no": code,
                "time": t_time,
                "route": route,
                "guest_count": 0,
            })
            b["guest_count"] += 1
        arr_sorted = sorted(arr_buckets.values(), key=lambda x: (-x["guest_count"], x["date"], x["transport_no"]))
        dep_sorted = sorted(dep_buckets.values(), key=lambda x: (-x["guest_count"], x["date"], x["transport_no"]))
        return {
            "module": "trips",
            "date_filter": date_f,
            "total_guests": len(guests),
            "arrival_ready": len(has_arr),
            "departure_ready": len(has_dep),
            "arrival_flights": arr_sorted[:150],
            "departure_flights": dep_sorted[:150],
        }

    if mod == "transfers":
        trips = board.get("trips") or []
        guests_by_id = {str(g.get("guest_id") or ""): g for g in (board.get("guests") or [])}
        plan_map = board.get("transfer_plans") or {}
        if isinstance(plan_map, list):
            plan_map = {str(p.get("block_key") or p.get("key") or ""): p for p in plan_map if isinstance(p, dict)}
        buckets: dict[tuple[str, str, str], dict[str, Any]] = {}
        for tr in trips:
            if str(tr.get("status") or "active") == "cancelled":
                continue
            d_str = str(tr.get("trip_date") or "").strip()
            if date_f and d_str != date_f:
                continue
            direction = str(tr.get("direction") or "arrival")
            code = str(tr.get("transport_no") or "待定").strip()
            key = (direction, d_str, code)
            b = buckets.setdefault(key, {
                "direction": direction,
                "date": d_str,
                "transport_no": code,
                "time": str(tr.get("trip_time") or tr.get("eta") or "").strip(),
                "terminal": str(tr.get("terminal") or "").strip(),
                "guest_count": 0,
                "guests": [],
            })
            gid = str(tr.get("guest_id") or "")
            g = guests_by_id.get(gid) or {}
            b["guest_count"] += 1
            if len(b["guests"]) < 15:
                b["guests"].append(str(g.get("name") or gid))
        batches = sorted(buckets.values(), key=lambda x: (x["date"], x["direction"], x["time"], x["transport_no"]))
        return {
            "module": "transfers",
            "date_filter": date_f,
            "total_batches": len(batches),
            "configured_plans_count": len(plan_map) if isinstance(plan_map, dict) else 0,
            "batches": batches[:150],
        }

    # meals
    cal = board.get("meal_calendar") or []
    meals = board.get("meals") or []
    if date_f:
        cal = [c for c in cal if str(c.get("meal_date") or c.get("date") or "") == date_f]
        meals = [m for m in meals if str(m.get("meal_date") or "") == date_f]
    tables_out = []
    for m in meals:
        slots = m.get("slots") or []
        if isinstance(slots, str):
            try:
                slots = json.loads(slots)
            except Exception:
                slots = []
        tables_out.append({
            "meal_id": str(m.get("meal_id") or ""),
            "meal_date": str(m.get("meal_date") or ""),
            "meal_slot": str(m.get("meal_slot") or ""),
            "table_no": str(m.get("table_no") or ""),
            "capacity": int(m.get("capacity") or 10),
            "seated": len(slots) if isinstance(slots, list) else 0,
            "is_main": bool(m.get("is_main")),
            "locked": bool(m.get("locked")),
        })
    return {
        "module": "meals",
        "date_filter": date_f,
        "calendar_days": len(cal),
        "calendar": cal[:30],
        "table_count": len(tables_out),
        "tables": tables_out[:150],
    }

def _batch_upsert_master_guests_impl(
    deps: WorkdeskAgentDeps,
    *,
    guests: list[dict[str, Any]],
    create_missing: bool = False,
    notification_mode: str = "notify",
    project_id: str = "",
) -> dict[str, Any]:
    can_master = deps.is_admin or (
        not _allowed_hotel_set(deps) and _perm_level(deps, "master") == "edit"
    )
    if not can_master or deps.ai_access != "propose":
        return {"error": "权限不足：仅管理员或汇总表可编辑负责人可批量写入汇总表，请改用 propose_change_request 提交协同建议。"}
    pid, err = _resolve_project_id(deps, project_id)
    if err:
        return {"error": err}
    if not isinstance(guests, list) or not guests:
        return {"error": "guests 列表不能为空"}
    if len(guests) > 200:
        return {"error": f"单次批量上限为 200 人（当前传入 {len(guests)} 人），请分批调用"}
    if not hasattr(deps.storage, "logistics"):
        return {"error": "保障台账存储未就绪"}

    board = deps.storage.get_logistics_board(pid) or {}
    existing_guests = board.get("guests") or []
    by_gid = {str(g.get("guest_id") or ""): g for g in existing_guests if g.get("guest_id")}
    by_name: dict[str, list[dict[str, Any]]] = {}
    for g in existing_guests:
        nm = str(g.get("name") or "").strip()
        if nm:
            by_name.setdefault(nm, []).append(g)

    valid_rows: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    seen_gids: set[str] = set()
    trip_keys = ("arr_date", "arr_flight", "arr_time", "arr_route", "arr_remark", "dep_date", "dep_flight", "dep_time", "dep_route", "dep_remark")

    for idx, item in enumerate(guests):
        if not isinstance(item, dict):
            skipped.append({"index": idx, "reason": "条目格式无效"})
            continue
        req_gid = str(item.get("guest_id") or "").strip()
        clean_name = str(item.get("name") or "").strip()
        req_dept = str(item.get("dept") or "").strip()
        if not req_gid and not clean_name:
            skipped.append({"index": idx, "reason": "缺少 name 或 guest_id"})
            continue

        existing_row: dict[str, Any] | None = None
        if req_gid:
            existing_row = by_gid.get(req_gid)
            if existing_row is None:
                skipped.append({"name": clean_name or req_gid, "reason": "未找到对应 guest_id"})
                continue
        else:
            same_name = by_name.get(clean_name) or []
            if len(same_name) == 1:
                existing_row = same_name[0]
            elif len(same_name) > 1:
                if req_dept:
                    by_d = [g for g in same_name if str(g.get("dept") or "").strip() == req_dept]
                    if len(by_d) == 1:
                        existing_row = by_d[0]
                if existing_row is None:
                    skipped.append({
                        "name": clean_name,
                        "reason": f"汇总表存在 {len(same_name)} 位同名人员，需指定部门或 guest_id",
                        "candidates": [
                                {"guest_id": str(g.get("guest_id") or ""), "name": str(g.get("name") or ""), "dept": str(g.get("dept") or ""), "phone_masked": mask_phone(g.get("mobile") or g.get("phone") or "")}
                                for g in same_name[:6]
                            ],
                        })
                    continue
            elif not create_missing:
                skipped.append({"name": clean_name, "reason": "汇总表中未找到该人员（未开启新增）"})
                continue

        ex = existing_row or {}
        gid = str(ex.get("guest_id") or "")
        if gid and gid in seen_gids:
            skipped.append({"name": clean_name or str(ex.get("name") or ""), "reason": "本批次中重复出现，已忽略重复项"})
            continue
        if gid:
            seen_gids.add(gid)

        merged_extra: dict[str, str] = {}
        raw_old_extra = ex.get("extra_fields")
        if isinstance(raw_old_extra, str) and raw_old_extra.strip():
            try:
                parsed_old = json.loads(raw_old_extra)
                if isinstance(parsed_old, dict):
                    merged_extra.update({str(k): str(v or "") for k, v in parsed_old.items() if str(k).strip()})
            except Exception:
                pass
        elif isinstance(raw_old_extra, dict):
            merged_extra.update({str(k): str(v or "") for k, v in raw_old_extra.items() if str(k).strip()})
        inc_extra = item.get("extra_fields")
        if isinstance(inc_extra, dict):
            for k, v in inc_extra.items():
                ks = str(k or "").strip()
                if ks:
                    merged_extra[ks] = str(v or "").strip()

        payload: dict[str, Any] = {
            "name": clean_name or str(ex.get("name") or "").strip(),
            "dept": req_dept or str(ex.get("dept") or "").strip(),
            "gender": str(item.get("gender") or "").strip() or str(ex.get("gender") or "").strip(),
            "mobile": str(item.get("mobile") or "").strip() or str(ex.get("mobile") or ex.get("phone") or "").strip(),
            "id_card": str(item.get("id_card") or "").strip() or str(ex.get("id_card") or "").strip(),
            "is_staff": (1 if bool(item["is_staff"]) else 0) if item.get("is_staff") is not None else int(ex.get("is_staff") or 0),
            "vip_level": str(item.get("vip_level") or "").strip() or str(ex.get("vip_level") or "").strip(),
            "diet_note": str(item.get("diet_note") or "").strip() or str(ex.get("diet_note") or "").strip(),
            "inviter": str(item.get("inviter") or "").strip() or str(ex.get("inviter") or "").strip(),
            "inviter_phone": str(item.get("inviter_phone") or "").strip() or str(ex.get("inviter_phone") or "").strip(),
            "attendance_status": str(item.get("attendance_status") or "").strip() or str(ex.get("attendance_status") or "confirmed"),
            "source_note": str(item.get("source_note") or "").strip() or str(ex.get("source_note") or "").strip(),
        }
        if gid:
            payload["guest_id"] = gid
        for tk in trip_keys:
            val = str(item.get(tk) or "").strip()
            if val:
                payload[tk] = val
        if merged_extra:
            payload["extra_fields"] = merged_extra
        valid_rows.append(payload)

    if not valid_rows:
        return {
            "ok": False,
            "updated_count": 0,
            "skipped_count": len(skipped),
            "skipped": skipped[:30],
            "error": "没有可执行的有效更新行，请核对姓名或开启 create_missing。",
        }

    try:
        plan_res = _submit_agent_plan(deps, pid, "master_upsert", {"rows": valid_rows}, notification_mode)
        plan = plan_res.get("plan") or {}
        return {
            "ok": True,
            "updated_count": len(valid_rows),
            "skipped_count": len(skipped),
            "skipped": skipped[:30],
            "plan_id": plan.get("id", ""),
            "plan_status": plan.get("status", ""),
            "requires_review": bool(plan.get("requires_review")),
            "board_counts": plan.get("board_counts") or {},
            "message": f"本批共处理 {len(valid_rows)} 人（跳过 {len(skipped)} 人）：{plan_res.get('message', '')}",
        }
    except (ValueError, PermissionError) as exc:
        return {"error": str(exc), "skipped_count": len(skipped), "skipped": skipped[:30]}


if AI_RUNTIME_AVAILABLE:
    class RoomPrefItem(BaseModel):
        guest_names: list[str] = Field(default_factory=list, description="人员姓名列表，如 ['胡世武', '王芳']")
        guest_ids: list[str] = Field(default_factory=list, description="可选，精确指定人员 guest_id 列表")
        guest_name: str = Field(default="", description="单人姓名简写")
        guest_id: str = Field(default="", description="单人 guest_id 简写")
        mode: Literal["paired", "solo", "default"] | None = Field(
            default=None,
            description="paired=同住绑定(2人+), solo=必须单住, default=恢复默认可拼房",
        )
        room_type_pref: str | None = Field(default=None, description="房型软偏好：''(不限)/大床/标间/套房")
        unbind: bool = Field(default=False, description="是否解除同住绑定")
else:
    RoomPrefItem = dict[str, Any]  # type: ignore[misc,assignment]


async def _prep_write_tool(
    ctx: RunContext[WorkdeskAgentDeps], tool_def: Any
) -> Any:
    deps = ctx.deps
    if not deps.is_admin and deps.ai_access != "propose":
        return None
    return tool_def


async def _prep_master_edit_tool(
    ctx: RunContext[WorkdeskAgentDeps], tool_def: Any
) -> Any:
    deps = ctx.deps
    if not deps.is_admin and deps.ai_access != "propose":
        return None
    acts = set(capabilities(deps.account, is_admin=deps.is_admin)["actions"])
    if not (acts & {"master.create", "master.update", "master.remove"}):
        return None
    return tool_def


async def _prep_rooms_assign_tool(
    ctx: RunContext[WorkdeskAgentDeps], tool_def: Any
) -> Any:
    deps = ctx.deps
    if not deps.is_admin and deps.ai_access != "propose":
        return None
    if "rooms.assign" not in capabilities(deps.account, is_admin=deps.is_admin)["actions"]:
        return None
    return tool_def


async def _prep_attachment_tool(
    ctx: RunContext[WorkdeskAgentDeps], tool_def: Any
) -> Any:
    if not _collect_thread_attachments(ctx.deps):
        return None
    return tool_def


async def _prep_sandbox_tool(
    ctx: RunContext[WorkdeskAgentDeps], tool_def: Any
) -> Any:
    if not HAS_MONTY:
        return None
    return tool_def


def _compact_business_plan_for_llm(plan: dict[str, Any]) -> dict[str, Any]:
    """Keep business plan tool return compact for LLM context while preserving full server-side plan."""
    if not isinstance(plan, dict):
        return plan
    try:
        if len(json.dumps(plan, ensure_ascii=False, default=str)) <= 6000:
            return plan
    except Exception:
        pass
    out = dict(plan)
    for list_key in ("diffs", "operations", "items", "assignments"):
        val = out.get(list_key)
        if isinstance(val, list) and len(val) > 15:
            out[f"{list_key}_total"] = len(val)
            out[list_key] = val[:15]
            out[f"{list_key}_truncated"] = True
    if isinstance(out.get("preview"), dict):
        pv = dict(out["preview"])
        for k, v in list(pv.items()):
            if isinstance(v, list) and len(v) > 15:
                pv[f"{k}_total"] = len(v)
                pv[k] = v[:15]
                pv[f"{k}_truncated"] = True
        out["preview"] = pv
    out["compact_note"] = "明细条目较多已自动采样前 15 条返回给对话；完整预检计划已落库并附在待审卡片中。"
    return out


def _build_agent() -> Agent[WorkdeskAgentDeps, str]:
    agent: Agent[WorkdeskAgentDeps, str] = Agent(
        deps_type=WorkdeskAgentDeps,
        retries=2,
    )

    @agent.tool(prepare=_prep_write_tool)
    def prepare_business_plan(ctx: RunContext[WorkdeskAgentDeps], kind: str, data: dict[str, Any], project_id: str = '', notification_mode: str = 'notify') -> dict[str, Any]:
        """预检住宿/接送机/餐食结构化计划（总表写入请勿调此工具，改用 apply_reconcile_job 或 batch_upsert_master_guests_tool）。kind: room_assign、transfer_action(action,payload)、meal_update(meal_id,guest_ids)。room_assign 支持 guest_ids、staff_hotel_id/client_hotel_id、hotel_by_guest、room_type_by_guest、room_type、check_in/check_out、cohabit_groups。返回需审核时不可自行批准。"""
        d=ctx.deps
        pid,err=_resolve_project_id(d,project_id)
        if err: return {'error':err}
        try:
            if d.ai_access!='propose': raise PermissionError('AI 仅可只读查询')
            _ensure_active(d)
            p=BusinessService(d.storage).prepare(pid,kind,data,account=d.account,is_admin=d.is_admin,notification_mode=notification_mode,origin='agent')
            d.tool_events.append({'kind':'business_plan','plan_id':p['id'],'status':p['status']})
            return _compact_business_plan_for_llm(p)
        except PermissionError as exc:
            return {'error': str(exc)}
        except (ValueError, TypeError) as exc:
            msg = str(exc)
            if any(k in msg for k in ('不支持的业务操作', '不支持的总表字段', '必填', '仅支持')):
                return _raise_recoverable_retry(f"参数校验未通过：{msg}。请按合法字段修正后重试。")
            return {'error': msg}

    @agent.tool(prepare=_prep_write_tool)
    def execute_business_plan(ctx: RunContext[WorkdeskAgentDeps], plan_id: str, project_id: str = '') -> dict[str, Any]:
        """执行已预检的日常低风险计划。高危、复杂或破例只返回需人工审核；没有批准参数。"""
        d=ctx.deps
        pid,err=_resolve_project_id(d,project_id)
        if err: return {'error':err}
        try:
            if d.ai_access!='propose': raise PermissionError('AI 仅可只读查询')
            _ensure_active(d)
            p=BusinessService(d.storage).execute(pid,plan_id,account=d.account,is_admin=d.is_admin)
            d.tool_events.append({'kind':'business_plan','plan_id':p['id'],'status':p['status']})
            return p
        except (ValueError,PermissionError) as exc:
            return {'error':str(exc)}

    @agent.tool
    def search_guests(
        ctx: RunContext[WorkdeskAgentDeps],
        query: str = "",
        filter_issue: str = "all",
        names: list[str] | None = None,
        group_by: str = "",
        response_format: str = "concise",
        fields: str = "",
        status: str = "active",
        offset: int = 0,
        limit: int = 30,
        project_id: str = "",
    ) -> dict[str, Any]:
        """检索、统计或列出汇总表人员名单（始终附带在册总人数/工作人员/客户计数；已脱敏手机号与证件号）。
        - status 可选: 'active'（默认，仅查在册人员，绝不混入已移出人员）或 'archived'（只读查询系统自带的已移出归档表，保留原去程/返程出票标注、移出原因与历史行程，适合统计“已出票未成行”人员）。
        - filter_issue 可选: all, staff, client, missing_trip, missing_room, missing_phone, diet, vip, conflict。
        - group_by 可选: arr_flight, dep_flight, dept, hotel, is_staff, attendance_status, vip_level（按维度聚合计数，不拉明细行）。
        - fields 可选: ''（默认）或 'trip'（仅返回身份+行程+出票状态字段，改航班/核票首选，体积省 65%）。
        - response_format 可选: concise（默认紧凑摘要）或 detailed（含完整行程对象）。
        - 按 names 批量检索时，未精确命中的姓名会自动返回 fuzzy_suggestions 同姓/近似候选，一步定位错别字。"""
        deps = ctx.deps
        st_mode = str(status or "active").strip().lower()
        if st_mode not in {"active", "archived"}:
            st_mode = "active"
        dedup_hit = _check_read_dedup(deps, "search_guests", {
            "query": str(query or "").strip().lower(),
            "filter_issue": str(filter_issue or "all").strip().lower(),
            "names": sorted(str(n or "").strip() for n in (names or []) if str(n or "").strip()),
            "group_by": str(group_by or "").strip().lower(),
            "response_format": str(response_format or "concise").strip().lower(),
            "fields": str(fields or "").strip().lower(),
            "status": st_mode,
            "offset": int(offset or 0),
            "limit": int(limit or 30),
            "project_id": str(project_id or deps.project_id or "").strip(),
        })
        if dedup_hit is not None:
            return dedup_hit
        pid, err = _resolve_project_id(deps, project_id)
        if err:
            return {"error": err}

        if st_mode == "archived":
            try:
                svc = BusinessService(deps.storage)
                arch_rows = svc.list_archived_guests(pid, account=deps.account, is_admin=deps.is_admin)
            except Exception as exc:
                return {"error": f"无权或无法查询已移出归档表：{exc}", "as_of": _now_as_of()}
            q_low = str(query or "").strip().lower()
            name_set = {str(n or "").strip() for n in (names or []) if str(n or "").strip()}
            matched_arch: list[dict[str, Any]] = []
            for r in arch_rows:
                nm = str(r.get("name") or "")
                if name_set and nm not in name_set:
                    continue
                if q_low:
                    hay = " ".join([
                        nm,
                        str(r.get("dept") or ""),
                        str(r.get("removed_reason") or ""),
                        json.dumps(r.get("extra_fields") or {}, ensure_ascii=False),
                    ]).lower()
                    if q_low not in hay:
                        continue
                matched_arch.append(r)
            off = max(0, int(offset or 0))
            lim = max(1, min(int(limit or 30), 500))
            page = matched_arch[off : off + lim]
            return {
                "as_of": _now_as_of(),
                "scope": "archived_only",
                "note": "以下均为已从总表移出的归档人员（不计入在册总人数），保留其原有出票等自定义字段、历史行程与移出原因。",
                "archived_total": len(arch_rows),
                "matched": len(matched_arch),
                "offset": off,
                "showing": len(page),
                "guests": page,
            }
        if all(_perm_level(deps, m) == "none" for m in ("overview", "master", "trips", "rooms", "transfers", "meals")):
            return {"error": "权限不足：当前账号无权检索嘉宾名单"}
        board = deps.storage.get_logistics_board(pid)
        if not isinstance(board, dict):
            return {"error": "未找到项目业务数据"}
        filtered = _filter_board_for_deps(board, deps)
        guests = filtered.get("guests") or []
        trips = filtered.get("trips") or []
        rooms = filtered.get("rooms") or []
        conflicts = filtered.get("conflicts") or []

        total_active_guests = len(guests)
        staff_count = sum(1 for g in guests if int(g.get("is_staff") or 0) == 1)
        client_count = max(0, total_active_guests - staff_count)

        trip_by_gid: dict[str, list[dict[str, Any]]] = {}
        for tr in trips:
            gid = str(tr.get("guest_id") or "")
            if gid:
                trip_by_gid.setdefault(gid, []).append(tr)
        room_by_gid: dict[str, str] = {}
        hotel_by_gid: dict[str, str] = {}
        for rm in rooms:
            hname = str(rm.get("hotel_name") or "").strip()
            label = f"{hname} {rm.get('room_no') or rm.get('room_type') or ''}".strip()
            for sl in rm.get("slots") or []:
                if isinstance(sl, dict) and sl.get("guest_id"):
                    sl_gid = str(sl["guest_id"])
                    room_by_gid[sl_gid] = label
                    if hname:
                        hotel_by_gid[sl_gid] = hname
        conflict_gids = {str(c.get("guest_id") or "") for c in conflicts if isinstance(c, dict) and c.get("guest_id")}

        q = str(query or "").strip().lower()
        name_set = {re.sub(r"\s+", "", str(n or "")).lower() for n in (names or []) if str(n or "").strip()}
        fi = str(filter_issue or "all").strip().lower()
        gb = str(group_by or "").strip().lower()
        rf = str(response_format or "concise").strip().lower()
        off = max(0, int(offset or 0))
        lim = max(1, min(int(limit or 30), 500))
        can_trips = _perm_level(deps, "trips") != "none" or _perm_level(deps, "overview") != "none"
        can_rooms = _perm_level(deps, "rooms") != "none" or _perm_level(deps, "overview") != "none"
        can_meals = _perm_level(deps, "meals") != "none" or _perm_level(deps, "overview") != "none"

        matched_raw: list[dict[str, Any]] = []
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

            if name_set:
                if re.sub(r"\s+", "", name).lower() not in name_set:
                    continue
            elif q:
                role_kw = "工作人员 员工 staff" if is_staff_flag else "客户 嘉宾 client"
                ef_txt = json.dumps(_parse_extra_fields(g.get("extra_fields")), ensure_ascii=False)
                hay = f"{name} {dept} {diet} {vip_lvl} {role_kw} {room_by_gid.get(gid, '')} {g.get('source_note') or ''} {ef_txt}".lower()
                if q not in hay:
                    continue
            matched_raw.append(g)

        if gb:
            allowed_gb = {"arr_flight", "dep_flight", "dept", "hotel", "is_staff", "attendance_status", "vip_level"}
            if gb not in allowed_gb:
                return _raise_recoverable_retry(f"参数 group_by='{gb}' 无效；合法维度仅为: {', '.join(sorted(allowed_gb))}。请更换合法维度重试。")
            groups_map: dict[str, dict[str, Any]] = {}
            for g in matched_raw:
                gid = str(g.get("guest_id") or g.get("id") or "")
                gname = str(g.get("name") or "")
                key = "未填写"
                if gb == "dept":
                    key = str(g.get("dept") or "").strip() or "未填部门"
                elif gb == "hotel":
                    key = hotel_by_gid.get(gid) or str(g.get("assigned_hotel_id") or "").strip() or "待分房"
                elif gb == "is_staff":
                    key = "工作人员" if int(g.get("is_staff") or 0) == 1 else "客户/嘉宾"
                elif gb == "attendance_status":
                    key = str(g.get("attendance_status") or "confirmed").strip() or "confirmed"
                elif gb == "vip_level":
                    key = str(g.get("vip_level") or "").strip() or "普通"
                elif gb in {"arr_flight", "dep_flight"}:
                    want_dir = "departure" if gb == "dep_flight" else "arrival"
                    t_match = next(
                        (t for t in (trip_by_gid.get(gid) or []) if str(t.get("direction") or "arrival") == want_dir and str(t.get("status") or "active") != "cancelled"),
                        None,
                    )
                    if t_match:
                        d_s = str(t_match.get("trip_date") or "").strip()
                        no_s = str(t_match.get("transport_no") or "").strip()
                        tm_s = str(t_match.get("trip_time") or t_match.get("eta") or "").strip()
                        key = " ".join(p for p in (no_s or "待定", d_s, tm_s) if p).strip()
                    else:
                        key = "未填行程"
                bucket = groups_map.setdefault(key, {"key": key, "count": 0, "sample_names": []})
                bucket["count"] += 1
                if len(bucket["sample_names"]) < 5 and gname:
                    bucket["sample_names"].append(gname)
            groups_sorted = sorted(groups_map.values(), key=lambda x: (-x["count"], x["key"]))
            return {
                "group_by": gb,
                "total_matched": len(matched_raw),
                "total_active_guests": total_active_guests,
                "staff_count": staff_count,
                "client_count": client_count,
                "group_count": len(groups_sorted),
                "groups": groups_sorted[:50],
            }

        sliced_raw = matched_raw[off : off + lim]
        trip_only = str(fields or "").strip().lower() in {"trip", "trips"}
        compact_mode = (rf != "detailed") or (len(sliced_raw) > 30)
        out_guests: list[dict[str, Any]] = []
        for g in sliced_raw:
            gid = str(g.get("guest_id") or g.get("id") or "")
            phone_raw = str(g.get("mobile") or g.get("phone") or "").strip()
            extra = _parse_extra_fields(g.get("extra_fields"))
            snote = str(g.get("source_note") or "").strip()
            item: dict[str, Any] = {
                "guest_id": gid,
                "name": str(g.get("name") or ""),
                "dept": str(g.get("dept") or ""),
                "is_staff": int(g.get("is_staff") or 0) == 1,
            }
            if trip_only:
                if extra:
                    trip_extra = {k: v for k, v in extra.items() if str(v or "").strip() and any(w in str(k) for w in ("出票", "票号", "航班", "行程", "去程", "返程", "到达", "离开", "备注"))}
                    if trip_extra:
                        item["extra_fields"] = trip_extra
                if snote:
                    item["source_note"] = snote
                if can_trips:
                    tlist = trip_by_gid.get(gid) or []
                    t_out = []
                    for t in tlist:
                        td: dict[str, Any] = {
                            "dir": "去" if t.get("direction") != "departure" else "返",
                            "date": str(t.get("trip_date") or ""),
                            "no": str(t.get("transport_no") or ""),
                        }
                        if str(t.get("trip_time") or t.get("eta") or "").strip():
                            td["time"] = str(t.get("trip_time") or t.get("eta") or "").strip()
                        if str(t.get("route") or "").strip():
                            td["route"] = str(t.get("route") or "").strip()
                        t_out.append(td)
                    if t_out:
                        item["trips"] = t_out
                out_guests.append(item)
                continue
            if str(g.get("gender") or "").strip():
                item["gender"] = str(g.get("gender")).strip()
            if str(g.get("vip_level") or "").strip():
                item["vip_level"] = str(g.get("vip_level")).strip()
            if str(g.get("attendance_status") or "confirmed") != "confirmed":
                item["attendance_status"] = str(g.get("attendance_status"))
            if extra:
                item["extra_fields"] = extra
            if snote:
                item["source_note"] = snote
            if phone_raw and (rf == "detailed" or len(sliced_raw) <= 100):
                item["phone_masked"] = mask_phone(phone_raw)
            if rf == "detailed":
                item["has_conflict"] = gid in conflict_gids
                if g.get("id_card"):
                    item["id_card_masked"] = mask_id_card(g.get("id_card"))
            if can_trips:
                tlist = trip_by_gid.get(gid) or []
                if compact_mode:
                    t_sum = [f"{'来' if t.get('direction') != 'departure' else '去'}:{t.get('trip_date') or ''}/{t.get('transport_no') or ''}" for t in tlist]
                    if t_sum:
                        item["trips"] = t_sum
                else:
                    item["trips"] = [
                        {
                            "direction": t.get("direction"),
                            "no": t.get("transport_no"),
                            "date": t.get("trip_date"),
                            "time": str(t.get("trip_time") or t.get("eta") or "").strip(),
                            "route": str(t.get("route") or t.get("terminal") or "").strip(),
                            "eta": t.get("eta"),
                            "terminal": t.get("terminal"),
                        }
                        for t in tlist
                    ]
            if can_rooms and (not compact_mode or room_by_gid.get(gid)):
                item["room"] = room_by_gid.get(gid) or "待分房"
                hid_cur = str(g.get("assigned_hotel_id") or "").strip()
                if hid_cur:
                    item["assigned_hotel_id"] = hid_cur
                    h_name = hotel_by_gid.get(gid) or ""
                    if not h_name:
                        for h_cfg in (board.get("hotels_config") or []):
                            if isinstance(h_cfg, dict) and str(h_cfg.get("id") or h_cfg.get("hotel_id") or "") == hid_cur:
                                h_name = str(h_cfg.get("name") or h_cfg.get("hotel_name") or "")
                                break
                    if h_name:
                        item["assigned_hotel_name"] = h_name
            if can_rooms:
                rpm = str(g.get("room_pref_mode") or "").strip()
                rtp = str(g.get("room_type_pref") or "").strip()
                rgid = str(g.get("room_group_id") or "").strip()
                if rpm:
                    item["room_pref_mode"] = rpm
                if rtp:
                    item["room_type_pref"] = rtp
                if rgid:
                    mates = [str(og.get("name") or "") for og in guests if str(og.get("room_group_id") or "").strip() == rgid and str(og.get("guest_id") or og.get("id") or "") != gid]
                    if mates:
                        item["roommates"] = mates
            if can_meals and str(g.get("diet_note") or "").strip():
                item["diet_note"] = str(g.get("diet_note")).strip()
            out_guests.append(item)

        has_more = (off + len(out_guests)) < len(matched_raw)
        res_sg: dict[str, Any] = {
            "as_of": _now_as_of(),
            "total_matched": len(matched_raw),
            "total_active_guests": total_active_guests,
            "staff_count": staff_count,
            "client_count": client_count,
            "offset": off,
            "showing": len(out_guests),
            "has_more": has_more,
            "next_offset": (off + len(out_guests)) if has_more else None,
            "response_format": "trip" if trip_only else ("detailed" if rf == "detailed" else "concise"),
            "compact": compact_mode,
            "guests": out_guests,
        }
        if name_set:
            found_norm = {re.sub(r"\s+", "", str(g.get("name") or "")).lower() for g in matched_raw}
            missing_names = [str(n).strip() for n in (names or []) if str(n).strip() and re.sub(r"\s+", "", str(n)).lower() not in found_norm]
            if missing_names:
                res_sg["not_found"] = missing_names
                fuzzy: dict[str, list[dict[str, str]]] = {}
                for mn in missing_names[:10]:
                    mn_c = re.sub(r"\s+", "", mn)
                    cands: list[tuple[int, dict[str, str]]] = []
                    for g in guests:
                        gn = re.sub(r"\s+", "", str(g.get("name") or ""))
                        if not gn:
                            continue
                        score = 0
                        if mn_c and gn[0] == mn_c[0]:
                            score += 2
                        shared = len(set(mn_c) & set(gn))
                        if shared >= max(1, min(len(mn_c), len(gn)) - 1):
                            score += shared * 2
                        if score >= 3:
                            cands.append((score, {"guest_id": str(g.get("guest_id") or g.get("id") or ""), "name": str(g.get("name") or ""), "dept": str(g.get("dept") or "")}))
                    if cands:
                        cands.sort(key=lambda x: x[0], reverse=True)
                        fuzzy[mn] = [c[1] for c in cands[:4]]
                if fuzzy:
                    res_sg["fuzzy_suggestions"] = fuzzy
        return res_sg

    @agent.tool
    def search_reference_tables(
        ctx: RunContext[WorkdeskAgentDeps],
        query: str = "",
        table_name: str = "",
        names: list[str] | None = None,
        offset: int = 0,
        limit: int = 30,
        project_id: str = "",
    ) -> dict[str, Any]:
        """只读检索或分页读取本项目关联的参考表（单次最多 200 行，支持 offset 翻页与 names 批量查；自动脱敏手机号与身份证号）。"""
        deps = ctx.deps
        pid, err = _resolve_project_id(deps, project_id)
        if err:
            return {"error": err}
        if not deps.is_admin:
            if _allowed_hotel_set(deps) or (
                _perm_level(deps, "master") == "none" and _perm_level(deps, "overview") == "none"
            ):
                return {"error": "权限不足：仅管理员或具备汇总表/总览权限的成员可检索项目参考表"}
        return _cap_tool_payload(
            _search_reference_table_rows(
                deps.storage,
                pid,
                query=query,
                table_name=table_name,
                names=names,
                offset=offset,
                limit=limit,
                mask_pii=True,
                exact_name=False,
            ),
            hint="请传 names 精准查或缩小 limit/query",
        )

    @agent.tool
    def reconcile_table_with_master(
        ctx: RunContext[WorkdeskAgentDeps],
        source: str = "attachment",
        filename: str = "",
        sheet: str = "",
        project_id: str = "",
    ) -> dict[str, Any]:
        """【核对外部表首选·第1步】将对话附件（source='attachment'）或项目参考表（source='reference'）与总表全量比对，在后端冻结不可变快照并返回 reconcile_job_id 与精简摘要（各桶计数、前5条样本、完整同名冲突名单、仅表内名单）。严禁先拉全表再比对。"""
        return _reconcile_table_with_master_impl(
            ctx.deps,
            source=source,
            filename=filename,
            sheet=sheet,
            project_id=project_id,
        )

    @agent.tool(prepare=_prep_master_edit_tool)
    def apply_reconcile_job(
        ctx: RunContext[WorkdeskAgentDeps],
        reconcile_job_id: str,
        set_fields: dict[str, Any] | None = None,
        set_extra_fields: dict[str, Any] | None = None,
        copy_columns: dict[str, str] | None = None,
        exclude_names: list[str] | None = None,
        disambiguation_map: dict[str, str] | None = None,
        allow_skip_ambiguous: bool = False,
        create_missing: bool = False,
        notification_mode: str = "notify",
        project_id: str = "",
    ) -> dict[str, Any]:
        """【核对后批量落库·第2步】基于 reconcile_table_with_master 返回的 reconcile_job_id 快照，由后端代码一次性确定性更新所有匹配人员（支持 1~500 人，天然幂等防重）。示例：set_extra_fields={'出票状态': '已出票'}，或 copy_columns={'票号': '票号', '航班号': 'arr_flight'}。多段联程写入 arr_flight/dep_flight 时必须用 ' / ' 写全纯航班/车次号（如 'CN7139 / EU2795'，勿混入日期、勿截断单段），后端与接送机原生自动取去程末段/返程首段。若快照存在未消歧同名冲突会被代码拦截，需传 disambiguation_map={姓名或行号: guest_id}。"""
        return _apply_reconcile_job_impl(
            ctx.deps,
            reconcile_job_id=reconcile_job_id,
            set_fields=set_fields,
            set_extra_fields=set_extra_fields,
            copy_columns=copy_columns,
            exclude_names=exclude_names,
            disambiguation_map=disambiguation_map,
            allow_skip_ambiguous=allow_skip_ambiguous,
            create_missing=create_missing,
            notification_mode=notification_mode,
            project_id=project_id,
        )

    @agent.tool
    def get_module_summary(
        ctx: RunContext[WorkdeskAgentDeps],
        module: str,
        date: str = "",
        category: str = "all",
        include_details: bool = False,
        limit: int = 15,
        project_id: str = "",
    ) -> dict[str, Any]:
        """统一只读态势与模块摘要入口。module 可选:
        - 'overview': 项目总览 KPI、酒店概况、饮食摘要与参考表清单
        - 'trips': 往返航班批次与人数分布（按人数降序，查大部队航班首选）
        - 'transfers': 接送机批次摘要（可按 date=YYYY-MM-DD 筛选）
        - 'rooms': 住宿分房概况（排房前传 include_details=True 获取完整房源与行程窗）
        - 'meals': 餐食排桌摘要（可按 date 筛选）
        - 'exceptions': 冲突、现场上报与待审批（category 可选 all/conflicts/field_reports/pending_approvals）"""
        dedup_hit = _check_read_dedup(ctx.deps, "get_module_summary", {
            "module": str(module or "").strip().lower(),
            "date": str(date or "").strip(),
            "category": str(category or "all").strip().lower(),
            "include_details": bool(include_details),
            "limit": int(limit or 15),
            "project_id": str(project_id or ctx.deps.project_id or "").strip(),
        })
        if dedup_hit is not None:
            return dedup_hit
        raw_mod = _get_module_summary_impl(
            ctx.deps,
            module=module,
            date=date,
            category=category,
            include_details=include_details,
            limit=limit,
            project_id=project_id,
        )
        if isinstance(raw_mod, dict) and "as_of" not in raw_mod:
            raw_mod["as_of"] = _now_as_of()
        return _cap_tool_payload(
            raw_mod,
            hint="请传 date 筛选或保持 include_details=False",
        )

    @agent.tool
    def search_project_rules(
        ctx: RunContext[WorkdeskAgentDeps],
        query: str,
        project_id: str = "",
        limit: int = 5,
    ) -> dict[str, Any]:
        """按需检索管理员「技能库（Playbooks）」中的业务 SOP/示例规范与项目备注。若项目上下文已注明技能库为 0 条，请勿调用。"""
        deps = ctx.deps
        pid = str(project_id or deps.project_id or "").strip()
        if pid:
            _, err = _resolve_project_id(deps, pid)
            if err:
                return {"error": err}
        q = str(query or "").strip()
        if not q:
            return {"error": "检索关键词不能为空"}
        lim = max(1, min(int(limit or 5), 20))
        dedup_hit = _check_read_dedup(deps, "search_project_rules", {"query": q.lower(), "project_id": pid, "limit": lim})
        if dedup_hit is not None:
            return dedup_hit

        docs: list[tuple[str, str, str, str]] = []
        try:
            snap = deps.storage.get_snapshot()
            for pb in snap.get("playbooks") or []:
                if isinstance(pb, dict):
                    title = str(pb.get("name") or pb.get("title") or "经验规范")
                    steps_val = pb.get("steps")
                    steps_txt = "\n".join(f"{i+1}. {x}" for i, x in enumerate(steps_val)) if isinstance(steps_val, list) else str(steps_val or "")
                    kw_val = pb.get("keywords")
                    kw_txt = " ".join(str(x) for x in kw_val) if isinstance(kw_val, list) else str(kw_val or "")
                    sections = []
                    if pb.get("guardrail") or pb.get("redlines"):
                        sections.append(f"【红线保护】\n{pb.get('guardrail') or pb.get('redlines')}")
                    if pb.get("input_spec"):
                        sections.append(f"【输入与示例】\n{pb.get('input_spec')}")
                    if steps_txt:
                        sections.append(f"【标准步骤】\n{steps_txt}")
                    if pb.get("verify_spec") or pb.get("acceptance"):
                        sections.append(f"【核对验收】\n{pb.get('verify_spec') or pb.get('acceptance')}")
                    if pb.get("description"):
                        sections.append(str(pb.get("description")))
                    body = "\n".join(sections).strip()
                    if body:
                        docs.append(("playbook", title, kw_txt, body))
            if pid:
                for t in snap.get("tasks") or []:
                    if isinstance(t, dict) and str(t.get("id") or "") == pid:
                        for nd in (t.get("timeline") or [])[-30:]:
                            if isinstance(nd, dict) and nd.get("kind") == "note" and nd.get("text"):
                                docs.append(("project_note", f"项目备注 {nd.get('time_label') or ''}", "", str(nd.get("text"))))
                        if t.get("ai_summary"):
                            docs.append(("project_summary", "最新项目纪要", "", str(t.get("ai_summary"))))
        except Exception:
            pass

        if not docs:
            return {"matches": [], "note": "当前技能库与项目备注均为 0 条，请勿重复调用 search_project_rules，直接按系统提示词或总表已有记录执行。"}

        raw_tokens = [t.lower() for t in re.findall(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]{2,}", q) if t]
        if not raw_tokens:
            raw_tokens = [q.lower()]
        search_terms: list[str] = list(dict.fromkeys(raw_tokens))
        for tok in raw_tokens:
            if len(tok) >= 4 and all("\u4e00" <= ch <= "\u9fff" for ch in tok):
                for idx_c in range(len(tok) - 1):
                    bg = tok[idx_c:idx_c + 2]
                    if bg not in search_terms:
                        search_terms.append(bg)

        scored: list[tuple[int, str, str, str]] = []
        for kind, title, kw_txt, body in docs:
            tl, kl, bl = title.lower(), kw_txt.lower(), body.lower()
            score = 0
            if q.lower() in tl:
                score += 20
            for term in search_terms[:24]:
                if term in tl:
                    score += 6
                if term in kl:
                    score += 5
                if term in bl:
                    score += 2
            if score > 0:
                scored.append((score, kind, title, body))

        scored.sort(key=lambda x: x[0], reverse=True)
        matches: list[dict[str, str]] = []
        for _, kind, title, body in scored[:lim]:
            matches.append({
                "kind": kind,
                "title": title,
                "content": body[:8000] if kind == "playbook" else body[:2000],
            })
        if not matches:
            return {
                "query": q,
                "matches": [],
                "available_titles": [d[1] for d in docs[:10]],
                "note": "未命中关键词，可参考 available_titles 直接按标题查询一次，不要盲目重复搜索。",
            }
        return {"query": q, "matches": matches}

    @agent.tool(prepare=_prep_master_edit_tool)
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
        attendance_status: str = "",
        extra_fields: dict[str, str] | None = None,
        autofill_from_reference: bool = True,
        notify_modules: list[str] | None = None,
        change_summary: str = "",
        guest_id: str = "",
        project_id: str = "",
        notification_mode: str = "notify",
    ) -> dict[str, Any]:
        """【仅限管理员/汇总表编辑权限】权威新增或更新汇总表人员，并自动从项目参考表安全补齐性别/手机号/身份证号（隐私不外泄），落库后自动向右侧「变更协同流」广播知会下游模块。多段联程请在 arr_flight/dep_flight 用 ' / ' 写全纯航班/车次号（如 'CN7139 / EU2795'、'V3140 / G108'，勿混入日期），arr_time/dep_time 同步用 ' / ' 对应（隔夜中转如 '12-19 07:40-09:25 / 12-20 08:00-10:25'，单程跨夜红眼/卧铺如 '20:20-06:51(+1)'）；后端与接送机原生自动取去程末段/返程首段，不会错乱，勿截断单段或退回 extra_fields。"""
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
                        "error": f"汇总表中存在 {len(same_name)} 位同名人员「{clean_name}」，请指定 guest_id 或先向用户确认部门。",
                        "needs_confirmation": True,
                        "candidates": [
                            {"guest_id": str(g.get("guest_id") or ""), "name": str(g.get("name") or ""), "dept": str(g.get("dept") or ""), "phone_masked": mask_phone(g.get("mobile") or g.get("phone") or "")}
                            for g in same_name[:6]
                        ],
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
        ref_gender = str(ref_fields.get("gender") or "").strip()
        if ref_gender.startswith("[未计算公式") or ref_gender.startswith("="):
            ref_gender = ""
        if not final_gender and ref_gender in ("男", "女"):
            final_gender = ref_gender
            autofilled_fields.append("性别")

        final_mobile = str(ex.get("mobile") or ex.get("phone") or "").strip()
        if not final_mobile and ref_fields.get("mobile"):
            final_mobile = str(ref_fields["mobile"]).strip()
            autofilled_fields.append("手机号")

        final_id_card = str(ex.get("id_card") or "").strip()
        if not final_id_card and ref_fields.get("id_card"):
            final_id_card = str(ref_fields["id_card"]).strip()
            autofilled_fields.append("身份证号")

        # Derive gender from 18-digit / 15-digit Chinese ID card when gender is still empty
        if not final_gender and final_id_card:
            clean_id = re.sub(r"\s+", "", final_id_card)
            if len(clean_id) == 18 and clean_id[16].isdigit():
                final_gender = "男" if int(clean_id[16]) % 2 == 1 else "女"
                autofilled_fields.append("性别(身份证推算)")
            elif len(clean_id) == 15 and clean_id[14].isdigit():
                final_gender = "男" if int(clean_id[14]) % 2 == 1 else "女"
                autofilled_fields.append("性别(身份证推算)")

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
            if arr_date: payload["arr_date"] = arr_date.strip()
            if arr_flight: payload["arr_flight"] = arr_flight.strip()
            if arr_time: payload["arr_time"] = arr_time.strip()
        if any((dep_date, dep_flight, dep_time)):
            if dep_date: payload["dep_date"] = dep_date.strip()
            if dep_flight: payload["dep_flight"] = dep_flight.strip()
            if dep_time: payload["dep_time"] = dep_time.strip()
        if isinstance(extra_fields, dict) and extra_fields:
            payload["extra_fields"] = {
                str(k).strip(): str(v or "").strip()
                for k, v in extra_fields.items()
                if str(k).strip()
            }

        try:
            return _submit_agent_plan(deps, pid, 'master_upsert', {'guest':payload}, notification_mode)
        except (ValueError, PermissionError) as exc:
            return {'error':str(exc)}


    @agent.tool(prepare=_prep_master_edit_tool)
    def batch_upsert_master_guests_tool(
        ctx: RunContext[WorkdeskAgentDeps],
        guests: list[dict[str, Any]],
        create_missing: bool = False,
        notification_mode: str = "notify",
        project_id: str = "",
    ) -> dict[str, Any]:
        """【仅限管理员/汇总表编辑权限】单次批量更新或新增 1~200 名汇总表人员（如批量标记已出票、补充票号/航班/备注/VIP/扩展字段）。每个元素为字典，至少含 name 或 guest_id，支持 dept、vip_level、diet_note、attendance_status、source_note、arr_date/arr_flight/arr_time/arr_route/dep_date/dep_flight/dep_time/dep_route、extra_fields。多段联程请用 ' / ' 写全纯航班/车次号（如 'CN7139 / EU2795'，勿混入日期）并同步用 ' / ' 写全时刻/航线（隔夜中转如 '12-19 07:40-09:25 / 12-20 08:00-10:25'，单程跨夜如 '20:20-06:51(+1)'）；后端与接送机原生自动取去程末段/返程首段，勿截断单段或改塞 extra_fields。未传字段自动保留原值。"""
        return _batch_upsert_master_guests_impl(
            ctx.deps,
            guests=guests,
            create_missing=create_missing,
            notification_mode=notification_mode,
            project_id=project_id,
        )

    @agent.tool(prepare=_prep_master_edit_tool)
    def remove_master_guest_tool(
        ctx: RunContext[WorkdeskAgentDeps],
        name: str,
        dept: str = "",
        guest_id: str = "",
        reason: str = "",
        notification_mode: str = "notify",
        notify_modules: list[str] | None = None,
        project_id: str = "",
    ) -> dict[str, Any]:
        """【仅限管理员/汇总表编辑权限】生成待人工核对的具体人员移出计划，并自动释放其未封账的酒店房态、接送机、餐食与行程，同时向右侧「变更协同流」广播知会下游模块。"""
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
            return _submit_agent_plan(deps, pid, 'master_remove', {'guest_ids':[gid]}, notification_mode)
        except (ValueError, PermissionError) as exc:
            return {'error':str(exc)}

    @agent.tool(prepare=_prep_write_tool)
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
        _ensure_active(deps)
        cr = deps.chat_store.create_change_request(
            project_id=pid,
            thread_id=deps.thread_id,
            proposer_id=deps.account_id,
            proposer_name=f"{deps.username}（AI 协同）",
            target_entity=clean_target or "项目变更",
            summary=clean_sum,
            impact_level="L1",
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

    @agent.tool(prepare=_prep_rooms_assign_tool)
    def set_guest_room_preferences(
        ctx: RunContext[WorkdeskAgentDeps],
        items: list[RoomPrefItem],
        project_id: str = "",
    ) -> dict[str, Any]:
        """批量设置人员的前置住宿偏好（同住绑定、必须单住、恢复默认、指定房型）。
        - 若未传 mode 但包含 2 人及以上且未传 unbind=true，自动按 mode="paired" 绑定同住。
        - 示例：[{"guest_names": ["胡世武", "王芳"], "mode": "paired", "room_type_pref": "大床"}, {"guest_names": ["赵国庆"], "mode": "solo", "room_type_pref": "套房"}]
        """
        deps = ctx.deps
        pid, err = _resolve_project_id(deps, project_id)
        if err:
            return {"error": err}
        if not deps.is_admin and deps.ai_access == "read":
            return {"error": "当前账号 AI 权限为只读，无法修改住宿偏好"}
        caps = capabilities(deps.account, is_admin=deps.is_admin)["actions"]
        if "rooms.assign" not in caps:
            return {"error": "当前账号缺少住宿分配权限（rooms.assign），无法设置住宿偏好"}
        if not isinstance(items, list) or not items:
            return {"error": "items 不能为空，请提供至少一条住宿偏好设置"}

        board = deps.storage.get_logistics_board(pid)
        active_guests = [
            g for g in (board.get("guests") or [])
            if str(g.get("status") or "active") == "active"
            and str(g.get("attendance_status") or "confirmed") != "cancelled"
        ]
        by_id = {str(g.get("guest_id") or ""): g for g in active_guests if g.get("guest_id")}
        by_name: dict[str, list[dict[str, Any]]] = {}
        for g in active_guests:
            nk = re.sub(r"\s+", "", str(g.get("name") or "")).lower()
            if nk:
                by_name.setdefault(nk, []).append(g)

        results: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for idx, raw_it in enumerate(items):
            if hasattr(raw_it, "model_dump"):
                it = raw_it.model_dump(exclude_unset=True)
            elif isinstance(raw_it, dict):
                it = raw_it
            else:
                errors.append({"index": idx, "error": "条目格式无效"})
                continue
            raw_ids = [str(x).strip() for x in (it.get("guest_ids") or []) if str(x).strip()]
            if it.get("guest_id"):
                gid_s = str(it.get("guest_id")).strip()
                if gid_s and gid_s not in raw_ids:
                    raw_ids.insert(0, gid_s)
            raw_names = [str(x).strip() for x in (it.get("guest_names") or []) if str(x).strip()]
            if it.get("guest_name"):
                gn_s = str(it.get("guest_name")).strip()
                if gn_s and gn_s not in raw_names:
                    raw_names.insert(0, gn_s)

            resolved_ids: list[str] = []
            resolved_names: list[str] = []
            item_err = ""
            for gid_i in raw_ids:
                if gid_i in by_id:
                    resolved_ids.append(gid_i)
                    resolved_names.append(str(by_id[gid_i].get("name") or gid_i))
                else:
                    item_err = f"未找到 guest_id={gid_i}"
                    break
            if not item_err:
                for nm in raw_names:
                    nk = re.sub(r"\s+", "", nm).lower()
                    hits = by_name.get(nk) or []
                    if not hits:
                        item_err = f"总表中未找到人员「{nm}」"
                        break
                    if len(hits) > 1:
                        depts = " / ".join(f"{h.get('name')}({h.get('dept') or '无部门'}, id={h.get('guest_id')})" for h in hits)
                        item_err = f"存在重名人员「{nm}」：{depts}，请传 guest_ids 精确指定"
                        break
                    gid_h = str(hits[0].get("guest_id") or "")
                    if gid_h not in resolved_ids:
                        resolved_ids.append(gid_h)
                        resolved_names.append(str(hits[0].get("name") or nm))
            if item_err or not resolved_ids:
                errors.append({"index": idx, "names": raw_names, "error": item_err or "未提供有效人员"})
                continue

            mode = it.get("mode")
            unbind = bool(it.get("unbind"))
            if mode is None and not unbind and len(resolved_ids) >= 2:
                mode = "paired"
            payload: dict[str, Any] = {"guest_ids": resolved_ids}
            if mode is not None:
                payload["mode"] = str(mode).strip()
            if unbind:
                payload["unbind"] = True
            if "room_type_pref" in it and it.get("room_type_pref") is not None:
                payload["room_type_pref"] = str(it.get("room_type_pref") or "").strip()

            try:
                r_act = deps.storage.logistics_room_action(pid, "set_room_pref", payload)
                results.append({
                    "names": resolved_names,
                    "guest_ids": resolved_ids,
                    "mode": r_act.get("mode") or mode or "keep",
                    "room_type_pref": r_act.get("room_type_pref") if "room_type_pref" in r_act else payload.get("room_type_pref"),
                    "room_group_id": r_act.get("room_group_id") or "",
                })
            except Exception as exc:
                errors.append({"index": idx, "names": resolved_names, "error": str(exc)})

        if results:
            deps.tool_events.append({
                "kind": "room_pref_updated",
                "tool": "set_guest_room_preferences",
                "status": "done",
                "updated_count": len(results),
            })
        return {
            "ok": len(errors) == 0,
            "updated_count": len(results),
            "results": results,
            "errors": errors,
        }

    @agent.tool
    def get_project_change_log(
        ctx: RunContext[WorkdeskAgentDeps],
        module: str = "",
        status: str = "",
        limit: int = 20,
        project_id: str = "",
    ) -> dict[str, Any]:
        """只读查询本项目最近的业务变更审计日志（包含操作者、时间、模块、动作、对象与字段变更摘要；不含其他会话对话原文）。
        - module 可选: ''（全部）, master, rooms, trips, transfers, meals
        - status 可选: ''（全部）, applied, pending, rejected, rolled_back"""
        deps = ctx.deps
        pid, err = _resolve_project_id(deps, project_id)
        if err:
            return {"error": err}
        mod_f = str(module or "").strip().lower()
        st_f = str(status or "").strip().lower()
        lim = max(1, min(int(limit or 20), 100))
        dedup_hit = _check_read_dedup(deps, "get_project_change_log", {
            "project_id": pid, "module": mod_f, "status": st_f, "limit": lim,
        })
        if dedup_hit is not None:
            return dedup_hit

        entries: list[dict[str, Any]] = []
        try:
            svc = BusinessService(deps.storage)
            plans = svc.feed(pid, account=deps.account, is_admin=deps.is_admin)
            for p_item in plans or []:
                if not isinstance(p_item, dict):
                    continue
                pm = str(p_item.get("module") or "").lower()
                ps = str(p_item.get("status") or "").lower()
                if mod_f and pm != mod_f:
                    continue
                if st_f and ps != st_f:
                    continue
                raw_diffs = p_item.get("diffs") or []
                diff_briefs: list[str] = []
                for d in raw_diffs[:20]:
                    if not isinstance(d, dict):
                        continue
                    g_lbl = str(d.get("name") or d.get("guest_id") or d.get("target") or "").strip()
                    ch_list = d.get("changes") or d.get("fields") or []
                    if isinstance(ch_list, list) and ch_list:
                        def _fmt_val(v: Any) -> str:
                            if v is None or v == "":
                                return "空"
                            if isinstance(v, (dict, list)):
                                s_v = json.dumps(v, ensure_ascii=False)
                            else:
                                s_v = str(v)
                            return s_v[:120] + ("…" if len(s_v) > 120 else "")

                        f_parts: list[str] = []
                        for c in ch_list[:15]:
                            if isinstance(c, dict):
                                fn = str(c.get("label") or c.get("field") or "").strip()
                                if "before" in c or "after" in c:
                                    b_s = _fmt_val(c.get("before"))
                                    a_s = _fmt_val(c.get("after"))
                                    f_parts.append(f"{fn}:{b_s}→{a_s}" if fn else f"{b_s}→{a_s}")
                                elif fn:
                                    f_parts.append(fn)
                            else:
                                f_parts.append(str(c)[:40])
                        joined = "; ".join(f_parts)
                        diff_briefs.append(f"{g_lbl}[{joined}]" if g_lbl else joined)
                    elif g_lbl:
                        diff_briefs.append(g_lbl)
                ts_val = int(p_item.get("executed_at") or p_item.get("created_at") or 0)
                ts_str = datetime.fromtimestamp(ts_val, timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S") if ts_val else ""
                entries.append({
                    "_ts": ts_val,
                    "time": ts_str,
                    "source": "business_plan",
                    "plan_id": str(p_item.get("id") or ""),
                    "actor": str(p_item.get("owner_name") or p_item.get("owner") or ""),
                    "module": pm,
                    "action": str(p_item.get("kind") or p_item.get("action") or ""),
                    "status": ps,
                    "requires_review": bool(p_item.get("requires_review")),
                    "review_reasons": list(p_item.get("review_reasons") or []),
                    "affected_count": len(raw_diffs),
                    "summary": str(p_item.get("summary") or "")[:160],
                    "targets": diff_briefs,
                })
        except Exception:
            pass

        if deps.chat_store is not None and hasattr(deps.chat_store, "list_change_requests"):
            try:
                crs = deps.chat_store.list_change_requests(project_id=pid, limit=30)
                for cr in crs or []:
                    if not isinstance(cr, dict):
                        continue
                    crs_st = str(cr.get("status") or "").lower()
                    if st_f and crs_st != st_f:
                        continue
                    aff = [str(m).lower() for m in (cr.get("affected_modules") or [])]
                    if mod_f and mod_f not in aff:
                        continue
                    ts_val = int(cr.get("updated_at") or cr.get("created_at") or 0)
                    ts_str = datetime.fromtimestamp(ts_val, timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S") if ts_val else ""
                    entries.append({
                        "_ts": ts_val,
                        "time": ts_str,
                        "source": "change_request",
                        "req_id": str(cr.get("req_id") or ""),
                        "actor": str(cr.get("proposer_name") or ""),
                        "module": ",".join(aff) or "master",
                        "action": f"propose({cr.get('impact_level') or 'L1'})",
                        "status": crs_st,
                        "target": str(cr.get("target_entity") or ""),
                        "summary": str(cr.get("summary") or "")[:160],
                    })
            except Exception:
                pass

        entries.sort(key=lambda x: x.get("_ts", 0), reverse=True)
        cleaned = [{k: v for k, v in e.items() if k != "_ts"} for e in entries[:lim]]
        return {
            "as_of": _now_as_of(),
            "project_id": pid,
            "total": len(entries),
            "showing": len(cleaned),
            "changes": cleaned,
        }

    @agent.tool
    def lookup_transport_schedule(
        ctx: RunContext[WorkdeskAgentDeps],
        transport_no: str,
        trip_date: str = "",
        nocache: bool = False,
    ) -> dict[str, Any]:
        """只读查询指定航班号或火车车次在某日的起降/发到时刻与站点信息（复用系统航班 Worker 与 12306 接口，绝不修改任何业务表）。
        - transport_no: 航班号或车次号（如 'CZ6257'、'CA1234'、'G123'、'D25'）
        - trip_date: 日期 'YYYY-MM-DD'，留空默认今天（北京时间）
        - 注意：当前仅支持按具体航班号/车次号查询，不支持按起终点城市搜索全天航线。"""
        deps = ctx.deps
        code = str(transport_no or "").strip().upper()
        if not code:
            return {"error": "请提供具体的航班号或车次号（例如 CZ6257、G123）"}
        dt = str(trip_date or "").strip()
        if not dt:
            dt = _now_as_of()[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", dt):
            return {"error": f"日期格式需为 YYYY-MM-DD，收到：{dt}"}

        dedup_hit = _check_read_dedup(deps, "lookup_transport_schedule", {
            "transport_no": code, "trip_date": dt, "nocache": bool(nocache),
        })
        if dedup_hit is not None:
            return dedup_hit

        try:
            from domains.logistics import (
                _call_flight_worker_batch,
                _call_train_worker_lookup,
                _lookup_train_12306,
                _split_transport_codes,
            )
        except Exception as exc:
            return {"error": f"行程查询模块暂不可用：{exc}", "as_of": _now_as_of()}

        lg_store = getattr(deps.storage, "logistics", None)
        if not nocache and lg_store is not None and hasattr(lg_store, "_get_schedule_cache_map"):
            try:
                cmap = lg_store._get_schedule_cache_map({(dt, code)})
                cached = cmap.get((dt, code))
                if cached and (cached.get("dep_time") or cached.get("arr_time") or cached.get("route")):
                    segs: list[Any] = []
                    if cached.get("segments_json"):
                        try:
                            segs = json.loads(str(cached.get("segments_json")))
                        except Exception:
                            segs = []
                    return {
                        "as_of": _now_as_of(),
                        "ok": True,
                        "from_cache": True,
                        "transport_no": code,
                        "trip_date": dt,
                        "transport_type": str(cached.get("transport_type") or ""),
                        "airline": str(cached.get("airline") or ""),
                        "dep_time": str(cached.get("dep_time") or ""),
                        "arr_time": str(cached.get("arr_time") or ""),
                        "dep_station": str(cached.get("dep_station") or ""),
                        "arr_station": str(cached.get("arr_station") or ""),
                        "route": str(cached.get("route") or ""),
                        "trip_time": str(cached.get("trip_time") or ""),
                        "segments": segs,
                        "source": str(cached.get("source") or "cache"),
                    }
            except Exception:
                pass

        cfg = (
            lg_store.get_worker_config(include_secret=True)
            if (lg_store is not None and hasattr(lg_store, "get_worker_config"))
            else {}
        )
        legs_parsed = _split_transport_codes(code)
        kind = legs_parsed[0][0] if legs_parsed else ("train" if re.match(r"^[GDZTKCLYS]\d+", code) else "flight")

        try:
            if kind == "train":
                train_w_url = str(cfg.get("train_worker_url") or "").strip()
                train_w_tok = str(cfg.get("train_worker_token") or "").strip()
                r_t = None
                if train_w_url:
                    r_t = _call_train_worker_lookup(
                        train_w_url,
                        train_w_tok,
                        code,
                        dt,
                        proxy_url=str(cfg.get("proxy_url") or ""),
                        insecure_ssl=bool(cfg.get("insecure_ssl", True)),
                    )
                if not (r_t and r_t.get("ok")):
                    r_t = _lookup_train_12306(code, dt)
                if not (r_t and (r_t.get("ok") or r_t.get("dep_time") or r_t.get("arr_time"))):
                    return {
                        "as_of": _now_as_of(),
                        "ok": False,
                        "transport_no": code,
                        "trip_date": dt,
                        "transport_type": "train",
                        "error": f"12306 未查询到车次 {code}（{dt}）",
                    }
                dep_st = str(r_t.get("dep_station") or "").strip()
                arr_st = str(r_t.get("arr_station") or "").strip()
                dep_tm = str(r_t.get("dep_time") or "").strip()
                arr_tm = str(r_t.get("arr_time") or "").strip()
                return {
                    "as_of": _now_as_of(),
                    "ok": True,
                    "from_cache": False,
                    "transport_no": code,
                    "trip_date": dt,
                    "transport_type": "train",
                    "airline": "铁路12306",
                    "dep_time": dep_tm,
                    "arr_time": arr_tm,
                    "dep_station": dep_st,
                    "arr_station": arr_st,
                    "route": f"{dep_st}-{arr_st}" if dep_st and arr_st else (dep_st or arr_st),
                    "trip_time": f"{dep_tm}-{arr_tm}" if dep_tm and arr_tm else dep_tm,
                    "source": "12306_worker" if train_w_url else "12306_direct",
                }
            else:
                worker_url = str(cfg.get("worker_url") or "").strip()
                if not worker_url:
                    return {
                        "as_of": _now_as_of(),
                        "ok": False,
                        "transport_no": code,
                        "trip_date": dt,
                        "transport_type": "flight",
                        "error": "系统尚未配置航班查询 Worker 地址，请联系管理员在设置中配置。",
                    }
                batch_res = _call_flight_worker_batch(
                    worker_url,
                    str(cfg.get("worker_token") or ""),
                    [{"date": dt, "code": code}],
                    proxy_url=str(cfg.get("proxy_url") or ""),
                    nocache=bool(nocache),
                    insecure_ssl=bool(cfg.get("insecure_ssl", True)),
                )
                r = next((x for x in (batch_res or []) if isinstance(x, dict) and x.get("ok")), None)
                if not r:
                    err_msg = str(batch_res[0].get("error") if batch_res and isinstance(batch_res[0], dict) else "") or f"未查到航班 {code}（{dt}）"
                    return {
                        "as_of": _now_as_of(),
                        "ok": False,
                        "transport_no": code,
                        "trip_date": dt,
                        "transport_type": "flight",
                        "error": err_msg,
                    }
                dep_st = str(r.get("dep_station") or "").strip()
                arr_st = str(r.get("arr_station") or "").strip()
                dep_tm = str(r.get("dep_time") or "").strip()
                arr_tm = str(r.get("arr_time") or "").strip()
                return {
                    "as_of": _now_as_of(),
                    "ok": True,
                    "from_cache": False,
                    "transport_no": code,
                    "trip_date": dt,
                    "transport_type": "flight",
                    "airline": str(r.get("airline") or ""),
                    "dep_time": dep_tm,
                    "arr_time": arr_tm,
                    "dep_station": dep_st,
                    "arr_station": arr_st,
                    "route": f"{dep_st}-{arr_st}" if dep_st and arr_st else (dep_st or arr_st),
                    "trip_time": f"{dep_tm}-{arr_tm}" if dep_tm and arr_tm else dep_tm,
                    "segments": r.get("segments") if isinstance(r.get("segments"), list) else [],
                    "is_estimated": bool(r.get("is_estimated")),
                    "source": f"worker:{r.get('source') or 'flight'}",
                }
        except Exception as exc:
            return {
                "as_of": _now_as_of(),
                "ok": False,
                "transport_no": code,
                "trip_date": dt,
                "error": f"查询异常：{exc}",
            }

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
        preset: Literal["", "room_demand_nightly"] = "",
        project_id: str = "",
    ) -> dict[str, Any]:
        """生成结构化文件并返回可供用户一键下载的链接（纯导出，不修改任何业务数据库）。
        - filename: 文件名（如 '黑河活动_每日在住与房型需求.xlsx' 或 '通知话术.md'）
        - preset: 可选后端直算模板！
          * 'room_demand_nightly': 直接读取当前项目总表、行程窗与住宿偏好（同住/单住/套房/大床/标间），由后端瞬时精准生成双 Sheet Excel（Sheet1 每日在住汇总：套房/大床房/标间按夜统计与峰值；Sheet2 住宿需求明细：带 套房1/大床房1/标间1 虚拟房号，同住人自动合并单元格）。凡用户要求按夜统计房型需求或导出含同住合并单元格的住宿需求表，必须优先用此 preset，无需传 headers/rows/sheets！
        - fmt: 格式，仅支持 'xlsx'、'csv'、'md'、'txt'（preset 非空时强制 xlsx）
        - 常规表格导出（xlsx/csv）：传 headers 与 rows，或 xlsx 多工作表 sheets=[{"name":"Sheet1","headers":[...],"rows":[[...]]}]
        - 文本导出（md/txt）：传 content
        - 工具返回的 `download_url` 字段为真实路径（如 `/api/chat/download/xxxx`）；前端会自动渲染底部下载卡片，若在正文附上链接请务必使用返回的真实路径，切勿写字面量占位符。"""
        deps = ctx.deps
        preset_key = str(preset or "").strip().lower()
        ext = "xlsx" if preset_key == "room_demand_nightly" else str(fmt or "").strip().lower().lstrip(".")
        if not ext and "." in str(filename or ""):
            ext = str(filename).rsplit(".", 1)[-1].lower()
        if ext not in {"xlsx", "csv", "md", "txt"}:
            return {"ok": False, "error": f"不支持的文件格式 '{ext}'，仅支持 xlsx / csv / md / txt", "as_of": _now_as_of()}

        raw_name = str(filename or "").strip() or f"导出文件.{ext}"
        # Sanitize filename strictly
        safe_base = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", Path(raw_name).name).strip(" .")
        if not safe_base:
            safe_base = f"导出文件.{ext}"
        if not safe_base.lower().endswith(f".{ext}"):
            safe_base = f"{Path(safe_base).stem}.{ext}"

        base_dir = Path(getattr(deps.storage, "data_dir", Path.cwd() / "data")) / "chat_exports"
        base_dir.mkdir(parents=True, exist_ok=True)

        # Opportunistic cleanup of exports older than 7 days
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

    @agent.tool(prepare=_prep_sandbox_tool)
    def run_data_script(
        ctx: RunContext[WorkdeskAgentDeps],
        code: str,
        project_id: str = "",
    ) -> dict[str, Any]:
        """在 Monty 安全只读沙箱中执行 Python 数据分析、交叉核对与自定义报表导出（绝不修改业务数据库，支持 math/collections/datetime/json/re，限时 8 秒）。
        沙箱内置以下受控外部函数（已自动做 RBAC 权限校验与手机号/证件号脱敏）：
        - get_guests(include_cancelled=False) -> list[dict]（含姓名/部门/性别/属性/住宿偏好/行程日期与航班/入住离店窗）
        - get_rooms_data() -> dict（hotels/rooms/room_stays/windows/timeline_days）
        - get_transfers_and_meals() -> dict（transfers/meals）
        - read_attachment_table(filename="", sheet="", limit=2000) -> dict（读取本对话含历史消息上传的表格附件：headers/rows/records/sheets）
        - read_reference_table(table_name="", sheet="", limit=2000) -> dict（读取项目已关联的参考表，自动脱敏 PII：headers/rows/records/available_tables）
        - save_excel(filename, sheets) -> dict（生成带样式的 .xlsx 并自动推送前端下载卡片！sheets 元素为 {"name": "表名", "headers": [...], "rows": [[...]], "merge_same_cols": {"group_col": 2, "cols": [2,3,4]} 或 [2,3], "merges": ["B3:B4"], "highlight_col": 2}）
        - save_text(filename, content, fmt="md") -> dict（导出 md/txt/csv 并推送下载卡片）
        脚本最后一个表达式的值将作为 result 返回（请返回精简统计摘要与 download_url，勿把几百行原始明细直接作为 result 返回）。"""
        deps = ctx.deps
        pid, err = _resolve_project_id(deps, project_id)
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

    return agent


_WORKDESK_AGENT = _build_agent() if AI_RUNTIME_AVAILABLE else None

def _build_ephemeral_agent() -> Agent[WorkdeskAgentDeps, str]:
    eph: Agent[WorkdeskAgentDeps, str] = Agent(
        deps_type=WorkdeskAgentDeps,
        instructions="你是「zywoo工作节点」轻量助手，请使用简体中文直接、准确、简洁地回答用户问题。如用户上传了附件，可调用 read_chat_attachment 读取与检索。",
        retries=2,
    )

    @eph.tool
    def read_chat_attachment(
        ctx: RunContext[WorkdeskAgentDeps],
        filename: str = "",
        query: str = "",
        sheet: str = "",
        offset: int = 0,
        limit: int = 30,
    ) -> dict[str, Any]:
        """读取或检索用户在本对话中上传的附件（支持 .xls/.xlsx/.xlsm/.csv/.docx/.pdf/.txt/.md/.json）。"""
        return _read_chat_attachment_tool_impl(
            ctx.deps,
            filename=filename,
            query=query,
            sheet=sheet,
            offset=offset,
            limit=limit,
        )

    return eph


_EPHEMERAL_AGENT = _build_ephemeral_agent() if AI_RUNTIME_AVAILABLE else None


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
    raw_caps = capabilities(deps.account, is_admin=deps.is_admin)
    agent_actions = [
        a for a in (raw_caps.get("actions") or [])
        if not str(a).endswith(".approve")
    ]
    cap_view = {
        "actions": agent_actions,
        "projects_scope": raw_caps.get("projects") or "all（不限项目，当前会话绑定本项目）",
        "hotels_scope": raw_caps.get("hotels") or "all（不限酒店）",
        "readonly_boundaries": [
            "酒店主档配置（新建/改名/删除酒店及修改地址）仅限管理员在前端页面维护，Agent 只读；如遇此类需求请通过 propose_change_request 发送协同建议",
            "审批待审计划（master.approve 等）仅限人工在前端审批卡片点击操作，Agent 无审批工具且严禁代批",
            "不读取其他会话的聊天原文（如需核查项目近期谁改了什么，请调用只读工具 get_project_change_log）",
            "严格绑定当前项目，不跨项目读写",
        ],
        "review_triggers": "删除/移出人员、覆盖已有住宿安排、跨封账日调整、单次批量超阈值或存在冲突会触发人工审核(requires_review=True)，返回体顶层 review_reasons 会给出具体原因。",
    }
    lines = [_STATIC_SYSTEM_PROMPT, "【当前服务端能力与边界清单】" + json.dumps(cap_view, ensure_ascii=False)]
    if effort == "deep":
        lines.append("当前推理强度：深度。请仔细核对跨模块影响、依赖风险与边界条件。")
    elif effort == "fast":
        lines.append("当前推理强度：快速。请直接给出核心结论与简明步骤。")
    can_direct_master = (
        deps.ai_access == "propose"
        and (deps.is_admin or (not _allowed_hotel_set(deps) and _perm_level(deps, "master") == "edit"))
    )
    if can_direct_master:
        ai_perm_desc = "汇总表业务维护（常规修改直接执行，高危移出/复杂变更须人工核对；静默仍同步）"
    elif deps.ai_access == "propose":
        ai_perm_desc = "按动作授权执行日常安排；总表字段变更须提交结构化申请"
    else:
        ai_perm_desc = "只读问答"
    lines.append(
        f"当前操作者：{deps.username}（{'管理员' if deps.is_admin else '协作者'}，AI 执行权限：{ai_perm_desc}）。"
    )
    if deps.project_id:
        lines.append(f"当前绑定项目 ID：{deps.project_id}")
    lines.append(
        "【工具调用效率规范】1) 互不依赖的只读查询（如同时查总表、参考表、航班分布）应在同一轮并行发起，工具调用之间不输出过渡旁白；"
        "2) 统计人数、航班批次或部门分布优先用 search_guests(group_by=...) 或 get_module_summary(module='trips')，禁止拉全表手数；"
        "3) 写入工具（upsert_master_guest_tool / batch_upsert_master_guests_tool / apply_reconcile_job / remove_master_guest_tool）成功后已直接返回最新 board_counts，无需再调 search_guests 复核人数；"
        "4) 涉及多维交叉统计、附件与总表联动分析或自定义样式/合并单元格导出 Excel 时，直接调用 run_data_script 在沙箱内取数计算并导出，严禁先调 get_module_summary(include_details=True) 或 search_guests(limit=500) 把 80–160KB 原始明细塞进上下文后再写脚本。"
    )
    if project_context.strip():
        lines.append("【当前项目静态概览】\n" + project_context.strip())
    return "\n\n".join(lines)


def _create_openai_model(base_url: str, api_key: str, model_name: str, *, http_client: httpx.AsyncClient) -> OpenAIChatModel:
    resolved_url = _resolve_openai_base_url(base_url)
    provider = OpenAIProvider(
        base_url=resolved_url,
        api_key=api_key,
        http_client=http_client,
    )
    # Hidden transport retries can consume a second paid request under one reservation.
    provider.client.max_retries = 0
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
    http_client: httpx.AsyncClient,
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

    try:
        comp_model = model_override or _create_openai_model(base_url, api_key, fast_model_name, http_client=http_client)
        comp_model = BudgetedModel(comp_model, deps=deps, model_name=fast_model_name, effort="fast", call_kind="compact")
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
            return new_summary, recent_slice
    except DailyBudgetExceeded:
        raise
    except Exception:
        logger.exception("Agent history compaction failed")
    return existing_summary, recent_slice


def _build_slot_llm_configs(storage: Any, *, requested_model: str = "", effort: str = "balanced") -> dict[str, Any]:
    cfg = {}
    if storage is not None:
        try:
            cfg = storage._load_settings().get("prompt_optimizer") or {}
        except Exception:
            cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}
    try:
        max_steps = max(1, min(100, int(cfg.get("max_tool_steps") or 30)))
    except (TypeError, ValueError):
        max_steps = 30
    try:
        cooldown_min = max(1, min(1440, int(cfg.get("failover_cooldown_minutes") or DEFAULT_COOLDOWN_MINUTES)))
    except (TypeError, ValueError):
        cooldown_min = DEFAULT_COOLDOWN_MINUTES

    p_url = str(cfg.get("base_url") or os.environ.get("OPENAI_BASE_URL") or "").strip()
    p_key = str(cfg.get("api_key") or os.environ.get("OPENAI_API_KEY") or "").strip()
    if p_key and not p_url:
        p_url = "https://api.openai.com/v1"
    p_main_cfg = str(cfg.get("model") or os.environ.get("OPENAI_MODEL") or "gpt-4o-mini").strip()
    p_fast_cfg = str(cfg.get("fast_model") or os.environ.get("OPENAI_FAST_MODEL") or "").strip() or p_main_cfg

    fb_enabled = bool(cfg.get("fallback_enabled", False))
    fb_url = str(cfg.get("fallback_base_url") or os.environ.get("OPENAI_FALLBACK_BASE_URL") or "").strip()
    fb_key = str(cfg.get("fallback_api_key") or os.environ.get("OPENAI_FALLBACK_API_KEY") or "").strip()
    if fb_key and not fb_url:
        fb_url = "https://api.openai.com/v1"
    fb_main_cfg = str(cfg.get("fallback_model") or os.environ.get("OPENAI_FALLBACK_MODEL") or p_main_cfg or "gpt-4o-mini").strip()
    fb_fast_cfg = str(cfg.get("fallback_fast_model") or os.environ.get("OPENAI_FALLBACK_FAST_MODEL") or "").strip() or fb_main_cfg

    req = str(requested_model or "").strip()
    prefer_fallback = False
    p_chosen = p_fast_cfg if effort == "fast" else p_main_cfg
    fb_chosen = fb_fast_cfg if effort == "fast" else fb_main_cfg
    if req.startswith("fallback::"):
        prefer_fallback = True
        raw_req = req.split("::", 1)[1].strip()
        if raw_req in {fb_main_cfg, fb_fast_cfg}:
            fb_chosen = raw_req
    elif req.startswith("primary::"):
        raw_req = req.split("::", 1)[1].strip()
        if raw_req in {p_main_cfg, p_fast_cfg}:
            p_chosen = raw_req
    elif req:
        if req in {p_main_cfg, p_fast_cfg}:
            p_chosen = req
        elif req in {fb_main_cfg, fb_fast_cfg} and bool(fb_url and fb_key):
            prefer_fallback = True
            fb_chosen = req
        # Otherwise req is a stale model from an older thread before provider switch: ignore it!

    primary = {
        "slot": "primary",
        "configured": bool(p_url and p_key),
        "base_url": p_url,
        "api_key": p_key,
        "model": p_chosen,
        "main_model": p_main_cfg,
        "fast_model": p_fast_cfg,
        "max_tool_steps": max_steps,
    }
    fallback = {
        "slot": "fallback",
        "configured": bool(fb_url and fb_key),
        "base_url": fb_url,
        "api_key": fb_key,
        "model": fb_chosen,
        "main_model": fb_main_cfg,
        "fast_model": fb_fast_cfg,
        "max_tool_steps": max_steps,
    }
    return {
        "primary": primary,
        "fallback": fallback,
        "fallback_enabled": fb_enabled,
        "failover_cooldown_minutes": cooldown_min,
        "prefer_fallback": prefer_fallback,
    }


def resolve_agent_llm_candidates(storage: Any, *, requested_model: str = "", effort: str = "balanced") -> dict[str, Any]:
    if storage is not None:
        LLM_CIRCUIT_BREAKER.attach_config_provider(lambda: _build_slot_llm_configs(storage))
    bundle = _build_slot_llm_configs(storage, requested_model=requested_model, effort=effort)
    if bundle.get("prefer_fallback") and bundle["fallback"].get("configured"):
        candidates = [bundle["fallback"]]
        if bundle["primary"].get("configured"):
            candidates.append(bundle["primary"])
    else:
        candidates = LLM_CIRCUIT_BREAKER.select_candidates(
            primary=bundle["primary"],
            fallback=bundle["fallback"],
            failover_enabled=bundle["fallback_enabled"],
            cooldown_minutes=bundle["failover_cooldown_minutes"],
        )
    active = candidates[0] if candidates else bundle["primary"]
    return {
        **active,
        "configured": any(c.get("configured") for c in candidates),
        "candidates": candidates,
        "primary": bundle["primary"],
        "fallback": bundle["fallback"],
        "fallback_enabled": bundle["fallback_enabled"],
        "failover_cooldown_minutes": bundle["failover_cooldown_minutes"],
    }


def resolve_agent_llm_config(storage: Any, *, requested_model: str = "", effort: str = "balanced") -> dict[str, Any]:
    res = resolve_agent_llm_candidates(storage, requested_model=requested_model, effort=effort)
    return {
        "slot": res.get("slot", "primary"),
        "configured": bool(res.get("configured")),
        "base_url": res.get("base_url", ""),
        "api_key": res.get("api_key", ""),
        "model": res.get("model", "gpt-4o-mini"),
        "main_model": res.get("main_model", "gpt-4o-mini"),
        "fast_model": res.get("fast_model", "gpt-4o-mini"),
        "max_tool_steps": res.get("max_tool_steps", 30),
    }




def _summarize_tool_step(tool_name: str, result_obj: Any) -> str:
    """Compact 1-line progress summary for interrupt checkpoints."""
    data = result_obj
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            data = {"text": data[:80]}
    if not isinstance(data, dict):
        return tool_name
    if data.get("error"):
        return f"{tool_name}（失败：{str(data['error'])[:40]}）"
    if tool_name == "batch_upsert_master_guests_tool":
        return f"批量更新总表（成功 {data.get('updated_count', 0)} 人，跳过 {data.get('skipped_count', 0)} 人，状态 {data.get('plan_status', '')}）"
    if tool_name == "read_chat_attachment":
        nm = str(data.get("name") or "附件")
        if data.get("kind") == "table":
            return f"读取附件「{nm}」（offset={data.get('offset', 0)}，返回 {data.get('showing', 0)}/{data.get('matched_rows', 0)} 行）"
        return f"读取附件「{nm}」（offset={data.get('offset', 0)}）"
    if tool_name == "search_guests":
        return f"检索总表名单（命中 {data.get('total_matched', 0)} 人）"
    if tool_name == "reconcile_table_with_master":
        sm = data.get("summary") if isinstance(data.get("summary"), dict) else {}
        jid = data.get("reconcile_job_id") or ""
        return f"外部表比对快照 {jid}（匹配 {sm.get('matched_count', 0)} / 同名 {sm.get('ambiguous_count', 0)} / 仅表内 {sm.get('only_in_table_count', 0)}）"
    if tool_name == "apply_reconcile_job":
        return f"快照批量落库（状态 {data.get('status', 'ok')}，更新 {data.get('applied_count', 0)} 人）"
    if tool_name == "get_module_summary":
        return f"获取模块态势（{data.get('module', '')}）"
    if tool_name == "upsert_master_guest_tool":
        plan = data.get("plan") if isinstance(data.get("plan"), dict) else {}
        return f"单人写入总表（状态 {plan.get('status', 'ok')}）"
    return f"{tool_name}（已完成）"


def _format_interrupt_checkpoint(reason_text: str, step_log: list[str], partial_chunks: list[str]) -> str:
    partial_txt = "".join(partial_chunks).strip()
    if not step_log and not partial_txt:
        return reason_text
    lines = [
        reason_text,
        "",
        "> **已保留本轮中断前进度**（直接回复「继续」将从断点承接，无需重跑）：",
    ]
    if step_log:
        recent = step_log[-12:]
        lines.append(f"> - 已完成步骤（共 {len(step_log)} 步）：{'；'.join(recent)}")
    if partial_txt:
        excerpt = partial_txt[-500:].replace("\n", " ")
        lines.append(f"> - 中断前已生成片段：{excerpt}")
    return "\n".join(lines)


def _extract_safe_upstream_hint(exc: Exception) -> str:
    raw = ""
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err_obj = body.get("error")
        if isinstance(err_obj, dict):
            raw = str(err_obj.get("message") or err_obj.get("code") or "")
        else:
            raw = str(body.get("message") or body.get("detail") or err_obj or "")
    elif isinstance(body, str):
        raw = body
    if not raw:
        raw = str(exc or "")
    # Scrub URLs and potential secret tokens before returning to client
    raw = re.sub(r"https?://\S+", "", raw)
    raw = re.sub(r"(?i)(sk-[a-z0-9_-]{4,}|bearer\s+\S+|api[_-]?key\s*[:=]\s*\S+)", "[redacted]", raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    return raw[:100]


def _public_agent_error(exc: Exception) -> tuple[str, str]:
    """Map upstream/runtime exceptions to accurate, safe user-facing diagnostics."""
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    cause = exc
    for _ in range(5):
        if status is None:
            status = getattr(cause, "status_code", None) or getattr(getattr(cause, "response", None), "status_code", None)
        if type(cause).__name__ == "OutputTokenLimitExceeded":
            return "output_token_limit", "本轮单次输出达到长度上限（思考过程或单次批量写入过长），已保留进度；可直接回复「继续」或分批处理。"
        if isinstance(cause, (httpx.TimeoutException, TimeoutError)) or type(cause).__name__ == "APITimeoutError":
            return "upstream_timeout", "模型服务响应超时（大表格处理耗时较长），已保留进度，可直接回复「继续」。"
        cause = cause.__cause__
        if cause is None:
            break
    hint = _extract_safe_upstream_hint(exc)
    hint_l = hint.lower()
    if status == 413 or any(k in hint_l for k in ("context_length", "maximum context", "context window", "too many tokens", "token limit", "payload too large")):
        suffix = f"：{hint}" if hint else ""
        return "context_too_long", f"本轮上下文或参数超出模型限制（HTTP {status or 400}{suffix}），已保留进度；请回复「继续」或分批处理。"
    if status == 429:
        return "upstream_rate_limit", "模型服务请求过于频繁（HTTP 429），请稍后重试。"
    if status in (401, 403):
        return "upstream_auth", f"模型服务鉴权失败（HTTP {status}），请联系管理员检查配置。"
    if status in (400, 422):
        suffix = f"：{hint}" if hint else ""
        return "upstream_bad_request", f"上游模型拒绝了本次请求（HTTP {status}{suffix}）。"
    if status in (500, 502, 503, 504):
        return "upstream_unavailable", f"上游模型网关异常（HTTP {status}），请稍后重试。"
    return "upstream_error", "模型服务调用异常，请稍后重试。"


SSE_HEARTBEAT_SECONDS = 1.0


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
    cancel_event: threading.Event | None = None,
) -> Iterator[dict[str, Any]]:
    """Closing this iterator cancels its worker, including silent upstream waits."""
    if not AI_RUNTIME_AVAILABLE:
        yield {"type": "error", "code": "runtime_unavailable", "error": "AI 运行组件未安装，请联系管理员；其他业务功能可正常使用。"}
        return
    llm_cfg = resolve_agent_llm_candidates(deps.storage, requested_model=requested_model, effort=effort)
    if model_override is None and not llm_cfg["configured"]:
        yield {"type": "not_configured", "model": llm_cfg["model"]}
        return
    deps.cancel_event = cancel_event if cancel_event is not None else threading.Event()
    ev_q: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=512)
    finished = threading.Event()

    def emit(event):
        if deps.cancel_event.is_set():
            raise asyncio.CancelledError()
        try:
            ev_q.put_nowait(event)
        except queue.Full:
            # A stalled consumer must not leave an unbounded transcript or paid worker.
            deps.cancel_event.set()
            raise asyncio.CancelledError()

    async def _runner() -> None:
        t0 = time.monotonic()
        chunks: list[str] = []
        step_log: list[str] = []
        cooldown_min = int(llm_cfg.get("failover_cooldown_minutes") or DEFAULT_COOLDOWN_MINUTES)
        failover_enabled = bool(llm_cfg.get("fallback_enabled", False))
        candidates = list(llm_cfg.get("candidates") or [llm_cfg])
        if model_override is not None:
            candidates = [candidates[0]]
        tried_slots: set[str] = set()
        switched_from = ""
        idx = 0
        turn_id = f"turn_{int(time.time())}_{secrets.token_hex(4)}"
        called_tool_names: list[str] = []
        last_model = str(candidates[0].get("model") or "") if candidates else ""
        last_slot = str(candidates[0].get("slot") or "primary") if candidates else "primary"

        def _log_turn(status: str, *, error_code: str = "", error_msg: str = "", usage: dict[str, Any] | None = None) -> None:
            if deps.chat_store is None or not hasattr(deps.chat_store, "record_turn_log"):
                return
            u = usage or {}
            try:
                deps.chat_store.record_turn_log(
                    turn_id=turn_id,
                    thread_id=deps.thread_id,
                    account_id=deps.account_id,
                    project_id=deps.project_id,
                    user_prompt_preview=user_prompt,
                    model=last_model,
                    slot=last_slot,
                    failover_switched=bool(switched_from),
                    effort=effort,
                    tool_names=called_tool_names,
                    input_tokens=int(u.get("input_tokens") or 0),
                    output_tokens=int(u.get("output_tokens") or 0),
                    cached_tokens=int(u.get("cached_tokens") or 0),
                    latency_ms=int((time.monotonic() - t0) * 1000),
                    status=status,
                    error_code=error_code,
                    error_msg=error_msg,
                )
            except Exception:
                pass
        try:
            while idx < len(candidates):
                cand = candidates[idx]
                idx += 1
                slot_name = str(cand.get("slot") or "primary")
                tried_slots.add(slot_name)
                chosen_model = cand["model"]
                last_model = str(chosen_model or "")
                last_slot = slot_name
                effective_prompt = user_prompt
                if switched_from and step_log:
                    progress_lines = "\n".join(f"- {s}" for s in step_log[-8:])
                    effective_prompt = (
                        f"{user_prompt}\n\n"
                        f"[系统提示：原线路异常已切换至备用线路继续执行。本轮已完成以下步骤，请勿重复执行已完成写操作，直接承接后续步骤：\n{progress_lines}]"
                    )
                try:
                    async with httpx.AsyncClient(
                        timeout=httpx.Timeout(150.0 if effort == "deep" else 90.0, connect=15.0),
                    ) as http_client:
                        summary_txt, trimmed_history = await _compact_if_needed(
                            deps=deps,
                            thread=thread,
                            prior_history=prior_history,
                            base_url=cand["base_url"],
                            api_key=cand["api_key"],
                            fast_model_name=cand["fast_model"],
                            model_override=model_override,
                            http_client=http_client,
                        )
                        msg_history = _history_to_model_messages(trimmed_history, summary_text=summary_txt)
                        instructions = _build_runtime_instructions(deps, effort=effort, project_context=project_context)
                        model = model_override or _create_openai_model(
                            cand["base_url"],
                            cand["api_key"],
                            chosen_model,
                            http_client=http_client,
                        )
                        model = BudgetedModel(model, deps=deps, model_name=chosen_model, effort=effort, call_kind="chat", history_processor=_prune_stale_tool_returns)
                        max_steps = cand["max_tool_steps"]
                        limits = UsageLimits(
                            request_limit=max_steps + 2,
                            tool_calls_limit=max_steps,
                        )

                        had_text_before_tool = bool(chunks)
                        needs_sep_before_next_text = bool(chunks)
                        inflight_tools: dict[str, tuple[float, str, str]] = {}
                        active_agent = _WORKDESK_AGENT if deps.project_id else _EPHEMERAL_AGENT
                        run_instructions = instructions if deps.project_id else (
                            "你是「zywoo工作节点」轻量助手，请使用简体中文直接、准确、简洁地回答用户问题。"
                            + (" 请仔细思考并核对边界条件。" if effort == "deep" else (" 请尽量精炼回答。" if effort == "fast" else ""))
                        )
                        async with active_agent.iter(
                            effective_prompt,
                            deps=deps,
                            model=model,
                            instructions=run_instructions,
                            message_history=msg_history,
                            usage_limits=limits,
                        ) as agent_run:
                            async for node in agent_run:
                                _ensure_active(deps)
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
                                                    emit({"type": "delta", "text": "\n\n"})
                                                    needs_sep_before_next_text = False
                                                chunks.append(delta_txt)
                                                had_text_before_tool = True
                                                emit({"type": "delta", "text": delta_txt})
                                elif Agent.is_call_tools_node(node):
                                    if had_text_before_tool:
                                        needs_sep_before_next_text = True
                                    async with node.stream(agent_run.ctx) as tool_stream:
                                        async for ev in tool_stream:
                                            if isinstance(ev, FunctionToolCallEvent):
                                                tname = str(getattr(ev.part, "tool_name", "") or "tool")
                                                tcid = str(getattr(ev.part, "tool_call_id", "") or tname)
                                                raw_args = getattr(ev.part, "args", "")
                                                try:
                                                    aprev = json.dumps(raw_args, ensure_ascii=False) if not isinstance(raw_args, str) else raw_args
                                                except Exception:
                                                    aprev = str(raw_args)
                                                aprev = re.sub(r"\b1[3-9]\d{9}\b", "1**********", aprev)[:320]
                                                inflight_tools[tcid] = (time.monotonic(), tname, aprev)
                                                emit({"type": "tool_start", "tool": tname})
                                            elif isinstance(ev, FunctionToolResultEvent):
                                                part = getattr(ev, "part", None) or getattr(ev, "result", None)
                                                tname = str(getattr(part, "tool_name", "") or "tool")
                                                tcid = str(getattr(part, "tool_call_id", "") or tname)
                                                res_content = getattr(part, "content", None)
                                                started_at, _, aprev = inflight_tools.pop(tcid, (time.monotonic(), tname, ""))
                                                tool_ms = int((time.monotonic() - started_at) * 1000)
                                                try:
                                                    raw_res = json.dumps(res_content, ensure_ascii=False) if not isinstance(res_content, str) else res_content
                                                except Exception:
                                                    raw_res = str(res_content)
                                                res_bytes = len(raw_res.encode("utf-8", errors="ignore"))
                                                err_txt = ""
                                                if isinstance(res_content, dict) and res_content.get("error"):
                                                    err_txt = str(res_content.get("error"))[:280]
                                                elif isinstance(res_content, str) and '"error"' in res_content[:120]:
                                                    try:
                                                        parsed_r = json.loads(res_content)
                                                        if isinstance(parsed_r, dict) and parsed_r.get("error"):
                                                            err_txt = str(parsed_r.get("error"))[:280]
                                                    except Exception:
                                                        pass
                                                if deps.chat_store is not None and hasattr(deps.chat_store, "record_tool_trace"):
                                                    try:
                                                        deps.chat_store.record_tool_trace(
                                                            thread_id=deps.thread_id,
                                                            turn_id=turn_id,
                                                            account_id=deps.account_id,
                                                            project_id=deps.project_id,
                                                            tool_name=tname,
                                                            args_preview=aprev,
                                                            result_bytes=res_bytes,
                                                            latency_ms=tool_ms,
                                                            is_error=bool(err_txt),
                                                            error_msg=err_txt,
                                                        )
                                                    except Exception:
                                                        pass
                                                step_log.append(_summarize_tool_step(tname, res_content))
                                                called_tool_names.append(tname)
                                                if not (
                                                    tname == "generate_chat_file"
                                                    and deps.tool_events
                                                    and deps.tool_events[-1].get("tool") == "generate_chat_file"
                                                    and isinstance(deps.tool_events[-1].get("result"), dict)
                                                ):
                                                    deps.tool_events.append({"kind": "tool_call", "tool": tname, "status": "done"})
                                                emit({"type": "tool_done", "tool": tname})

                            res_out = str(getattr(agent_run.result, "output", "") or "") if agent_run.result is not None else ""
                            final_text = "".join(chunks).strip() or res_out
                            # Auto-heal literal placeholder ](download_url) if the model copied it verbatim
                            gen_urls = [
                                str(ev["result"]["download_url"])
                                for ev in deps.tool_events
                                if ev.get("tool") == "generate_chat_file"
                                and isinstance(ev.get("result"), dict)
                                and ev["result"].get("download_url")
                            ]
                            if gen_urls and "](download_url)" in final_text:
                                url_iter = iter(gen_urls)
                                last_u = gen_urls[-1]
                                final_text = re.sub(
                                    r"\]\(download_url\)",
                                    lambda _m: f"]({next(url_iter, last_u)})",
                                    final_text,
                                )
                            usage_dict = _usage_to_dict(agent_run.usage)

                    if model_override is None:
                        LLM_CIRCUIT_BREAKER.record_success(slot_name)
                    latency_ms = int((time.monotonic() - t0) * 1000)
                    _log_turn("done", usage=usage_dict)
                    emit({"type": "done", "text": final_text, "tool_calls": list(deps.tool_events),
                          "usage": {**usage_dict, "latency_ms": latency_ms, "model": chosen_model,
                                    "slot": slot_name, "failover_switched": bool(switched_from)}})
                    return
                except (asyncio.CancelledError, DailyBudgetExceeded, UsageLimitExceeded):
                    raise
                except Exception as exc:
                    if model_override is None and is_channel_failure(exc):
                        LLM_CIRCUIT_BREAKER.trip(slot_name, str(exc), cooldown_minutes=cooldown_min)
                        # Mutual backup: if started on fallback and fallback tripped, allow trying primary
                        if idx >= len(candidates) and failover_enabled:
                            other_key = "primary" if slot_name == "fallback" else "fallback"
                            other_cfg = llm_cfg.get(other_key)
                            if other_cfg and other_cfg.get("configured") and other_key not in tried_slots:
                                candidates.append(other_cfg)
                        if idx < len(candidates):
                            next_slot = str(candidates[idx].get("slot") or "fallback")
                            from_lbl = "主线路" if slot_name == "primary" else "备用线路"
                            to_lbl = "备用线路" if next_slot == "fallback" else "主线路"
                            switched_from = slot_name
                            notice = (
                                ("\n\n" if chunks else "")
                                + f"> ⚠️ {from_lbl}异常（已熔断 {cooldown_min} 分钟并定时探活），已自动切换至{to_lbl}继续执行。\n\n"
                            )
                            chunks.append(notice)
                            emit({"type": "delta", "text": notice})
                            logger.warning(
                                "Agent failover %s -> %s account=%s thread=%s err=%s",
                                slot_name, next_slot, deps.account_id, deps.thread_id, exc,
                            )
                            continue
                    raise
        except asyncio.CancelledError:
            logger.info("Agent run cancelled account=%s thread=%s", deps.account_id, deps.thread_id)
            raise
        except DailyBudgetExceeded:
            msg = _format_interrupt_checkpoint(
                "今日 AI 额度不足以安全执行下一次请求，已停止。请缩小上下文、等待北京时间次日重置，或联系管理员调整日硬上限。",
                step_log,
                chunks,
            )
            _log_turn("daily_budget", error_code="daily_budget", error_msg=msg)
            emit({"type": "error", "code": "daily_budget", "error": msg})
        except UsageLimitExceeded:
            msg = _format_interrupt_checkpoint(
                "本轮模型或工具调用已达防循环上限，已自动中止。可适当调高「工具步数上限」或直接回复「继续」。",
                step_log,
                chunks,
            )
            _log_turn("usage_limit", error_code="usage_limit", error_msg=msg)
            emit({"type": "error", "code": "usage_limit", "error": msg})
        except Exception as exc:
            logger.exception("Agent upstream run failed account=%s thread=%s", deps.account_id, deps.thread_id)
            code, message = _public_agent_error(exc)
            msg = _format_interrupt_checkpoint(message, step_log, chunks)
            _log_turn("error", error_code=str(code or "error"), error_msg=str(message or "")[:280])
            emit({"type": "error", "code": code, "error": msg})

    async def _supervise():
        task = asyncio.create_task(_runner())
        try:
            while not task.done():
                if deps.cancel_event.is_set():
                    task.cancel()
                    break
                await asyncio.sleep(0.05)
            await task
        except asyncio.CancelledError:
            pass
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def _thread_target() -> None:
        try:
            asyncio.run(_supervise())
        finally:
            finished.set()
            try:
                ev_q.put_nowait(None)
            except queue.Full:
                pass

    worker = threading.Thread(target=_thread_target, daemon=True, name="workdesk-agent")
    worker.start()
    try:
        while True:
            try:
                item = ev_q.get(timeout=SSE_HEARTBEAT_SECONDS)
            except queue.Empty:
                if finished.is_set():
                    break
                yield {"type": "heartbeat"}
                continue
            if item is None:
                break
            yield item
            if finished.is_set() and ev_q.empty():
                break
    finally:
        deps.cancel_event.set()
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
