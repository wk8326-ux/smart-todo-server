"""Standalone & pytest-compatible verification for Meals v2 calendar & smart seating."""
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


def test_meals_v2_calendar_and_seating() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="meals_v2_test_"))
    try:
        store = LogisticsStore(tmp)
        tid = "task_meals_v2"

        # Seed guests: 3 VIPs, 2 Halal, 14 DeptA (incl. 3 staff), 8 DeptB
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
        assert cal_res["slots"]["午餐"]["need_seating"] is False, "Non-banquet must force need_seating=False"
        assert cal_res["slots"]["晚餐"]["need_seating"] is True

        # 2. Auto assign with 1 main table (12 seats, leave empty), 10-seat std, halal sep, balanced split, elegant names
        res = store.logistics_meal_action(
            tid,
            "auto_assign",
            {
                "meal_date": "2026-12-24",
                "meal_slot": "晚餐",
                "config": {
                    "main_count": 1,
                    "main_cap": 12,
                    "std_cap": 10,
                    "main_fill": "leave",
                    "staff_mode": "with_dept",
                    "naming_mode": "elegant",
                    "halal_sep": True,
                    "balanced_split": True,
                },
            },
        )
        assert res["assigned_guests"] == len(guests), f"Expected {len(guests)}, got {res}"

        board = store.get_board(tid)
        assert "2026-12-24" in board["meal_calendar"]
        meals = board["meals"]
        assert len(meals) >= 4
        # Main table first with 3 VIPs & capacity 12
        assert meals[0]["is_main"] == 1
        assert meals[0]["capacity"] == 12
        assert len(meals[0]["slots"]) == 3
        # Halal table second
        assert meals[1]["table_kind"] == "halal"
        assert len(meals[1]["slots"]) == 2

        # 3. Lock main table, rename, add empty table, move guest, toggle VIP
        main_id = meals[0]["meal_id"]
        store.logistics_meal_action(
            tid,
            "update_table",
            {"meal_id": main_id, "table_no": "高山流水主席", "capacity": 14, "is_main": True, "locked": True},
        )
        added = store.logistics_meal_action(
            tid,
            "add_table",
            {"meal_date": "2026-12-24", "meal_slot": "晚餐", "table_no": "机动空桌", "capacity": 8, "is_main": False},
        )
        new_id = added["meal_id"]
        store.logistics_meal_action(
            tid,
            "move_guest",
            {"guest_id": "g_b1", "meal_date": "2026-12-24", "meal_slot": "晚餐", "target_meal_id": new_id},
        )
        vip_res = store.logistics_meal_action(tid, "toggle_guest_vip", {"guest_id": "g_b1"})
        assert vip_res["vip_level"] == "VIP"

        # 4. Re-run auto_assign with main_count=0 -> locked main table must stay untouched!
        res2 = store.logistics_meal_action(
            tid,
            "auto_assign",
            {
                "meal_date": "2026-12-24",
                "meal_slot": "晚餐",
                "config": {"main_count": 0, "std_cap": 10, "naming_mode": "numeric", "halal_sep": True},
            },
        )
        assert res2["locked_kept"] >= 1
        board2 = store.get_board(tid)
        kept = [m for m in board2["meals"] if m["meal_id"] == main_id]
        assert len(kept) == 1 and kept[0]["table_no"] == "高山流水主席" and kept[0]["capacity"] == 14

        # 5. Delete table works cleanly
        store.logistics_meal_action(tid, "delete_table", {"meal_id": main_id})
        board3 = store.get_board(tid)
        assert all(m["meal_id"] != main_id for m in board3["meals"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)




def test_meals_v2_batch_move_presets_and_auth() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="meals_v2_auth_"))
    try:
        store = LogisticsStore(tmp)
        tid = "task_auth_1"
        store.upsert_items(tid, "guests", [
            {"guest_id": "g1", "name": "张三", "dept": "一部", "is_staff": 0},
            {"guest_id": "g2", "name": "李四", "dept": "一部", "is_staff": 1},
        ], actor="human")

        # Custom presets persistence
        pr = store.logistics_meal_action(tid, "save_presets", {"presets": ["不管饭", "酒店自助", "盒饭"]})
        assert "不管饭" in pr["presets"] and "统一桌餐" in pr["presets"]
        b = store.get_board(tid)
        assert "不管饭" in b["meal_presets"]

        # Batch move
        t1 = store.logistics_meal_action(tid, "add_table", {"meal_date": "2026-12-24", "meal_slot": "晚餐", "table_no": "1号桌"})
        mv = store.logistics_meal_action(tid, "move_guest", {
            "guest_ids": ["g1", "g2"],
            "meal_date": "2026-12-24",
            "meal_slot": "晚餐",
            "target_meal_id": t1["meal_id"],
        })
        assert mv["moved_count"] == 2

        # Permission matrix checks via web_bridge.authorize_lan_tool_call
        import web_bridge as wb
        admin_acc = {"role": "admin", "allowed_projects": [tid], "permissions": {}}
        meals_lead = {"role": "user", "allowed_projects": [tid], "permissions": {"meals": "edit"}}
        meals_ro = {"role": "user", "allowed_projects": [tid], "permissions": {"meals": "read"}}

        assert wb.authorize_lan_tool_call("app_logistics_meal_action", {"task_id": tid, "action": "save_calendar_day"}, admin_acc) is None
        assert wb.authorize_lan_tool_call("app_logistics_meal_action", {"task_id": tid, "action": "auto_assign"}, meals_lead) is None
        assert wb.authorize_lan_tool_call("app_logistics_meal_action", {"task_id": tid, "action": "toggle_guest_vip"}, admin_acc) is None
        # meals_lead without master.update should be prompted to use collab flow for VIP toggle
        assert wb.authorize_lan_tool_call("app_logistics_meal_action", {"task_id": tid, "action": "toggle_guest_vip"}, meals_lead) is not None
        # read-only cannot edit meals
        assert wb.authorize_lan_tool_call("app_logistics_meal_action", {"task_id": tid, "action": "auto_assign"}, meals_ro) is not None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    test_meals_v2_calendar_and_seating()
    test_meals_v2_batch_move_presets_and_auth()
    print("MEALS_V2_TEST_OK")
