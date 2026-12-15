"""Regression tests for Transfer-Trip alignment (stale legs_json healing) and staff self/follow toggle."""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "server") not in sys.path:
    sys.path.insert(0, str(ROOT / "server"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from domains.logistics import LogisticsStore, _extract_transfer_leg_info


def test_trip_edit_syncs_legs_and_heals_stale_legs() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="tf_trip_sync_"))
    try:
        store = LogisticsStore(tmp)
        tid = "task_tf_sync"
        store.upsert_items(tid, "guests", [
            {"guest_id": "g_yj", "name": "于敬", "dept": "公益二部一局", "is_staff": 0},
            {"guest_id": "g_ztj", "name": "张涛静", "dept": "公益二部一局", "is_staff": 0},
            {"guest_id": "g_staff", "name": "刘妍", "dept": "公益四部", "is_staff": 1},
        ], actor="human")

        # 1. Seed initial connecting trip with wrong leg V5156 in both transport_no and legs_json
        with store._connect(tid) as conn:
            stale_legs = json.dumps([
                {"date": "2026-12-24", "code": "G213", "is_primary": False},
                {"date": "2026-12-24", "code": "V5156", "is_primary": True},
            ], ensure_ascii=False)
            conn.execute(
                """
                INSERT INTO trips(
                    trip_id, guest_id, direction, transport_no, trip_date,
                    legs_json, parse_status, status, review_state, updated_at
                ) VALUES (?, ?, 'arrival', ?, '2026-12-24', ?, 'clean', 'ontime', 'confirmed', '2026-12-20T00:00:00')
                """,
                ("trp_arr_g_ztj", "g_ztj", "G213 / V5156", stale_legs),
            )
            # Simulate an already-corrupted legacy row (transport_no updated to V5165, legs_json still V5156)
            conn.execute(
                """
                INSERT INTO trips(
                    trip_id, guest_id, direction, transport_no, trip_date,
                    legs_json, parse_status, status, review_state, updated_at
                ) VALUES (?, ?, 'arrival', ?, '2026-12-24', ?, 'clean', 'ontime', 'human_edited', '2026-12-20T00:00:00')
                """,
                ("trp_arr_g_yj", "g_yj", "G213 / V5165", stale_legs),
            )

        # 2. Human edits g_ztj from G213 / V5156 -> G213 / V5165 via upsert_items
        store.upsert_items(tid, "trips", [{
            "trip_id": "trp_arr_g_ztj",
            "guest_id": "g_ztj",
            "direction": "arrival",
            "transport_no": "G213 / V5165",
            "trip_date": "2026-12-24",
        }], actor="human")

        # 3. Verify get_board returns aligned V5165 legs for BOTH edited and previously-corrupted rows
        board = store.get_board(tid)
        trips_by_gid = {tr["guest_id"]: tr for tr in board["trips"]}
        for gid in ("g_ztj", "g_yj"):
            tr = trips_by_gid[gid]
            codes = [lg["code"] for lg in tr["legs"]]
            assert codes == ["G213", "V5165"], f"{gid} legs mismatch: {codes}"
            _day, prim_code, _tm, _st = _extract_transfer_leg_info(tr)
            assert prim_code == "V5165", f"{gid} primary transfer code mismatch: {prim_code}"

        # 4. Verify batch_guest_override toggles staff self -> follow cleanly
        bid = "2026-12-25|arrival|EU2795"
        store.transfer_action(tid, "batch_guest_override", {
            "items": [{"block_id": bid, "guest_id": "g_staff", "mode": "self", "note": "员工自行安排"}]
        })
        b1 = store.get_board(tid)
        assert b1["transfer_guest_overrides"].get(f"{bid}::g_staff", {}).get("mode") == "self"

        store.transfer_action(tid, "batch_guest_override", {
            "items": [{"block_id": bid, "guest_id": "g_staff", "mode": "follow", "note": ""}]
        })
        b2 = store.get_board(tid)
        assert f"{bid}::g_staff" not in b2["transfer_guest_overrides"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    test_trip_edit_syncs_legs_and_heals_stale_legs()
    print("TRANSFERS_TRIP_SYNC_TEST_OK")
