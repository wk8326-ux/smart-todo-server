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
from dataclasses import dataclass, field
import json
import os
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
    "你是 zywoo 项目协同工作台的 AI 业务助手，服务于多人协作的活动履约管理"
    "（汇总表、航班行程、接送机、酒店分房、餐食安排与审批流）。\n"
    "工作原则：\n"
    "1. 回答简洁、结构清晰、直接给出可执行结论；严禁编造未查到的嘉宾、航班或房间数据。\n"
    "2. 涉及项目统计、名单查询、异常排查或项目规范时，优先调用可用工具获取实时确定性数据。\n"
    "3. 你只具备只读查询与发起 L0/L1 变更草案的权限，绝不能声称已直接修改数据库或表格；"
    "若用户要求调整安排且你拥有提案工具，请调用 propose_change_request 生成结构化审批草案。\n"
    "4. 尊重权限边界与隐私脱敏，切勿尝试索取或还原已脱敏的手机号与证件号。"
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
        task = deps.storage.get_task(pid) if hasattr(deps.storage, "get_task") else None
        return {
            "project_id": pid,
            "project_title": str((task or {}).get("title") or pid),
            "kpi": dash.get("kpi") or {},
            "hotels": (dash.get("hotels") or [])[:12],
            "diet_summary": (dash.get("diet_summary") or [])[:12],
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
        """按关键词或异常维度检索嘉宾名单（已脱敏手机号与证件号）。filter_issue 可选: all, missing_trip, missing_room, missing_phone, diet, vip, conflict。"""
        deps = ctx.deps
        pid, err = _resolve_project_id(deps, project_id)
        if err:
            return {"error": err}
        if not deps.is_admin and all(_perm_level(deps, m) == "none" for m in ("overview", "trips", "rooms", "transfers", "meals")):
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
            has_trip = bool(trip_by_gid.get(gid))
            has_room = bool(room_by_gid.get(gid))
            has_conflict = gid in conflict_gids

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
                hay = f"{name} {dept} {diet} {vip_lvl} {room_by_gid.get(gid, '')}".lower()
                if q not in hay:
                    continue

            item: dict[str, Any] = {
                "name": name,
                "dept": dept,
                "gender": str(g.get("gender") or ""),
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
    def propose_change_request(
        ctx: RunContext[WorkdeskAgentDeps],
        summary: str,
        target_entity: str,
        affected_modules: list[str],
        impact_level: str = "L1",
        project_id: str = "",
    ) -> dict[str, Any]:
        """生成结构化 L0/L1 变更草案并送入跨模块审批流（不会直接修改业务数据）。affected_modules 可选: master, trips, transfers, rooms, meals。"""
        deps = ctx.deps
        if deps.ai_access != "propose":
            return {"error": "当前账号仅具 AI 只读问答权限，无权发起变更草案（如需开通请联系管理员在账号权限中调整）"}
        pid, err = _resolve_project_id(deps, project_id)
        if err:
            return {"error": err}
        if deps.chat_store is None:
            return {"error": "协同审批存储未就绪"}
        clean_mods = [str(m).strip().lower() for m in (affected_modules or []) if str(m).strip().lower() in (CHAT_VALID_MODULES - {"overview"})]
        if not clean_mods:
            clean_mods = ["master"]
        lvl = "L0" if str(impact_level or "").strip().upper() == "L0" else "L1"
        clean_sum = str(summary or "").strip()[:500]
        clean_target = str(target_entity or "").strip()[:120]
        if not clean_sum:
            return {"error": "变更摘要不能为空"}
        cr = deps.chat_store.create_change_request(
            project_id=pid,
            thread_id=deps.thread_id,
            proposer_id=deps.account_id,
            proposer_name=f"{deps.username} (AI 草案)",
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
            "message": "已生成审批草案，需对应模块负责人确认后方可执行。",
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
    lines.append(
        f"当前操作者：{deps.username}（{'管理员' if deps.is_admin else '协作者'}，AI 权限：{deps.ai_access}）。"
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
