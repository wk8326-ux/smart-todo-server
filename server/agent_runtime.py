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
    from pydantic_ai import Agent, BinaryContent, ModelRetry, RunContext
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
    BinaryContent = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

from domains.dashboard_stats import build_project_dashboard
from domains.schemas import (
    derive_gender_from_id_card,
    extract_hotel_name_map,
    is_active_guest,
    normalize_trip_leg,
)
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
    "【工具边界】总表写用 apply_reconcile_job / batch_upsert_master_guests_tool / upsert_master_guest_tool / remove_master_guest_tool（自定义列放 extra_fields；**项目表头默认锁定，禁止 AI 擅自新建扩展列；票务回填严格使用固定 6 列：`去程出票`/`去程实际航班`/`去程票号` 与 `返程出票`/`返程实际航班`/`返程票号`，严禁写入笼统旧列 `出票状态`/`票号`/`实际航班`**）；设置住宿前置偏好（同住绑定、必须单住、指定大床/标间/套房或酒店自建房型）直接用 set_guest_room_preferences；**凡按用户上传模板填表（须先在沙箱读原表头并严格保留用户的表头与列结构）、按夜在住统计、复杂多维统计、多表交叉分析或自定义样式/合并单元格 Excel 导出，必须使用 run_data_script 在 Monty 安全沙箱内写 Python 一次算完并调用 save_excel/save_text 导出（严禁手算上百人或手拼上百行 JSON rows）**；查房态/单住同住约束或修改真实房号/按房号落位用 get_room_roster + plan_room_number_sync（勿查总表，勿把改房间门牌号当成改酒店主档，映射预览后由管理员点「确认执行」）；住宿/接送机/餐食排班写用 prepare_business_plan + execute_business_plan；无编辑权用 propose_change_request。\n"
    "【多段联程与跨天示例】中转/联程在 arr_flight / dep_flight 用 ' / ' 写全纯航班或车次号（勿混入日期），arr_time / arr_route 同步用 ' / ' 对应各段，arr_date / dep_date 填抵达或离开活动地的核心日期。\n"
    "  - 示例1（当日两段联程）：arr_date='2026-12-24', arr_flight='CN7139 / EU2795', arr_time='07:55-09:50 / 12:10-14:00', arr_route='北京首都-哈尔滨 / 哈尔滨-黑河'\n"
    "  - 示例2（隔夜中转，首程 12-19 飞中转地、次程 12-20 抵活动地）：arr_date='2026-12-20', arr_flight='CA8383 / MU5613', arr_time='12-19 07:40-09:25 / 12-20 08:00-10:25', arr_route='北京大兴-哈尔滨太平 / 哈尔滨太平-黑河'（按实际短日期写，不要写 (-1)）\n"
    "  - 示例3（返程隔夜中转，首程 12-27 离活动地、次程 12-28 抵目的地）：dep_date='2026-12-27', dep_flight='EU2796 / CA1644', dep_time='12-27 14:40-16:00 / 12-28 08:30-10:30', dep_route='黑河-哈尔滨 / 哈尔滨-北京首都'\n"
    "  - 示例4（单程跨夜红眼/卧铺）：arr_date='2026-12-24', arr_flight='K7033', arr_time='20:20-06:51(+1)', arr_route='哈尔滨-黑河'\n"
    "【输出结构化规范（强制）】严禁输出大段无分层纯文本！回复必须结构清晰、易扫读：(1) 首句先给核心结论或执行结果；(2) 超过 2 个要点或步骤时，使用 Markdown 小标题（###）与短项目符号（-）分段，每段不超过 2–3 句；(3) 涉及多人/多航班/对照数据时优先用紧凑 Markdown 表格呈现；(4) 关键数字、人名、航班号、状态结论用 **加粗** 突出；(5) 若需用户确认或下一步行动，末尾单独一行给明确指引。\n"
    "【典型范例】\n"
    "1. 附件对账打标：reconcile_table_with_master -> 无冲突 -> apply_reconcile_job(reconcile_job_id, set_extra_fields={'去程出票':'已出票'}, copy_columns={'票号':'去程票号'}) -> 若返回 pending_review 则提示用户点卡片确认。\n"
    "2. 核对出票/行程差异：直接调 reconcile_table_with_master(source='attachment', sheet=...) -> 直接读取 ticket_and_trip_audit 中的四类差异清单呈现给用户，无需手动翻页拼接。\n"
    "3. 断点续传：若上一轮有【已保留本轮中断前进度】，用户回复「继续」时直接承接未完成步骤，不重复已落库批次。\n"
    "4. 统计与导出分工：短文本或 ≤20 行简单小表 → generate_chat_file；按用户上传表格模板填表（严格保留附件原表头与工作表结构）、按夜住宿统计、多维交叉统计或自定义样式/合并单元格 Excel → 一步直调 run_data_script（沙箱内直接调 get_guests / get_rooms_data / read_attachment_table / save_excel 完成）。\n"
    "5. 航班与 12306 查询：统一调用 lookup_transport_schedule（已知编号传 transport_no；查起终点全天航班传 mode='flight_route'；查单机场进出港传 mode='flight_airport'；查 12306 车次与实时余票传 mode='train_tickets'）。\n"
    "6. 联网搜索与外链引用：查询机票参考票价、天气、酒店周边口碑、行业/政务资讯或发言稿素材时调用 web_search；引用外部网页信息时务必附上工具返回的真实可点击 Markdown 链接 `[来源标题](url)`（严禁编造链接），方便用户一键打开查看。"
)


# Modularized agent internals (re-exported here for 100% backward compatibility)
from agent.attachments import (  # noqa: E402,F401
    _collect_thread_attachments,
    _get_project_task,
    _list_project_reference_tables,
    _mask_ref_row,
    _mask_text_pii,
    _prep_attachment_tool,
    _read_chat_attachment_content,
    _read_chat_attachment_tool_impl,
    _read_docx_text,
    _read_pdf_text,
    _read_tabular_rows,
    _resolve_safe_chat_attachment_path,
    _resolve_safe_reference_path,
    _search_reference_table_rows,
    build_chat_attachment_prompt_context,
    load_chat_image_attachments,
)
from agent.reconcile import (  # noqa: E402,F401
    _apply_reconcile_job_impl,
    _batch_upsert_master_guests_impl,
    _build_reconcile_ticket_and_trip_audit,
    _parse_extra_fields,
    _reconcile_table_with_master_impl,
    _submit_agent_plan,
)
from agent.shared import (  # noqa: E402,F401
    RoomPrefItem,
    WorkdeskAgentDeps,
    _TOOL_CLEAR_KEEP_RECENT,
    _TOOL_CLEAR_THRESHOLD_CHARS,
    _TOOL_PAYLOAD_CAP_CHARS,
    _TOOL_TURN_HIGH_WATER_CHARS,
    _allowed_hotel_set,
    _cap_tool_payload,
    _check_read_dedup,
    _compact_business_plan_for_llm,
    _ensure_active,
    _filter_board_for_deps,
    _now_as_of,
    _perm_level,
    _prep_master_edit_tool,
    _prep_rooms_assign_tool,
    _prep_sandbox_tool,
    _prep_write_tool,
    _prune_stale_tool_returns,
    _raise_recoverable_retry,
    _resolve_openai_base_url,
    _resolve_project_id,
    _summarize_tool_return_content,
    mask_id_card,
    mask_phone,
    mask_pii_in_text,
)
from agent.summary import _get_module_summary_impl  # noqa: E402,F401
from agent.tools_files import register_ephemeral_tools, register_file_tools  # noqa: E402
from agent.tools_read import register_read_tools  # noqa: E402
from agent.tools_write import register_write_tools  # noqa: E402


def _build_agent() -> Agent[WorkdeskAgentDeps, str]:
    agent: Agent[WorkdeskAgentDeps, str] = Agent(
        deps_type=WorkdeskAgentDeps,
        retries=2,
    )
    register_write_tools(agent)
    register_read_tools(agent)
    register_file_tools(agent)
    return agent


_WORKDESK_AGENT = _build_agent() if AI_RUNTIME_AVAILABLE else None

_EPHEMERAL_SYSTEM_PROMPT = (
    "你是「zywoo工作节点」通用办公助手（临时会话，未绑定具体活动项目），请使用简体中文直接、准确、高质量地完成用户任务。\n"
    "【擅长场景】发言稿/讲话稿/通知文案撰写与文字润色加工、散装表格清洗/统计/对比汇总、结构化文件导出、航班/高铁时刻查询。\n"
    "【工具使用原则】\n"
    "1. 纯写作、润色、总结或直接问答无需调用工具，直接输出高质量正文；仅当用户要求保存成文件时调用 `generate_chat_file` 生成下载卡片。\n"
    "2. 若对话上传了附件，先用 `read_chat_attachment(mode='schema')` 看结构，或直接用 `run_data_script` 在 Monty 安全沙箱中用 `read_attachment_table` 一次性完成统计汇总、两表比对并用 `save_excel`/`save_text` 导出带样式文件。\n"
    "3. 查询航班或 12306 时刻/余票统一调用 `lookup_transport_schedule`（传 `transport_no` 查具体编号；传 `mode='flight_route'`/`'flight_airport'`/`'train_tickets'` 按城市/机场/日期自由查询全天班次与实时余票）。\n"
    "4. 需要查机票参考票价、天气、酒店信息、最新新闻或发言稿背景素材时调用 `web_search`；引用外部网页信息时务必附上工具返回的真实可点击 Markdown 链接 `[来源标题](url)`，严禁编造链接。\n"
    "5. 临时会话不读取也不修改任何活动项目数据库；如用户问到某个具体活动项目的总表/住宿/接送数据，请礼貌提示对方切入对应项目对话即可。"
)


def _build_ephemeral_agent() -> Agent[WorkdeskAgentDeps, str]:
    eph: Agent[WorkdeskAgentDeps, str] = Agent(
        deps_type=WorkdeskAgentDeps,
        instructions=_EPHEMERAL_SYSTEM_PROMPT,
        retries=2,
    )
    register_ephemeral_tools(eph)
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
            "酒店主档配置（新建/改名/删除酒店及修改地址）仅限管理员在前端页面维护，Agent 只读；但修改房间门牌号（随机号→真实号）与按房号落位请直接使用 get_room_roster + plan_room_number_sync",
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
        "4) 涉及多维交叉统计、附件与总表联动分析或自定义样式/合并单元格导出 Excel 时，直接调用 run_data_script 在沙箱内取数计算并导出，严禁先调 get_module_summary(include_details=True) 或 search_guests(limit=500) 把 80–160KB 原始明细塞进上下文后再写脚本；"
        "5) `guest_id`（如 `gst_xxxxxxxxxx`）仅为系统无语义主键，展示、统计或导出姓名一律取 `name` / `guest_name` 字段，严禁拆分 `guest_id` 猜姓名。"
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
        if type(cause).__name__ in ("OutputTokenLimitExceeded", "IncompleteToolCall"):
            return "output_token_limit", "本轮单次输出或工具参数达到长度上限（思考过程或单次批量写入过长），已保留进度；可直接回复「继续」或分批处理。"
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
    if isinstance(exc, (AttributeError, TypeError, KeyError, NameError, IndexError, ZeroDivisionError)):
        return "tool_runtime_error", f"后端工具执行发生内部异常（{type(exc).__name__}），并非上游模型故障，请联系管理员查看服务端日志。"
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
                        if deps.project_id:
                            run_instructions = instructions
                        else:
                            now_cst = datetime.now(timezone(timedelta(hours=8)))
                            wd_cn = ("一", "二", "三", "四", "五", "六", "日")[now_cst.weekday()]
                            run_instructions = (
                                f"当前北京时间：{now_cst.strftime('%Y-%m-%d %H:%M')}（星期{wd_cn}）。"
                                "若用户只说“24号/明天/后天/本周五”等相对日期，请直接据此换算为完整 YYYY-MM-DD 后查询，无需反问年月。\n"
                                + _EPHEMERAL_SYSTEM_PROMPT
                                + ("\n请仔细思考并核对边界条件。" if effort == "deep" else ("\n请尽量精炼回答。" if effort == "fast" else ""))
                            )
                        image_parts = (
                            [
                                BinaryContent(data=im["data"], media_type=im["media_type"])
                                for im in load_chat_image_attachments(deps.storage, deps.thread_attachments)
                            ]
                            if BinaryContent is not None and deps.thread_attachments
                            else []
                        )
                        model_user_input: Any = [effective_prompt, *image_parts] if image_parts else effective_prompt
                        async with active_agent.iter(
                            model_user_input,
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
                                                aprev = mask_pii_in_text(aprev)[:320]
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
                                                emit({
                                                    "type": "tool_done",
                                                    "tool": tname,
                                                    "ok": not bool(err_txt),
                                                    "duration_ms": tool_ms,
                                                })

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
