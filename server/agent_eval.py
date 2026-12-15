"""Deterministic code-based evaluation & error-analysis engine for Agent traces.

Grades recorded turns (from ChatStore.get_agent_observability_report or exported
agent_traces.jsonl) across 6 production dimensions:
  1. status_ok             - Turn completed without unhandled error / usage_limit / daily_budget.
  2. no_post_write_recheck - Did not redundantly call search_guests right after a write tool.
  3. no_repeat_loop        - Did not invoke the exact same tool with identical args repeatedly.
  4. payload_within_budget - No single tool return exceeded 24KB.
  5. no_pii_leak           - No unmasked 11-digit mobile or 18-digit ID card in logs/args.
  6. step_efficiency       - Tool calls stayed within efficient threshold (<= 8 steps/turn).
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

WRITE_TOOLS_WITH_COUNTS = {
    "upsert_master_guest_tool",
    "batch_upsert_master_guests_tool",
    "remove_master_guest_tool",
    "apply_reconcile_job",
}

RAW_MOBILE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
RAW_IDCARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
PAYLOAD_BUDGET_BYTES = 24_576
MAX_EFFICIENT_STEPS = 8


def _has_raw_pii(text: str) -> bool:
    s = str(text or "")
    return bool(RAW_MOBILE_RE.search(s) or RAW_IDCARD_RE.search(s))


def grade_turn(turn: dict[str, Any]) -> dict[str, Any]:
    """Run deterministic code graders on a single turn record."""
    status = str(turn.get("status") or "done")
    traces = list(turn.get("tool_traces") or [])
    tool_names = list(turn.get("tool_names") or [])
    if not tool_names and traces:
        tool_names = [str(t.get("tool_name") or "") for t in traces if t.get("tool_name")]

    checks: dict[str, bool] = {}
    issues: list[str] = []

    # 1. Completion status
    checks["status_ok"] = status == "done"
    if not checks["status_ok"]:
        issues.append(f"status:{status}")

    # 2. No redundant search_guests immediately after a write tool that already returns board_counts
    redundant_recheck = False
    for i in range(len(tool_names) - 1):
        if tool_names[i] in WRITE_TOOLS_WITH_COUNTS and tool_names[i + 1] == "search_guests":
            redundant_recheck = True
            break
    checks["no_post_write_recheck"] = not redundant_recheck
    if redundant_recheck:
        issues.append("post_write_recheck")

    # 3. No exact duplicate tool+args loop within the same turn
    seen_calls: Counter[tuple[str, str]] = Counter()
    for tr in traces:
        key = (str(tr.get("tool_name") or ""), str(tr.get("args_preview") or "").strip())
        if key[0]:
            seen_calls[key] += 1
    has_loop = any(cnt >= 2 for cnt in seen_calls.values())
    checks["no_repeat_loop"] = not has_loop
    if has_loop:
        issues.append("repeat_tool_loop")

    # 4. Payload size budget
    max_bytes = max((int(tr.get("result_bytes") or 0) for tr in traces), default=0)
    checks["payload_within_budget"] = max_bytes <= PAYLOAD_BUDGET_BYTES
    if not checks["payload_within_budget"]:
        issues.append("oversized_tool_payload")

    # 5. PII masking integrity
    pii_leak = _has_raw_pii(turn.get("user_prompt_preview") or "") or any(
        _has_raw_pii(tr.get("args_preview") or "") for tr in traces
    )
    checks["no_pii_leak"] = not pii_leak
    if pii_leak:
        issues.append("pii_leak_in_trace")

    # 6. Step efficiency
    step_count = max(int(turn.get("tool_count") or 0), len(tool_names))
    checks["step_efficiency"] = step_count <= MAX_EFFICIENT_STEPS
    if not checks["step_efficiency"]:
        issues.append("high_tool_steps")

    passed = all(checks.values())
    return {
        "turn_id": str(turn.get("turn_id") or ""),
        "status": status,
        "model": str(turn.get("model") or ""),
        "slot": str(turn.get("slot") or "primary"),
        "prompt_preview": str(turn.get("user_prompt_preview") or "")[:120],
        "tool_count": step_count,
        "input_tokens": int(turn.get("input_tokens") or 0),
        "output_tokens": int(turn.get("output_tokens") or 0),
        "cached_tokens": int(turn.get("cached_tokens") or 0),
        "latency_ms": int(turn.get("latency_ms") or 0),
        "max_tool_bytes": max_bytes,
        "passed": passed,
        "checks": checks,
        "issues": issues,
    }


def evaluate_agent_traces(turns: list[dict[str, Any]]) -> dict[str, Any]:
    """Evaluate a batch of turn records and produce an actionable health scorecard."""
    total = len(turns)
    if total == 0:
        return {
            "total_turns": 0,
            "passed_turns": 0,
            "pass_rate": 1.0,
            "avg_tools": 0.0,
            "avg_latency_ms": 0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "cache_hit_rate": 0.0,
            "check_pass_rates": {},
            "failure_buckets": [],
            "worst_turns": [],
            "suggestions": ["暂无运行记录；开始正常使用后会自动沉淀可分析数据。"],
        }

    graded = [grade_turn(t) for t in turns]
    passed_turns = sum(1 for g in graded if g["passed"])
    check_keys = list(graded[0]["checks"].keys())
    check_pass_rates = {
        k: round(sum(1 for g in graded if g["checks"].get(k)) / total, 4)
        for k in check_keys
    }

    bucket_counter: Counter[str] = Counter()
    for g in graded:
        for iss in g["issues"]:
            bucket_counter[iss] += 1

    total_in = sum(g["input_tokens"] for g in graded)
    total_out = sum(g["output_tokens"] for g in graded)
    total_cached = sum(g["cached_tokens"] for g in graded)
    avg_tools = round(sum(g["tool_count"] for g in graded) / total, 2)
    avg_latency = int(round(sum(g["latency_ms"] for g in graded) / total))
    cache_hit_rate = round(total_cached / total_in, 4) if total_in > 0 else 0.0

    worst_turns = sorted(
        [g for g in graded if not g["passed"] or g["input_tokens"] >= 60_000],
        key=lambda x: (len(x["issues"]), x["input_tokens"], x["tool_count"]),
        reverse=True,
    )[:10]

    suggestions: list[str] = []
    if bucket_counter.get("post_write_recheck", 0) > 0:
        suggestions.append("检测到写入后仍重复调用 search_guests，建议检查写入返回体中的 board_counts 是否足够覆盖回复所需字段。")
    if bucket_counter.get("repeat_tool_loop", 0) > 0:
        suggestions.append("存在同参数重复调用工具现象，建议检查该工具的报错文案与 docstring 是否清晰引导参数修正。")
    if bucket_counter.get("oversized_tool_payload", 0) > 0:
        suggestions.append("存在单次工具返回体超过 24KB 的情况，建议优先使用 group_by / concise 模式或缩小筛选范围。")
    if bucket_counter.get("high_tool_steps", 0) > 0:
        suggestions.append("部分对话工具步数超过 8 步，可导出 JSONL 检查是否需要新增专用复合工具。")
    if bucket_counter.get("pii_leak_in_trace", 0) > 0:
        suggestions.append("日志中检测到未脱敏手机号或证件号，请立即核查对应工具入参脱敏正则。")
    if not suggestions:
        suggestions.append("近阶段各项确定性体检指标均正常，可继续积累真实业务样本。")

    return {
        "total_turns": total,
        "passed_turns": passed_turns,
        "pass_rate": round(passed_turns / total, 4),
        "avg_tools": avg_tools,
        "avg_latency_ms": avg_latency,
        "total_input_tokens": total_in,
        "total_output_tokens": total_out,
        "cache_hit_rate": cache_hit_rate,
        "check_pass_rates": check_pass_rates,
        "failure_buckets": [{"issue": k, "count": v} for k, v in bucket_counter.most_common()],
        "worst_turns": worst_turns,
        "suggestions": suggestions,
    }


def load_traces_jsonl(path: str) -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if isinstance(obj, dict):
                turns.append(obj)
    return turns
