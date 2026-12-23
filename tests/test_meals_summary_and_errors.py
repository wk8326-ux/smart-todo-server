"""Regression tests for meals module summary (dict meal_calendar + seated guest names) and tool error classification."""
from __future__ import annotations

from pathlib import Path
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from agent.shared import WorkdeskAgentDeps  # noqa: E402
from agent.summary import _get_module_summary_impl  # noqa: E402
from agent_runtime import _public_agent_error  # noqa: E402
from storage import WorkdeskStorage  # noqa: E402


def test_meals_summary_handles_dict_meal_calendar_and_returns_guest_names(tmp_path: Path):
    st = WorkdeskStorage(tmp_path / "data")
    task = st.create_task(title="餐食排桌测试", force_dedicated=True)
    pid = task["id"]

    g1 = st.logistics.upsert_master_guest(
        pid,
        {"name": "向平超", "dept": "公益一部二局", "vip_level": "VIP", "diet_note": "忌海鲜"},
        origin="human",
    )
    g2 = st.logistics.upsert_master_guest(
        pid,
        {"name": "杨克新", "dept": "公益一部六局", "is_staff": True},
        origin="human",
    )
    st.logistics.logistics_meal_action(
        pid,
        "save_calendar_day",
        {
            "date": "2026-12-25",
            "slots": {
                "早餐": {"mode": "酒店自助", "need_seating": False},
                "晚餐": {"mode": "桌餐", "need_seating": True},
            },
        },
    )
    st.logistics.logistics_meal_action(
        pid,
        "save_calendar_day",
        {
            "date": "2026-12-26",
            "slots": {"早餐": {"mode": "酒店自助", "need_seating": False}},
        },
    )
    created = st.logistics.logistics_meal_action(
        pid,
        "add_table",
        {"meal_date": "2026-12-25", "meal_slot": "晚餐", "table_no": "1号桌", "capacity": 10},
    )
    board = created.get("logistics_board") or st.get_logistics_board(pid)
    t1 = next(m for m in board["meals"] if m.get("table_no") == "1号桌")
    st.logistics.logistics_meal_action(
        pid,
        "move_guest",
        {
            "meal_date": "2026-12-25",
            "meal_slot": "晚餐",
            "target_meal_id": t1["meal_id"],
            "guest_ids": [g1["guest_id"], g2["guest_id"]],
        },
    )

    st.ensure_admin_account("admin", "very-strong-pass-123")
    admin_acc = st._load_settings()["lan_access"]["accounts"][0]
    deps = WorkdeskAgentDeps(
        storage=st,
        chat_store=None,
        project_id=pid,
        thread_id="thr_test",
        account_id=admin_acc["id"],
        username=admin_acc["username"],
        account=admin_acc,
        is_admin=True,
        cancel_event=threading.Event(),
    )

    # 1. Filtered by date (previously crashed with AttributeError on dict meal_calendar)
    res_day = _get_module_summary_impl(deps, module="meals", date="2026-12-25", include_details=True)
    assert res_day["module"] == "meals"
    assert res_day["calendar_days"] == 1
    assert res_day["calendar"][0]["date"] == "2026-12-25"
    assert res_day["table_count"] == 1
    assert res_day["total_seated"] == 2
    tbl = res_day["tables"][0]
    assert tbl["table_no"] == "1号桌"
    assert tbl["seated"] == 2
    assert tbl["guest_names"] == ["向平超", "杨克新"]
    assert tbl["guests"][0]["dept"] == "公益一部二局"
    assert tbl["guests"][0]["vip_level"] == "VIP"
    assert tbl["guests"][1]["is_staff"] is True

    # 2. Unfiltered (previously crashed on cal[:30] dict slicing with TypeError)
    res_all = _get_module_summary_impl(deps, module="meals", date="", include_details=False)
    assert res_all["calendar_days"] == 2
    assert len(res_all["calendar"]) == 2
    assert res_all["tables"][0]["guest_names"] == ["向平超", "杨克新"]
    assert "guests" not in res_all["tables"][0]


def test_public_agent_error_distinguishes_internal_tool_bug_from_upstream():
    code, msg = _public_agent_error(AttributeError("'str' object has no attribute 'get'"))
    assert code == "tool_runtime_error"
    assert "AttributeError" in msg
    assert "并非上游模型故障" in msg
