"""v1.6.1 tests: Tremor Dashboard ('项目态势') + upgraded work views across modules."""

import json
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(ROOT / "server")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from server.domains.dashboard_stats import build_project_dashboard
from server.web_bridge import APP_VERSION, LocalWebBridge


class _FakeStorage:
    def __init__(self, tmp_dir: Path):
        self.data_dir = tmp_dir
        self._board = {
            "guests": [
                {
                    "guest_id": "g1",
                    "name": "张总",
                    "dept": "华东客户",
                    "sex": "男",
                    "role": "VIP客户",
                    "is_vip": True,
                    "mobile": "13800001111",
                    "diet_note": "清真",
                    "attendance_status": "confirmed",
                },
                {
                    "guest_id": "g2",
                    "name": "李工",
                    "dept": "研发部",
                    "sex": "女",
                    "role": "内部员工",
                    "mobile": "",
                    "diet_note": "",
                    "attendance_status": "confirmed",
                },
            ],
            "trips": [
                {
                    "guest_id": "g1",
                    "direction": "arrival",
                    "trip_date": "2026-12-15",
                    "transport_no": "CA1501",
                    "trip_time": "14:20-16:40",
                    "route": "北京首都-上海虹桥",
                },
            ],
            "transfers": [
                {
                    "transfer_id": "tf1",
                    "direction": "pickup",
                    "vehicle_label": "1号商务车",
                    "depart_time": "16:50",
                    "terminal": "上海虹桥T2",
                    "capacity": 7,
                    "slots": [{"type": "guest", "guest_id": "g1"}],
                },
            ],
            "rooms": [
                {
                    "room_id": "r1",
                    "hotel": "虹桥迎宾馆",
                    "room_no": "801",
                    "slots": [{"type": "guest", "guest_id": "g1"}],
                },
            ],
            "meals": [
                {
                    "meal_id": "m1",
                    "table_no": "1号桌",
                    "meal_slot": "欢迎晚宴",
                    "capacity": 10,
                    "slots": [{"type": "guest", "guest_id": "g1"}],
                },
            ],
            "conflicts": [],
            "counts": {"total": 2, "missing_trip": 1, "unassigned_room": 1, "conflicts": 0},
        }
        self._accounts = {
            "acc_admin": {
                "id": "acc_admin",
                "username": "admin",
                "display_name": "管理员",
                "role": "admin",
                "enabled": True,
                "permissions": {"master": "edit", "trips": "edit", "transfers": "edit", "rooms": "edit", "meals": "edit"},
                "allowed_projects": ["p1"],
                "allowed_hotels": [],
            },
        }

    def get_data_dir(self):
        return self.data_dir

    def get_lan_access_config(self, include_hashes=False):
        return {"enabled": True, "accounts": list(self._accounts.values())}

    def get_lan_account_by_id(self, acc_id):
        return self._accounts.get(acc_id)

    def get_logistics_board(self, task_id):
        return dict(self._board)


def test_app_version_v160():
    assert APP_VERSION.startswith(("v1.", "v2.")), f"Unexpected APP_VERSION: {APP_VERSION}"


def test_build_project_dashboard_metrics():
    with tempfile.TemporaryDirectory() as td:
        st = _FakeStorage(Path(td))
        res = build_project_dashboard(st._board, project_id="p1", pending_collab_count=2)
        kpi = res["kpi"]
        assert kpi["total_guests"] == 2
        assert kpi["vip_count"] == 1
        assert kpi["trip_ready_count"] == 1
        assert kpi["missing_trip_count"] == 1
        assert kpi["room_assigned_count"] == 1
        assert kpi["diet_special_count"] == 1
        assert kpi["pending_collab_count"] == 2
        assert len(res["arrival_peaks"]) == 1
        assert res["arrival_peaks"][0]["hour"] == "16:00"
        assert len(res["flight_groups"]) == 1
        assert res["flight_groups"][0]["code"] == "CA1501"
        assert len(res["hotels"]) == 1
        assert res["hotels"][0]["name"] == "虹桥迎宾馆"
        assert len(res["diet_summary"]) == 1
        assert res["diet_summary"][0]["note"] == "清真"
        assert len(res["demographics"]["vip_list"]) == 1


def test_dashboard_http_endpoint_and_built_assets():
    with tempfile.TemporaryDirectory() as td:
        st = _FakeStorage(Path(td))
        bridge = LocalWebBridge(
            html_path=ROOT / "dist" / "app.html",
            tool_registry={},
            storage=st,
            data_dir=Path(td),
            preferred_port=0,
        )
        bridge.start()
        try:
            url = f"http://127.0.0.1:{bridge.port}/api/project/dashboard?project_id=p1"
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 200
                data = json.loads(resp.read().decode("utf-8"))
                assert data["kpi"]["total_guests"] == 2
                assert data["kpi"]["vip_count"] == 1
                assert len(data["hotels"]) == 1
        finally:
            bridge.stop()

    import re as _re
    web_html = (ROOT / "dist" / "web.html").read_text("utf-8")
    m_js = _re.search(r'src="/assets/(app\.[^"]+\.js)"', web_html)
    m_css = _re.search(r'href="/assets/(app\.[^"]+\.css)"', web_html)
    assert m_js and m_css, "dist/web.html must reference built app.<hash>.{js,css}"
    assets_dir = ROOT / "dist" / "assets"
    js_path = assets_dir / m_js.group(1)
    css_path = assets_dir / m_css.group(1)
    assert js_path.exists() and css_path.exists(), f"Missing built assets: {js_path}, {css_path}"
    js_txt = js_path.read_text("utf-8")
    css_txt = css_path.read_text("utf-8")
    for token in (APP_VERSION, "/api/project/dashboard", "db-kpis", "trp-cluster-card", "tfd-card", "mv-triage-bar", "ml-diet-banner"):
        assert token in js_txt, f"Missing JS token: {token}"
    for token in (".db-kpis", ".trp-cluster-card", ".tfd-card", ".mv-triage-bar", ".ml-diet-banner"):
        assert token in css_txt, f"Missing CSS token: {token}"



def test_real_workdesk_storage_dashboard_aggregation():
    from storage import WorkdeskStorage
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td))
        t = st.create_task(title="真实项目集成测试")
        tid = t["id"]
        with st.logistics._connect(tid) as conn:
            conn.execute(
                "INSERT INTO guests (guest_id, name, dept, gender, mobile, is_staff, vip_level, diet_note, status, review_state, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("g1", "王总", "华北客户", "男", "13900001111", 0, "VIP", "素食", "active", "confirmed", "2026-12-11T00:00:00Z"),
            )
            conn.execute(
                "INSERT INTO trips (trip_id, guest_id, direction, transport_no, terminal, eta, trip_date, trip_time, route, status, review_state, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("t1", "g1", "arrival", "MU5101", "浦东T1", "2026-12-15 15:30", "2026-12-15", "13:10-15:30", "北京-上海", "ontime", "confirmed", "2026-12-11T00:00:00Z"),
            )
            conn.execute(
                "INSERT INTO rooms (room_id, hotel_name, room_type, room_no, capacity, slots_json, review_state, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                ("r1", "浦东香格里拉", "大床房", "1208", 1, "[]", "confirmed", "2026-12-11T00:00:00Z"),
            )
            conn.execute(
                "INSERT INTO room_stays (stay_id, guest_id, room_id, check_in, check_out, status, updated_at) VALUES (?,?,?,?,?,?,?)",
                ("s1", "g1", "r1", "2026-12-15", "2026-12-17", "planned", "2026-12-11T00:00:00Z"),
            )
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                ("transfer_fleet", json.dumps([{"id": "bus_1", "name": "1号大巴", "seats": 45}], ensure_ascii=False)),
            )
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                ("transfer_plans", json.dumps({"2026-12-15|arrival|浦东T1|MU5101": {"mode": "bus", "bus_ids": ["bus_1"], "depart_time": "16:00"}}, ensure_ascii=False)),
            )
            conn.commit()
        board = st.get_logistics_board(tid)
        dash = build_project_dashboard(board, project_id=tid, project_title="真实项目集成测试")
        assert dash["kpi"]["total_guests"] == 1
        assert dash["kpi"]["vip_count"] == 1
        assert dash["kpi"]["room_assigned_count"] == 1
        assert dash["kpi"]["transfer_assigned_count"] == 1
        assert dash["hotels"][0]["name"] == "浦东香格里拉"
        assert dash["transfer_schedule"][0]["bus"] == "1号大巴"
        assert dash["demographics"]["vip_list"][0]["name"] == "王总"

if __name__ == "__main__":
    test_app_version_v160()
    test_build_project_dashboard_metrics()
    test_dashboard_http_endpoint_and_built_assets()
    test_real_workdesk_storage_dashboard_aggregation()
    print("ALL v1.6.1 TESTS PASSED")
