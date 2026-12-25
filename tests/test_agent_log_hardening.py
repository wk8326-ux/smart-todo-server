"""Regression tests for P0/P1 Agent log hardening & tool reliability fixes."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "server")):
    if p not in sys.path:
        sys.path.insert(0, p)

from server.agent.shared import (
    WorkdeskAgentDeps,
    _TOOL_PAYLOAD_CAP_CHARS,
    _cap_tool_payload,
    _resolve_project_id,
    mask_pii_in_text,
)
from server.agent_runtime import _public_agent_error
from server.agent_sandbox import HAS_MONTY, execute_sandbox_data_script
from server.business_service import BusinessService
from server.storage import WorkdeskStorage
from server.store.chat_store import ChatStore


def test_mask_pii_in_text_and_chat_store_trace(tmp_path: Path) -> None:
    raw = '姓名张三手机号13812345678身份证11010519900307123X{"mobile":"13987654321"}'
    masked = mask_pii_in_text(raw)
    assert "13812345678" not in masked
    assert "13987654321" not in masked
    assert "11010519900307123X" not in masked
    assert "138****5678" in masked
    assert "139****4321" in masked
    assert "110105********123X" in masked

    cs = ChatStore(tmp_path / "chat.db")
    cs.record_tool_trace(
        thread_id="thr_1",
        turn_id="turn_1",
        tool_name="upsert_master_guest_tool",
        args_preview=raw,
        error_msg="失败：身份证11010519900307123X手机号13812345678",
        is_error=True,
    )
    traces = cs.list_tool_traces(limit=5)
    assert len(traces) == 1
    assert "13812345678" not in traces[0]["args_preview"]
    assert "11010519900307123X" not in traces[0]["args_preview"]
    assert "13812345678" not in traces[0]["error_msg"]
    assert "11010519900307123X" not in traces[0]["error_msg"]


def test_resolve_project_id_falls_back_on_hallucinated_pid(tmp_path: Path) -> None:
    st = WorkdeskStorage(tmp_path)
    created = st.create_task("测试项目")
    real_pid = created["id"]
    deps = WorkdeskAgentDeps(
        storage=st,
        chat_store=None,
        account_id="local_admin",
        username="admin",
        is_admin=True,
        account={"role": "admin"},
        project_id=real_pid,
        ai_access="propose",
    )
    # Hallucinated project_id should safely fall back to bound project_id
    pid, err = _resolve_project_id(deps, "tsk_20260911_wrong_id")
    assert err is None
    assert pid == real_pid

    # Without bound project_id, unknown project_id should return clean error instead of raising KeyError
    deps.project_id = ""
    pid2, err2 = _resolve_project_id(deps, "tsk_20260911_wrong_id")
    assert pid2 == ""
    assert err2 and "未找到项目" in err2


def test_public_agent_error_handles_incomplete_tool_call() -> None:
    class IncompleteToolCall(Exception):
        pass

    code, msg = _public_agent_error(IncompleteToolCall("Model token limit (8192) exceeded"))
    assert code == "output_token_limit"
    assert "长度上限" in msg


def test_payload_cap_ceiling_24k() -> None:
    assert _TOOL_PAYLOAD_CAP_CHARS <= 24_000
    big_rows = [{"name": f"嘉宾{i}", "note": "x" * 200} for i in range(200)]
    capped = _cap_tool_payload({"changes": big_rows})
    assert capped.get("truncated") is True
    assert len(capped["changes"]) < 200


def test_plan_rooms_accepts_names_in_cohabit_groups(tmp_path: Path) -> None:
    st = WorkdeskStorage(tmp_path)
    task = st.create_task("排房测试")
    pid = task["id"]
    st.logistics.save_hotels_config(
        pid,
        [{"id": "h1", "name": "测试酒店", "room_types": [{"id": "rt1", "name": "标间", "capacity": 2, "count": 5}]}],
    )
    st.logistics.upsert_master_guest(pid, {"name": "魏晓飞", "dept": "一组", "gender": "男", "arr_date": "2026-12-24", "dep_date": "2026-12-26"})
    st.logistics.upsert_master_guest(pid, {"name": "吴克", "dept": "一组", "gender": "男", "arr_date": "2026-12-24", "dep_date": "2026-12-26"})
    board = st.get_logistics_board(pid)
    gids = [g["guest_id"] for g in board["guests"]]
    assert len(gids) == 2

    svc = BusinessService(st)
    plan = svc.prepare(
        pid,
        "room_assign",
        {
            "guest_ids": gids,
            "hotel_id": "h1",
            "room_type": "标间",
            "cohabit_groups": [["魏晓飞", "吴克"]],
        },
        account={"role": "admin"},
        is_admin=True,
    )
    assert plan["id"].startswith("bp_")
    assert any("同住" in r for r in (plan.get("review_reasons") or []))


def test_sandbox_json_helpers_and_friendly_hints(tmp_path: Path) -> None:
    if not HAS_MONTY:
        return
    st = WorkdeskStorage(tmp_path)
    task = st.create_task("沙箱测试")
    deps = WorkdeskAgentDeps(
        storage=st,
        chat_store=None,
        account_id="local_admin",
        username="admin",
        is_admin=True,
        account={"role": "admin"},
        project_id=task["id"],
        ai_access="propose",
    )
    res_ok = execute_sandbox_data_script(
        deps=deps,
        project_id=task["id"],
        code='s = json_dumps({"a": 1}); json_loads(s)',
        collect_attachments_fn=lambda _d: [],
        now_as_of_fn=lambda: "2026-12-25 09:30:00",
    )
    assert res_ok["ok"] is True
    assert res_ok["result"] == {"a": 1}

    res_hint = execute_sandbox_data_script(
        deps=deps,
        project_id=task["id"],
        code="json.dumps({'a': 1})",
        collect_attachments_fn=lambda _d: [],
        now_as_of_fn=lambda: "2026-12-25 09:30:00",
    )
    assert res_hint["ok"] is False
    assert "json_dumps" in res_hint["error"]
