"""End-to-end tests for room_number_sync, big-bed paired capacity, and Agent tool invocation."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

from business_service import BusinessService
from domains.room_number_sync import build_room_roster
from storage import WorkdeskStorage


class RoomNumberSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.storage = WorkdeskStorage(self.root / "data")
        ws = self.root / "ws"
        ws.mkdir(exist_ok=True)
        t = self.storage.create_task(title="真实房号同步测试项目", workspace_dir=str(ws))
        self.project_id = t["id"]
        self.admin_acc = {
            "id": "acc_admin",
            "username": "admin",
            "display_name": "管理员",
            "role": "admin",
            "enabled": True,
            "ai_access": "propose",
            "allowed_projects": [self.project_id],
        }
        self.readonly_acc = {
            "id": "acc_viewer",
            "username": "viewer",
            "display_name": "只读协作者",
            "role": "collaborator",
            "enabled": True,
            "ai_access": "read",
            "allowed_projects": [self.project_id],
            "permissions": {"rooms": "view", "master": "view"},
        }
        lan_cfg = self.storage.save_lan_access_config(
            enabled=True,
            accounts=[
                {**self.admin_acc, "password": "AdminPass!123"},
                {**self.readonly_acc, "password": "ViewerPass!123"},
            ],
        )
        self.admin_acc = lan_cfg["accounts"][0]
        self.readonly_acc = lan_cfg["accounts"][1]
        self.storage.logistics.save_hotels_config(
            self.project_id,
            [
                {
                    "id": "h_sm",
                    "name": "商贸酒店",
                    "room_types": [
                        {"id": "rt_twin", "name": "标间", "capacity": 2, "count": 0, "unit_price": 300},
                        {"id": "rt_king", "name": "大床房", "capacity": 1, "count": 0, "unit_price": 350},
                        {"id": "rt_suite", "name": "套房", "capacity": 1, "count": 0, "unit_price": 800},
                    ],
                },
                {
                    "id": "h_jl",
                    "name": "锦江酒店",
                    "room_types": [
                        {"id": "rt_jl_twin", "name": "标间", "capacity": 2, "count": 0, "unit_price": 280},
                    ],
                },
            ],
            sync_rooms=False,
        )
        # Seed rooms & guests directly via transaction for deterministic setup
        now = "2026-12-21T10:00:00"
        with self.storage.logistics.transaction(self.project_id) as conn:
            rooms_seed = [
                ("rm_301_twin", "h_sm", "商贸酒店", "rt_twin", "标间", "301", 2, 0, 1),  # locked!
                ("rm_301_suite", "h_sm", "商贸酒店", "rt_suite", "套房", "301", 1, 0, 0),  # duplicate no, diff type
                ("rm_303_twin", "h_sm", "商贸酒店", "rt_twin", "标间", "303", 2, 0, 0),
                ("rm_205_king", "h_sm", "商贸酒店", "rt_king", "大床房", "205", 1, 0, 0),
                ("rm_206_king", "h_sm", "商贸酒店", "rt_king", "大床房", "206", 1, 0, 0),
                ("rm_401_solo", "h_sm", "商贸酒店", "rt_twin", "标间", "401", 2, 0, 0),
                ("rm_jl_801", "h_jl", "锦江酒店", "rt_jl_twin", "标间", "801", 2, 0, 0),
            ]
            for rid, hid, hname, rtid, rtype, rno, cap, ecap, lck in rooms_seed:
                conn.execute(
                    "INSERT INTO rooms(room_id, hotel_id, hotel_name, room_type_id, room_type, room_no, "
                    "capacity, extra_cap, unit_price, locked, checked_in, slots_json, review_state, source_note, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 300, ?, 0, '[]', 'confirmed', '', ?)",
                    (rid, hid, hname, rtid, rtype, rno, cap, ecap, lck, now),
                )

            guests_seed = [
                ("g_wy", "王裕", "市场部", "男", "h_sm", "", "", ""),
                ("g_jxh", "金学浩", "市场部", "男", "h_sm", "", "", ""),
                ("g_cb", "陈波", "业务部", "男", "h_sm", "", "", ""),
                ("g_glf", "郭乐飞", "业务部", "男", "h_sm", "", "", ""),
                ("g_late", "赵六", "后勤部", "男", "h_sm", "", "", ""),  # second segment in 303
                ("g_vip", "郑红兵", "总经办", "男", "h_sm", "solo", "", "套房"),
                ("g_solo", "周总", "高管", "男", "h_sm", "solo", "", "标间"),
                ("g_dup1", "张伟", "财务部", "男", "h_sm", "", "", ""),
                ("g_dup2", "张伟", "技术部", "男", "h_jl", "", "", ""),
                ("g_h_only", "李明", "研发部", "男", "h_sm", "", "", "标间"),
                ("g_no_hotel", "孙七", "外联部", "女", "", "", "", ""),
                ("g_c1", "李新梅", "嘉宾组", "女", "h_sm", "", "", "大床房"),
                ("g_c2", "王家菁", "嘉宾组", "女", "h_sm", "", "", "大床房"),
                ("g_c3", "王小宝", "嘉宾组", "男", "h_sm", "", "", "大床房"),
                ("g_stranger", "路人甲", "外部", "男", "h_sm", "", "", ""),
            ]
            for gid, name, dept, gender, ahid, rmode, rgrp, rpref in guests_seed:
                conn.execute(
                    "INSERT INTO guests(guest_id, name, dept, gender, assigned_hotel_id, room_pref_mode, "
                    "room_group_id, room_type_pref, status, attendance_status, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', 'confirmed', ?)",
                    (gid, name, dept, gender, ahid, rmode, rgrp, rpref, now),
                )

            stays_seed = [
                ("st_wy", "g_wy", "rm_301_twin", "2026-12-20", "2026-12-27"),
                ("st_jxh", "g_jxh", "rm_301_twin", "2026-12-20", "2026-12-27"),
                ("st_cb", "g_cb", "rm_303_twin", "2026-12-20", "2026-12-23"),
                ("st_glf", "g_glf", "rm_303_twin", "2026-12-20", "2026-12-23"),
                ("st_late", "g_late", "rm_303_twin", "2026-12-24", "2026-12-27"),
                ("st_vip", "g_vip", "rm_301_suite", "2026-12-20", "2026-12-27"),
                ("st_solo", "g_solo", "rm_401_solo", "2026-12-20", "2026-12-27"),
                ("st_c1", "g_c1", "rm_205_king", "2026-12-20", "2026-12-27"),
            ]
            for sid, gid, rid, ci, co in stays_seed:
                conn.execute(
                    "INSERT INTO room_stays(stay_id, guest_id, room_id, check_in, check_out, "
                    "checked_in_days_json, status, switched_from, switched_to, note, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, '[]', 'confirmed', '', '', '', ?)",
                    (sid, gid, rid, ci, co, now),
                )

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_01_room_roster_duplicate_room_nos_and_constraints(self) -> None:
        roster = build_room_roster(self.storage, self.project_id, hotel_name="商贸酒店")
        dups = roster["duplicate_room_nos"]
        self.assertEqual(len(dups), 1)
        self.assertEqual(dups[0]["room_no"], "301")
        rtypes = {r["room_type"] for r in dups[0]["rooms"]}
        self.assertEqual(rtypes, {"标间", "套房"})
        solo_rm = next(r for r in roster["rooms"] if r["room_id"] == "rm_401_solo")
        self.assertEqual(solo_rm["occupants"][0]["room_pref_mode"], "solo")

    def test_02_inplace_rename_locked_restore_and_multisegment_warning(self) -> None:
        svc = BusinessService(self.storage)
        plan = svc.prepare(
            self.project_id,
            "room_number_sync",
            {
                "items": [
                    {"guest_name": "王裕", "target_room_no": "1518"},
                    {"guest_name": "金学浩", "target_room_no": "1518"},  # roommate same target -> deduped
                    {"guest_name": "陈波", "target_room_no": "1516"},
                ]
            },
            account=self.admin_acc,
            is_admin=True,
        )
        self.assertEqual(plan["status"], "pending")
        self.assertTrue(plan["requires_review"])
        rows = plan["preview_meta"]["mapping_rows"]
        self.assertEqual(len(rows), 2)
        r1518 = next(r for r in rows if r["to_room_no"] == "1518")
        self.assertTrue(r1518["was_locked"])
        self.assertTrue(any("临时解锁" in n and "恢复锁定" in n for n in r1518["notes"]))
        r1516 = next(r for r in rows if r["to_room_no"] == "1516")
        self.assertTrue(any("赵六" in n and "不迁出" in n for n in r1516["notes"]))

        applied = svc.execute(self.project_id, plan["id"], human_review=True, account=self.admin_acc, is_admin=True)
        self.assertEqual(applied["status"], "applied")

        with self.storage.logistics.transaction(self.project_id) as conn:
            rm301 = conn.execute("SELECT room_no, locked FROM rooms WHERE room_id='rm_301_twin'").fetchone()
            self.assertEqual(rm301["room_no"], "1518")
            self.assertEqual(int(rm301["locked"]), 1)  # lock restored!
            # Suite 301 must remain untouched
            rm301s = conn.execute("SELECT room_no FROM rooms WHERE room_id='rm_301_suite'").fetchone()
            self.assertEqual(rm301s["room_no"], "301")
            # Multi-segment guest 赵六 remains in rm_303_twin (now 1516)
            late_st = conn.execute("SELECT room_id FROM room_stays WHERE guest_id='g_late'").fetchone()
            self.assertEqual(late_st["room_id"], "rm_303_twin")

        # Rollback restores 301 / 303 and lock
        rb = svc.rollback(self.project_id, plan["id"], account=self.admin_acc, is_admin=True)
        self.assertEqual(rb["status"], "rolled_back")
        with self.storage.logistics.transaction(self.project_id) as conn:
            rm301 = conn.execute("SELECT room_no, locked FROM rooms WHERE room_id='rm_301_twin'").fetchone()
            self.assertEqual(rm301["room_no"], "301")
            self.assertEqual(int(rm301["locked"]), 1)

    def test_03_swap_cycle_and_ambiguous_duplicate_room_no(self) -> None:
        svc = BusinessService(self.storage)
        # Ambiguous room_no 301 without room_type
        plan_amb = svc.prepare(
            self.project_id,
            "room_number_sync",
            {"items": [{"from_room_no": "301", "hotel_name": "商贸酒店", "target_room_no": "1518"}]},
            account=self.admin_acc,
            is_admin=True,
        )
        self.assertEqual(len(plan_amb["preview_meta"]["ambiguous"]), 1)
        self.assertEqual(len(plan_amb["diffs"]), 0)

        # Swap cycle 301(标间) <-> 303(标间)
        plan_swap = svc.prepare(
            self.project_id,
            "room_number_sync",
            {
                "items": [
                    {"from_room_no": "301", "hotel_name": "商贸酒店", "room_type": "标间", "target_room_no": "303"},
                    {"from_room_no": "303", "hotel_name": "商贸酒店", "room_type": "标间", "target_room_no": "301"},
                ]
            },
            account=self.admin_acc,
            is_admin=True,
        )
        self.assertEqual(len(plan_swap["diffs"]), 2)
        svc.execute(self.project_id, plan_swap["id"], human_review=True, account=self.admin_acc, is_admin=True)
        with self.storage.logistics.transaction(self.project_id) as conn:
            self.assertEqual(conn.execute("SELECT room_no FROM rooms WHERE room_id='rm_301_twin'").fetchone()["room_no"], "303")
            self.assertEqual(conn.execute("SELECT room_no FROM rooms WHERE room_id='rm_303_twin'").fetchone()["room_no"], "301")
        svc.rollback(self.project_id, plan_swap["id"], account=self.admin_acc, is_admin=True)
        with self.storage.logistics.transaction(self.project_id) as conn:
            self.assertEqual(conn.execute("SELECT room_no FROM rooms WHERE room_id='rm_301_twin'").fetchone()["room_no"], "301")
            self.assertEqual(conn.execute("SELECT room_no FROM rooms WHERE room_id='rm_303_twin'").fetchone()["room_no"], "303")

    def test_04_state_machine_create_room_need_hotel_and_duplicate_name(self) -> None:
        svc = BusinessService(self.storage)
        plan = svc.prepare(
            self.project_id,
            "room_number_sync",
            {
                "items": [
                    {"guest_name": "李明", "target_room_no": "1534", "check_in": "2026-12-20", "check_out": "2026-12-22"},
                    {"guest_name": "孙七", "target_room_no": "1999"},
                    {"guest_name": "张伟", "target_room_no": "1520"},
                ]
            },
            account=self.admin_acc,
            is_admin=True,
        )
        pm = plan["preview_meta"]
        # 李明 has hotel h_sm & no room & 1534 doesn't exist -> create_and_assign
        self.assertEqual(len(plan["diffs"]), 1)
        self.assertEqual((plan.get("preview_meta") or {}).get("mapping_rows", [{}])[0].get("action"), "新建房号并落位")
        # 孙七 has no hotel & 1999 not in any hotel -> need_hotel
        # 张伟 has 2 matches -> duplicate_guest_name with dept
        kinds = {x["kind"] for x in pm["need_clarify"]}
        self.assertEqual(kinds, {"need_hotel", "duplicate_guest_name"})
        dup_item = next(x for x in pm["need_clarify"] if x["kind"] == "duplicate_guest_name")
        self.assertEqual({c["dept"] for c in dup_item["candidates"]}, {"财务部", "技术部"})

        # Execute 李明 create_and_assign, then rollback deletes newly created room
        svc.execute(self.project_id, plan["id"], human_review=True, account=self.admin_acc, is_admin=True)
        with self.storage.logistics.transaction(self.project_id) as conn:
            rm_new = conn.execute("SELECT room_id FROM rooms WHERE hotel_id='h_sm' AND room_no='1534'").fetchone()
            self.assertIsNotNone(rm_new)
            st_lm = conn.execute("SELECT room_id FROM room_stays WHERE guest_id='g_h_only'").fetchone()
            self.assertEqual(st_lm["room_id"], rm_new["room_id"])

        svc.rollback(self.project_id, plan["id"], account=self.admin_acc, is_admin=True)
        with self.storage.logistics.transaction(self.project_id) as conn:
            self.assertIsNone(conn.execute("SELECT room_id FROM rooms WHERE hotel_id='h_sm' AND room_no='1534'").fetchone())
            self.assertIsNone(conn.execute("SELECT room_id FROM room_stays WHERE guest_id='g_h_only'").fetchone())

    def test_05_big_bed_paired_capacity_and_solo_guard(self) -> None:
        svc = BusinessService(self.storage)
        # 1) Unpaired 2nd guest into 1-cap big-bed 205 -> blocked!
        plan_unpaired = svc.prepare(
            self.project_id,
            "room_number_sync",
            {"items": [{"guest_name": "王家菁", "target_room_no": "205", "check_in": "2026-12-20", "check_out": "2026-12-27"}]},
            account=self.admin_acc,
            is_admin=True,
        )
        self.assertEqual(len(plan_unpaired["diffs"]), 0)
        self.assertTrue(any("大床房" in c["reason"] and "同住偏好" in c["reason"] for c in plan_unpaired["preview_meta"]["conflicts"]))

        # 2) Solo room 401 -> moving 路人甲 into it is blocked!
        plan_solo = svc.prepare(
            self.project_id,
            "room_number_sync",
            {"items": [{"guest_name": "路人甲", "target_room_no": "401", "check_in": "2026-12-20", "check_out": "2026-12-27"}]},
            account=self.admin_acc,
            is_admin=True,
        )
        self.assertEqual(len(plan_solo["diffs"]), 0)
        self.assertTrue(any("单住" in c["reason"] for c in plan_solo["preview_meta"]["conflicts"]))

        # 3) Bind paired preference for 李新梅 + 王家菁 + 王小宝 (couple + child) -> 2 guests allowed in 205 without extra_bed!
        self.storage.logistics_room_action(
            self.project_id,
            "set_room_pref",
            {"guest_ids": ["g_c1", "g_c2", "g_c3"], "mode": "paired", "room_type_pref": "大床房"},
        )
        plan_pair2 = svc.prepare(
            self.project_id,
            "room_number_sync",
            {
                "items": [
                    {"guest_name": "王家菁", "target_room_no": "205", "check_in": "2026-12-20", "check_out": "2026-12-27", "allow_split_pair": True},
                ]
            },
            account=self.admin_acc,
            is_admin=True,
        )
        self.assertEqual(len(plan_pair2["diffs"]), 1)
        svc.execute(self.project_id, plan_pair2["id"], human_review=True, account=self.admin_acc, is_admin=True)
        # Verify board conflicts do NOT report overcap for paired 2 guests in big-bed 205
        board = self.storage.get_logistics_board(self.project_id)
        overcaps = [c for c in (board.get("room_conflicts") or []) if c.get("room_id") == "rm_205_king" and c.get("kind") == "overcap"]
        self.assertEqual(overcaps, [])

        # 4) 3rd paired guest (child) in big-bed 205: blocked without extra_bed, allowed with extra_bed=True!
        plan_pair3_no_bed = svc.prepare(
            self.project_id,
            "room_number_sync",
            {"items": [{"guest_name": "王小宝", "target_room_no": "205", "check_in": "2026-12-20", "check_out": "2026-12-27"}]},
            account=self.admin_acc,
            is_admin=True,
        )
        self.assertEqual(len(plan_pair3_no_bed["diffs"]), 0)

        plan_pair3_bed = svc.prepare(
            self.project_id,
            "room_number_sync",
            {"items": [{"guest_name": "王小宝", "target_room_no": "205", "check_in": "2026-12-20", "check_out": "2026-12-27", "extra_bed": True}]},
            account=self.admin_acc,
            is_admin=True,
        )
        self.assertEqual(len(plan_pair3_bed["diffs"]), 1)
        svc.execute(self.project_id, plan_pair3_bed["id"], human_review=True, account=self.admin_acc, is_admin=True)
        board2 = self.storage.get_logistics_board(self.project_id)
        overcaps2 = [c for c in (board2.get("room_conflicts") or []) if c.get("room_id") == "rm_205_king" and c.get("kind") == "overcap"]
        self.assertEqual(overcaps2, [])

    def test_06_agent_tool_registration_and_invocation_flow(self) -> None:
        """Verify _WORKDESK_AGENT registers and invokes get_room_roster + plan_room_number_sync end-to-end."""
        from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
        from pydantic_ai.models.function import AgentInfo, FunctionModel
        import agent_runtime as ar

        tool_names = set(ar._WORKDESK_AGENT._function_toolset.tools.keys())
        self.assertIn("get_room_roster", tool_names)
        self.assertIn("plan_room_number_sync", tool_names)

        # Verify prompt boundaries no longer tell Agent to refuse room number renames
        prompt_text = ar._build_runtime_instructions(
            ar.WorkdeskAgentDeps(
                storage=self.storage,
                chat_store=None,
                account=self.admin_acc,
                account_id=self.admin_acc["id"],
                username=self.admin_acc["username"],
                is_admin=True,
                ai_access="propose",
                project_id=self.project_id,
            ),
            effort="balanced",
            project_context="",
        )
        self.assertIn("get_room_roster", prompt_text)
        self.assertIn("plan_room_number_sync", prompt_text)

        called_sequence: list[str] = []

        def fake_llm(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            # Step 1: call get_room_roster (NOT search_guests)
            if not called_sequence:
                called_sequence.append("get_room_roster")
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="get_room_roster",
                            args={"hotel_name": "商贸酒店", "guest_names": ["王裕", "陈波"]},
                        )
                    ]
                )
            # Step 2: call plan_room_number_sync
            if len(called_sequence) == 1:
                called_sequence.append("plan_room_number_sync")
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="plan_room_number_sync",
                            args={
                                "items": [
                                    {"guest_name": "王裕", "target_room_no": "1518"},
                                    {"guest_name": "陈波", "target_room_no": "1516"},
                                ]
                            },
                        )
                    ]
                )
            # Step 3: final response
            return ModelResponse(parts=[TextPart(content="已生成真实房号映射预览，请点击确认执行。")])

        deps = ar.WorkdeskAgentDeps(
            storage=self.storage,
            chat_store=None,
            account=self.admin_acc,
            account_id=self.admin_acc["id"],
            username=self.admin_acc["username"],
            is_admin=True,
            ai_access="propose",
            project_id=self.project_id,
        )
        res = ar._WORKDESK_AGENT.run_sync(
            "把王裕改成1518，陈波改成1516",
            deps=deps,
            model=FunctionModel(fake_llm),
        )
        self.assertEqual(called_sequence, ["get_room_roster", "plan_room_number_sync"])
        self.assertIn("确认执行", res.output)
        plan_events = [ev for ev in deps.tool_events if ev.get("kind") == "business_plan"]
        self.assertEqual(len(plan_events), 1)
        plan_id = plan_events[0]["plan_id"]
        self.assertEqual(plan_events[0]["status"], "pending")

        # Admin confirms the plan produced by Agent
        svc = BusinessService(self.storage)
        svc.execute(self.project_id, plan_id, human_review=True, account=self.admin_acc, is_admin=True)
        with self.storage.logistics.transaction(self.project_id) as conn:
            self.assertEqual(conn.execute("SELECT room_no FROM rooms WHERE room_id='rm_301_twin'").fetchone()["room_no"], "1518")
            self.assertEqual(conn.execute("SELECT room_no FROM rooms WHERE room_id='rm_303_twin'").fetchone()["room_no"], "1516")

        # Read-only collaborator must NOT have plan_room_number_sync exposed
        ro_deps = ar.WorkdeskAgentDeps(
            storage=self.storage,
            chat_store=None,
            account=self.readonly_acc,
            account_id=self.readonly_acc["id"],
            username=self.readonly_acc["username"],
            is_admin=False,
            ai_access="read",
            project_id=self.project_id,
        )
        seen_ro_tools: list[str] = []

        def check_ro_tools(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            seen_ro_tools.extend([t.name for t in info.function_tools])
            return ModelResponse(parts=[TextPart(content="ok")])

        ar._WORKDESK_AGENT.run_sync("查一下房号", deps=ro_deps, model=FunctionModel(check_ro_tools))
        self.assertIn("get_room_roster", seen_ro_tools)
        self.assertNotIn("plan_room_number_sync", seen_ro_tools)


    def test_07_in_batch_capacity_preview_and_snapshot_dedup(self) -> None:
        """P1-1: Cumulative in-batch capacity preview; P1-3: rollback snapshot dedup."""
        now = "2026-12-21T10:00:00"
        with self.storage.logistics.transaction(self.project_id) as conn:
            for gid, name in [("g_b1", "甲一"), ("g_b2", "甲二"), ("g_b3", "甲三")]:
                conn.execute(
                    "INSERT INTO guests(guest_id, name, dept, gender, status, attendance_status, assigned_hotel_id, updated_at) "
                    "VALUES (?, ?, '业务部', '男', 'active', 'confirmed', 'h_sm', ?)",
                    (gid, name, now),
                )
            conn.execute(
                "INSERT INTO rooms(room_id, hotel_id, hotel_name, room_type_id, room_type, room_no, capacity, extra_cap, locked, slots_json, updated_at) "
                "VALUES ('rm_empty_twin', 'h_sm', '商贸酒店', 'rt_twin', '标间', '901', 2, 0, 1, '[]', ?)",
                (now,),
            )

        svc = BusinessService(self.storage)
        # 3 guests into a 2-bed room in one batch -> 3rd guest MUST be blocked at prepare() preview!
        plan = svc.prepare(
            self.project_id,
            "room_number_sync",
            {
                "items": [
                    {"guest_name": "甲一", "target_room_no": "901", "check_in": "2026-12-20", "check_out": "2026-12-23"},
                    {"guest_name": "甲二", "target_room_no": "901", "check_in": "2026-12-20", "check_out": "2026-12-23"},
                    {"guest_name": "甲三", "target_room_no": "901", "check_in": "2026-12-20", "check_out": "2026-12-23"},
                ]
            },
            account=self.admin_acc,
            is_admin=True,
        )
        self.assertEqual(len(plan["diffs"]), 2)
        self.assertEqual(len(plan["preview_meta"]["conflicts"]), 1)
        self.assertIn("床位上限", plan["preview_meta"]["conflicts"][0]["reason"])

        # Same-batch 2 guests into a locked room with extra_bed on 2nd -> rollback must restore extra_cap=0 and locked=1
        plan_eb = svc.prepare(
            self.project_id,
            "room_number_sync",
            {
                "items": [
                    {"guest_name": "甲一", "target_room_no": "901", "check_in": "2026-12-20", "check_out": "2026-12-23"},
                    {"guest_name": "甲二", "target_room_no": "901", "check_in": "2026-12-20", "check_out": "2026-12-23", "extra_bed": True},
                ]
            },
            account=self.admin_acc,
            is_admin=True,
        )
        svc.execute(self.project_id, plan_eb["id"], human_review=True, account=self.admin_acc, is_admin=True)
        with self.storage.logistics.transaction(self.project_id) as conn:
            rm_after = conn.execute("SELECT extra_cap, locked FROM rooms WHERE room_id='rm_empty_twin'").fetchone()
            self.assertEqual(rm_after["extra_cap"], 1)
            self.assertEqual(rm_after["locked"], 1)
        svc.rollback(self.project_id, plan_eb["id"], account=self.admin_acc, is_admin=True)
        with self.storage.logistics.transaction(self.project_id) as conn:
            rm_rb = conn.execute("SELECT extra_cap, locked FROM rooms WHERE room_id='rm_empty_twin'").fetchone()
            self.assertEqual(rm_rb["extra_cap"], 0)
            self.assertEqual(rm_rb["locked"], 1)

    def test_08_multi_segment_stay_and_cross_type_guard(self) -> None:
        """P1-2: Multi-segment stay never silently deletes other segments; P2-1: cross-type never renames old room."""
        now = "2026-12-21T10:00:00"
        with self.storage.logistics.transaction(self.project_id) as conn:
            conn.execute(
                "INSERT INTO guests(guest_id, name, dept, gender, status, attendance_status, assigned_hotel_id, updated_at) "
                "VALUES ('g_multi', '多段客', '市场部', '男', 'active', 'confirmed', 'h_sm', ?)",
                (now,),
            )
            conn.execute(
                "INSERT INTO rooms(room_id, hotel_id, hotel_name, room_type_id, room_type, room_no, capacity, extra_cap, locked, slots_json, updated_at) "
                "VALUES ('rm_sm_501', 'h_sm', '商贸酒店', 'rt_twin', '标间', '501', 2, 0, 0, '[]', ?)",
                (now,),
            )
            conn.execute(
                "INSERT INTO rooms(room_id, hotel_id, hotel_name, room_type_id, room_type, room_no, capacity, extra_cap, locked, slots_json, updated_at) "
                "VALUES ('rm_sm_502', 'h_sm', '商贸酒店', 'rt_twin', '标间', '502', 2, 0, 0, '[]', ?)",
                (now,),
            )
            conn.execute(
                "INSERT INTO rooms(room_id, hotel_id, hotel_name, room_type_id, room_type, room_no, capacity, extra_cap, locked, slots_json, updated_at) "
                "VALUES ('rm_jl_601', 'h_jl', '锦江酒店', 'rt_jl_twin', '标间', '601', 2, 0, 0, '[]', ?)",
                (now,),
            )
            conn.execute(
                "INSERT INTO room_stays(stay_id, guest_id, room_id, check_in, check_out, status, updated_at) "
                "VALUES ('st_m1', 'g_multi', 'rm_sm_501', '2026-12-20', '2026-12-23', 'active', ?)",
                (now,),
            )
            conn.execute(
                "INSERT INTO room_stays(stay_id, guest_id, room_id, check_in, check_out, status, updated_at) "
                "VALUES ('st_m2', 'g_multi', 'rm_jl_601', '2026-12-23', '2026-12-27', 'active', ?)",
                (now,),
            )

        svc = BusinessService(self.storage)
        # 1) Multi-segment without specifying segment -> must ask need_clarify (multi_segment_stay)
        plan_ask = svc.prepare(
            self.project_id,
            "room_number_sync",
            {"items": [{"guest_name": "多段客", "target_room_no": "502"}]},
            account=self.admin_acc,
            is_admin=True,
        )
        self.assertEqual(len(plan_ask["diffs"]), 0)
        nc_kinds = [x["kind"] for x in plan_ask["preview_meta"]["need_clarify"]]
        self.assertIn("multi_segment_stay", nc_kinds)

        # 2) Specifying stay_id='st_m1' moves ONLY segment 1 and preserves segment 2!
        plan_seg = svc.prepare(
            self.project_id,
            "room_number_sync",
            {"items": [{"guest_name": "多段客", "stay_id": "st_m1", "target_room_no": "502"}]},
            account=self.admin_acc,
            is_admin=True,
        )
        self.assertEqual(len(plan_seg["diffs"]), 1)
        svc.execute(self.project_id, plan_seg["id"], human_review=True, account=self.admin_acc, is_admin=True)
        with self.storage.logistics.transaction(self.project_id) as conn:
            stays_after = [dict(r) for r in conn.execute("SELECT room_id, check_in, check_out FROM room_stays WHERE guest_id='g_multi' ORDER BY check_in").fetchall()]
            self.assertEqual(len(stays_after), 2)
            self.assertEqual(stays_after[0]["room_id"], "rm_sm_502")
            self.assertEqual(stays_after[1]["room_id"], "rm_jl_601")

        # 3) Cross-room-type missing target: guest in 502(标间) asked to move to 1534(套房) -> must NOT rename 502!
        plan_ct = svc.prepare(
            self.project_id,
            "room_number_sync",
            {"items": [{"guest_name": "多段客", "from_room_no": "502", "target_room_no": "1534", "room_type": "套房"}]},
            account=self.admin_acc,
            is_admin=True,
        )
        self.assertEqual(len(plan_ct["diffs"]), 0)
        self.assertEqual(plan_ct["preview_meta"]["need_clarify"][0]["kind"], "cross_type_target_missing")

        # 4) After user confirms create_if_missing=True -> creates 1534 套房 & moves only segment 1, keeps 502 intact!
        plan_ct_go = svc.prepare(
            self.project_id,
            "room_number_sync",
            {"items": [{"guest_name": "多段客", "from_room_no": "502", "target_room_no": "1534", "room_type": "套房", "create_if_missing": True}]},
            account=self.admin_acc,
            is_admin=True,
        )
        self.assertEqual(len(plan_ct_go["diffs"]), 1)
        svc.execute(self.project_id, plan_ct_go["id"], human_review=True, account=self.admin_acc, is_admin=True)
        with self.storage.logistics.transaction(self.project_id) as conn:
            self.assertEqual(conn.execute("SELECT room_no FROM rooms WHERE room_id='rm_sm_502'").fetchone()["room_no"], "502")
            new_suite = conn.execute("SELECT room_type FROM rooms WHERE hotel_id='h_sm' AND room_no='1534'").fetchone()
            self.assertIsNotNone(new_suite)
            self.assertEqual(new_suite["room_type"], "套房")
            stays_after2 = [dict(r) for r in conn.execute("SELECT room_id FROM room_stays WHERE guest_id='g_multi'").fetchall()]
            self.assertEqual(len(stays_after2), 2)

if __name__ == "__main__":
    unittest.main()
