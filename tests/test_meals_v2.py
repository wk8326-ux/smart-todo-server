"""Standalone & pytest-compatible verification for Meals v2/v3 calendar, smart seating, external placeholders & permissions."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import sys
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "server") not in sys.path:
    sys.path.insert(0, str(ROOT / "server"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from domains.logistics import LogisticsStore


def test_meals_v3_calendar_reuse_tight_pack_and_renumber() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="meals_v3_test_"))
    try:
        store = LogisticsStore(tmp)
        tid = "task_meals_v3"

        # Seed guests: 3 VIPs, 2 Halal, 14 DeptA (incl. 3 staff), 8 DeptB -> total 27
        guests = [
            {"guest_id": "g_v1", "name": "张伟", "dept": "主办方领导", "vip_level": "VIP", "is_staff": 0},
            {"guest_id": "g_v2", "name": "李明华", "dept": "公益一部", "vip_level": "VIP", "is_staff": 0},
            {"guest_id": "g_v3", "name": "王建国", "dept": "公益二部", "vip_level": "VIP", "is_staff": 0},
            {"guest_id": "g_h1", "name": "马俊杰", "dept": "公益一部", "diet_note": "清真", "is_staff": 0},
            {"guest_id": "g_h2", "name": "马丽娜", "dept": "公益二部", "diet_note": "清真不吃猪肉", "is_staff": 0},
        ]
        for i in range(1, 15):
            guests.append({
                "guest_id": f"g_a{i}",
                "name": f"甲员{i}",
                "dept": "公益一部",
                "is_staff": 1 if i > 11 else 0,
            })
        for i in range(1, 9):
            guests.append({
                "guest_id": f"g_b{i}",
                "name": f"乙员{i}",
                "dept": "公益二部",
                "is_staff": 0,
            })
        store.upsert_items(tid, "guests", guests, actor="human")

        # 1. Save calendar day
        cal_res = store.logistics_meal_action(
            tid,
            "save_calendar_day",
            {
                "date": "2026-12-24",
                "slots": {
                    "早餐": {"mode": "酒店自助", "note": "一楼餐厅", "need_seating": False},
                    "午餐": {"mode": "自行安排·事后报销", "note": "", "need_seating": True},
                    "晚餐": {"mode": "统一桌餐", "note": "欢迎晚宴", "need_seating": True},
                },
            },
        )
        assert cal_res["slots"]["午餐"]["need_seating"] is False
        assert cal_res["slots"]["晚餐"]["need_seating"] is True

        # 2. Manually add 5 empty tables (1st marked main with 12 seats), then auto_assign with balanced_split=False
        t1 = store.logistics_meal_action(tid, "add_table", {"meal_date": "2026-12-24", "meal_slot": "晚餐", "capacity": 12, "is_main": True})
        for _ in range(4):
            store.logistics_meal_action(tid, "add_table", {"meal_date": "2026-12-24", "meal_slot": "晚餐", "capacity": 10, "is_main": False})

        res = store.logistics_meal_action(
            tid,
            "auto_assign",
            {
                "meal_date": "2026-12-24",
                "meal_slot": "晚餐",
                "config": {"std_cap": 10, "staff_mode": "with_dept", "halal_sep": True, "balanced_split": False},
            },
        )
        assert res["assigned_guests"] == len(guests)
        # Must reuse existing 5 unlocked tables instead of creating new ones!
        assert res["created_tables"] == 0, f"Expected reuse of manual tables, got {res}"

        board = store.get_board(tid)
        meals = board["meals"]
        assert len(meals) == 5
        # Main table got 3 VIPs
        assert meals[0]["meal_id"] == t1["meal_id"]
        assert len(meals[0]["slots"]) == 3
        # Remaining 22 non-halal + 2 halal -> 1 halal table (2) + 3 std tables (10, 10, 2) = 5 total tables, no wasted half-empty extra table
        std_counts = sorted([len(m["slots"]) for m in meals if m["table_kind"] == "standard"], reverse=True)
        assert std_counts == [10, 10, 2], f"Tight pack should fill 10,10,2; got {std_counts}"
        # No elegant names
        assert all("高山流水" not in m["table_no"] for m in meals)

        # 3. Lock main table + custom rename, add extra empty table, clean empty tables, check renumbering
        store.logistics_meal_action(
            tid,
            "update_table",
            {"meal_id": t1["meal_id"], "table_no": "主席主桌", "capacity": 14, "is_main": True, "locked": True},
        )
        extra_empty = store.logistics_meal_action(
            tid, "add_table", {"meal_date": "2026-12-24", "meal_slot": "晚餐", "capacity": 10}
        )
        cleaned = store.logistics_meal_action(
            tid, "clean_empty_tables", {"meal_date": "2026-12-24", "meal_slot": "晚餐"}
        )
        assert cleaned["removed_count"] == 1
        board2 = store.get_board(tid)
        assert all(m["meal_id"] != extra_empty["meal_id"] for m in board2["meals"])
        # Custom table name preserved
        assert board2["meals"][0]["table_no"] == "主席主桌"

        # 4. Swap two tables and verify order swaps while default numeric names stay sequential
        m_a, m_b = board2["meals"][0]["meal_id"], board2["meals"][2]["meal_id"]
        store.logistics_meal_action(tid, "swap_tables", {"meal_id_a": m_a, "meal_id_b": m_b})
        board3 = store.get_board(tid)
        assert board3["meals"][0]["meal_id"] == m_b
        assert board3["meals"][2]["meal_id"] == m_a
        assert board3["meals"][2]["table_no"] == "主席主桌"

        # 5. Delete a table and verify numeric tables renumber sequentially without gaps
        del_id = board3["meals"][0]["meal_id"]
        store.logistics_meal_action(tid, "delete_table", {"meal_id": del_id})
        board4 = store.get_board(tid)
        num_nos = [m["table_no"] for m in board4["meals"] if m["table_no"].endswith("号桌")]
        assert num_nos == [f"{i}号桌" for i in range(1, len(num_nos) + 1)], f"Expected sequential renumbering, got {num_nos}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_meals_v3_external_placeholders_and_permissions() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="meals_v3_ext_"))
    try:
        store = LogisticsStore(tmp)
        tid = "task_ext_1"
        store.upsert_items(tid, "guests", [
            {"guest_id": "g1", "name": "张三", "dept": "一部", "is_staff": 0},
            {"guest_id": "g2", "name": "李四", "dept": "一部", "is_staff": 1},
        ], actor="human")

        t1 = store.logistics_meal_action(tid, "add_table", {"meal_date": "2026-12-24", "meal_slot": "晚餐", "capacity": 10})
        t2 = store.logistics_meal_action(tid, "add_table", {"meal_date": "2026-12-24", "meal_slot": "晚餐", "capacity": 10})

        # Batch add 3 external guests by newline directly into t1
        add_res = store.logistics_meal_action(
            tid,
            "add_external_guests",
            {
                "meal_date": "2026-12-24",
                "meal_slot": "晚餐",
                "names": "孙某某\n王某某\n刘某",
                "target_meal_id": t1["meal_id"],
            },
        )
        assert add_res["added_count"] == 3
        ext_ids = [x["id"] for x in add_res["added"]]

        # Must NOT pollute master guests table
        board = store.get_board(tid)
        assert len(board["guests"]) == 2
        t1_row = next(m for m in board["meals"] if m["meal_id"] == t1["meal_id"])
        assert len(t1_row["slots"]) == 3
        assert all(s["type"] == "placeholder" and s.get("id") for s in t1_row["slots"])

        # Move one external guest to t2 and one back to unseated external pool
        store.logistics_meal_action(
            tid,
            "move_guest",
            {"guest_ids": [ext_ids[0]], "meal_date": "2026-12-24", "meal_slot": "晚餐", "target_meal_id": t2["meal_id"]},
        )
        store.logistics_meal_action(
            tid,
            "move_guest",
            {"guest_ids": [ext_ids[1]], "meal_date": "2026-12-24", "meal_slot": "晚餐", "target_meal_id": ""},
        )
        board2 = store.get_board(tid)
        assert len(board2["meal_external_pool"].get("2026-12-24|晚餐") or []) == 1

        # Delete external placeholder
        del_res = store.logistics_meal_action(
            tid,
            "delete_external_guests",
            {"ext_ids": [ext_ids[0], ext_ids[1]], "meal_date": "2026-12-24", "meal_slot": "晚餐"},
        )
        assert del_res["removed_count"] == 2

        # Permission matrix checks via web_bridge.authorize_lan_tool_call
        import web_bridge as wb
        admin_acc = {"role": "admin", "allowed_projects": [tid], "permissions": {}}
        meals_lead = {"role": "user", "allowed_projects": [tid], "permissions": {"meals": "edit"}}
        meals_ro = {"role": "user", "allowed_projects": [tid], "permissions": {"meals": "read"}}

        for edit_act in (
            "save_calendar_day",
            "auto_assign",
            "add_table",
            "delete_table",
            "clean_empty_tables",
            "swap_tables",
            "move_guest",
            "add_external_guests",
            "delete_external_guests",
        ):
            assert wb.authorize_lan_tool_call("app_logistics_meal_action", {"task_id": tid, "action": edit_act}, admin_acc) is None
            assert wb.authorize_lan_tool_call("app_logistics_meal_action", {"task_id": tid, "action": edit_act}, meals_lead) is None
            assert wb.authorize_lan_tool_call("app_logistics_meal_action", {"task_id": tid, "action": edit_act}, meals_ro) is not None

        assert wb.authorize_lan_tool_call("app_logistics_meal_action", {"task_id": tid, "action": "toggle_guest_vip"}, admin_acc) is None
        assert wb.authorize_lan_tool_call("app_logistics_meal_action", {"task_id": tid, "action": "toggle_guest_vip"}, meals_lead) is not None
        assert wb.authorize_lan_tool_call("app_logistics_meal_action", {"task_id": tid, "action": "toggle_guest_vip"}, meals_ro) is not None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    test_meals_v3_calendar_reuse_tight_pack_and_renumber()
    test_meals_v3_external_placeholders_and_permissions()
    print("MEALS_V3_TEST_OK")
