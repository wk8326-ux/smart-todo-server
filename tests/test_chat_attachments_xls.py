from __future__ import annotations

from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from tabular_reader import read_tables  # noqa: E402
from agent_runtime import (  # noqa: E402
    WorkdeskAgentDeps,
    _batch_upsert_master_guests_impl,
    _get_module_summary_impl,
    _reconcile_table_with_master_impl,
    _read_chat_attachment_tool_impl,
    build_chat_attachment_prompt_context,
    resolve_agent_llm_config,
)
from business_service import BusinessService  # noqa: E402
from storage import WorkdeskStorage  # noqa: E402


def _make_html_xls_bytes() -> bytes:
    html = """
    <html><head><meta charset="utf-8"></head><body>
    <table>
      <tr><th>姓名</th><th>部门</th><th>航班号</th><th>票号</th><th>联系电话</th><th>状态</th></tr>
      <tr><td>于敬</td><td>公益二部一局</td><td>V5165</td><td>784-1234567890</td><td>13811050599</td><td>已出票</td></tr>
      <tr><td>张涛静</td><td>公益二部一局</td><td>V5165</td><td>784-9876543210</td><td>13900112233</td><td>已出票</td></tr>
      <tr><td>王五</td><td>公益一部</td><td>EU2795</td><td>784-5555666677</td><td>13712345678</td><td>待出票</td></tr>
      <tr><td>李雷</td><td></td><td>EU2795</td><td>784-0000111122</td><td></td><td>已出票</td></tr>
    </table>
    </body></html>
    """
    return html.encode("utf-8")


def _make_xml_xls_bytes() -> bytes:
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet">
      <Worksheet Name="出票明细">
        <Table>
          <Row><Cell><Data>姓名</Data></Cell><Cell><Data>航班号</Data></Cell><Cell><Data>票号</Data></Cell></Row>
          <Row><Cell><Data>李明华</Data></Cell><Cell><Data>CZ6657</Data></Cell><Cell><Data>784-1111222233</Data></Cell></Row>
        </Table>
      </Worksheet>
    </Workbook>
    """
    return xml.encode("utf-8")


def test_tabular_reader_supports_xls_html_and_xml():
    headers, records = read_tables(_make_html_xls_bytes(), filename="2026第四届黑河冰雪康养活动(1).xls")
    assert "姓名" in headers and "航班号" in headers and "票号" in headers
    assert len(records) == 4
    assert records[0]["姓名"] == "于敬"
    assert records[0]["航班号"] == "V5165"
    assert records[1]["姓名"] == "张涛静"

    headers2, records2 = read_tables(_make_xml_xls_bytes(), filename="出票单.xls")
    assert headers2 == ["姓名", "航班号", "票号"]
    assert len(records2) == 1
    assert records2[0]["姓名"] == "李明华"
    assert records2[0]["__sheet__"] == "出票明细"


def test_chat_attachment_readable_for_collaborator_and_path_safe():
    with tempfile.TemporaryDirectory() as tmp:
        storage = WorkdeskStorage(data_dir=Path(tmp))
        raw = _make_html_xls_bytes()
        staged = storage._stage_raw_bytes(filename="2026第四届黑河冰雪康养活动(1).xls", raw_bytes=raw, task_id="")
        att = {
            "name": "2026第四届黑河冰雪康养活动(1).xls",
            "stage_id": staged["stage_id"],
            "path": staged["stage_path"],
            "ext": staged["ext"],
            "size": len(raw),
        }

        ctx = build_chat_attachment_prompt_context(storage, [att])
        assert "2026第四届黑河冰雪康养活动(1).xls" in ctx
        assert "于敬" in ctx
        assert "V5165" in ctx
        assert "784-1234567890" in ctx
        assert "138****0599" in ctx
        assert "13811050599" not in ctx

        collab_deps = WorkdeskAgentDeps(
            storage=storage,
            chat_store=None,
            account_id="acc_collab_1",
            username="小王",
            is_admin=False,
            account={"id": "acc_collab_1", "permissions": {"meals": "edit"}, "ai_access": "read"},
            project_id="",
            thread_id="thr_1",
            ai_access="read",
            thread_attachments=[att],
        )
        res = _read_chat_attachment_tool_impl(collab_deps, query="张涛静")
        assert res["kind"] == "table"
        assert res["total_rows"] == 4
        assert res["matched_rows"] == 1
        assert res["rows"][0]["姓名"] == "张涛静"
        assert res["rows"][0]["票号"] == "784-9876543210"
        assert res["rows"][0]["联系电话"] == "139****2233"

        evil_att = {"name": "passwd.txt", "path": "/etc/passwd"}
        evil_deps = WorkdeskAgentDeps(
            storage=storage,
            chat_store=None,
            account_id="acc_collab_1",
            username="小王",
            is_admin=False,
            account={"id": "acc_collab_1", "permissions": {}, "ai_access": "read"},
            thread_attachments=[evil_att],
        )
        evil_res = _read_chat_attachment_tool_impl(evil_deps)
        assert "error" in evil_res
        assert "root:" not in str(evil_res)


def test_max_tool_steps_up_to_100_and_batch_upsert_tool():
    with tempfile.TemporaryDirectory() as tmp:
        storage = WorkdeskStorage(data_dir=Path(tmp))
        cfg = storage.save_prompt_optimizer_config(
            base_url="https://api.example.com/v1",
            api_key="sk-test",
            model="deepseek-chat",
            max_tool_steps=80,
        )
        assert cfg["max_tool_steps"] == 80
        llm_cfg = resolve_agent_llm_config(storage)
        assert llm_cfg["max_tool_steps"] == 80

        cfg_over = storage.save_prompt_optimizer_config(
            base_url="https://api.example.com/v1",
            api_key="__KEEP__",
            model="deepseek-chat",
            max_tool_steps=999,
        )
        assert cfg_over["max_tool_steps"] == 100

        task = storage.create_task(title="黑河康养测试项目")
        pid = task["id"]
        storage.logistics.upsert_master_guest(pid, {"name": "于敬", "dept": "公益二部一局", "extra_fields": {"原有列": "保留"}})
        storage.logistics.upsert_master_guest(pid, {"name": "张涛静", "dept": "公益二部一局"})

        admin_deps = WorkdeskAgentDeps(
            storage=storage,
            chat_store=None,
            account_id="__local_admin__",
            username="管理员",
            is_admin=True,
            account={},
            project_id=pid,
            thread_id="thr_batch",
            ai_access="propose",
        )

        out = _batch_upsert_master_guests_impl(
            admin_deps,
            guests=[
                {"name": "于敬", "extra_fields": {"出票状态": "已出票", "票号": "784-1234567890"}},
                {"name": "张涛静", "extra_fields": {"出票状态": "已出票", "票号": "784-9876543210"}},
                {"name": "不存在的人", "extra_fields": {"出票状态": "已出票"}},
            ],
            create_missing=False,
            notification_mode="silent",
            project_id=pid,
        )
        assert out["ok"] is True
        assert out["updated_count"] == 2
        assert out["skipped_count"] == 1
        assert out["plan_status"] == "applied"

        board = storage.get_logistics_board(pid)
        g_map = {g["name"]: g for g in board["guests"]}
        ef_yj = g_map["于敬"]["extra_fields"]
        assert ef_yj["原有列"] == "保留"
        assert ef_yj["出票状态"] == "已出票"
        assert ef_yj["票号"] == "784-1234567890"
        assert g_map["张涛静"]["extra_fields"]["出票状态"] == "已出票"


def test_reconcile_table_with_master_and_module_summary_and_actionable_errors():
    with tempfile.TemporaryDirectory() as tmp:
        storage = WorkdeskStorage(data_dir=Path(tmp))
        task = storage.create_task(title="黑河对账测试")
        pid = task["id"]
        storage.logistics.upsert_master_guest(pid, {"name": "于敬", "dept": "公益二部一局", "arr_date": "2026-12-24", "arr_flight": "V5165"})
        storage.logistics.upsert_master_guest(pid, {"name": "张涛静", "dept": "公益二部一局", "arr_date": "2026-12-24", "arr_flight": "V5165"})
        storage.logistics.upsert_master_guest(pid, {"name": "李雷", "dept": "一部", "mobile": "13500001111"})
        storage.logistics.upsert_master_guest(pid, {"name": "李雷", "dept": "二部", "mobile": "13500002222"})
        storage.logistics.upsert_master_guest(pid, {"name": "赵六", "dept": "三部"})

        raw = _make_html_xls_bytes()
        staged = storage._stage_raw_bytes(filename="2026第四届黑河冰雪康养活动(1).xls", raw_bytes=raw, task_id=pid)
        att = {
            "name": "2026第四届黑河冰雪康养活动(1).xls",
            "stage_id": staged["stage_id"],
            "path": staged["stage_path"],
            "ext": staged["ext"],
            "size": len(raw),
        }
        deps = WorkdeskAgentDeps(
            storage=storage,
            chat_store=None,
            account_id="__local_admin__",
            username="管理员",
            is_admin=True,
            account={},
            project_id=pid,
            thread_id="thr_rec",
            ai_access="propose",
            thread_attachments=[att],
        )

        rec = _reconcile_table_with_master_impl(deps, source="attachment", project_id=pid)
        s = rec["summary"]
        assert s["matched_count"] == 2  # 于敬 + 张涛静
        assert s["ambiguous_count"] == 1  # 李雷 (2 candidates)
        assert s["only_in_table_count"] == 1  # 王五
        assert s["only_in_master_count"] == 3  # 2x 李雷 + 赵六
        assert len(rec["ambiguous"][0]["candidates"]) == 2
        assert rec["ambiguous"][0]["candidates"][0]["guest_id"]

        # Transfers & meals summary
        tsum = _get_module_summary_impl(deps, module="transfers", project_id=pid)
        assert tsum["module"] == "transfers"
        assert tsum["total_batches"] >= 1
        msum = _get_module_summary_impl(deps, module="meals", project_id=pid)
        assert msum["module"] == "meals"

        # Actionable unsupported-field error in BusinessService
        svc = BusinessService(storage)
        try:
            svc.prepare(pid, "master_upsert", {"guest": {"name": "于敬", "ticket_status": "已出票"}}, account={}, is_admin=True)
            assert False, "Expected ValueError"
        except ValueError as exc:
            assert "ticket_status" in str(exc)
            assert "extra_fields" in str(exc)


if __name__ == "__main__":
    test_tabular_reader_supports_xls_html_and_xml()
    test_chat_attachment_readable_for_collaborator_and_path_safe()
    test_max_tool_steps_up_to_100_and_batch_upsert_tool()
    test_reconcile_table_with_master_and_module_summary_and_actionable_errors()
    print("AGENT_NATIVE_ALL_TESTS_OK")
