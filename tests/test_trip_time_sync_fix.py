import tempfile
from pathlib import Path
from domains.logistics import (
    LogisticsStore,
    _normalize_trip_fields,
    _trip_needs_schedule_fill,
)


def test_normalize_and_needs_fill_pure_date():
    td, tt, eta, rt, rk = _normalize_trip_fields({
        "trip_date": "2026-12-24",
        "trip_time": "2026-12-24",
        "eta": "2026-12-24",
    })
    assert td == "2026-12-24", td
    assert tt == "", f"Pure date must be stripped from trip_time, got {tt!r}"
    assert eta == "2026-12-24", eta

    assert _trip_needs_schedule_fill({"transport_no": "G213 / V5165", "trip_time": "", "route": ""}) is True
    assert _trip_needs_schedule_fill({"transport_no": "G213 / V5165", "trip_time": "2026-12-24", "route": "哈尔滨-黑河"}) is True
    assert _trip_needs_schedule_fill({"transport_no": "G213 / V5165", "trip_time": "15:42-19:01 / 20:20-06:51(+1)", "route": "长沙南-铜仁 / 哈尔滨-黑河"}) is False


def test_human_edited_backfill_from_cache():
    with tempfile.TemporaryDirectory() as tmp:
        dom = LogisticsStore(data_dir=Path(tmp))
        task_id = "t_sync_human"

        dom._upsert_schedule_cache([
            {
                "trip_date": "2026-12-24",
                "transport_no": "G213",
                "transport_type": "train",
                "airline": "铁路12306",
                "dep_time": "15:42",
                "arr_time": "19:01",
                "dep_station": "长沙南",
                "arr_station": "铜仁",
                "trip_time": "15:42-19:01",
                "route": "长沙南-铜仁",
                "is_estimated": 0,
                "source": "12306",
            },
            {
                "trip_date": "2026-12-24",
                "transport_no": "V5165",
                "transport_type": "train",
                "airline": "铁路12306",
                "dep_time": "20:20",
                "arr_time": "06:51",
                "dep_station": "哈尔滨",
                "arr_station": "黑河",
                "trip_time": "20:20-06:51(+1)",
                "route": "哈尔滨-黑河",
                "is_estimated": 0,
                "source": "12306",
            },
        ])

        dom.upsert_items(task_id, "guests", [
            {"guest_id": "g1", "name": "于敬", "dept": "测试部"},
            {"guest_id": "g2", "name": "自定义", "dept": "测试部"},
        ], actor="human")

        with dom._connect(task_id) as conn:
            conn.execute(
                """INSERT INTO trips (trip_id, guest_id, direction, transport_no, trip_date, trip_time, eta, route, terminal, review_state, parse_status, updated_at)
                   VALUES ('tr1', 'g1', 'arrival', 'G213 / V5165', '2026-12-24', '2026-12-24', '2026-12-24', '', '', 'human_edited', 'clean', '2026-12-15')"""
            )
            conn.execute(
                """INSERT INTO trips (trip_id, guest_id, direction, transport_no, trip_date, trip_time, eta, route, terminal, review_state, parse_status, updated_at)
                   VALUES ('tr2', 'g2', 'arrival', 'G213', '2026-12-24', '09:00-12:00', '2026-12-24 09:00-12:00', '自定义出发-自定义到达', '自定义出发-自定义到达', 'human_edited', 'clean', '2026-12-15')"""
            )

        res = dom.apply_flight_templates(task_id, fetch_remote=False)
        assert res["updated_count"] == 1, res

        with dom._connect(task_id) as conn:
            r1 = dict(conn.execute("SELECT trip_time, route, review_state FROM trips WHERE trip_id = 'tr1'").fetchone())
            r2 = dict(conn.execute("SELECT trip_time, route, review_state FROM trips WHERE trip_id = 'tr2'").fetchone())

        assert r1["trip_time"] == "15:42-19:01 / 20:20-06:51(+1)", r1
        assert r1["route"] == "长沙南-铜仁 / 哈尔滨-黑河", r1
        assert r1["review_state"] == "human_edited", r1

        assert r2["trip_time"] == "09:00-12:00", r2
        assert r2["route"] == "自定义出发-自定义到达", r2
        assert r2["review_state"] == "human_edited", r2


if __name__ == "__main__":
    test_normalize_and_needs_fill_pure_date()
    test_human_edited_backfill_from_cache()
    print("OK: test_trip_time_sync_fix passed")
