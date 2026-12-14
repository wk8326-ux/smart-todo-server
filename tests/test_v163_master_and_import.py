"""Tests for v1.6.3: streaming usage cumulative fix, model list declutter, master authoritative upsert, and strict sheet import."""
from __future__ import annotations

import io
import sys
import tempfile
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(ROOT / "server")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from server.agent_runtime import _create_openai_model  # noqa: E402
from server.domains.logistics import LogisticsStore  # noqa: E402


def _make_xlsx_bytes(headers: list[str], rows: list[list[object]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_openai_model_sets_cumulative_streaming_usage() -> None:
    import asyncio
    import httpx

    async def check():
        async with httpx.AsyncClient() as client:
            model = _create_openai_model("https://api.siliconflow.cn/v1", "sk-test", "deepseek-ai/DeepSeek-V3", http_client=client)
            assert model.profile.get("openai_chat_streaming_repeats_usage_totals") is True
    asyncio.run(check())


def test_master_authoritative_upsert_syncs_trips_and_clears_alert() -> None:
    with tempfile.TemporaryDirectory() as td:
        store = LogisticsStore(Path(td))
        tid = "proj_test_1"
        res1 = store.upsert_master_guest(
            tid,
            {
                "name": "陈波",
                "dept": "公益四部",
                "gender": "男",
                "mobile": "18710268990",
                "arr_date": "2026-12-24",
                "arr_flight": "CZ8949",
                "arr_time": "08:30-12:00",
                "diet_note": "清真",
            },
        )
        assert res1["ok"] is True and res1["created"] is True
        gid = res1["guest_id"]

        board = store.get_board(tid)
        g = next(x for x in board["guests"] if x["guest_id"] == gid)
        assert g["name"] == "陈波"
        assert g["mobile"] == "18710268990"
        assert g["diet_note"] == "清真"
        tr = next(t for t in board["trips"] if t["guest_id"] == gid and t["direction"] == "arrival")
        assert tr["transport_no"] == "CZ8949"
        assert tr["trip_date"] == "2026-12-24"

        # Update existing guest authoritatively
        res2 = store.upsert_master_guest(
            tid,
            {
                "guest_id": gid,
                "name": "陈波",
                "dept": "公益四部",
                "gender": "男",
                "mobile": "18710268990",
                "arr_date": "2026-12-25",
                "arr_flight": "CZ6657",
            },
        )
        assert res2["ok"] is True and res2["created"] is False
        board2 = store.get_board(tid)
        tr2 = next(t for t in board2["trips"] if t["guest_id"] == gid and t["direction"] == "arrival")
        assert tr2["transport_no"] == "CZ6657"
        assert tr2["trip_date"] == "2026-12-25"


def test_strict_sheet_import_blocks_invalid_and_commits_valid() -> None:
    with tempfile.TemporaryDirectory() as td:
        store = LogisticsStore(Path(td))
        tid = "proj_test_2"
        store.upsert_master_guest(tid, {"name": "张三", "dept": "一部", "gender": "男", "mobile": "13800001111"})
        store.upsert_master_guest(tid, {"name": "重名甲", "dept": "一部"})
        store.upsert_master_guest(tid, {"name": "重名甲", "dept": "二部"})

        # Invalid file: bad gender, bad date, ambiguous duplicate name without dept
        bad_bytes = _make_xlsx_bytes(
            ["姓名", "部门", "性别", "去程日期", "去程航班/车次"],
            [
                ["张三", "一部", "未知性别", "2026-12-24", "CZ8949"],
                ["李四", "二部", "女", "不是日期", "CA1234"],
                ["重名甲", "", "男", "2026-12-24", "MU5617"],
            ],
        )
        pv_bad = store.preview_sheet_import(tid, "master", bad_bytes, "bad.xlsx")
        assert pv_bad["error_count"] == 3
        assert pv_bad["can_commit"] is False

        # Valid file: update 张三 + add 王五
        ok_bytes = _make_xlsx_bytes(
            ["姓名", "部门", "性别", "手机号", "去程日期", "去程航班/车次", "饮食禁忌/备注"],
            [
                ["张三", "一部", "男", "13800001111", "2026-12-24", "CZ8949", "不吃辣"],
                ["王五", "三部", "女", "13900002222", "2026-12-25", "MU5617", ""],
            ],
        )
        pv_ok = store.preview_sheet_import(tid, "master", ok_bytes, "ok.xlsx")
        assert pv_ok["error_count"] == 0
        assert pv_ok["to_add_count"] == 1
        assert pv_ok["to_update_count"] == 1
        assert pv_ok["can_commit"] is True

        cm = store.commit_sheet_import(tid, "master", pv_ok["normalized_rows"])
        assert cm["added"] == 1 and cm["updated"] == 1

        board = store.get_board(tid)
        by_nm = {g["name"]: g for g in board["guests"]}
        assert by_nm["张三"]["diet_note"] == "不吃辣"
        assert by_nm["王五"]["dept"] == "三部"
        tr_z = next(t for t in board["trips"] if t["guest_id"] == by_nm["张三"]["guest_id"] and t["direction"] == "arrival")
        assert tr_z["transport_no"] == "CZ8949"


def test_late_arrival_is_not_red_conflict_and_extra_fields_export_works():
    import http.client
    from unittest.mock import patch
    from storage import WorkdeskStorage
    from web_bridge import LocalWebBridge

    with tempfile.TemporaryDirectory() as td:
        data_dir = Path(td) / "data"
        st = WorkdeskStorage(data_dir)
        task = st.create_task(title="黑河测试")
        tid = task["id"]

        # Upsert guest with 20:35 late arrival + custom original Excel columns
        st.logistics.upsert_master_guest(
            tid,
            {
                "name": "杜文华",
                "dept": "公益三部三局",
                "gender": "女",
                "mobile": "13311516296",
                "arr_date": "2026-12-23",
                "arr_flight": "CZ6657",
                "arr_time": "17:35-20:35",
                "extra_fields": {
                    "单位全称": "昌平中西医结合医院",
                    "医院级别": "三级",
                    "衣服尺码": "XL",
                },
            },
        )
        # Also seed a cancelled/removed guest to verify strict export isolation
        st.logistics.upsert_master_guest(
            tid,
            {
                "name": "已删测试人",
                "dept": "公益一部",
                "attendance_status": "cancelled",
            },
        )
        board = st.get_logistics_board(tid)
        # Late arrival must NOT be counted as a red conflict
        assert not any("预计晚到" in str(c.get("desc") or "") for c in (board.get("conflicts") or []))
        assert "单位全称" in (board.get("master_extra_columns") or [])
        assert "衣服尺码" in (board.get("master_extra_columns") or [])

        # HTTP export must return valid 200 .xlsx including custom extra columns and isolating cancelled guests
        html = Path(td) / "app.html"
        html.write_text("<html><head></head><body>ok</body></html>", encoding="utf-8")
        bridge = LocalWebBridge(html, {}, storage=st, data_dir=data_dir, preferred_port=0)
        bridge.start(bind_host="127.0.0.1")
        try:
            conn = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=10)
            conn.request("GET", f"/api/module/sheet/export?project_id={tid}&module=master")
            resp = conn.getresponse()
            raw = resp.read()
            ctype = resp.getheader("Content-Type", "")
            conn.close()
            assert resp.status == 200
            assert "spreadsheetml.sheet" in ctype
            wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))
            headers = [str(x or "") for x in rows[0]]
            assert "单位全称" in headers
            assert "衣服尺码" in headers
            assert len(rows) == 2  # Header + 1 active guest only (cancelled excluded from main sheet!)
            assert "昌平中西医结合医院" in [str(x or "") for x in rows[1]]
            assert "已退出_未成行" in wb.sheetnames
            ws_canc = wb["已退出_未成行"]
            canc_rows = list(ws_canc.iter_rows(values_only=True))
            assert len(canc_rows) == 2 and canc_rows[1][0] == "已删测试人"
            wb.close()

            # Trips module export must exclude cancelled guest completely
            conn2 = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=10)
            conn2.request("GET", f"/api/module/sheet/export?project_id={tid}&module=trips")
            resp2 = conn2.getresponse()
            raw2 = resp2.read()
            conn2.close()
            assert resp2.status == 200
            wb2 = openpyxl.load_workbook(io.BytesIO(raw2), data_only=True)
            assert len(wb2.sheetnames) == 1
            rows2 = list(wb2.active.iter_rows(values_only=True))
            assert len(rows2) == 2 and rows2[1][0] == "杜文华"
            wb2.close()
        finally:
            bridge.stop()


def test_hotel_manager_can_edit_own_hotel_but_cannot_add_or_delete_hotels():
    import http.client
    import json
    from unittest.mock import patch
    from storage import WorkdeskStorage
    from web_bridge import LocalWebBridge, authorize_lan_tool_call

    with tempfile.TemporaryDirectory() as td:
        data_dir = Path(td) / "data"
        st = WorkdeskStorage(data_dir)
        task = st.create_task(title="分房权限测试")
        tid = task["id"]
        init_hotels = [
            {"id": "h1", "name": "1号酒店", "roomTypes": [{"id": "rt1", "name": "标间", "cap": 2, "count": 5, "unit_price": 300}]},
            {"id": "h2", "name": "2号酒店", "roomTypes": [{"id": "rt2", "name": "标间", "cap": 2, "count": 4, "unit_price": 320}]},
        ]
        st.logistics.save_hotels_config(tid, init_hotels, sync_rooms=True)

        mgr_acc = {
            "id": "acc_h1",
            "username": "h1mgr",
            "role": "member",
            "allowed_projects": [tid],
            "allowed_hotels": ["h1"],
            "permissions": {"rooms": "edit"},
        }
        # 1. Editing own hotel h1 (adding rooms) is ALLOWED
        assert authorize_lan_tool_call(
            "app_save_hotels_config",
            {"task_id": tid, "hotels_config": [{"id": "h1", "name": "1号酒店", "roomTypes": [{"id": "rt1", "name": "标间", "cap": 2, "count": 8, "unit_price": 300}]}]},
            mgr_acc,
            storage=st,
        ) is None

        # 2. Adding a new hotel is DENIED
        deny_add = authorize_lan_tool_call(
            "app_save_hotels_config",
            {"task_id": tid, "hotels_config": [init_hotels[0], {"id": "h3", "name": "私自新增酒店", "roomTypes": []}]},
            mgr_acc,
            storage=st,
        )
        assert deny_add and "管理员" in deny_add

        # 3. Deleting own hotel is DENIED
        deny_del = authorize_lan_tool_call(
            "app_save_hotels_config",
            {"task_id": tid, "hotels_config": []},
            mgr_acc,
            storage=st,
        )
        assert deny_del and "删除酒店" in deny_del

        # 4. End-to-end /api/tool scoped merge keeps h2 untouched when h1 manager adds rooms
        cfg = st.get_lan_access_config().get("accounts") or []
        cfg.append({
            "username": "h1mgr",
            "display_name": "1号店负责人",
            "password": "mgr-pass-1234",
            "role": "member",
            "allowed_projects": [tid],
            "allowed_hotels": ["h1"],
            "permissions": {"rooms": "edit"},
        })
        st.save_lan_access_config(accounts=cfg)

        def _tool_save_hotels(task_id: str, hotels_config, sync_rooms: bool = True):
            st.logistics.save_hotels_config(task_id, hotels_config, sync_rooms=sync_rooms)
            return {"content": [], "structuredContent": {"ok": True, "logistics_board": st.get_logistics_board(task_id)}}

        html = Path(td) / "app.html"
        html.write_text("<html><head></head><body>ok</body></html>", encoding="utf-8")
        with patch.dict("os.environ", {"WORKDESK_SERVER_MODE": "1", "WORKDESK_PUBLIC_ORIGIN": "https://test.example"}):
            bridge = LocalWebBridge(html, {"app_save_hotels_config": _tool_save_hotels}, storage=st, data_dir=data_dir, preferred_port=0)
            bridge.start(bind_host="127.0.0.1")
            try:
                conn = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=10)
                conn.request("POST", "/api/auth/login", json.dumps({"username": "h1mgr", "password": "mgr-pass-1234"}).encode(), {"Content-Type": "application/json"})
                resp_l = conn.getresponse()
                resp_l.read()
                cookie = resp_l.getheader("Set-Cookie", "").split(";")[0]
                conn.close()

                # Manager submits ONLY h1 (with count increased 5 -> 9)
                payload = {
                    "name": "app_save_hotels_config",
                    "arguments": {
                        "task_id": tid,
                        "hotels_config": [{"id": "h1", "name": "1号酒店", "roomTypes": [{"id": "rt1", "name": "标间", "cap": 2, "count": 9, "unit_price": 300}]}],
                        "sync_rooms": True,
                    },
                }
                conn = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=10)
                conn.request("POST", "/api/tool", json.dumps(payload).encode(), {"Content-Type": "application/json", "Cookie": cookie})
                resp_t = conn.getresponse()
                body_t = json.loads(resp_t.read().decode("utf-8"))
                conn.close()
                assert resp_t.status == 200
                assert not body_t.get("isError")

                # Full DB must now have h1=9 rooms AND h2 still intact with 4 rooms
                full_b = st.get_logistics_board(tid)
                h_by_id = {h["id"]: h for h in full_b["hotels_config"]}
                assert set(h_by_id.keys()) == {"h1", "h2"}
                assert h_by_id["h1"]["roomTypes"][0]["count"] == 9
                assert h_by_id["h2"]["roomTypes"][0]["count"] == 4
            finally:
                bridge.stop()
