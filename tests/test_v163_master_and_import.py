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
    model = _create_openai_model("https://api.siliconflow.cn/v1", "sk-test", "deepseek-ai/DeepSeek-V3")
    assert model.profile.get("openai_chat_streaming_repeats_usage_totals") is True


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
