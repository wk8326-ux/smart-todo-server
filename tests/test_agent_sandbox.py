import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import openpyxl

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "server")):
    if p not in sys.path:
        sys.path.insert(0, p)

from server.agent_sandbox import HAS_MONTY
from server.storage import WorkdeskStorage
from server.store.chat_store import ChatStore

try:
    from server.agent_runtime import _WORKDESK_AGENT, WorkdeskAgentDeps
    HAS_PYDANTIC_AI = True
except ImportError:
    HAS_PYDANTIC_AI = False


def _seed_sandbox_project(st: WorkdeskStorage) -> str:
    task = st.create_task(title="沙箱数据加工测试项目")
    pid = task["id"]
    st.save_lan_access_config(
        enabled=True,
        accounts=[
            {"id": "admin1", "username": "admin", "role": "admin", "password": "test-pass-1234"},
            {"id": "m1", "username": "member1", "role": "member", "password": "test-pass-1234", "permissions": {"master": "read"}, "allowed_projects": [pid]},
        ],
    )
    rows = [
        ("胡世武", "男", "市场部", 0, "13812345678", "110101199001011234", "2026-12-24", "2026-12-27"),
        ("王芳", "女", "市场部", 0, "13987654321", "110101199202022345", "2026-12-24", "2026-12-27"),
        ("赵国庆", "男", "运营部", 1, "13700001111", "110101198803033456", "2026-12-24", "2026-12-26"),
    ]
    gids = []
    for name, gender, dept, is_staff, mob, idc, arr, dep in rows:
        res = st.logistics.upsert_master_guest(
            pid,
            {
                "name": name,
                "gender": gender,
                "dept": dept,
                "is_staff": is_staff,
                "mobile": mob,
                "id_card": idc,
                "arr_date": arr,
                "dep_date": dep,
                "source_note": f"联系 {mob}",
            },
        )
        gids.append(str(res.get("guest_id") or ""))
    st.logistics_room_action(pid, "set_room_pref", {"guest_ids": [gids[0], gids[1]], "mode": "paired", "room_type_pref": "大床"})
    st.logistics_room_action(pid, "set_room_pref", {"guest_id": gids[2], "mode": "solo", "room_type_pref": "套房"})
    return pid


def test_monty_sandbox_data_processing_excel_merge_and_attachment():
    if not (HAS_MONTY and HAS_PYDANTIC_AI):
        return
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid = _seed_sandbox_project(st)

        # Create a sample uploaded Excel attachment inside storage's safe staging directory
        staged_dir = Path(getattr(st, "staging_dir", Path(td) / "data" / "staging"))
        staged_dir.mkdir(parents=True, exist_ok=True)
        att_path = staged_dir / "sample_upload.xlsx"
        wb_in = openpyxl.Workbook()
        ws_in = wb_in.active
        ws_in.title = "补贴名单"
        ws_in.append(["姓名", "金额", "电话"])
        ws_in.append(["胡世武", 500, "13812345678"])
        ws_in.append(["赵国庆", 300, "13700001111"])
        wb_in.save(att_path)

        thr = cs.create_thread(owner_account_id="admin1", owner_username="admin", scope="project", project_id=pid)
        cs.add_message(
            thr["thread_id"],
            owner_account_id="admin1",
            role="user",
            content="附件",
            attachments=[{"name": "sample_upload.xlsx", "stage_path": str(att_path)}],
        )

        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "role": "admin"},
            project_id=pid,
            thread_id=thr["thread_id"],
        )
        ctx = SimpleNamespace(deps=deps)
        run_fn = _WORKDESK_AGENT._function_toolset.tools["run_data_script"].function

        script = """
import collections
guests = get_guests()
att = read_attachment_table("sample_upload.xlsx")
bonus = {r[0]: int(r[1]) for r in att["rows"] if len(r) >= 2}
by_dept = collections.Counter(g["dept"] for g in guests)

detail_rows = []
for g in sorted(guests, key=lambda x: (x["dept"], x["name"])):
    tag = "大床房1" if g["room_group_id"] else "套房1"
    detail_rows.append([g["dept"], tag, g["room_type_pref"] or "标间", g["name"], bonus.get(g["name"], 0), g["source_note"]])

exported = save_excel("自定义部门交叉表.xlsx", [
    {
        "name": "交叉明细",
        "headers": ["部门", "房号", "房型", "姓名", "补贴", "备注"],
        "rows": detail_rows,
        "merge_same_cols": {"group_col": 2, "cols": [2, 3]},
        "highlight_col": 2,
    }
])
{"dept_counts": dict(by_dept), "att_phones": [r[2] for r in att["rows"]], "file": exported}
"""
        out = run_fn(ctx, code=script)
        assert out["ok"] is True, out
        res = out["result"]
        assert res["dept_counts"] == {"市场部": 2, "运营部": 1}
        # PII must be masked in both guests and attachment rows
        assert all("13812345678" not in ph for ph in res["att_phones"])
        assert all("****" in ph for ph in res["att_phones"])

        # Download card tool_event must be recorded
        dl_url = res["file"]["download_url"]
        assert dl_url.startswith("/api/chat/download/")
        assert any(
            ev.get("tool") == "generate_chat_file"
            and (ev.get("result") or {}).get("download_url") == dl_url
            for ev in deps.tool_events
        )

        # Verify actual Excel file merged cells (B2:B3 and C2:C3 for 市场部 大床房1)
        out_xlsx = Path(td) / "data" / "chat_exports" / f"{res['file']['file_id']}.xlsx"
        wb_out = openpyxl.load_workbook(out_xlsx)
        ws_out = wb_out["交叉明细"]
        merged = {str(r) for r in ws_out.merged_cells.ranges}
        assert "B2:B3" in merged
        assert "C2:C3" in merged
        # Source note phone must also be masked
        assert "13812345678" not in str(ws_out.cell(2, 6).value or "")


def test_monty_sandbox_blocks_os_access_and_enforces_rbac():
    if not (HAS_MONTY and HAS_PYDANTIC_AI):
        return
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid = _seed_sandbox_project(st)

        # Non-admin without rooms permission
        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="m1",
            username="member1",
            is_admin=False,
            account={"id": "m1", "role": "member", "permissions": {"master": "read"}, "allowed_projects": [pid]},
            project_id=pid,
            ai_access="read",
        )
        ctx = SimpleNamespace(deps=deps)
        run_fn = _WORKDESK_AGENT._function_toolset.tools["run_data_script"].function

        # 1. OS / filesystem import must fail inside Monty sandbox
        out_os = run_fn(ctx, code="import subprocess\nsubprocess.check_output(['whoami'])")
        assert out_os["ok"] is False

        # 2. RBAC blocks get_rooms_data when rooms.read is absent
        out_rbac = run_fn(ctx, code="get_rooms_data()")
        assert out_rbac["ok"] is False
        assert "rooms.read" in str(out_rbac.get("error") or "")


def test_trip_fields_worker_config_compact_plan_and_id_gender():
    if not (HAS_MONTY and HAS_PYDANTIC_AI):
        return
    from server.agent_runtime import _compact_business_plan_for_llm, _get_module_summary_impl

    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid = _seed_sandbox_project(st)

        # Seed a hotel & assign to 胡世武, plus two-leg arrival trip with trip_time & route
        st.save_logistics_hotels_config(pid, [{"id": "h_test_1", "name": "黑河国际大酒店", "address": "中央街1号"}])
        board = st.get_logistics_board(pid)
        hu = next(g for g in board["guests"] if g["name"] == "胡世武")
        st.logistics_room_action(pid, "assign_guests_hotel", {"guest_ids": [hu["guest_id"]], "hotel_id": "h_test_1"})
        st.logistics.upsert_master_guest(
            pid,
            {
                "guest_id": hu["guest_id"],
                "arr_date": "2026-12-21",
                "arr_flight": "CN7139 / MU5613",
                "arr_time": "07:55-09:50 / 12:20-13:50",
                "arr_route": "北京首都-哈尔滨 / 哈尔滨-黑河",
            },
        )

        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "role": "admin"},
            project_id=pid,
            ai_access="propose",
        )
        ctx = SimpleNamespace(deps=deps)

        # 1. Sandbox get_guests & get_rooms_data expose full trip_time/route/hotel_name
        run_fn = _WORKDESK_AGENT._function_toolset.tools["run_data_script"].function
        out = run_fn(
            ctx,
            code="""
gs = get_guests()
hu = [g for g in gs if g["name"] == "胡世武"][0]
rd = get_rooms_data()
{"arr_flight": hu.get("arr_flight"), "arr_time": hu.get("arr_time"), "arr_route": hu.get("arr_route"), "hotel": hu.get("assigned_hotel_name"), "hotels": rd.get("hotels")}
""",
        )
        assert out["ok"] is True, out
        res = out["result"]
        assert "CN7139" in res["arr_flight"] and "MU5613" in res["arr_flight"]
        assert "07:55-09:50" in res["arr_time"]
        assert "哈尔滨" in res["arr_route"]
        assert res["hotel"] == "黑河国际大酒店"
        assert any(h.get("name") == "黑河国际大酒店" for h in res["hotels"])

        # 2. search_guests automatically returns detailed trip/hotel info for <=5 named guests
        sg_fn = _WORKDESK_AGENT._function_toolset.tools["search_guests"].function
        sg_out = sg_fn(ctx, names=["胡世武"])
        hu_sg = sg_out["guests"][0]
        assert hu_sg.get("assigned_hotel_name") == "黑河国际大酒店"
        assert any("07:55" in (t.get("time") or "") for t in (hu_sg.get("trips") or []))

        # 3. _compact_business_plan_for_llm shrinks large diffs payload
        big_plan = {
            "id": "bp_1",
            "status": "pending_review",
            "diffs": [{"guest": f"嘉宾{i}", "detail": "x" * 120} for i in range(120)],
        }
        compact = _compact_business_plan_for_llm(big_plan)
        assert compact["diffs_total"] == 120
        assert len(compact["diffs"]) == 15
        assert compact["diffs_truncated"] is True

        # 4. get_module_summary(rooms, include_details=True) respects limit
        rm_sum = _get_module_summary_impl(deps, module="rooms", include_details=True, limit=10)
        assert rm_sum["guests_showing"] <= 10
        assert "windows" not in rm_sum

        # 5. lookup_transport_schedule reads worker config from deps.storage.logistics
        st.save_logistics_worker_config(worker_url="https://example-worker.invalid", worker_token="tok123")
        # Seed a cached flight directly in logistics transport cache and verify cache hit works.
        # Use a date beyond the 2-day live-bypass window so this test stays deterministic on any day.
        from datetime import date, timedelta
        cache_date = (date.today() + timedelta(days=5)).isoformat()
        st.logistics._upsert_schedule_cache(
            [
                {
                    "trip_date": cache_date,
                    "transport_no": "CZ6657",
                    "transport_type": "flight",
                    "airline": "南方航空",
                    "dep_time": "07:00",
                    "arr_time": "11:35",
                    "dep_station": "北京大兴",
                    "arr_station": "黑河瑷珲",
                    "route": "北京大兴-黑河瑷珲",
                    "trip_time": "07:00-11:35",
                    "source": "worker:flightstats",
                }
            ]
        )
        lk_fn = _WORKDESK_AGENT._function_toolset.tools["lookup_transport_schedule"].function
        lk_res = lk_fn(ctx, transport_no="CZ6657", trip_date=cache_date)
        assert lk_res.get("ok") is True, lk_res
        assert lk_res.get("from_cache") is True
        assert lk_res.get("trip_time") == "07:00-11:35"


def test_web_bridge_project_context_non_empty():
    from server.web_bridge import LocalWebBridge

    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        pid = _seed_sandbox_project(st)
        bridge = LocalWebBridge(html_path=Path(td) / "app.html", tool_registry={}, storage=st)
        ctx_text = bridge._build_project_context(pid, {"authenticated": True, "is_admin": True})
        assert "沙箱数据加工测试项目" in ctx_text
        assert "总人数 3" in ctx_text
        assert "可用技能库" in ctx_text


def test_sandbox_guest_boolean_flags_and_single_thread_trace_export():
    if not (HAS_MONTY and HAS_PYDANTIC_AI):
        return
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid = _seed_sandbox_project(st)
        # Add one guest missing mobile, id_card, and flight
        st.logistics.upsert_master_guest(
            pid,
            {"name": "缺项嘉宾", "dept": "测试部", "gender": "男", "is_staff": 0},
        )
        # Add arrival flight to 胡世武
        board = st.get_logistics_board(pid)
        hu = next(g for g in board["guests"] if g["name"] == "胡世武")
        st.logistics.upsert_master_guest(
            pid,
            {"guest_id": hu["guest_id"], "arr_date": "2026-12-24", "arr_flight": "CA1234"},
        )

        thr = cs.create_thread(owner_account_id="admin1", owner_username="admin", scope="project", project_id=pid, title="统计测试会话")
        cs.add_message(thr["thread_id"], owner_account_id="admin1", role="user", content="按部门统计有效人数、缺航班、缺手机")
        cs.add_message(thr["thread_id"], owner_account_id="admin1", role="assistant", content="统计完成。")
        turn_id = "turn_test_001"
        cs.record_turn_log(
            turn_id=turn_id,
            thread_id=thr["thread_id"],
            account_id="admin1",
            project_id=pid,
            user_prompt_preview="按部门统计有效人数、缺航班、缺手机",
            model="test-model",
            effort="balanced",
            tool_names=["run_data_script"],
            input_tokens=1000,
            output_tokens=200,
            latency_ms=1234,
            status="done",
        )
        cs.record_tool_trace(
            thread_id=thr["thread_id"],
            turn_id=turn_id,
            account_id="admin1",
            project_id=pid,
            tool_name="run_data_script",
            args_preview="dept_stats",
            result_bytes=256,
            latency_ms=35,
            is_error=False,
        )

        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "role": "admin"},
            project_id=pid,
            thread_id=thr["thread_id"],
        )
        ctx = SimpleNamespace(deps=deps)
        run_fn = _WORKDESK_AGENT._function_toolset.tools["run_data_script"].function
        out = run_fn(
            ctx,
            code="""
gs = get_guests()
{g["name"]: {"has_mobile": g["has_mobile"], "has_id_card": g["has_id_card"], "has_arr_trip": g["has_arr_trip"], "status": g["status"], "has_raw_mobile": "mobile" in g} for g in gs}
""",
        )
        assert out["ok"] is True, out
        res = out["result"]
        assert res["胡世武"] == {"has_mobile": True, "has_id_card": True, "has_arr_trip": True, "status": "active", "has_raw_mobile": False}
        assert res["缺项嘉宾"] == {"has_mobile": False, "has_id_card": False, "has_arr_trip": False, "status": "active", "has_raw_mobile": False}

        # Single-thread trace report includes thread context & messages
        report = cs.get_agent_observability_report(days=30, limit=50, thread_id=thr["thread_id"])
        assert report["thread"]["thread_id"] == thr["thread_id"]
        assert report["thread"]["title"] == "统计测试会话"
        assert len(report["messages"]) == 2
        assert len(report["turns"]) == 1
        assert report["turns"][0]["tool_traces"][0]["tool_name"] == "run_data_script"

        # Add a second turn and verify single-turn (msg_id) export returns ONLY the second turn
        import time as _time
        _time.sleep(1.1)
        cs.add_message(thr["thread_id"], owner_account_id="admin1", role="user", content="第二轮提问：查北京到上海高铁")
        m2_asst = cs.add_message(
            thr["thread_id"],
            owner_account_id="admin1",
            role="assistant",
            content="第二轮回答：已查到 46 趟高铁。",
            tool_calls=[{"tool": "lookup_transport_schedule", "status": "done"}],
        )
        turn_id_2 = "turn_test_002"
        cs.record_turn_log(
            turn_id=turn_id_2,
            thread_id=thr["thread_id"],
            account_id="admin1",
            project_id=pid,
            user_prompt_preview="第二轮提问：查北京到上海高铁",
            model="test-model",
            effort="balanced",
            tool_names=["lookup_transport_schedule"],
            input_tokens=500,
            output_tokens=100,
            latency_ms=888,
            status="done",
        )
        cs.record_tool_trace(
            thread_id=thr["thread_id"],
            turn_id=turn_id_2,
            account_id="admin1",
            project_id=pid,
            tool_name="lookup_transport_schedule",
            args_preview="train_tickets",
            result_bytes=1200,
            latency_ms=210,
            is_error=False,
        )
        single = cs.get_agent_observability_report(days=30, limit=50, thread_id=thr["thread_id"], msg_id=m2_asst["msg_id"])
        assert single["single_turn"] is True
        assert single["msg_id"] == m2_asst["msg_id"]
        assert single["user_message"]["content"] == "第二轮提问：查北京到上海高铁"
        assert single["assistant_message"]["content"] == "第二轮回答：已查到 46 趟高铁。"
        assert len(single["messages"]) == 2
        assert len(single["turns"]) == 1
        assert single["turns"][0]["turn_id"] == turn_id_2
        assert single["turns"][0]["tool_traces"][0]["tool_name"] == "lookup_transport_schedule"


def test_ephemeral_agent_general_office_tools():
    if not (HAS_MONTY and HAS_PYDANTIC_AI):
        return
    import asyncio
    from server.agent_runtime import _EPHEMERAL_AGENT

    tools = _EPHEMERAL_AGENT._function_toolset.tools
    assert set(tools.keys()) == {
        "read_chat_attachment",
        "run_data_script",
        "generate_chat_file",
        "lookup_transport_schedule",
        "web_search",
    }

    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        thr = cs.create_thread(owner_account_id="admin1", owner_username="admin", scope="ephemeral", project_id="")

        # 1. Without attachments, read_chat_attachment is dynamically hidden via prepare
        deps_empty = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "role": "admin"},
            project_id="",
            thread_id=thr["thread_id"],
        )
        ctx_empty = SimpleNamespace(deps=deps_empty)
        att_tool = tools["read_chat_attachment"]
        prep_none = asyncio.run(att_tool.prepare(ctx_empty, att_tool.tool_def))
        assert prep_none is None

        # 2. generate_chat_file works without project_id (e.g. speech draft markdown export)
        gen_fn = tools["generate_chat_file"].function
        md_res = gen_fn(ctx_empty, filename="领导致辞发言稿.md", fmt="md", content="# 领导致辞\n\n各位来宾大家好！")
        assert md_res["ok"] is True, md_res
        assert md_res["download_url"].startswith("/api/chat/download/")

        # 3. run_data_script handles ad-hoc uploaded Excel & blocks project DB access
        staged_dir = Path(getattr(st, "staging_dir", Path(td) / "data" / "staging"))
        staged_dir.mkdir(parents=True, exist_ok=True)
        att_path = staged_dir / "adhoc_sales.xlsx"
        wb_in = openpyxl.Workbook()
        ws_in = wb_in.active
        ws_in.append(["区域", "金额"])
        ws_in.append(["华北", 1200])
        ws_in.append(["华北", 800])
        ws_in.append(["华东", 1500])
        wb_in.save(att_path)
        cs.add_message(
            thr["thread_id"],
            owner_account_id="admin1",
            role="user",
            content="帮我按区域汇总这份表格并导出 Excel",
            attachments=[{"name": "adhoc_sales.xlsx", "stage_path": str(att_path)}],
        )
        prep_visible = asyncio.run(att_tool.prepare(ctx_empty, att_tool.tool_def))
        assert prep_visible is not None

        run_fn = tools["run_data_script"].function
        out_ok = run_fn(
            ctx_empty,
            code="""
import collections
tbl = read_attachment_table("adhoc_sales.xlsx")
sums = collections.defaultdict(int)
for r in tbl["records"]:
    sums[r["区域"]] += int(r["金额"])
rows = [[k, v] for k, v in sorted(sums.items())]
f = save_excel("区域金额汇总.xlsx", [{"name": "汇总", "headers": ["区域", "总金额"], "rows": rows}])
{"sums": dict(sums), "file": f}
""",
        )
        assert out_ok["ok"] is True, out_ok
        assert out_ok["result"]["sums"] == {"华东": 1500, "华北": 2000}
        assert out_ok["result"]["file"]["download_url"].startswith("/api/chat/download/")

        # Project DB access inside ephemeral sandbox must fail cleanly
        out_deny = run_fn(ctx_empty, code="get_guests()")
        assert out_deny["ok"] is False
        assert "未指定项目" in str(out_deny.get("error") or "")


def test_upsert_standard_contact_self_travel_and_sandbox_no_keyerror():
    if not (HAS_MONTY and HAS_PYDANTIC_AI):
        return
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid = _seed_sandbox_project(st)
        st.update_task_meta(pid, allow_agent_new_extra_cols=True)

        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "role": "admin"},
            project_id=pid,
            ai_access="propose",
        )
        ctx = SimpleNamespace(deps=deps)
        upsert_fn = _WORKDESK_AGENT._function_toolset.tools["upsert_master_guest_tool"].function
        batch_fn = _WORKDESK_AGENT._function_toolset.tools["batch_upsert_master_guests_tool"].function
        run_fn = _WORKDESK_AGENT._function_toolset.tools["run_data_script"].function

        # 1. Direct mobile, id_card, self_travel, source_note via upsert_master_guest_tool
        u1 = upsert_fn(
            ctx,
            name="修国辉",
            dept="公益四部",
            is_staff=False,
            mobile="18088772666",
            id_card="231283197309020016",
            self_travel=True,
            source_note="行程自理",
            extra_fields={"职务": "处长"},
        )
        assert not u1.get("error"), u1
        assert u1.get("has_mobile") is True
        assert u1.get("has_id_card") is True
        assert u1.get("self_travel") is True

        # 2. Masked mobile must NOT overwrite existing real mobile
        u2 = upsert_fn(ctx, name="修国辉", mobile="180****2666", dept="公益四部")
        assert not u2.get("error"), u2
        board = st.get_logistics_board(pid)
        xiu = next(g for g in board["guests"] if g["name"] == "修国辉")
        assert xiu["mobile"] == "18088772666"
        assert xiu["id_card"] == "231283197309020016"
        assert xiu["gender"] == "男"
        assert xiu["source_note"] == "行程自理"

        # 3. Fallback: misplaced 手机号/身份证号 inside extra_fields via batch_upsert gets promoted to standard columns
        b1 = batch_fn(
            ctx,
            create_missing=True,
            guests=[
                {
                    "name": "胡玉龙",
                    "dept": "公益四部",
                    "is_staff": True,
                    "extra_fields": {"手机号": "18611168990", "身份证号": "130528199406097214", "单位全称": "测试基金会", "临时标记": "待删"},
                }
            ],
        )
        assert b1.get("ok") is True, b1
        assert b1.get("with_mobile_count") == 1
        assert b1.get("with_id_card_count") == 1
        board2 = st.get_logistics_board(pid)
        hu2 = next(g for g in board2["guests"] if g["name"] == "胡玉龙")
        assert hu2["mobile"] == "18611168990"
        assert hu2["id_card"] == "130528199406097214"
        assert hu2["gender"] == "男"
        ef_hu2 = hu2.get("extra_fields") or {}
        assert "手机号" not in ef_hu2 and "身份证号" not in ef_hu2
        assert ef_hu2.get("单位全称") == "测试基金会"
        assert ef_hu2.get("临时标记") == "待删"

        # Explicit empty string deletes existing extra_fields key cleanly
        u_del = upsert_fn(ctx, name="胡玉龙", dept="公益四部", extra_fields={"临时标记": ""})
        assert not u_del.get("error"), u_del
        board3 = st.get_logistics_board(pid)
        hu3 = next(g for g in board3["guests"] if g["name"] == "胡玉龙")
        assert "临时标记" not in (hu3.get("extra_fields") or {})
        assert (hu3.get("extra_fields") or {}).get("单位全称") == "测试基金会"

        # 4. Sandbox get_guests() never raises KeyError for guests without any trips
        out = run_fn(
            ctx,
            code="""
gs = get_guests()
res = {}
for g in gs:
    # Direct indexing (not .get) must succeed for every guest even when no trips exist
    res[g["name"]] = {
        "arr_flight": g["arr_flight"],
        "dep_flight": g["dep_flight"],
        "nights": g["nights"],
        "self_travel": g["self_travel"],
        "has_arr_trip": g["has_arr_trip"],
        "has_mobile": g["has_mobile"],
        "has_id_card": g["has_id_card"],
    }
res
""",
        )
        assert out["ok"] is True, out
        assert out["result"]["修国辉"]["self_travel"] is True
        assert out["result"]["修国辉"]["has_arr_trip"] is True
        assert out["result"]["胡玉龙"]["arr_flight"] == ""
        assert out["result"]["胡玉龙"]["has_mobile"] is True
        assert out["result"]["胡玉龙"]["has_id_card"] is True


def test_search_transport_routes_flight_airport_and_train_tickets(monkeypatch):
    if not HAS_PYDANTIC_AI:
        return
    import domains.logistics as lg_mod
    from server.agent_runtime import _EPHEMERAL_AGENT

    assert "lookup_transport_schedule" in _WORKDESK_AGENT._function_toolset.tools
    assert "lookup_transport_schedule" in _EPHEMERAL_AGENT._function_toolset.tools

    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        st.save_logistics_worker_config(
            worker_url="https://flight-worker.example.invalid",
            worker_token="ftok",
            train_worker_url="https://train-worker.example.invalid",
            train_worker_token="ttok",
        )
        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "role": "admin"},
            project_id="",
        )
        ctx = SimpleNamespace(deps=deps)
        search_fn = _EPHEMERAL_AGENT._function_toolset.tools["lookup_transport_schedule"].function

        captured: list[tuple[str, dict]] = []

        def fake_route(w_url, w_tok, orig, dest, dt, **kw):
            captured.append(("route", {"orig": orig, "dest": dest, "dt": dt, **kw}))
            return {
                "ok": True,
                "date": dt,
                "matched_date": "2026-12-19",
                "matched_weekday": "Thursday",
                "is_estimated": True,
                "flights": [
                    {"code": "CA1527", "airline": "中国国航", "dep_station": "北京首都", "arr_station": "上海虹桥", "dep_time": "14:30", "arr_time": "16:45", "is_stopover": False},
                    {"code": "CZ6658", "airline": "南方航空", "dep_station": "黑河瑷珲", "arr_station": "北京大兴", "dep_time": "12:20", "arr_time": "16:50", "is_stopover": True, "stopover_stations": ["哈尔滨太平"]},
                ],
            }

        def fake_airport(w_url, w_tok, ap, btype, dt, **kw):
            captured.append(("airport", {"ap": ap, "btype": btype, "dt": dt, **kw}))
            return {
                "ok": True,
                "type": "arrivals",
                "date": dt,
                "matched_date": dt,
                "is_estimated": False,
                "flights": [
                    {"code": "MU5613", "airline": "东方航空", "dep_station": "哈尔滨太平", "arr_station": "黑河瑷珲", "dep_time": "12:20", "arr_time": "13:50"},
                ],
            }

        def fake_tickets(w_url, w_tok, orig, dest, dt, **kw):
            captured.append(("tickets", {"orig": orig, "dest": dest, "dt": dt, **kw}))
            return {
                "ok": True,
                "status": True,
                "date": dt,
                "trains": [
                    {
                        "code": "G27",
                        "from_station_name": "北京南",
                        "to_station_name": "上海虹桥",
                        "start_time": "19:00",
                        "arrive_time": "23:18",
                        "duration": "04:18",
                        "can_buy": True,
                        "seats": {"business": "3", "first_class": "有", "second_class": "有", "hard_seat": None, "no_seat": "--"},
                    }
                ],
            }

        monkeypatch.setattr(lg_mod, "_call_flight_worker_route", fake_route)
        monkeypatch.setattr(lg_mod, "_call_flight_worker_airport", fake_airport)
        monkeypatch.setattr(lg_mod, "_call_train_worker_tickets", fake_tickets)

        r1 = search_fn(ctx, mode="flight_route", origin="北京", destination="上海", trip_date="2026-12-24", dep_after="14:00")
        assert r1["ok"] is True and r1["is_estimated"] is True and r1["total_count"] == 2
        assert r1["flights"][0]["code"] == "CA1527"
        assert r1["flights"][1]["code"] == "CZ6658" and r1["flights"][1]["is_stopover"] is True and r1["flights"][1]["stopover_stations"] == ["哈尔滨太平"]
        assert "同星期几" in r1["note"]

        r2 = search_fn(ctx, mode="flight_airport", origin="黑河", board_type="arrivals", trip_date="2026-12-20")
        assert r2["ok"] is True and r2["board_type"] == "arrivals" and r2["flights"][0]["code"] == "MU5613"

        r3 = search_fn(ctx, mode="train_tickets", origin="北京", destination="上海", trip_date="2026-12-24", train_types="G,D", only_available=True)
        assert r3["ok"] is True and r3["total_count"] == 1
        assert r3["trains"][0]["code"] == "G27"
        assert r3["trains"][0]["seats"] == {"商务座": "3", "一等座": "有", "二等座": "有"}

        # Short date formats ('24号', '12月24日') normalize automatically without error
        r4 = search_fn(ctx, mode="flight_route", origin="北京", destination="上海", trip_date="24号", dep_after="14:00")
        assert r4["ok"] is True and r4["date"].endswith("-24")
        assert len(captured) == 4

        # Deterministic cache bypass rule: nocache is not exposed to Agent; today/tomorrow force nocache=True, D+5 uses cache
        import inspect as _inspect
        from datetime import datetime as _dt, timedelta as _td, timezone as _tz
        assert "nocache" not in _inspect.signature(search_fn).parameters
        assert "nocache" not in _inspect.signature(_WORKDESK_AGENT._function_toolset.tools["lookup_transport_schedule"].function).parameters
        today_cst = _dt.now(_tz(_td(hours=8))).date()
        d_today = today_cst.strftime("%Y-%m-%d")
        d_tmrw = (today_cst + _td(days=1)).strftime("%Y-%m-%d")
        d_later = (today_cst + _td(days=5)).strftime("%Y-%m-%d")
        captured.clear()
        rt0 = search_fn(ctx, mode="flight_route", origin="北京", destination="上海", trip_date=d_today)
        rt1 = search_fn(ctx, mode="flight_route", origin="北京", destination="上海", trip_date=d_tmrw)
        rt5 = search_fn(ctx, mode="flight_route", origin="北京", destination="上海", trip_date=d_later)
        assert rt0["cache_policy"] == "live_imminent" and captured[0][1]["nocache"] is True
        assert rt1["cache_policy"] == "live_imminent" and captured[1][1]["nocache"] is True
        assert rt5["cache_policy"] == "cached_schedule" and captured[2][1]["nocache"] is False

        # Smart mode auto-inference when mode is omitted
        captured.clear()
        auto_train = search_fn(ctx, origin="北京", destination="上海", trip_date="2026-12-24", only_available=True)
        auto_route = search_fn(ctx, origin="北京", destination="上海", trip_date="2026-12-24")
        auto_airport = search_fn(ctx, origin="黑河", trip_date="2026-12-20")
        assert auto_train["ok"] is True and captured[0][0] == "tickets"
        assert auto_route["ok"] is True and captured[1][0] == "route"
        assert auto_airport["ok"] is True and captured[2][0] == "airport"


def test_tool_schema_slimming_forbids_dead_and_deterministic_params():
    if not HAS_PYDANTIC_AI:
        return
    import inspect
    from agent_runtime import _EPHEMERAL_AGENT

    banned = {
        "project_id",
        "notification_mode",
        "response_format",
        "autofill_from_reference",
        "include_codeshare",
        "notify_modules",
        "change_summary",
        "nocache",
        "preset",
    }
    main_tools = _WORKDESK_AGENT._function_toolset.tools
    eph_tools = _EPHEMERAL_AGENT._function_toolset.tools
    assert len(main_tools) <= 21
    assert "web_search" in main_tools and "web_search" in eph_tools
    for scope_name, tool_map in (("main", main_tools), ("ephemeral", eph_tools)):
        for tname, tdef in tool_map.items():
            params = set(inspect.signature(tdef.function).parameters.keys())
            leaked = params & banned
            assert not leaked, f"{scope_name}.{tname} leaked deterministic/dead params: {sorted(leaked)}"


def test_web_search_dual_engine_fallback_and_url_sanitization(monkeypatch):
    import asyncio
    from domains import web_search as ws_mod
    from agent.tools_files import _prep_web_search_tool, _web_search_tool_impl

    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "role": "admin"},
            project_id="",
        )
        ctx = SimpleNamespace(deps=deps)
        dummy = SimpleNamespace(name="web_search")

        # 1. Config persistence masks Tavily API key and toggles dynamic tool mount
        pub = st.save_prompt_optimizer_config(
            base_url="https://api.example.com/v1",
            web_search_mode="auto",
            tavily_api_key="tvly-secret-998877",
            searxng_url="http://127.0.0.1:8888",
        )
        assert pub["web_search_mode"] == "auto"
        assert pub["has_tavily_api_key"] is True
        assert "tvly-secret-998877" not in pub["masked_tavily_api_key"]
        assert asyncio.run(_prep_web_search_tool(ctx, dummy)) is dummy

        # 2. URL cleaner strips broken relative redirect links while keeping valid https links
        assert ws_mod._clean_public_url("http:///go/v1/broken") == ""
        assert ws_mod._clean_public_url("javascript:alert(1)") == ""
        assert ws_mod._clean_public_url("https://flights.ctrip.com/test") == "https://flights.ctrip.com/test"

        # 3. Auto fallback: Tavily fails -> seamlessly falls back to SearXNG
        ws_mod._SEARCH_CACHE.clear()
        calls: list[str] = []

        def fake_tavily(q, key, **kw):
            calls.append("tavily")
            raise RuntimeError("quota exceeded")

        def fake_searxng(q, url, **kw):
            calls.append("searxng")
            return {
                "ok": True,
                "engine": "searxng",
                "answer": "",
                "results": [
                    {"title": "黑河机票参考", "url": "https://flights.ctrip.com/hek-bjs", "source": "flights.ctrip.com", "snippet": "CZ8950 直飞约 840 元", "published_date": ""},
                ],
            }

        monkeypatch.setattr(ws_mod, "_call_tavily", fake_tavily)
        monkeypatch.setattr(ws_mod, "_call_searxng", fake_searxng)

        out = _web_search_tool_impl(deps, query="黑河 北京 机票价格")
        assert out["ok"] is True
        assert out["engine"] == "searxng"
        assert out["fallback_from"] == "tavily"
        assert calls == ["tavily", "searxng"]
        assert out["results"][0]["url"] == "https://flights.ctrip.com/hek-bjs"

        # 4. Turning mode off hides web_search from Agent
        st.save_prompt_optimizer_config(base_url="https://api.example.com/v1", web_search_mode="off")
        assert asyncio.run(_prep_web_search_tool(ctx, dummy)) is None
