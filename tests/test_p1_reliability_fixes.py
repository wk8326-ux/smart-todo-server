"""Phase 2 (P1) reliability, data consistency, and schema alignment regression tests."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys
import time

import pytest

SERVER_DIR = Path(__file__).resolve().parent.parent / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from domains.dashboard_stats import NumberBool, _is_vip, build_project_dashboard
from domains.guardrails import FieldLockStore
from domains.logistics import LogisticsStore, _norm_gender_bucket, _parse_arrival_dt
from domains.module_specs import MODULE_SPECS, build_module_sheet_rows
from storage import WorkdeskStorage
from store.agent_jobs import AgentJobStore
from store.chat_store import ChatStore
from store.hot_backup import create_hot_backup


def test_wp1_sqlite_init_cache_and_secondary_indexes(tmp_path: Path) -> None:
    store = LogisticsStore(tmp_path)
    with store._connect("proj_idx") as conn:
        indexes = {r["name"] for r in conn.execute("PRAGMA index_list(room_stays)").fetchall()}
        assert "idx_room_stays_room" in indexes
        assert "idx_room_stays_guest" in indexes
        assert "idx_room_stays_dates" in indexes
    # DB path is now cached
    db_key = str(store.db_path("proj_idx").resolve())
    assert db_key in store._initialized_dbs


def test_wp1_settings_read_cache_and_invalidation(tmp_path: Path) -> None:
    st = WorkdeskStorage(tmp_path)
    s1 = st._load_settings()
    s1["mutated"] = True
    s2 = st._load_settings()
    # Deepcopy protects cache from caller mutation
    assert "mutated" not in s2
    st._save_settings({"engine_mode": "agy", "custom_flag": 42})
    assert st._settings_cache is None
    s3 = st._load_settings()
    assert s3["custom_flag"] == 42


def test_wp2_upsert_rooms_preserves_v2_columns(tmp_path: Path) -> None:
    store = LogisticsStore(tmp_path)
    with store._connect("proj_rm") as conn:
        conn.execute(
            """
            INSERT INTO rooms(
                room_id, hotel_id, room_type_id, hotel_name, room_type, room_no,
                capacity, extra_cap, locked, checked_in, unit_price, slots_json,
                review_state, source_note, updated_at
            ) VALUES ('rm_1', 'h_1', 'rt_1', '主酒店', '标间', '101', 2, 1, 1, 1, 588.5, '[]', 'confirmed', '', '2026-01-01')
            """
        )
    store.upsert_items(
        "proj_rm",
        "rooms",
        [{"room_id": "rm_1", "hotel_name": "主酒店", "room_type": "标间", "room_no": "101A", "capacity": 2}],
        actor="human",
    )
    with store._connect("proj_rm") as conn:
        row = dict(conn.execute("SELECT * FROM rooms WHERE room_id = 'rm_1'").fetchone())
    assert row["room_no"] == "101A"
    assert row["hotel_id"] == "h_1"
    assert row["room_type_id"] == "rt_1"
    assert row["extra_cap"] == 1
    assert row["locked"] == 1
    assert row["checked_in"] == 1
    assert row["unit_price"] == 588.5


def test_wp2_gender_bucket_and_arrival_dt() -> None:
    assert _norm_gender_bucket("男") == "男"
    assert _norm_gender_bucket("女") == "女"
    assert _norm_gender_bucket("") == "未知"
    assert _norm_gender_bucket(None) == "未知"

    dt = _parse_arrival_dt("2026-05-01 18:30-21:15")
    assert dt is not None and dt.hour == 21 and dt.minute == 15

    dt_next = _parse_arrival_dt("2026-05-01 23:10-01:20+1")
    assert dt_next is not None and dt_next.day == 2 and dt_next.hour == 1


def test_wp2_guardrails_explicit_delete_empty_allowed(tmp_path: Path) -> None:
    import threading

    fls = FieldLockStore(tmp_path, threading.RLock())
    res = fls.validate_changes(
        "proj_g",
        [
            {
                "entity_key": "张三",
                "field": "手机号",
                "old_value": "13800138000",
                "new_value": "",
                "source": "human_verified",
                "explicit_delete": True,
            }
        ],
        stage="L2",
    )
    assert len(res["approved"]) == 1
    assert not res["interrupts"]
    assert not res["auto_blocked"]


def test_wp3_module_specs_and_dashboard_alignment() -> None:
    assert MODULE_SPECS["meals"]["export_kind"] == "meals"
    assert NumberBool("是") is True
    assert _is_vip({"is_vip": "0", "vip": "false", "vip_level": "否"}) is False
    assert _is_vip({"is_vip": "1"}) is True

    board = {
        "guests": [
            {"guest_id": "g1", "name": "王总", "dept": "总部", "gender": "男", "mobile": "13900001111", "vip_level": "VIP", "diet_note": "清真"},
            {"guest_id": "g2", "name": "李秘", "dept": "总部", "gender": "女", "mobile": "13900002222", "vip_level": "普通"},
        ],
        "trips": [
            {"guest_id": "g1", "direction": "arrival", "trip_date": "2026-06-01", "transport_no": "CA1234", "trip_time": "10:00-12:00"},
        ],
        "rooms": [
            {"room_id": "r1", "hotel_name": "喜来登", "room_type": "大床", "room_no": "801", "slots": [{"type": "guest", "guest_id": "g1"}]},
        ],
        "meals": [
            {"meal_id": "m1", "table_no": "VIP-1", "slots": [{"type": "guest", "guest_id": "g1"}]},
        ],
        "counts": {"red_conflicts": 3},
    }
    master_rows = build_module_sheet_rows(board, "master")
    assert master_rows[0]["手机号"] == "13900001111"
    trip_rows = build_module_sheet_rows(board, "trips")
    assert trip_rows[0]["去程航班/车次"] == "CA1234"
    room_rows = build_module_sheet_rows(board, "rooms")
    assert room_rows[0]["酒店名称"] == "喜来登" and room_rows[0]["房号"] == "801"
    meal_rows = build_module_sheet_rows(board, "meals")
    assert meal_rows[0]["桌号"] == "VIP-1" and meal_rows[0]["饮食禁忌/备注"] == "清真"

    # Dashboard counts vip_total beyond 24 and reads red_conflicts
    many_vips = [{"guest_id": f"v{i}", "name": f"贵宾{i}", "vip_level": "VIP"} for i in range(30)]
    dash = build_project_dashboard({"guests": many_vips, "counts": {"red_conflicts": 5}}, project_id="p1")
    assert dash["kpi"]["vip_count"] == 30
    assert len(dash["demographics"]["vip_list"]) == 24
    assert dash["kpi"]["conflicts_count"] == 5


def test_wp5_chat_update_and_agent_job_lease_reclaim(tmp_path: Path) -> None:
    cs = ChatStore(tmp_path / "chat.db")
    thr = cs.create_thread(owner_account_id="acc1", owner_username="u1")
    msg = cs.add_message(thr["thread_id"], owner_account_id="acc1", role="assistant", content="queued...", status="queued")
    updated = cs.update_message(msg["msg_id"], content="已完成回复", status="done")
    assert updated is not None and updated["content"] == "已完成回复" and updated["status"] == "done"

    aj = AgentJobStore(tmp_path / "jobs.db")
    job = aj.enqueue(kind="chat_reply", prompt="hi", payload={"assistant_msg_id": msg["msg_id"]})
    claimed = aj.claim_next(worker_id="w1")
    assert claimed is not None and claimed["job_id"] == job["job_id"]
    # Simulate stale claimed job older than lease timeout
    with aj._connect() as conn:
        conn.execute("UPDATE agent_jobs SET claimed_at = ? WHERE job_id = ?", (int(time.time()) - 900, job["job_id"]))
    reclaimed = aj.claim_next(worker_id="w2", lease_timeout_sec=600)
    assert reclaimed is not None and reclaimed["job_id"] == job["job_id"] and reclaimed["worker_id"] == "w2"


def test_wp6_hot_backup_uses_custom_tmp_dir(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "tasks.json").write_text('{"tasks": []}', encoding="utf-8")
    backups_dir = tmp_path / "backups"
    custom_tmp = tmp_path / "custom_tmp"
    archive = create_hot_backup(data_dir, backups_dir, tmp_dir=custom_tmp)
    assert archive.exists()
    assert custom_tmp.exists()
