import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "server")):
    if p not in sys.path:
        sys.path.insert(0, p)

from server.business_service import BusinessService
from server.storage import WorkdeskStorage
from server.store.chat_store import ChatStore

try:
    from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel, DeltaToolCall
    from server.agent_runtime import (
        _WORKDESK_AGENT,
        _get_module_summary_impl,
        WorkdeskAgentDeps,
        run_workdesk_agent_sync,
    )
    HAS_PYDANTIC_AI = True
except ImportError:
    HAS_PYDANTIC_AI = False


def _make_tool_model(tool_name: str, args: dict):
    def _fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        last_parts = messages[-1].parts if messages else []
        tool_returns = [p for p in last_parts if getattr(p, "part_kind", "") == "tool-return"]
        if not tool_returns:
            return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=args)])
        return ModelResponse(parts=[TextPart(content=json.dumps(tool_returns[0].content, ensure_ascii=False))])

    async def _stream_fn(messages: list[ModelMessage], info: AgentInfo):
        last_parts = messages[-1].parts if messages else []
        tool_returns = [p for p in last_parts if getattr(p, "part_kind", "") == "tool-return"]
        if not tool_returns:
            yield {0: DeltaToolCall(name=tool_name, json_args=json.dumps(args, ensure_ascii=False))}
        else:
            yield json.dumps(tool_returns[0].content, ensure_ascii=False)

    return FunctionModel(_fn, stream_function=_stream_fn)


def _seed_project(st: WorkdeskStorage) -> str:
    task = st.create_task(title="黑河测试活动")
    pid = task["id"]
    st.save_lan_access_config(enabled=True, accounts=[{"id": "admin1", "username": "admin", "role": "admin", "password": "test-pass-1234"}])
    st.logistics.upsert_master_guest(
        pid,
        {
            "name": "张三",
            "dept": "公益一部",
            "is_staff": 1,
            "mobile": "13812345678",
            "arr_date": "2026-12-24",
            "arr_flight": "CZ6657",
            "arr_time": "11:35",
            "dep_date": "2026-12-27",
            "dep_flight": "CZ6658",
            "dep_time": "12:20",
        },
        actor="tester",
    )
    st.logistics.upsert_master_guest(
        pid,
        {
            "name": "李四",
            "dept": "公益一部",
            "is_staff": 0,
            "mobile": "13987654321",
            "arr_date": "2026-12-24",
            "arr_flight": "CZ6657",
            "arr_time": "11:35",
            "dep_date": "2026-12-27",
            "dep_flight": "CZ6658",
            "dep_time": "12:20",
        },
        actor="tester",
    )
    st.logistics.upsert_master_guest(
        pid,
        {
            "name": "王五",
            "dept": "公益二部",
            "is_staff": 0,
            "mobile": "13700001111",
            "arr_date": "2026-12-24",
            "arr_flight": "CA1234",
            "arr_time": "15:00",
        },
        actor="tester",
    )
    return pid


def test_per_row_optimistic_lock_and_board_counts():
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        pid = _seed_project(st)
        svc = BusinessService(st)
        admin = {"id": "admin1", "username": "admin", "display_name": "管理员"}

        guests = st.get_logistics_board(pid)["guests"]
        g_zhang = next(g for g in guests if g["name"] == "张三")
        g_li = next(g for g in guests if g["name"] == "李四")

        # Plan A targets 张三
        plan_a = svc.prepare(
            pid,
            "master_upsert",
            {"rows": [{"guest_id": g_zhang["guest_id"], "name": "张三", "diet_note": "清真"}]},
            account=admin,
            is_admin=True,
        )
        assert "before_hashes" not in plan_a
        # Concurrent edit to UNRELATED guest 李四
        st.logistics.upsert_master_guest(
            pid,
            {"guest_id": g_li["guest_id"], "name": "李四", "dept": g_li["dept"], "diet_note": "素食"},
            actor="other_user",
        )
        # Plan A must STILL succeed because 张三 was untouched
        exec_a = svc.execute(pid, plan_a["id"], account=admin, is_admin=True)
        assert exec_a["status"] == "applied"
        assert exec_a["board_counts"] == {"total_active": 3, "staff_count": 1, "guest_count": 2}

        # Plan B targets 张三 again
        plan_b = svc.prepare(
            pid,
            "master_upsert",
            {"rows": [{"guest_id": g_zhang["guest_id"], "name": "张三", "vip_level": "VIP"}]},
            account=admin,
            is_admin=True,
        )
        # Concurrent edit to the SAME guest 张三
        st.logistics.upsert_master_guest(
            pid,
            {"guest_id": g_zhang["guest_id"], "name": "张三", "dept": g_zhang["dept"], "diet_note": "不吃辣"},
            actor="other_user",
        )
        # Plan B MUST be blocked to prevent dirty overwrite
        blocked = False
        try:
            svc.execute(pid, plan_b["id"], account=admin, is_admin=True)
        except ValueError as exc:
            blocked = "为防脏写已拦截" in str(exc)
        assert blocked, "Expected per-row optimistic lock to block dirty overwrite on same guest"


def test_chat_store_turn_logs_and_observability_report():
    with tempfile.TemporaryDirectory() as td:
        cs = ChatStore(Path(td) / "chat.db")
        tid = cs.record_turn_log(
            turn_id="turn_obs_1",
            thread_id="thr_obs",
            account_id="admin1",
            project_id="proj_1",
            user_prompt_preview="查张三 13812345678 身份证 110101199001011234",
            model="deepseek-v4.1-flash",
            slot="primary",
            failover_switched=False,
            effort="balanced",
            tool_names=["search_guests", "upsert_master_guest_tool"],
            input_tokens=15000,
            output_tokens=800,
            cached_tokens=10000,
            latency_ms=3200,
            status="done",
        )
        cs.record_tool_trace(
            thread_id="thr_obs",
            turn_id=tid,
            account_id="admin1",
            project_id="proj_1",
            tool_name="search_guests",
            args_preview='{"group_by": "arr_flight"}',
            result_bytes=280,
            latency_ms=12,
            is_error=False,
        )
        rep = cs.get_agent_observability_report(days=7, status="all", limit=20)
        assert rep["summary"]["total_turns"] == 1
        assert rep["summary"]["success_turns"] == 1
        assert rep["turns"][0]["tool_count"] == 2
        assert "13812345678" not in rep["turns"][0]["user_prompt_preview"]
        assert "110101199001011234" not in rep["turns"][0]["user_prompt_preview"]
        assert len(rep["turns"][0]["tool_traces"]) == 1
        assert rep["top_tools"][0]["tool_name"] == "search_guests"


def test_tool_slimming_and_unified_module_summary():
    if not HAS_PYDANTIC_AI:
        return
    tool_names = set(_WORKDESK_AGENT._function_toolset.tools.keys())
    assert "get_project_overview" not in tool_names
    assert "list_logistics_exceptions" not in tool_names
    assert "get_accommodation_context" not in tool_names
    assert "get_module_summary" in tool_names
    assert "run_data_script" in tool_names
    assert "web_search" in tool_names
    assert "get_room_roster" in tool_names
    assert "plan_room_number_sync" in tool_names
    assert len(tool_names) <= 21, f"Expected <=21 tools, got {len(tool_names)}: {sorted(tool_names)}"

    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid = _seed_project(st)
        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "username": "admin"},
            project_id=pid,
            thread_id="thr_1",
            ai_access="propose",
        )
        ov = _get_module_summary_impl(deps, module="overview")
        assert ov["module"] == "overview" and "kpi" in ov

        tr = _get_module_summary_impl(deps, module="trips")
        assert tr["module"] == "trips" and tr["total_guests"] == 3
        assert tr["arrival_flights"][0]["transport_no"] == "CZ6657"
        assert tr["arrival_flights"][0]["guest_count"] == 2

        rm_compact = _get_module_summary_impl(deps, module="rooms")
        assert rm_compact["module"] == "rooms" and rm_compact["total_guests"] == 3 and "windows" not in rm_compact
        rm_full = _get_module_summary_impl(deps, module="rooms", include_details=True)
        assert rm_full["module"] == "rooms" and "rooms" in rm_full and rm_full["guests"] and "check_in" in rm_full["guests"][0]

        ex = _get_module_summary_impl(deps, module="exceptions")
        assert ex["module"] == "exceptions" and "conflicts_total" in ex


def test_search_guests_group_by_and_write_board_counts_and_turn_logs():
    if not HAS_PYDANTIC_AI:
        return
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid = _seed_project(st)
        thr = cs.create_thread(owner_account_id="admin1", owner_username="admin", scope="project", project_id=pid)
        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "username": "admin"},
            project_id=pid,
            thread_id=thr["thread_id"],
            ai_access="propose",
        )

        # 1. search_guests with group_by='arr_flight'
        ev1 = run_workdesk_agent_sync(
            deps=deps,
            thread=thr,
            prior_history=[],
            user_prompt="查大部队航班 13812345678",
            model_override=_make_tool_model("search_guests", {"group_by": "arr_flight"}),
        )
        assert ev1["type"] == "done"
        data1 = json.loads(ev1["text"])
        assert data1["group_by"] == "arr_flight"
        assert data1["total_active_guests"] == 3
        assert data1["staff_count"] == 1
        assert data1["client_count"] == 2
        assert "guests" not in data1
        assert data1["groups"][0]["count"] == 2
        assert "CZ6657" in data1["groups"][0]["key"]

        # 2. upsert_master_guest_tool returns board_counts
        ev2 = run_workdesk_agent_sync(
            deps=deps,
            thread=thr,
            prior_history=[],
            user_prompt="新增工作人员李重阳",
            model_override=_make_tool_model(
                "upsert_master_guest_tool",
                {"name": "李重阳", "dept": "公益四部", "is_staff": True},
            ),
        )
        assert ev2["type"] == "done"
        data2 = json.loads(ev2["text"])
        assert data2["board_counts"]["total_active"] == 4
        assert data2["board_counts"]["staff_count"] == 2
        assert data2["board_counts"]["guest_count"] == 2

        # 3. Observability report recorded both turns with PII masked and linked tool_traces
        rep = cs.get_agent_observability_report(days=7, status="all", limit=20)
        assert rep["summary"]["total_turns"] == 2
        assert rep["summary"]["success_turns"] == 2
        prompts = " ".join(t["user_prompt_preview"] for t in rep["turns"])
        assert "13812345678" not in prompts
        assert "1**********" in prompts
        assert all(len(t["tool_traces"]) >= 1 for t in rep["turns"])


if __name__ == "__main__":
    test_per_row_optimistic_lock_and_board_counts()
    test_chat_store_turn_logs_and_observability_report()
    test_tool_slimming_and_unified_module_summary()
    test_search_guests_group_by_and_write_board_counts_and_turn_logs()
    print(f"ALL ACI AND OBSERVABILITY TESTS PASSED (pydantic_ai={HAS_PYDANTIC_AI})")
