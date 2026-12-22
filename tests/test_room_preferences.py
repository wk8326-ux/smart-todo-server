import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "server")):
    if p not in sys.path:
        sys.path.insert(0, p)

from server.storage import WorkdeskStorage
from server.store.chat_store import ChatStore

try:
    from server.agent_runtime import (
        _WORKDESK_AGENT,
        _get_module_summary_impl,
        WorkdeskAgentDeps,
    )
    HAS_PYDANTIC_AI = True
except ImportError:
    HAS_PYDANTIC_AI = False


def _seed_guests(st: WorkdeskStorage) -> tuple[str, dict[str, str]]:
    task = st.create_task(title="住宿偏好回归测试")
    pid = task["id"]
    st.save_lan_access_config(
        enabled=True,
        accounts=[{"id": "admin1", "username": "admin", "role": "admin", "password": "test-pass-1234"}],
    )
    ids: dict[str, str] = {}
    for key, name, gender, dept in [
        ("a", "胡世武", "男", "市场部"),
        ("b", "王芳", "女", "市场部"),
        ("c", "赵国庆", "男", "运营部"),
        ("c_cancelled", "赵国庆", "男", "旧名单"),
    ]:
        res = st.logistics.upsert_master_guest(
            pid,
            {"name": name, "gender": gender, "dept": dept, "is_staff": 0},
        )
        ids[key] = str(res.get("guest_id") or (res.get("guest") or {}).get("guest_id") or "")
    st.logistics.update_guest_attendance(pid, ids["c_cancelled"], "cancelled")
    return pid, ids


def test_agent_set_guest_room_preferences_and_summary():
    if not HAS_PYDANTIC_AI:
        return
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid, ids = _seed_guests(st)

        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "role": "admin"},
            project_id=pid,
        )
        ctx = SimpleNamespace(deps=deps)
        fn = _WORKDESK_AGENT._function_toolset.tools["set_guest_room_preferences"].function

        # 1. Paired + solo (with cancelled duplicate name "赵国庆" ignored)
        res = fn(
            ctx,
            items=[
                {"guest_names": ["胡世武", "王芳"], "mode": "paired", "room_type_pref": "大床"},
                {"guest_names": ["赵国庆"], "mode": "solo", "room_type_pref": "套房"},
            ],
        )
        assert res.get("ok") is True, res
        assert res["updated_count"] == 2
        assert res["errors"] == []

        # 2. Verify rooms module summary exposes room_preferences and excludes cancelled
        summary = _get_module_summary_impl(deps, module="rooms")
        rp = summary.get("room_preferences") or {}
        assert rp["counts"]["paired_groups"] == 1
        assert rp["counts"]["paired_guests"] == 2
        assert rp["counts"]["solo_guests"] == 1
        assert sorted(rp["paired_groups"][0]["members"]) == ["王芳", "胡世武"]
        assert rp["solo_guests"][0]["name"] == "赵国庆"
        assert rp["solo_guests"][0]["room_type_pref"] == "套房"


def test_dissolve_singleton_ignores_cancelled_members():
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        pid, ids = _seed_guests(st)

        # Pair a + b + c_cancelled (cancelled) initially, then switch a to solo.
        # Only 1 active non-cancelled member (b) remains, so the group must dissolve.
        st.logistics_room_action(
            pid,
            "set_room_pref",
            {"guest_ids": [ids["a"], ids["b"], ids["c_cancelled"]], "mode": "paired"},
        )
        st.logistics_room_action(
            pid,
            "set_room_pref",
            {"guest_id": ids["a"], "mode": "solo"},
        )
        board = st.get_logistics_board(pid)
        g_by_id = {g["guest_id"]: g for g in board["guests"]}
        assert g_by_id[ids["a"]]["room_pref_mode"] == "solo"
        assert g_by_id[ids["b"]]["room_group_id"] == ""
        assert g_by_id[ids["b"]]["room_pref_mode"] == ""


def test_generate_chat_file_emits_tool_event_and_dynamic_tool_pruning():
    if not HAS_PYDANTIC_AI:
        return
    import asyncio
    from server.agent_runtime import (
        _prep_attachment_tool,
        _prep_master_edit_tool,
        _prep_rooms_assign_tool,
        _prep_write_tool,
        _public_agent_error,
    )

    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid, _ = _seed_guests(st)

        # 1. generate_chat_file must push structured download_url result into deps.tool_events
        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "role": "admin"},
            project_id=pid,
        )
        ctx = SimpleNamespace(deps=deps)
        gen_fn = _WORKDESK_AGENT._function_toolset.tools["generate_chat_file"].function
        out = gen_fn(
            ctx,
            filename="测试导出(按夜).xlsx",
            fmt="xlsx",
            headers=["姓名", "房型"],
            rows=[["胡世武", "大床"]],
        )
        assert out["ok"] is True
        assert out["download_url"].startswith("/api/chat/download/")
        assert any(
            ev.get("tool") == "generate_chat_file"
            and (ev.get("result") or {}).get("download_url") == out["download_url"]
            for ev in deps.tool_events
        )

        # 2. Dynamic prepare guards hide write/attachment tools for read-only users without attachments
        ro_deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="viewer1",
            username="viewer",
            is_admin=False,
            account={"id": "viewer1", "role": "member", "modules": ["rooms"]},
            project_id=pid,
            ai_access="read",
            thread_attachments=[],
        )
        ro_ctx = SimpleNamespace(deps=ro_deps)
        dummy_def = SimpleNamespace(name="dummy")
        assert asyncio.run(_prep_write_tool(ro_ctx, dummy_def)) is None
        assert asyncio.run(_prep_master_edit_tool(ro_ctx, dummy_def)) is None
        assert asyncio.run(_prep_rooms_assign_tool(ro_ctx, dummy_def)) is None
        assert asyncio.run(_prep_attachment_tool(ro_ctx, dummy_def)) is None

        # Admin sees write tools; attachment tool appears only when thread_attachments is non-empty
        assert asyncio.run(_prep_write_tool(ctx, dummy_def)) is dummy_def
        assert asyncio.run(_prep_master_edit_tool(ctx, dummy_def)) is dummy_def
        assert asyncio.run(_prep_rooms_assign_tool(ctx, dummy_def)) is dummy_def
        assert asyncio.run(_prep_attachment_tool(ctx, dummy_def)) is None
        deps.thread_attachments.append({"name": "名单.xlsx"})
        assert asyncio.run(_prep_attachment_tool(ctx, dummy_def)) is dummy_def

        # 3. _public_agent_error never leaks secrets or raw RuntimeError internals
        code, msg = _public_agent_error(RuntimeError("secret proxy http://internal:1234 sk-secret"))
        assert code == "upstream_error"
        assert "secret" not in msg.lower()
        assert "http://" not in msg


def test_prep_attachment_sees_history_and_room_demand_nightly_preset():
    if not HAS_PYDANTIC_AI:
        return
    import asyncio
    import openpyxl
    from server.agent_runtime import _prep_attachment_tool

    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid, ids = _seed_guests(st)

        # Add extra shared-pool guests + trip dates
        for name, gender, dept, arr, dep in [
            ("李明", "男", "公益一部", "2026-12-24", "2026-12-27"),
            ("张伟", "男", "公益一部", "2026-12-24", "2026-12-27"),
            ("陈敏", "女", "公益二部", "2026-12-25", "2026-12-27"),
        ]:
            st.logistics.upsert_master_guest(
                pid,
                {"name": name, "gender": gender, "dept": dept, "is_staff": 0, "arr_date": arr, "dep_date": dep},
            )
        # Set trip dates on seeded guests a, b, c
        for k, arr, dep in [("a", "2026-12-24", "2026-12-27"), ("b", "2026-12-24", "2026-12-27"), ("c", "2026-12-24", "2026-12-26")]:
            st.logistics.upsert_master_guest(pid, {"guest_id": ids[k], "arr_date": arr, "dep_date": dep})
        st.logistics_room_action(pid, "set_room_pref", {"guest_ids": [ids["a"], ids["b"]], "mode": "paired", "room_type_pref": "大床"})
        st.logistics_room_action(pid, "set_room_pref", {"guest_id": ids["c"], "mode": "solo", "room_type_pref": "套房"})

        # 1. History attachment in prior message must keep read_chat_attachment visible on follow-up turns
        thr = cs.create_thread(owner_account_id="admin1", owner_username="admin", scope="project", project_id=pid)
        cs.add_message(
            thr["thread_id"],
            owner_account_id="admin1",
            role="user",
            content="上传表格",
            attachments=[{"name": "历史表格.xlsx", "path": "dummy.xlsx"}],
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
            thread_attachments=[],  # follow-up turn with NO new upload
        )
        ctx = SimpleNamespace(deps=deps)
        dummy_def = SimpleNamespace(name="read_chat_attachment")
        assert asyncio.run(_prep_attachment_tool(ctx, dummy_def)) is dummy_def

        # 2. Agent tool no longer exposes hardcoded preset (flexible sandbox handles custom headers);
        #    internal _generate_chat_file_impl helper still supports preset="room_demand_nightly"
        import inspect
        from agent.tools_files import _generate_chat_file_impl
        gen_fn = _WORKDESK_AGENT._function_toolset.tools["generate_chat_file"].function
        assert "preset" not in inspect.signature(gen_fn).parameters
        res = _generate_chat_file_impl(deps, filename="黑河活动_每日在住统计与住宿需求(按夜).xlsx", preset="room_demand_nightly")
        assert res["ok"] is True, res
        assert res["preset"] == "room_demand_nightly"
        assert res["row_count"] == 6  # 6 active non-cancelled guests
        summ = res["summary"]
        assert summ["paired_groups"] == 1
        assert summ["peak_rooms"]["套房"] == 1
        assert summ["peak_rooms"]["大床房"] == 1
        # Night 12-25: 李明+张伟(2男=1标间) + 陈敏(1女=1标间) = 2标间
        assert summ["peak_rooms"]["标间"] == 2
        assert summ["peak_rooms"]["合计"] == 4

        # Verify generated xlsx content & merged cells for paired roommates
        xlsx_path = Path(td) / "data" / "chat_exports" / f"{res['file_id']}.xlsx"
        assert xlsx_path.exists()
        wb = openpyxl.load_workbook(xlsx_path)
        assert wb.sheetnames == ["每日在住汇总", "住宿需求明细"]
        ws2 = wb["住宿需求明细"]
        # Row 2: 套房1 (赵国庆 solo), Row 3-4: 大床房1 (胡世武 & 王芳 paired, merged cols B/C/D)
        assert ws2.cell(2, 2).value == "套房1"
        assert ws2.cell(3, 2).value == "大床房1"
        merged_ranges = {str(rng) for rng in ws2.merged_cells.ranges}
        assert "B3:B4" in merged_ranges
        assert "C3:C4" in merged_ranges
        assert "D3:D4" in merged_ranges


def test_paired_room_guard_conflicts_and_binding_warnings():
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        task = st.create_task(title="同住防线测试")
        pid = task["id"]
        st.logistics.save_hotels_config(
            pid,
            [
                {
                    "id": "h1",
                    "name": "商贸酒店",
                    "types": [{"id": "rt_twin", "name": "标间", "cap": 2, "count": 4}],
                }
            ],
        )
        for name, dept, gender in (
            ("胡世武", "一部", "男"),
            ("刘铁峰", "四部", "男"),
            ("尹逊路", "六部", "男"),
            ("常永军", "三部", "男"),
        ):
            st.logistics.upsert_master_guest(
                pid,
                {"name": name, "dept": dept, "gender": gender, "arr_date": "2026-12-24", "dep_date": "2026-12-26"},
            )
        b0 = st.get_logistics_board(pid)
        ids = {g["name"]: g["guest_id"] for g in b0["guests"]}
        rooms = [r for r in b0["rooms"] if r["room_type"] == "标间"]
        r1, r2, r3 = rooms[0]["room_id"], rooms[1]["room_id"], rooms[2]["room_id"]

        # Scenario A: Bind first -> hard-block outsider entering & paired guest joining outsider
        res_bind = st.logistics_room_action(
            pid,
            "set_room_pref",
            {"guest_ids": [ids["胡世武"], ids["刘铁峰"]], "mode": "paired", "room_type_pref": "标间"},
        )
        assert res_bind["mode"] == "paired"
        assert res_bind.get("warnings") == []

        st.logistics_room_action(pid, "place_guest_stay", {"room_id": r1, "guest_id": ids["胡世武"], "check_in": "2026-12-24", "check_out": "2026-12-26", "check_cap": True})
        # Partner can join the same room
        st.logistics_room_action(pid, "place_guest_stay", {"room_id": r1, "guest_id": ids["刘铁峰"], "check_in": "2026-12-24", "check_out": "2026-12-26", "check_cap": True})
        # Unrelated outsider in r2; placing 胡世武 into r2 must be blocked (capacity or paired-room guard)
        st.logistics_room_action(pid, "place_guest_stay", {"room_id": r2, "guest_id": ids["尹逊路"], "check_in": "2026-12-24", "check_out": "2026-12-26", "check_cap": True})
        try:
            st.logistics_room_action(pid, "place_guest_stay", {"room_id": r2, "guest_id": ids["胡世武"], "check_in": "2026-12-24", "check_out": "2026-12-26", "check_cap": True})
            raise AssertionError("Expected paired guest blocked from joining outsider room")
        except ValueError as exc:
            msg = str(exc)
            assert ("同住" in msg or "床位不足" in msg), msg

        # Remove 刘铁峰 so r1 has 1 bed free, then try placing 常永军 into r1 -> MUST be blocked
        b_mid = st.get_logistics_board(pid)
        liu_stay = next(s for s in b_mid["room_stays"] if s["guest_id"] == ids["刘铁峰"])
        st.logistics_room_action(pid, "remove_stay", {"stay_id": liu_stay["stay_id"]})
        try:
            st.logistics_room_action(pid, "place_guest_stay", {"room_id": r1, "guest_id": ids["常永军"], "check_in": "2026-12-24", "check_out": "2026-12-26", "check_cap": True})
            raise AssertionError("Expected outsider blocked from joining paired guest room")
        except ValueError as exc:
            assert "同住" in str(exc) and "刘铁峰" in str(exc)

        # Scenario B: Assign first (legacy order) -> bind later -> emits warnings + paired_mismatch & paired_split conflicts
        st.logistics_room_action(pid, "set_room_pref", {"guest_id": ids["胡世武"], "mode": "default", "unbind": True})
        st.logistics_room_action(pid, "place_guest_stay", {"room_id": r1, "guest_id": ids["常永军"], "check_in": "2026-12-24", "check_out": "2026-12-26", "check_cap": True})
        st.logistics_room_action(pid, "place_guest_stay", {"room_id": r3, "guest_id": ids["刘铁峰"], "check_in": "2026-12-24", "check_out": "2026-12-26", "check_cap": True})

        res_late = st.logistics_room_action(
            pid,
            "set_room_pref",
            {"guest_ids": [ids["胡世武"], ids["刘铁峰"]], "mode": "paired", "room_type_pref": "标间"},
        )
        warns = res_late.get("warnings") or []
        assert any("常永军" in w for w in warns), warns
        assert any("分居" in w for w in warns), warns

        b_cf = st.get_logistics_board(pid)
        kinds = {c.get("kind") for c in (b_cf.get("stay_conflicts") or [])}
        assert "paired_mismatch" in kinds, b_cf.get("stay_conflicts")
        assert "paired_split" in kinds, b_cf.get("stay_conflicts")
