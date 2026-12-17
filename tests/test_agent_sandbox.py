import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import openpyxl

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "server")):
    if p not in sys.path:
        sys.path.insert(0, p)

from server.agent_sandbox import HAS_MONTY
from server.storage import WorkdeskStorage
from server.store.chat_store import ChatStore

try:
    from server.agent_runtime import _WORKDESK_AGENT, WorkdeskAgentDeps
    HAS_PYDANTIC_AI = True
except ImportError:
    HAS_PYDANTIC_AI = False


def _seed_sandbox_project(st: WorkdeskStorage) -> str:
    task = st.create_task(title="沙箱数据加工测试项目")
    pid = task["id"]
    st.save_lan_access_config(
        enabled=True,
        accounts=[
            {"id": "admin1", "username": "admin", "role": "admin", "password": "test-pass-1234"},
            {"id": "m1", "username": "member1", "role": "member", "password": "test-pass-1234", "permissions": {"master": "read"}, "allowed_projects": [pid]},
        ],
    )
    rows = [
        ("胡世武", "男", "市场部", 0, "13812345678", "110101199001011234", "2026-12-24", "2026-12-27"),
        ("王芳", "女", "市场部", 0, "13987654321", "110101199202022345", "2026-12-24", "2026-12-27"),
        ("赵国庆", "男", "运营部", 1, "13700001111", "110101198803033456", "2026-12-24", "2026-12-26"),
    ]
    gids = []
    for name, gender, dept, is_staff, mob, idc, arr, dep in rows:
        res = st.logistics.upsert_master_guest(
            pid,
            {
                "name": name,
                "gender": gender,
                "dept": dept,
                "is_staff": is_staff,
                "mobile": mob,
                "id_card": idc,
                "arr_date": arr,
                "dep_date": dep,
                "source_note": f"联系 {mob}",
            },
        )
        gids.append(str(res.get("guest_id") or ""))
    st.logistics_room_action(pid, "set_room_pref", {"guest_ids": [gids[0], gids[1]], "mode": "paired", "room_type_pref": "大床"})
    st.logistics_room_action(pid, "set_room_pref", {"guest_id": gids[2], "mode": "solo", "room_type_pref": "套房"})
    return pid


def test_monty_sandbox_data_processing_excel_merge_and_attachment():
    if not (HAS_MONTY and HAS_PYDANTIC_AI):
        return
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid = _seed_sandbox_project(st)

        # Create a sample uploaded Excel attachment inside storage's safe staging directory
        staged_dir = Path(getattr(st, "staging_dir", Path(td) / "data" / "staging"))
        staged_dir.mkdir(parents=True, exist_ok=True)
        att_path = staged_dir / "sample_upload.xlsx"
        wb_in = openpyxl.Workbook()
        ws_in = wb_in.active
        ws_in.title = "补贴名单"
        ws_in.append(["姓名", "金额", "电话"])
        ws_in.append(["胡世武", 500, "13812345678"])
        ws_in.append(["赵国庆", 300, "13700001111"])
        wb_in.save(att_path)

        thr = cs.create_thread(owner_account_id="admin1", owner_username="admin", scope="project", project_id=pid)
        cs.add_message(
            thr["thread_id"],
            owner_account_id="admin1",
            role="user",
            content="附件",
            attachments=[{"name": "sample_upload.xlsx", "stage_path": str(att_path)}],
        )

        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "role": "admin"},
            project_id=pid,
            thread_id=thr["thread_id"],
        )
        ctx = SimpleNamespace(deps=deps)
        run_fn = _WORKDESK_AGENT._function_toolset.tools["run_data_script"].function

        script = """
import collections
guests = get_guests()
att = read_attachment_table("sample_upload.xlsx")
bonus = {r[0]: int(r[1]) for r in att["rows"] if len(r) >= 2}
by_dept = collections.Counter(g["dept"] for g in guests)

detail_rows = []
for g in sorted(guests, key=lambda x: (x["dept"], x["name"])):
    tag = "大床房1" if g["room_group_id"] else "套房1"
    detail_rows.append([g["dept"], tag, g["room_type_pref"] or "标间", g["name"], bonus.get(g["name"], 0), g["source_note"]])

exported = save_excel("自定义部门交叉表.xlsx", [
    {
        "name": "交叉明细",
        "headers": ["部门", "房号", "房型", "姓名", "补贴", "备注"],
        "rows": detail_rows,
        "merge_same_cols": {"group_col": 2, "cols": [2, 3]},
        "highlight_col": 2,
    }
])
{"dept_counts": dict(by_dept), "att_phones": [r[2] for r in att["rows"]], "file": exported}
"""
        out = run_fn(ctx, code=script)
        assert out["ok"] is True, out
        res = out["result"]
        assert res["dept_counts"] == {"市场部": 2, "运营部": 1}
        # PII must be masked in both guests and attachment rows
        assert all("13812345678" not in ph for ph in res["att_phones"])
        assert all("****" in ph for ph in res["att_phones"])

        # Download card tool_event must be recorded
        dl_url = res["file"]["download_url"]
        assert dl_url.startswith("/api/chat/download/")
        assert any(
            ev.get("tool") == "generate_chat_file"
            and (ev.get("result") or {}).get("download_url") == dl_url
            for ev in deps.tool_events
        )

        # Verify actual Excel file merged cells (B2:B3 and C2:C3 for 市场部 大床房1)
        out_xlsx = Path(td) / "data" / "chat_exports" / f"{res['file']['file_id']}.xlsx"
        wb_out = openpyxl.load_workbook(out_xlsx)
        ws_out = wb_out["交叉明细"]
        merged = {str(r) for r in ws_out.merged_cells.ranges}
        assert "B2:B3" in merged
        assert "C2:C3" in merged
        # Source note phone must also be masked
        assert "13812345678" not in str(ws_out.cell(2, 6).value or "")


def test_monty_sandbox_blocks_os_access_and_enforces_rbac():
    if not (HAS_MONTY and HAS_PYDANTIC_AI):
        return
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid = _seed_sandbox_project(st)

        # Non-admin without rooms permission
        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="m1",
            username="member1",
            is_admin=False,
            account={"id": "m1", "role": "member", "permissions": {"master": "read"}, "allowed_projects": [pid]},
            project_id=pid,
            ai_access="read",
        )
        ctx = SimpleNamespace(deps=deps)
        run_fn = _WORKDESK_AGENT._function_toolset.tools["run_data_script"].function

        # 1. OS / filesystem import must fail inside Monty sandbox
        out_os = run_fn(ctx, code="import subprocess\nsubprocess.check_output(['whoami'])")
        assert out_os["ok"] is False

        # 2. RBAC blocks get_rooms_data when rooms.read is absent
        out_rbac = run_fn(ctx, code="get_rooms_data()")
        assert out_rbac["ok"] is False
        assert "rooms.read" in str(out_rbac.get("error") or "")
