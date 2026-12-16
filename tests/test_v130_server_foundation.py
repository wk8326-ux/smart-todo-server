"""Regression tests for v1.3.0: desktop tool lockdown in server mode, SQLite audit log, and admin metrics."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from storage import WorkdeskStorage  # noqa: E402
from web_bridge import APP_VERSION, LocalWebBridge, SERVER_MODE_BLOCKED_TOOLS  # noqa: E402


def _req(port: int, path: str, body=None, cookie: str = "", method: str = "POST"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Content-Type": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    raw = json.dumps(body).encode() if body is not None else b""
    conn.request(method, path, raw if method != "GET" else None, headers)
    resp = conn.getresponse()
    result = (resp.status, dict(resp.getheaders()), resp.read())
    conn.close()
    return result


def test_desktop_tools_blocked_and_audit_and_metrics():
    assert APP_VERSION.startswith(("v1.", "v2."))
    assert "app_open_local_path" in SERVER_MODE_BLOCKED_TOOLS
    assert "app_test_reminder_toast" in SERVER_MODE_BLOCKED_TOOLS

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        data_dir = tmp / "data"
        storage = WorkdeskStorage(data_dir)
        storage.ensure_admin_account("admin", "very-strong-password-123")
        cfg = storage.get_lan_access_config(include_hashes=True)
        cfg["accounts"].append({
            "username": "member1",
            "password": "member-password-123",
            "display_name": "协作者1",
            "role": "member",
            "allowed_projects": [],
            "permissions": {"trips": "read"},
        })
        storage.save_lan_access_config(accounts=cfg["accounts"])

        def _fake_save(task_id="", worker_token="", note=""):
            return {"isError": False, "content": [{"type": "text", "text": "ok"}], "structuredContent": {"ok": True}}

        registry = {
            "app_get_state": lambda: {"ok": True},
            "app_open_local_path": lambda path="": {"ok": True},
            "app_save_flight_worker_config": _fake_save,
        }
        with patch.dict("os.environ", {"WORKDESK_SERVER_MODE": "1", "WORKDESK_PUBLIC_ORIGIN": "https://test.example"}):
            bridge = LocalWebBridge(
                ROOT / "dist" / "app.html",
                registry,
                storage=storage,
                data_dir=data_dir,
                preferred_port=0,
            )
            bridge.start(bind_host="127.0.0.1")
            try:
                # Unauthenticated cannot read audit or metrics
                assert _req(bridge.port, "/api/audit", method="GET")[0] == 401
                assert _req(bridge.port, "/api/metrics", method="GET")[0] == 401

                # Admin login
                st, hdrs, _ = _req(bridge.port, "/api/auth/login", {"username": "admin", "password": "very-strong-password-123"})
                assert st == 200
                admin_cookie = hdrs["Set-Cookie"].split(";")[0]

                # Member login
                st_m, hdrs_m, _ = _req(bridge.port, "/api/auth/login", {"username": "member1", "password": "member-password-123"})
                assert st_m == 200
                member_cookie = hdrs_m["Set-Cookie"].split(";")[0]

                # Non-admin blocked from /api/audit and /api/metrics
                assert _req(bridge.port, "/api/audit", cookie=member_cookie, method="GET")[0] == 403
                assert _req(bridge.port, "/api/metrics", cookie=member_cookie, method="GET")[0] == 403

                # Even admin is blocked from desktop-only OS tools in server mode
                st_blk, _, body_blk = _req(
                    bridge.port,
                    "/api/tool",
                    {"name": "app_open_local_path", "arguments": {"path": "/etc/passwd"}},
                    cookie=admin_cookie,
                )
                assert st_blk == 403
                assert "服务器模式已禁用" in body_blk.decode("utf-8")

                # Mutating tool call is audited with secrets redacted
                st_mut, _, _ = _req(
                    bridge.port,
                    "/api/tool",
                    {
                        "name": "app_save_flight_worker_config",
                        "arguments": {"task_id": "proj_1", "worker_token": "super-secret-tok", "note": "updated"},
                    },
                    cookie=admin_cookie,
                )
                assert st_mut == 200

                # Admin reads audit log
                st_a, _, body_a = _req(bridge.port, "/api/audit?limit=20", cookie=admin_cookie, method="GET")
                assert st_a == 200
                events = json.loads(body_a)["events"]
                actions = [e["action"] for e in events]
                assert "auth.login" in actions
                assert "tool.app_open_local_path" in actions
                assert "tool.app_save_flight_worker_config" in actions
                raw_audit = body_a.decode("utf-8")
                assert "super-secret-tok" not in raw_audit
                assert "very-strong-password-123" not in raw_audit

                # Admin reads metrics
                st_met, _, body_met = _req(bridge.port, "/api/metrics", cookie=admin_cookie, method="GET")
                assert st_met == 200
                met = json.loads(body_met)
                assert met["version"] == APP_VERSION
                assert met["max_requests"] == 24
                assert met["audit_events"] >= 3
                assert met["disk_free_mb"] >= 0
            finally:
                bridge.stop()


if __name__ == "__main__":
    test_desktop_tools_blocked_and_audit_and_metrics()
    print("[OK] v1.3.0 standalone verification passed (1/1)")
