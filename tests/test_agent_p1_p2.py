import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "server")):
    if p not in sys.path:
        sys.path.insert(0, p)

from server.agent_eval import evaluate_agent_traces, grade_turn
from server.agent_runtime import _cap_tool_payload, _prune_stale_tool_returns


@dataclass
class _DummyPart:
    part_kind: str
    content: Any
    tool_name: str = "search_guests"


@dataclass
class _DummyMsg:
    parts: list[Any]


def test_tool_result_clearing_preserves_recent_and_handles():
    bulky_old = {
        "reconcile_job_id": "rj_12345",
        "status": "ready",
        "total_matched": 88,
        "board_counts": {"total_active": 122, "staff_count": 25, "guest_count": 97},
        "guests": [{"name": f"嘉宾{i}", "dept": "测试部门" * 60} for i in range(520)],
    }
    recent_1 = {"guests": [{"name": f"近期A{i}"} for i in range(30)]}
    recent_2 = {"guests": [{"name": f"近期B{i}"} for i in range(30)]}

    msgs = [
        _DummyMsg(parts=[_DummyPart("user-prompt", "帮我对账")]),
        _DummyMsg(parts=[_DummyPart("tool-return", bulky_old)]),
        _DummyMsg(parts=[_DummyPart("text", "正在处理")]),
        _DummyMsg(parts=[_DummyPart("tool-return", recent_1)]),
        _DummyMsg(parts=[_DummyPart("tool-return", recent_2)]),
    ]
    pruned = _prune_stale_tool_returns(msgs)

    # Old bulky tool-return must be compressed while preserving critical handles & counts
    old_after = pruned[1].parts[0].content
    assert isinstance(old_after, dict)
    assert old_after.get("_pruned") is True
    assert old_after.get("reconcile_job_id") == "rj_12345"
    assert old_after.get("total_matched") == 88
    assert old_after.get("board_counts", {}).get("total_active") == 122
    assert "guests" not in old_after

    # Most recent 2 tool-returns must remain completely intact
    assert pruned[3].parts[0].content == recent_1
    assert pruned[4].parts[0].content == recent_2


def test_cap_tool_payload_enforces_hard_ceiling():
    big = {
        "total_matched": 100,
        "guests": [{"name": f"人员{i}", "note": "A" * 600} for i in range(100)],
    }
    capped = _cap_tool_payload(big, max_chars=8000)
    assert capped.get("truncated") is True
    assert "truncation_hint" in capped
    assert len(json.dumps(capped, ensure_ascii=False)) <= 8000


def test_agent_eval_detects_all_failure_modes_and_scores_clean_turns():
    good_turn = {
        "turn_id": "t_good",
        "status": "done",
        "model": "deepseek-v4.1-flash",
        "user_prompt_preview": "新增李重阳，随大部队",
        "tool_count": 3,
        "tool_names": ["search_guests", "get_module_summary", "upsert_master_guest_tool"],
        "input_tokens": 20000,
        "output_tokens": 800,
        "cached_tokens": 15000,
        "latency_ms": 4000,
        "tool_traces": [
            {"tool_name": "search_guests", "args_preview": '{"query":"李重阳"}', "result_bytes": 400},
            {"tool_name": "get_module_summary", "args_preview": '{"module":"trips"}', "result_bytes": 900},
            {"tool_name": "upsert_master_guest_tool", "args_preview": '{"name":"李重阳"}', "result_bytes": 600},
        ],
    }
    bad_turn = {
        "turn_id": "t_bad",
        "status": "done",
        "model": "deepseek-v4.1-flash",
        "user_prompt_preview": "查 13812345678",
        "tool_count": 9,
        "tool_names": ["upsert_master_guest_tool", "search_guests"] + ["search_guests"] * 7,
        "input_tokens": 90000,
        "output_tokens": 2000,
        "cached_tokens": 30000,
        "latency_ms": 42000,
        "tool_traces": [
            {"tool_name": "upsert_master_guest_tool", "args_preview": '{"name":"A"}', "result_bytes": 500},
            {"tool_name": "search_guests", "args_preview": '{"query":"A"}', "result_bytes": 30000},
            {"tool_name": "search_guests", "args_preview": '{"query":"A"}', "result_bytes": 1200},
        ],
    }

    g_good = grade_turn(good_turn)
    assert g_good["passed"] is True
    assert g_good["issues"] == []

    g_bad = grade_turn(bad_turn)
    assert g_bad["passed"] is False
    for expected in ("post_write_recheck", "repeat_tool_loop", "oversized_tool_payload", "pii_leak_in_trace", "high_tool_steps"):
        assert expected in g_bad["issues"], f"Missing {expected} in {g_bad['issues']}"

    sc = evaluate_agent_traces([good_turn, bad_turn])
    assert sc["total_turns"] == 2
    assert sc["passed_turns"] == 1
    assert sc["pass_rate"] == 0.5
    assert len(sc["failure_buckets"]) >= 5
    assert len(sc["suggestions"]) >= 3

    # CLI test
    with tempfile.TemporaryDirectory() as td:
        jf = Path(td) / "traces.jsonl"
        jf.write_text(
            json.dumps(good_turn, ensure_ascii=False) + "\n" + json.dumps(bad_turn, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "eval_agent_traces.py"), "--jsonl", str(jf), "--json-out"],
            capture_output=True,
            text=True,
            check=True,
        )
        cli_out = json.loads(proc.stdout)
        assert cli_out["total_turns"] == 2
        assert cli_out["passed_turns"] == 1


if __name__ == "__main__":
    test_tool_result_clearing_preserves_recent_and_handles()
    test_cap_tool_payload_enforces_hard_ceiling()
    test_agent_eval_detects_all_failure_modes_and_scores_clean_turns()
    print("ALL P1/P2 TESTS PASSED")
