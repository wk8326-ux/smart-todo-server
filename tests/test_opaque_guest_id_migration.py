"""Regression tests for opaque surrogate guest_ids (`gst_<10 hex>`), atomic full-DB legacy migration,
in-place guest replacement, and sandbox guest_name enrichment."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from storage import WorkdeskStorage  # noqa: E402


def test_new_guest_uses_opaque_id_and_renaming_never_collides_with_old_name(tmp_path: Path):
    st = WorkdeskStorage(tmp_path / "data")
    task = st.create_task(title="无语义主键测试", force_dedicated=True)
    pid = task["id"]

    r1 = st.logistics.upsert_master_guest(
        pid,
        {
            "name": "邵世才",
            "dept": "公益二部一局",
            "gender": "男",
            "arr_date": "2026-12-24",
            "arr_flight": "CZ6657",
        },
        origin="human",
    )
    gid1 = r1["guest_id"]
    assert re.match(r"^gst_[0-9a-f]{10}$", gid1)
    assert "邵世才" not in gid1
    assert "::" not in gid1

    # Replace 邵世才 with 李合国 in place (preserving same guest_id & trip)
    r2 = st.logistics.upsert_master_guest(
        pid,
        {"guest_id": gid1, "name": "李合国", "dept": "公益二部一局"},
        origin="human",
    )
    assert r2["guest_id"] == gid1

    # Later re-adding a brand new 邵世才 must NOT collide with or overwrite 李合国
    r3 = st.logistics.upsert_master_guest(
        pid,
        {"name": "邵世才", "dept": "公益二部一局"},
        origin="human",
    )
    gid3 = r3["guest_id"]
    assert re.match(r"^gst_[0-9a-f]{10}$", gid3)
    assert gid3 != gid1

    board = st.get_logistics_board(pid)
    names = sorted(g["name"] for g in board["guests"])
    assert names == ["李合国", "邵世才"]


def test_migrate_legacy_guest_ids_atomically_rewrites_all_tables_and_meta(tmp_path: Path):
    st = WorkdeskStorage(tmp_path / "data")
    task = st.create_task(title="全库洗ID测试", force_dedicated=True)
    pid = task["id"]

    # Seed legacy dept::name guest_ids directly across guests, trips, rooms, room_stays, meals, transfers, and meta
    old_gid_a = "公益二部一局::邵世才"
    old_gid_b = "公益二部一局::张守才"
    with st.logistics._connect(pid) as conn:
        conn.execute(
            "INSERT INTO guests(guest_id, name, dept, gender, status, attendance_status, review_state, updated_at) "
            "VALUES (?, '李合国', '公益二部一局', '男', 'active', 'confirmed', 'human_edited', '2026-12-23T00:00:00Z')",
            (old_gid_a,),
        )
        conn.execute(
            "INSERT INTO guests(guest_id, name, dept, gender, status, attendance_status, review_state, updated_at) "
            "VALUES (?, '张守才', '公益二部一局', '女', 'active', 'confirmed', 'confirmed', '2026-12-23T00:00:00Z')",
            (old_gid_b,),
        )
        conn.execute(
            "INSERT INTO trips(trip_id, guest_id, direction, transport_no, trip_date, review_state, updated_at) "
            "VALUES (?, ?, 'arrival', 'CZ6657', '2026-12-24', 'confirmed', '2026-12-23T00:00:00Z')",
            (f"trp_arr_{old_gid_a}", old_gid_a),
        )
        conn.execute(
            "INSERT INTO rooms(room_id, hotel_id, hotel_name, room_type, room_no, capacity, slots_json, updated_at) "
            "VALUES ('rm_218', 'h1', '商贸酒店', '标间', '218', 2, ?, '2026-12-23T00:00:00Z')",
            (json.dumps([{"type": "guest", "guest_id": old_gid_a}, {"type": "guest", "guest_id": old_gid_b}], ensure_ascii=False),),
        )
        conn.execute(
            "INSERT INTO room_stays(stay_id, guest_id, room_id, check_in, check_out, status, updated_at) "
            "VALUES (?, ?, 'rm_218', '2026-12-24', '2026-12-27', 'planned', '2026-12-23T00:00:00Z')",
            (f"stay_rm_218_{old_gid_a}_abc", old_gid_a),
        )
        conn.execute(
            "INSERT INTO room_stays(stay_id, guest_id, room_id, check_in, check_out, status, updated_at) "
            "VALUES (?, ?, 'rm_218', '2026-12-24', '2026-12-27', 'planned', '2026-12-23T00:00:00Z')",
            (f"stay_rm_218_{old_gid_b}_def", old_gid_b),
        )
        conn.execute(
            "INSERT INTO meals(meal_id, meal_date, meal_slot, table_no, capacity, slots_json, updated_at) "
            "VALUES ('ml_10', '2026-12-25', '晚餐', '10号桌', 10, ?, '2026-12-23T00:00:00Z')",
            (json.dumps([{"type": "guest", "guest_id": old_gid_a}, {"type": "guest", "guest_id": old_gid_b}], ensure_ascii=False),),
        )
        st.logistics._save_meta_json(conn, "transfer_guest_overrides", {f"blk1::{old_gid_a}": {"mode": "self"}})
        st.logistics._save_meta_json(conn, "mixed_gender_approvals", {f"rm_218|{old_gid_a},{old_gid_b}": {"note": "已确认"}})
        st.logistics._save_meta_json(conn, "online_master_authority", {old_gid_a: "active", old_gid_b: "active"})
        st.logistics._save_meta_json(conn, "room_undo_stack", [{"ts": 1}])

    res = st.logistics.migrate_legacy_guest_ids(pid)
    assert res["migrated"] == 2
    assert res["counts"]["guests"] == 2
    assert res["counts"]["trips"] == 1
    assert res["counts"]["room_stays"] == 2
    assert res["counts"]["rooms"] == 1
    assert res["counts"]["meals"] == 1

    # Second run is strictly idempotent
    res2 = st.logistics.migrate_legacy_guest_ids(pid)
    assert res2["migrated"] == 0

    board = st.get_logistics_board(pid)
    raw_dump = json.dumps(board, ensure_ascii=False)
    assert "邵世才" not in raw_dump
    assert "::" not in json.dumps([g["guest_id"] for g in board["guests"]])

    li = next(g for g in board["guests"] if g["name"] == "李合国")
    zhang = next(g for g in board["guests"] if g["name"] == "张守才")
    assert re.match(r"^gst_[0-9a-f]{10}$", li["guest_id"])
    assert board["trips"][0]["guest_id"] == li["guest_id"]
    assert board["room_stays"][0]["guest_id"] == li["guest_id"]
    assert [s["guest_id"] for s in board["rooms"][0]["slots"]] == [li["guest_id"], zhang["guest_id"]]
    assert [s["guest_id"] for s in board["meals"][0]["slots"]] == [li["guest_id"], zhang["guest_id"]]
    assert f"blk1::{li['guest_id']}" in board["transfer_guest_overrides"]
    assert f"rm_218|{','.join(sorted([li['guest_id'], zhang['guest_id']]))}" in board["mixed_gender_approvals"]
