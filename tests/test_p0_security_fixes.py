"""Comprehensive P0 security & OOM hardening regression tests (Phase 1)."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from domains import excel as excel_mod  # noqa: E402
from domains.guardrails import FieldLockStore  # noqa: E402
from domains.logistics import LogisticsStore, _safe_excel_cell, _write_xlsx_table  # noqa: E402
import gemini_runner  # noqa: E402
from storage import WorkdeskStorage, _xml_escape  # noqa: E402
from store.net_guard import validate_outbound_url  # noqa: E402
from web_bridge import LocalWebBridge, SERVER_MODE_BLOCKED_TOOLS  # noqa: E402


def _req(port: int, method: str, path: str, *, cookie: str = "", body: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Host": f"127.0.0.1:{port}"}
    if cookie:
        headers["Cookie"] = cookie
    raw = None
    if body is not None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
        headers["Origin"] = f"http://127.0.0.1:{port}"
    conn.request(method, path, body=raw, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    hdrs = dict(resp.getheaders())
    conn.close()
    return resp.status, hdrs, data


def test_module_sheet_master_and_dashboard_rbac(tmp_path: Path):
    storage = WorkdeskStorage(tmp_path / "data")
    storage.ensure_admin_account("admin", "admin-strong-password-123")
    proj = storage.create_task(title="P0-RBAC-Proj", force_dedicated=True)
    tid = proj["id"]

    # Create 2 collaborators: one hotel-restricted, one with overview=none
    cfg = storage.get_lan_access_config(include_hashes=True)
    cfg["accounts"].extend([
        {
            "username": "hotel_only",
            "password": "hotel-password-123",
            "role": "member",
            "allowed_projects": [tid],
            "allowed_hotels": ["h1"],
            "permissions": {"overview": "read", "trips": "none", "rooms": "edit", "transfers": "none", "meals": "none"},
        },
        {
            "username": "no_master",
            "password": "nomaster-password-123",
            "role": "member",
            "allowed_projects": [tid],
            "allowed_hotels": [],
            "permissions": {"overview": "none", "trips": "none", "rooms": "read", "transfers": "none", "meals": "none"},
        },
        {
            "username": "all_none",
            "password": "allnone-password-123",
            "role": "member",
            "allowed_projects": [tid],
            "allowed_hotels": [],
            "permissions": {"overview": "none", "trips": "none", "rooms": "none", "transfers": "none", "meals": "none"},
        },
    ])
    storage.save_lan_access_config(accounts=cfg["accounts"])

    # Seed two hotels & two guests in logistics board
    storage.save_logistics_hotels_config(
        tid,
        [
            {"id": "h1", "name": "授权酒店", "room_types": [{"id": "rt1", "name": "标间", "cap": 2, "count": 2}]},
            {"id": "h2", "name": "其他酒店", "room_types": [{"id": "rt2", "name": "标间", "cap": 2, "count": 2}]},
        ],
    )
    with patch.dict(os.environ, {"WORKDESK_SERVER_MODE": "1"}, clear=False):
        bridge = LocalWebBridge(ROOT / "dist" / "app.html", {}, storage=storage, data_dir=tmp_path / "data", preferred_port=0)
        bridge.start(bind_host="127.0.0.1")
        try:
            st1, h1, _ = _req(bridge.port, "POST", "/api/auth/login", body={"username": "hotel_only", "password": "hotel-password-123"})
            assert st1 == 200
            c_hotel = h1["Set-Cookie"].split(";")[0]

            st2, h2, _ = _req(bridge.port, "POST", "/api/auth/login", body={"username": "no_master", "password": "nomaster-password-123"})
            assert st2 == 200
            c_nomaster = h2["Set-Cookie"].split(";")[0]

            st3, h3, _ = _req(bridge.port, "POST", "/api/auth/login", body={"username": "all_none", "password": "allnone-password-123"})
            assert st3 == 200
            c_allnone = h3["Set-Cookie"].split(";")[0]

            # Both hotel-restricted and overview=none accounts must be blocked from module=master (PII leak fix)
            assert _req(bridge.port, "GET", f"/api/module/sheet?project_id={tid}&module=master", cookie=c_hotel)[0] == 403
            assert _req(bridge.port, "GET", f"/api/module/sheet?project_id={tid}&module=master", cookie=c_nomaster)[0] == 403

            # All-none account must be blocked from /api/project/dashboard
            assert _req(bridge.port, "GET", f"/api/project/dashboard?project_id={tid}", cookie=c_allnone)[0] == 403

            # Admin can still read master sheet
            st_a, h_a, _ = _req(bridge.port, "POST", "/api/auth/login", body={"username": "admin", "password": "admin-strong-password-123"})
            assert st_a == 200
            c_admin = h_a["Set-Cookie"].split(";")[0]
            assert _req(bridge.port, "GET", f"/api/module/sheet?project_id={tid}&module=master", cookie=c_admin)[0] == 200
        finally:
            bridge.stop()


def test_collab_decide_blocks_overview_and_scales_past_200(tmp_path: Path):
    storage = WorkdeskStorage(tmp_path / "data")
    storage.ensure_admin_account("admin", "admin-strong-password-123")
    proj = storage.create_task(title="Collab-Proj", force_dedicated=True)
    tid = proj["id"]
    cfg = storage.get_lan_access_config(include_hashes=True)
    cfg["accounts"].append({
        "username": "collab1",
        "password": "collab-password-123",
        "role": "member",
        "allowed_projects": [tid],
        "permissions": {"overview": "read", "trips": "edit", "rooms": "none", "transfers": "none", "meals": "none"},
    })
    storage.save_lan_access_config(accounts=cfg["accounts"])

    with patch.dict(os.environ, {"WORKDESK_SERVER_MODE": "1"}, clear=False):
        bridge = LocalWebBridge(ROOT / "dist" / "app.html", {}, storage=storage, data_dir=tmp_path / "data", preferred_port=0)
        bridge.start(bind_host="127.0.0.1")
        try:
            st_c, h_c, _ = _req(bridge.port, "POST", "/api/auth/login", body={"username": "collab1", "password": "collab-password-123"})
            assert st_c == 200
            c_collab = h_c["Set-Cookie"].split(";")[0]

            # Seed 205 change requests so oldest falls outside list_change_requests(limit=200)
            assert bridge._chat_store is not None
            oldest = bridge._chat_store.create_change_request(
                project_id=tid,
                proposer_id="admin",
                proposer_name="admin",
                target_entity="最早提案",
                summary="测试跨 200 条审批",
                impact_level="L1",
                affected_modules=["overview", "trips"],
            )
            for idx in range(205):
                bridge._chat_store.create_change_request(
                    project_id=tid,
                    proposer_id="admin",
                    proposer_name="admin",
                    target_entity=f"bulk_{idx}",
                    summary="filler",
                    impact_level="L1",
                    affected_modules=["trips"],
                )

            # Collaborator MUST NOT be allowed to decide 'overview' (read-only capped)
            st_ov, _, _ = _req(
                bridge.port,
                "POST",
                "/api/collab/requests/decide",
                cookie=c_collab,
                body={"req_id": oldest["req_id"], "module": "overview", "decision": "approved"},
            )
            assert st_ov == 403

            # Collaborator with trips=edit CAN still decide oldest request beyond 200th row
            st_ok, _, raw_ok = _req(
                bridge.port,
                "POST",
                "/api/collab/requests/decide",
                cookie=c_collab,
                body={"req_id": oldest["req_id"], "module": "trips", "decision": "approved"},
            )
            assert st_ok == 200
            assert json.loads(raw_ok)["ok"] is True
        finally:
            bridge.stop()


def test_commit_staged_and_path_traversal_and_rollback_blocked(tmp_path: Path):
    storage = WorkdeskStorage(tmp_path / "data")
    storage.ensure_admin_account("admin", "admin-strong-password-123")
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()
    t1 = storage.create_task(title="Task-A", workspace_dir=str(ws_a), force_dedicated=True)
    t2 = storage.create_task(title="Task-B", workspace_dir=str(ws_b), force_dedicated=True)

    settings_path = storage.data_dir / "settings.json"
    assert settings_path.is_file()
    settings_before = settings_path.read_bytes()

    # 1. _commit_staged_to_task must NEVER read or unlink files outside staging_dir
    with pytest.raises(PermissionError):
        storage.append_to_task(t1["id"], staged_files=[{"stage_path": str(settings_path), "orig_name": "stolen.json"}])
    assert settings_path.is_file()
    assert settings_path.read_bytes() == settings_before

    # 2. resolve_allowed_local_path must reject settings.json, tasks.json, and DB files
    with pytest.raises(PermissionError):
        storage.resolve_allowed_local_path(str(settings_path))
    with pytest.raises(PermissionError):
        storage.resolve_allowed_local_path(str(storage.data_dir / "tasks.json"))

    # 3. delete_playbook, FieldLockStore, and LogisticsStore must block traversal IDs
    with pytest.raises(ValueError):
        storage.delete_playbook("../settings")
    fl = FieldLockStore(storage.data_dir, storage._lock)
    with pytest.raises(ValueError):
        fl.list_locks("../escape")
    ls = LogisticsStore(storage.data_dir)
    with pytest.raises(ValueError):
        ls.db_path("../escape")

    # 4. stage_local_file must be blocked in server mode
    with patch.dict(os.environ, {"WORKDESK_SERVER_MODE": "1"}, clear=False):
        with pytest.raises(PermissionError):
            storage.stage_local_file(str(settings_path))

    # 5. rollback_task_snapshot must block cross-task files
    t1_master = Path(t1["workspace_dir"]) / "master_a.csv"
    t1_master.write_text("姓名,部门\n甲,一部\n", encoding="utf-8")
    storage.update_task_meta(t1["id"], master_file=str(t1_master))
    t2_secret = Path(t2["workspace_dir"]) / "secret_b.csv"
    t2_secret.write_text("姓名,部门\n乙,二部\n", encoding="utf-8")
    with pytest.raises(PermissionError):
        storage.rollback_task_snapshot(t1["id"], str(t2_secret), str(t1_master))


def test_server_mode_blocked_tools_and_csp_safe_app_html(tmp_path: Path):
    for required_blocked in (
        "app_run_gemini_task",
        "app_spawn_ai_discussion",
        "app_ring_doorbell",
        "app_ring_quick_runner",
        "app_cancel_running",
        "app_scan_workspace_tables",
        "logistics_import_trips",
    ):
        assert required_blocked in SERVER_MODE_BLOCKED_TOOLS

    storage = WorkdeskStorage(tmp_path / "data")
    storage.ensure_admin_account("admin", "admin-strong-password-123")
    with patch.dict(os.environ, {"WORKDESK_SERVER_MODE": "1"}, clear=False):
        bridge = LocalWebBridge(
            ROOT / "dist" / "app.html",
            {"app_run_gemini_task": lambda task_id="": {"ok": True}, "app_scan_workspace_tables": lambda workspace_dir="": {"ok": True}},
            storage=storage,
            data_dir=tmp_path / "data",
            preferred_port=0,
        )
        bridge.start(bind_host="127.0.0.1")
        try:
            st, h, _ = _req(bridge.port, "POST", "/api/auth/login", body={"username": "admin", "password": "admin-strong-password-123"})
            assert st == 200
            cookie = h["Set-Cookie"].split(";")[0]

            assert _req(bridge.port, "POST", "/api/tool", cookie=cookie, body={"name": "app_run_gemini_task", "arguments": {"task_id": "t1"}})[0] == 403
            assert _req(bridge.port, "POST", "/api/tool", cookie=cookie, body={"name": "app_scan_workspace_tables", "arguments": {"workspace_dir": "/etc"}})[0] == 403

            # GET /app.html in server_mode must serve split CSP-compliant web.html (zero inline script)
            st_html, _, body_html = _req(bridge.port, "GET", "/app.html")
            assert st_html == 200
            html_txt = body_html.decode("utf-8")
            assert re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html_txt) is None
        finally:
            bridge.stop()


def test_ssrf_and_saved_secret_exfiltration_blocked(tmp_path: Path):
    for bad_url in (
        "file:///etc/passwd",
        "ftp://example.com/a",
        "http://127.0.0.1:8765/healthz",
        "http://169.254.169.254/latest/meta-data/",
        "http://localhost:8080/v1",
        "http://10.0.0.5/v1",
        "https://user:pass@api.example.com/v1",
    ):
        with pytest.raises(ValueError):
            validate_outbound_url(bad_url)

    # Stored optimizer API key must NOT be sent to a different base_url during connection test
    storage = WorkdeskStorage(tmp_path / "data")
    storage.save_prompt_optimizer_config(base_url="https://api.example.com/v1", api_key="sk-super-secret-prod", model="gpt-4o-mini")
    res = storage.test_prompt_optimizer_connection(base_url="https://attacker.example/v1", api_key="__KEEP__")
    assert res["ok"] is False
    assert "禁止将已保存密钥发送至新地址" in res["error"]

    # Stored worker token must NOT be sent to a different worker_url during connection test
    ls = LogisticsStore(tmp_path / "data")
    cfg = ls.save_worker_config("https://good.workers.dev", "prod-worker-secret", "", False)
    assert cfg["insecure_ssl"] is False
    with pytest.raises(ValueError, match="禁止将已保存密钥发送至新地址"):
        ls.test_worker_connection(worker_url="https://evil.workers.dev", worker_token="__KEEP__", kind="flight")


def test_powershell_escaping_env_scrubbing_and_safe_pid_kill(tmp_path: Path):
    escaped = gemini_runner._ps_quote("a'; calc.exe; #")
    assert escaped == "'a''; calc.exe; #'"
    with pytest.raises(ValueError):
        gemini_runner._ps_quote("bad\nline")

    scrubbed = gemini_runner._scrub_child_env({
        "PATH": "/usr/bin",
        "WORKDESK_ADMIN_PASSWORD": "secret",
        "WORKDESK_AGENT_TOKEN": "tok",
        "ANTIGRAVITY_CSRF_TOKEN": "csrf",
    })
    assert "PATH" in scrubbed
    assert "WORKDESK_ADMIN_PASSWORD" not in scrubbed
    assert "WORKDESK_AGENT_TOKEN" not in scrubbed
    assert "ANTIGRAVITY_CSRF_TOKEN" not in scrubbed

    assert _xml_escape("a<'&\">b") == "a&lt;&apos;&amp;&quot;&gt;b"

    # cancel_task_running with pid=0 or pid=-1 must never invoke os.kill or subprocess.run
    storage = WorkdeskStorage(tmp_path / "data")
    t = storage.create_task(title="PID-Safety")
    with storage._tasks_lock():
        tasks = storage._load_tasks()
        tasks[0]["runner_pid"] = -1
        storage._save_tasks(tasks)
    with patch("dispatch.agy_adapter.subprocess.run") as m_sub, patch("dispatch.agy_adapter.os.kill") as m_kill:
        storage.cancel_task_running(t["id"])
        m_sub.assert_not_called()
        m_kill.assert_not_called()


def test_excel_formula_injection_defusedxml_b64_and_hotels_summary(tmp_path: Path):
    import openpyxl

    assert "defusedxml" in excel_mod.ET.__name__ or "defusedxml" in getattr(excel_mod.ET, "__file__", "")

    assert _safe_excel_cell('=HYPERLINK("http://evil.example")').startswith("'=")
    assert _safe_excel_cell("+cmd|' /C calc'!A0").startswith("'+")
    assert _safe_excel_cell("@SUM(1+1)").startswith("'@")
    assert _safe_excel_cell("-2+3").startswith("'-")
    assert _safe_excel_cell("-42.5") == "-42.5"

    xlsx_path = tmp_path / "export.xlsx"
    _write_xlsx_table(xlsx_path, "导出:表[1]", [["姓名", "备注"], ["张三", '=cmd|" /C calc"!A0']])
    wb = openpyxl.load_workbook(xlsx_path, data_only=False)
    try:
        ws = wb.active
        assert ws["B2"].value == '\'=cmd|" /C calc"!A0'
        assert ws["B2"].data_type == "s"
    finally:
        wb.close()

    # _decode_b64 must reject oversized payloads BEFORE calling base64.b64decode
    storage = WorkdeskStorage(tmp_path / "data")
    oversized = "A" * (21 * 1024 * 1024)
    with patch("storage.base64.b64decode") as m_dec:
        with pytest.raises(ValueError, match="15 MB"):
            storage._decode_b64(oversized)
        m_dec.assert_not_called()

    # get_snapshot must use lightweight get_hotels_summary instead of full get_board
    proj = storage.create_task(title="Light-Hotels", force_dedicated=True)
    storage.save_logistics_hotels_config(
        proj["id"],
        [{"id": "h1", "name": "轻查酒店", "room_types": [{"id": "rt1", "name": "标间", "cap": 2, "count": 1}]}],
    )
    with patch.object(storage.logistics, "get_board", side_effect=AssertionError("get_snapshot must not call get_board")):
        snap = storage.get_snapshot()
    assert snap["project_hotels"][proj["id"]] == [{"id": "h1", "name": "轻查酒店"}]


def test_frontend_xss_fixes_present_in_source_and_built_bundle():
    ov = (ROOT / "ui" / "src" / "views" / "overlays.js").read_text(encoding="utf-8")
    assert "esc(isDedicated ? (task.session_label || '专属会话')" in ov
    assert "esc(`（原文件：${f.orig_name}）`)" in ov
    assert "esc(`已保存 (${po.masked_api_key})`)" in ov

    lg = (ROOT / "ui" / "src" / "views" / "logistics.js").read_text(encoding="utf-8")
    assert "SAFE_HEX_COLOR_RE" in lg
    assert "esc(colors.conflict)" in lg
    assert "esc(inactiveTip)" in lg
    assert "insecure_ssl: Boolean(workerCfg.insecure_ssl)" in lg

    web_html = (ROOT / "dist" / "web.html").read_text(encoding="utf-8")
    m_js = re.search(r'src="/assets/(app\.[a-f0-9]+\.js)"', web_html)
    assert m_js
    built_js = (ROOT / "dist" / "assets" / m_js.group(1)).read_text(encoding="utf-8")
    assert "^#[0-9a-fA-F]{3,8}$" in built_js
