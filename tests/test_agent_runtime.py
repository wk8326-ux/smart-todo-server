"""Offline tests for PydanticAI runtime, RBAC/PII masking, FTS5 rules, compaction, SSE & token monitoring."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.usage import RequestUsage

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from agent_runtime import WorkdeskAgentDeps, mask_id_card, mask_phone, run_workdesk_agent_sync
from storage import WorkdeskStorage
from store.chat_store import ChatStore
from web_bridge import LocalWebBridge


def _seed_project(storage: WorkdeskStorage) -> str:
    task = storage.create_task(title="年度峰会")
    pid = task["id"]
    storage.save_lan_access_config(enabled=True, accounts=[
        {'id':'admin1','username':'admin','role':'admin','password':'test-pass-1234'},
        {'id':'acc_ok','username':'ok_user','role':'admin','password':'test-pass-1234'},
        {'id':'acc_h1','username':'hotel1','password':'test-pass-1234','allowed_projects':[pid],'allowed_hotels':['虹桥酒店'],'permissions':{'rooms':'read'},'ai_access':'read'},
        {'id':'acc_ro','username':'ro_user','password':'test-pass-1234','allowed_projects':[pid],'permissions':{'rooms':'edit'},'ai_access':'read'},
    ])
    with storage.logistics._connect(pid) as conn:
        conn.execute(
            "INSERT INTO guests (guest_id, name, dept, gender, mobile, is_staff, vip_level, diet_note, status, review_state, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("g1", "张总", "华东大区", "男", "13812345678", 0, "VIP", "清真", "active", "confirmed", "2026-12-14T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO guests (guest_id, name, dept, gender, mobile, is_staff, vip_level, diet_note, status, review_state, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("g2", "李敏", "华南大区", "女", "13987654321", 0, "", "", "active", "confirmed", "2026-12-14T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO rooms (room_id, hotel_name, room_type, room_no, capacity, slots_json, review_state, updated_at) VALUES (?,?,?,?,?,?,?,?)",
            ("r1", "虹桥酒店", "大床房", "801", 1, json.dumps([{"guest_id": "g1", "guest_name": "张总"}]), "confirmed", "2026-12-14T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO rooms (room_id, hotel_name, room_type, room_no, capacity, slots_json, review_state, updated_at) VALUES (?,?,?,?,?,?,?,?)",
            ("r2", "浦东酒店", "大床房", "902", 1, json.dumps([{"guest_id": "g2", "guest_name": "李敏"}]), "confirmed", "2026-12-14T00:00:00Z"),
        )
    storage.save_playbook(
        name="VIP接机规范",
        guardrail="严禁泄露嘉宾真实手机号；所有VIP嘉宾必须安排专车提前30分钟到达机场",
        input_spec="航班表与嘉宾名单",
        steps=["核对航班号", "安排专车提前30分钟到达"],
        verify_spec="接机确认表签字",
        keywords=["VIP", "专车", "接机"],
    )
    return pid


def _make_tool_calling_model(tool_name: str, tool_args: dict, final_prefix: str = "查询完成"):
    """Return a FunctionModel that calls one tool on turn 1 and returns text on turn 2."""
    def _fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        # If last message has a tool-return part, produce final answer echoing tool result
        last_parts = messages[-1].parts if messages else []
        tool_returns = [p for p in last_parts if getattr(p, "part_kind", "") == "tool-return"]
        if tool_returns:
            payload = str(getattr(tool_returns[0], "content", ""))
            return ModelResponse(
                parts=[TextPart(content=f"{final_prefix}: {payload}")],
                usage=RequestUsage(input_tokens=120, output_tokens=45, cache_read_tokens=40),
            )
        return ModelResponse(
            parts=[ToolCallPart(tool_name=tool_name, args=tool_args)],
            usage=RequestUsage(input_tokens=100, output_tokens=20),
        )

    async def _stream_fn(messages: list[ModelMessage], info: AgentInfo):
        last_parts = messages[-1].parts if messages else []
        tool_returns = [p for p in last_parts if getattr(p, "part_kind", "") == "tool-return"]
        if tool_returns:
            payload = str(getattr(tool_returns[0], "content", ""))
            yield f"{final_prefix}: "
            yield payload
            return
        yield {0: DeltaToolCall(name=tool_name, json_args=json.dumps(tool_args, ensure_ascii=False))}

    return FunctionModel(_fn, stream_function=_stream_fn)


def test_mask_helpers():
    assert mask_phone("13812345678") == "138****5678"
    assert mask_id_card("110101199001011234") == "110********1234"


def test_agent_search_guests_masks_pii_and_enforces_hotel_rbac():
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid = _seed_project(st)
        thr = cs.create_thread(owner_account_id="acc_h1", owner_username="hotel1", scope="project", project_id=pid)

        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="acc_h1",
            username="hotel1",
            is_admin=False,
            account={
                "id": "acc_h1",
                "username": "hotel1",
                "allowed_projects": [pid],
                "allowed_hotels": ["虹桥酒店"],
                "permissions": {"rooms": "read", "overview": "none", "trips": "none", "transfers": "none", "meals": "none"},
                "ai_access": "read",
            },
            project_id=pid,
            thread_id=thr["thread_id"],
            ai_access="read",
        )
        model = _make_tool_calling_model("search_guests", {"query": "", "filter_issue": "all"})
        ev = run_workdesk_agent_sync(
            deps=deps,
            thread=thr,
            prior_history=[],
            user_prompt="查一下所有嘉宾",
            model_override=model,
        )
        assert ev["type"] == "done"
        txt = ev["text"]
        assert "张总" in txt
        assert "138****5678" in txt
        assert "13812345678" not in txt
        # Hotel-scoped collaborator must not see guests from other hotel
        assert "李敏" not in txt


def test_agent_propose_change_request_respects_ai_access_and_creates_approval():
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid = _seed_project(st)
        thr = cs.create_thread(owner_account_id="acc_ro", owner_username="ro_user", scope="project", project_id=pid)

        # 1. Read-only AI account cannot create change requests
        deps_ro = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="acc_ro",
            username="ro_user",
            is_admin=False,
            account={"id": "acc_ro", "allowed_projects": [pid], "permissions": {"rooms": "edit"}},
            project_id=pid,
            thread_id=thr["thread_id"],
            ai_access="read",
        )
        model = _make_tool_calling_model(
            "propose_change_request",
            {"summary": "将张总调换至套房", "target_entity": "张总", "affected_modules": ["rooms"], "impact_level": "L1"},
        )
        ev_ro = run_workdesk_agent_sync(deps=deps_ro, thread=thr, prior_history=[], user_prompt="帮张总换房", model_override=model)
        assert ev_ro["type"] == "done"
        assert any(k in ev_ro["text"] for k in ("无权发起变更草案", "Unknown tool name"))
        assert cs.list_change_requests(project_id=pid) == []

        # 2. Account with propose access creates structured change request (never mutates DB directly)
        deps_ok = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="acc_ok",
            username="ok_user",
            is_admin=True,
            account={"id": "acc_ok", "role": "admin"},
            project_id=pid,
            thread_id=thr["thread_id"],
            ai_access="propose",
        )
        ev_ok = run_workdesk_agent_sync(deps=deps_ok, thread=thr, prior_history=[], user_prompt="帮张总换房", model_override=model)
        assert ev_ok["type"] == "done"
        reqs = cs.list_change_requests(project_id=pid)
        assert len(reqs) == 1
        assert reqs[0]["target_entity"] == "张总"
        assert any(tc.get("kind") == "change_request" for tc in ev_ok["tool_calls"])


def test_agent_fts5_rules_and_compaction_and_token_monitoring():
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid = _seed_project(st)
        thr = cs.create_thread(owner_account_id="admin1", owner_username="admin", scope="project", project_id=pid)

        # Seed 12 prior messages to trigger conversation compaction
        prior = []
        for i in range(12):
            m = cs.add_message(thr["thread_id"], owner_account_id="admin1", role="user" if i % 2 == 0 else "assistant", content=f"历史消息内容第{i}条 " + ("测试" * 40))
            prior.append(m)

        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "role": "admin"},
            project_id=pid,
            thread_id=thr["thread_id"],
            ai_access="propose",
        )

        # Compaction uses simple text response; main run searches FTS5 rules
        def _combo_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            first_txt = str(getattr(messages[0].parts[0], "content", "")) if messages else ""
            if "压缩为不超过" in first_txt:
                return ModelResponse(
                    parts=[TextPart(content="结构化摘要：双方已讨论 VIP 接机和分房原则。")],
                    usage=RequestUsage(input_tokens=300, output_tokens=50),
                )
            last_parts = messages[-1].parts if messages else []
            tool_returns = [p for p in last_parts if getattr(p, "part_kind", "") == "tool-return"]
            if tool_returns:
                return ModelResponse(
                    parts=[TextPart(content=f"规范检索结果: {getattr(tool_returns[0], 'content', '')}")],
                    usage=RequestUsage(input_tokens=150, output_tokens=40, cache_read_tokens=80),
                )
            return ModelResponse(
                parts=[ToolCallPart(tool_name="search_project_rules", args={"query": "VIP 专车"})],
                usage=RequestUsage(input_tokens=110, output_tokens=20),
            )

        async def _combo_stream(messages: list[ModelMessage], info: AgentInfo):
            last_parts = messages[-1].parts if messages else []
            tool_returns = [p for p in last_parts if getattr(p, "part_kind", "") == "tool-return"]
            if tool_returns:
                yield f"规范检索结果: {getattr(tool_returns[0], 'content', '')}"
                return
            yield {0: DeltaToolCall(name="search_project_rules", json_args=json.dumps({"query": "VIP 专车"}, ensure_ascii=False))}

        model = FunctionModel(_combo_fn, stream_function=_combo_stream)
        from unittest.mock import patch as _patch
        import agent_runtime as _ar_mod
        with _patch.object(_ar_mod, "COMPACT_TRIGGER_MSGS", 10), _patch.object(_ar_mod, "COMPACT_KEEP_RECENT", 4):
            ev = run_workdesk_agent_sync(deps=deps, thread=thr, prior_history=prior, user_prompt="VIP接机有什么规范", model_override=model)
        assert ev["type"] == "done"
        assert "VIP接机规范" in ev["text"]

        # Verify summary persisted on thread
        updated_thr = cs.get_thread(thr["thread_id"], owner_account_id="admin1")
        assert updated_thr is not None
        assert "结构化摘要" in updated_thr["summary_text"]
        assert updated_thr["summary_msg_count"] == 8

        # Verify token usage monitoring + soft warning (never blocks)
        usage_summary = cs.get_token_usage_summary(
            accounts=[{"id": "admin1", "username": "admin", "display_name": "管理员", "role": "admin", "ai_access": "propose", "daily_token_warn": 100}],
        )
        assert usage_summary["totals"]["today_calls"] >= 2  # compact + chat
        assert usage_summary["totals"]["today_tokens"] >= 350
        row = next(x for x in usage_summary["by_account"] if x["account_id"] == "admin1")
        assert row["warn_exceeded"] is True


def test_http_sse_stream_and_ai_usage_endpoint_and_ai_access_none():
    with tempfile.TemporaryDirectory() as td:
        data_dir = Path(td) / "data"
        st = WorkdeskStorage(data_dir)
        st.ensure_admin_account("admin", "admin-pass-1234")
        cfg = st.get_lan_access_config(include_hashes=False)["accounts"]
        cfg.append({
            "username": "noai",
            "display_name": "无AI协作者",
            "password": "user-pass-1234",
            "role": "member",
            "ai_access": "none",
            "daily_token_warn": 0,
        })
        st.save_lan_access_config(accounts=cfg)
        html = Path(td) / "app.html"
        html.write_text("<html><head></head><body>ok</body></html>", encoding="utf-8")

        async def _simple_stream(messages: list[ModelMessage], info: AgentInfo):
            yield "你好，"
            yield "流式测试成功！"

        with patch.dict("os.environ", {"WORKDESK_SERVER_MODE": "1", "WORKDESK_PUBLIC_ORIGIN": "https://test.example"}):
            bridge = LocalWebBridge(html, {}, storage=st, data_dir=data_dir, preferred_port=0)
            bridge._agent_model_override = FunctionModel(
                lambda m, i: ModelResponse(parts=[TextPart(content="ok")]),
                stream_function=_simple_stream,
            )
            bridge.start(bind_host="127.0.0.1")
            try:
                def _req(method, path, body=None, cookie=""):
                    conn = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=10)
                    h = {"Content-Type": "application/json"}
                    if cookie:
                        h["Cookie"] = cookie
                    conn.request(method, path, json.dumps(body).encode() if body is not None else None, h)
                    resp = conn.getresponse()
                    raw = resp.read()
                    hdrs = resp.headers
                    conn.close()
                    return resp.status, hdrs, raw

                # Login as noai -> /api/chat/send_stream must be 403
                st_l, hdr_l, _ = _req("POST", "/api/auth/login", {"username": "noai", "password": "user-pass-1234"})
                assert st_l == 200
                noai_cookie = hdr_l["Set-Cookie"].split(";")[0]
                st_blk, _, _ = _req("POST", "/api/chat/send_stream", {"content": "hello"}, cookie=noai_cookie)
                assert st_blk == 403

                # Login as admin -> SSE stream succeeds and returns meta + delta + done
                st_a, hdr_a, _ = _req("POST", "/api/auth/login", {"username": "admin", "password": "admin-pass-1234"})
                assert st_a == 200
                admin_cookie = hdr_a["Set-Cookie"].split(";")[0]
                st_s, hdr_s, raw_s = _req("POST", "/api/chat/send_stream", {"content": "测试流式"}, cookie=admin_cookie)
                assert st_s == 200
                assert "text/event-stream" in hdr_s.get("Content-Type", "")
                sse_txt = raw_s.decode("utf-8")
                assert "event: meta" in sse_txt
                assert "event: delta" in sse_txt
                assert "event: done" in sse_txt
                assert "流式测试成功！" in sse_txt

                # Admin can query /api/ai/usage; non-admin gets 403
                st_u_no, _, _ = _req("GET", "/api/ai/usage", cookie=noai_cookie)
                assert st_u_no == 403
                st_u, _, raw_u = _req("GET", "/api/ai/usage", cookie=admin_cookie)
                assert st_u == 200
                u_data = json.loads(raw_u.decode("utf-8"))
                assert u_data["ok"] is True
                assert u_data["totals"]["today_calls"] >= 1
            finally:
                bridge.stop()


def test_mixed_text_and_tool_call_completes_all_turns():
    """Regression: models emitting preface text + tool_calls in turn 1 must execute tools and finish turn 2."""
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
            account={"id": "admin1", "role": "admin"},
            project_id=pid,
            thread_id=thr["thread_id"],
            ai_access="propose",
        )

        async def _mixed_stream(messages: list[ModelMessage], info: AgentInfo):
            last_parts = messages[-1].parts if messages else []
            tool_returns = [p for p in last_parts if getattr(p, "part_kind", "") == "tool-return"]
            if not tool_returns:
                yield "我先核对名单，再为你生成草案。"
                yield {
                    0: DeltaToolCall(name="search_guests", json_args=json.dumps({"query": "郭乐飞"}, ensure_ascii=False)),
                    1: DeltaToolCall(
                        name="propose_change_request",
                        json_args=json.dumps(
                            {
                                "target_entity": "郭乐飞",
                                "summary": "新增工作人员郭乐飞至总表（公益四部）",
                                "affected_modules": ["master"],
                                "impact_level": "L0",
                            },
                            ensure_ascii=False,
                        ),
                    ),
                }
            else:
                yield "已完成核对并生成添加郭乐飞的变更草案。"

        model = FunctionModel(stream_function=_mixed_stream)
        ev = run_workdesk_agent_sync(
            deps=deps,
            thread=thr,
            prior_history=[],
            user_prompt="添加工作人员：郭乐飞到总表。部门写公益四部。",
            model_override=model,
        )
        assert ev["type"] == "done"
        assert "已完成核对并生成添加郭乐飞的变更草案" in ev["text"]
        assert ev["usage"]["requests"] >= 2
        assert ev["usage"]["tool_calls"] >= 2
        reqs = cs.list_change_requests(project_id=pid)
        assert any(r["target_entity"] == "郭乐飞" for r in reqs)


def _seed_reference_table(storage: WorkdeskStorage, pid: str) -> Path:
    import openpyxl
    ref_dir = storage.data_dir / "uploads" / pid
    ref_dir.mkdir(parents=True, exist_ok=True)
    ref_path = ref_dir / "ref_staff.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["部门", "姓名", "性别", "年龄", "出生日期", "身份证号", "联系电话"])
    ws.append(["市场拓展部", "郭乐飞", "男", "32", "1994-05-01", "110101199405011234", "13899998888"])
    ws.append(["综合部", "王小梅", "女", "28", "1998-08-12", "310101199808125678", "13966667777"])
    wb.save(ref_path)
    # Link reference table onto project task
    tasks_file = storage.data_dir / "tasks.json"
    state_obj = json.loads(tasks_file.read_text(encoding="utf-8"))
    for t in state_obj.get("tasks") or []:
        if isinstance(t, dict) and t.get("id") == pid:
            t["linked_tables"] = [
                {
                    "id": "tbl_ref_1",
                    "name": "工作人员信息表.xlsx",
                    "role": "reference",
                    "path": str(ref_path),
                    "usage": "工作人员信息表，用于判断是否为工作人员及填充通讯录",
                }
            ]
    tasks_file.write_text(json.dumps(state_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return ref_path


def test_reference_table_search_and_staff_filter():
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid = _seed_project(st)
        _seed_reference_table(st, pid)
        # Seed one staff member in master table
        with st.logistics._connect(pid) as conn:
            conn.execute(
                "INSERT INTO guests (guest_id, name, dept, gender, mobile, is_staff, vip_level, diet_note, status, review_state, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("g_staff", "周工", "公益四部", "男", "13700001111", 1, "", "", "active", "confirmed", "2026-12-14T00:00:00Z"),
            )
        thr = cs.create_thread(owner_account_id="admin1", owner_username="admin", scope="project", project_id=pid)
        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "role": "admin"},
            project_id=pid,
            thread_id=thr["thread_id"],
            ai_access="propose",
        )

        # 1. Reference table search masks mobile and id_card
        ev1 = run_workdesk_agent_sync(
            deps=deps,
            thread=thr,
            prior_history=[],
            user_prompt="查参考表郭乐飞",
            model_override=_make_tool_calling_model("search_reference_tables", {"query": "郭乐飞"}),
        )
        assert ev1["type"] == "done"
        assert "郭乐飞" in ev1["text"]
        assert "138****8888" in ev1["text"]
        assert "110********1234" in ev1["text"]
        assert "13899998888" not in ev1["text"]
        assert "110101199405011234" not in ev1["text"]

        # 2. Staff filter & keyword '工作人员' matches staff member
        ev2 = run_workdesk_agent_sync(
            deps=deps,
            thread=thr,
            prior_history=[],
            user_prompt="查工作人员",
            model_override=_make_tool_calling_model("search_guests", {"query": "工作人员", "filter_issue": "staff"}),
        )
        assert ev2["type"] == "done"
        assert "周工" in ev2["text"]
        assert "张总" not in ev2["text"]


def test_master_upsert_tool_autofills_pii_from_reference_and_broadcasts():
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid = _seed_project(st)
        st.save_lan_access_config(enabled=True, accounts=[{'id':'admin1','username':'admin','role':'admin','password':'test-pass-1234'}])
        _seed_reference_table(st, pid)
        thr = cs.create_thread(owner_account_id="admin1", owner_username="admin", scope="project", project_id=pid)

        # 1. Non-admin without master edit is blocked
        member_deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="m1",
            username="member1",
            is_admin=False,
            account={
                "id": "m1",
                "role": "member",
                "allowed_projects": [pid],
                "permissions": {"overview": "read", "master": "read", "trips": "edit"},
            },
            project_id=pid,
            thread_id=thr["thread_id"],
            ai_access="propose",
        )
        ev_denied = run_workdesk_agent_sync(
            deps=member_deps,
            thread=thr,
            prior_history=[],
            user_prompt="加郭乐飞",
            model_override=_make_tool_calling_model(
                "upsert_master_guest_tool",
                {"name": "郭乐飞", "dept": "公益四部", "is_staff": True},
            ),
        )
        assert ev_denied["type"] == "done"
        assert any(k in ev_denied["text"] for k in ("权限不足", "Unknown tool name"))

        # 2. Admin writes authoritatively -> private autofill to SQLite, masked response to LLM, NOTIFY broadcast to collab
        admin_deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "role": "admin"},
            project_id=pid,
            thread_id=thr["thread_id"],
            ai_access="propose",
        )
        ev_ok = run_workdesk_agent_sync(
            deps=admin_deps,
            thread=thr,
            prior_history=[],
            user_prompt="添加工作人员郭乐飞到总表，部门写公益四部",
            model_override=_make_tool_calling_model(
                "upsert_master_guest_tool",
                {"name": "郭乐飞", "dept": "公益四部", "is_staff": True},
            ),
        )
        assert ev_ok["type"] == "done"
        # LLM output never receives raw mobile or id_card
        assert "applied" in ev_ok["text"]
        assert "13899998888" not in ev_ok["text"]
        assert "110101199405011234" not in ev_ok["text"]

        # Database received full authoritative record with explicit dept override + reference PII autofill
        board = st.get_logistics_board(pid)
        glf = next((g for g in board["guests"] if g["name"] == "郭乐飞"), None)
        assert glf is not None
        assert glf["dept"] == "公益四部"
        assert int(glf["is_staff"]) == 1
        assert glf["gender"] == "男"
        assert glf["mobile"] == "13899998888"
        assert glf["id_card"] == "110101199405011234"

        from business_service import BusinessService
        reqs = BusinessService(st).feed(pid, account={'id':'admin1'}, is_admin=True)
        assert len(reqs) == 1 and reqs[0]['status'] == 'applied'
        assert 'trips' in set(reqs[0]['followups'])
        assert any(tc.get('kind') == 'business_plan' for tc in ev_ok.get('tool_calls') or [])


def test_remove_master_guest_tool_archives_and_broadcasts():
    from agent_runtime import _build_runtime_instructions
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid = _seed_project(st)
        st.save_lan_access_config(enabled=True, accounts=[{'id':'admin1','username':'admin','role':'admin','password':'test-pass-1234'}])
        thr = cs.create_thread(owner_account_id="admin1", owner_username="admin", scope="project", project_id=pid)

        # 1. Admin runtime instructions must explicitly state direct write execution (not misleading 'propose')
        admin_deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "role": "admin"},
            project_id=pid,
            thread_id=thr["thread_id"],
            ai_access="propose",
        )
        instr = _build_runtime_instructions(admin_deps, effort="balanced", project_context="")
        assert "高危移出/复杂变更须人工核对" in instr
        assert "AI 权限：propose" not in instr

        # 2. Non-admin without master edit is blocked
        member_deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="m1",
            username="member1",
            is_admin=False,
            account={
                "id": "m1",
                "role": "member",
                "allowed_projects": [pid],
                "permissions": {"overview": "read", "master": "read"},
            },
            project_id=pid,
            thread_id=thr["thread_id"],
            ai_access="propose",
        )
        ev_denied = run_workdesk_agent_sync(
            deps=member_deps,
            thread=thr,
            prior_history=[],
            user_prompt="删除李敏",
            model_override=_make_tool_calling_model("remove_master_guest_tool", {"name": "李敏"}),
        )
        assert ev_denied["type"] == "done"
        assert any(k in ev_denied["text"] for k in ("权限不足", "Unknown tool name"))

        # 3. Admin removes 李敏 directly -> archived from board, room released, NOTIFY broadcast created
        ev_rm = run_workdesk_agent_sync(
            deps=admin_deps,
            thread=thr,
            prior_history=[],
            user_prompt="删除李敏",
            model_override=_make_tool_calling_model("remove_master_guest_tool", {"name": "李敏", "reason": "行程取消"}),
        )
        assert ev_rm["type"] == "done"
        assert any(tc.get('kind') == 'business_plan' for tc in ev_rm.get('tool_calls') or [])
        # The model can propose deletion but cannot silently approve its own plan.
        assert any(g['name'] == '李敏' for g in st.get_logistics_board(pid)['guests'])
        from business_service import BusinessService
        svc = BusinessService(st)
        plans = svc.feed(pid, account={'id':'admin1'}, is_admin=True)
        assert len(plans) == 1 and plans[0]['status'] == 'pending'
        done = svc.execute(pid, plans[0]['id'], account={'id':'admin1'}, is_admin=True, human_review=True)
        assert done['status'] == 'applied'
        assert not any(g['name'] == '李敏' for g in st.get_logistics_board(pid)['guests'])
        archived = svc.list_archived_guests(pid, account={'id':'admin1'}, is_admin=True)
        lm_arch = next((g for g in archived if g['name'] == '李敏'), None)
        assert lm_arch is not None and lm_arch.get('removed_reason') == '行程取消'
        assert lm_arch.get('mobile') == '13987654321'

        # 4. search_guests(names=["李敏"]) automatically surfaces archived_matches with PII masked (no raw phone/id_card)
        ev_arch = run_workdesk_agent_sync(
            deps=admin_deps,
            thread=thr,
            prior_history=[],
            user_prompt="查李敏的信息",
            model_override=_make_tool_calling_model("search_guests", {"names": ["李敏"]}),
        )
        assert ev_arch["type"] == "done"
        assert "13987654321" not in ev_arch["text"]
        assert "archived_matches" in ev_arch["text"]
        assert "139****4321" in ev_arch["text"]
