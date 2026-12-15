from __future__ import annotations

import io
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from tabular_reader import read_tables  # noqa: E402
from agent_runtime import (  # noqa: E402
    WorkdeskAgentDeps,
    build_chat_attachment_prompt_context,
    _read_chat_attachment_tool_impl,
)
from storage import WorkdeskStorage  # noqa: E402


def _make_html_xls_bytes() -> bytes:
    html = """
    <html><head><meta charset="utf-8"></head><body>
    <table>
      <tr><th>姓名</th><th>部门</th><th>航班号</th><th>票号</th><th>联系电话</th><th>状态</th></tr>
      <tr><td>于敬</td><td>公益二部一局</td><td>V5165</td><td>784-1234567890</td><td>13811050599</td><td>已出票</td></tr>
      <tr><td>张涛静</td><td>公益二部一局</td><td>V5165</td><td>784-9876543210</td><td>13900112233</td><td>已出票</td></tr>
      <tr><td>王五</td><td>公益一部</td><td>EU2795</td><td>784-5555666677</td><td>13712345678</td><td>待出票</td></tr>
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
    assert len(records) == 3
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

        # 1. Prompt context includes preview + PII masking (keeps ticket number & flight intact)
        ctx = build_chat_attachment_prompt_context(storage, [att])
        assert "2026第四届黑河冰雪康养活动(1).xls" in ctx
        assert "于敬" in ctx
        assert "V5165" in ctx
        assert "784-1234567890" in ctx
        assert "138****0599" in ctx
        assert "13811050599" not in ctx

        # 2. Non-admin collaborator with NO master/overview permissions can read their own chat attachment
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
        assert res["total_rows"] == 3
        assert res["matched_rows"] == 1
        assert res["rows"][0]["姓名"] == "张涛静"
        assert res["rows"][0]["票号"] == "784-9876543210"
        assert res["rows"][0]["联系电话"] == "139****2233"

        # 3. Path traversal outside staging_dir is strictly blocked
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


if __name__ == "__main__":
    test_tabular_reader_supports_xls_html_and_xml()
    test_chat_attachment_readable_for_collaborator_and_path_safe()
    print("CHAT_ATTACH_XLS_TEST_OK")
