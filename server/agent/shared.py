"""Shared runtime types, PII masking, RBAC helpers, payload guards & dynamic tool filters."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import re
import threading
from typing import Any, Literal

from agent_sandbox import HAS_MONTY
from business_policy import capabilities
from business_service import BusinessService
from store.net_guard import validate_outbound_url

try:
    from pydantic import BaseModel, Field
    from pydantic_ai import ModelRetry, RunContext
    AI_RUNTIME_AVAILABLE = True
except ImportError:
    AI_RUNTIME_AVAILABLE = False
    BaseModel = object  # type: ignore[misc,assignment]
    Field = None  # type: ignore[assignment]
    ModelRetry = RuntimeError  # type: ignore[misc,assignment]
    RunContext = Any  # type: ignore[misc,assignment]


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
_TOOL_PAYLOAD_CAP_CHARS = 24_000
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
    for list_key in ("rows", "matches", "guests", "batches", "tables", "rooms", "stays", "arrival_flights", "departure_flights", "changes", "entries"):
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


def mask_pii_in_text(raw: Any) -> str:
    """Mask mainland 11-digit mobile numbers and 15/18-digit ID numbers in arbitrary text/JSON."""
    s = str(raw or "")
    if not s:
        return ""
    s = re.sub(r"(?<!\d)(\d{6})\d{8}(\d{3}[\dXx])(?!\d)", r"\1********\2", s)
    s = re.sub(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)", r"\1****\2", s)
    return s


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
            found_task = deps.storage.get_task(pid)
        except KeyError:
            found_task = None
        except Exception:
            found_task = {"id": pid}
        if found_task is None:
            fallback_ok = False
            if bound_pid and bound_pid != pid:
                try:
                    fallback_ok = deps.storage.get_task(bound_pid) is not None
                except Exception:
                    fallback_ok = False
            if fallback_ok:
                pid = bound_pid
            else:
                return "", f"未找到项目 ID：{pid}（请检查项目 ID 是否正确）"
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
