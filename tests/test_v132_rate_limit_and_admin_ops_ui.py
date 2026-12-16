"""Regression tests for v1.3.2: persistent login rate limiting across restarts and admin Ops/Audit UI."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import re
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from storage import WorkdeskStorage  # noqa: E402
from web_bridge import APP_VERSION, LocalWebBridge  # noqa: E402


def _req(port: int, path: str, body=None, headers=None, method: str = "POST"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    h = {"Content-Type": "application/json", **(headers or {})}
    conn.request(method, path, json.dumps(body or {}).encode() if method != "GET" else None, h)
    resp = conn.getresponse()
    result = (resp.status, dict(resp.getheaders()), resp.read())
    conn.close()
    return result


def test_login_rate_limit_persists_across_restart():
    assert APP_VERSION.startswith(("v1.", "v2."))
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        data_dir = tmp / "data"
        storage = WorkdeskStorage(data_dir)
        storage.ensure_admin_account("admin", "very-strong-password-123")
        env = {"WORKDESK_SERVER_MODE": "1", "WORKDESK_PUBLIC_ORIGIN": "https://test.example"}
        with patch.dict("os.environ", env):
            b1 = LocalWebBridge(ROOT / "dist" / "app.html", {}, storage=storage, data_dir=data_dir, preferred_port=0)
            b1.start(bind_host="127.0.0.1")
            try:
                for _ in range(10):
                    st, _, _ = _req(b1.port, "/api/auth/login", {"username": "admin", "password": "wrong"}, headers={"X-Forwarded-For": "203.0.113.9"})
                    assert st == 401
            finally:
                b1.stop()

            # Restart server instance on same data_dir: 11th attempt MUST still be rate-limited (429)
            b2 = LocalWebBridge(ROOT / "dist" / "app.html", {}, storage=storage, data_dir=data_dir, preferred_port=0)
            b2.start(bind_host="127.0.0.1")
            try:
                st2, _, _ = _req(b2.port, "/api/auth/login", {"username": "admin", "password": "wrong"}, headers={"X-Forwarded-For": "203.0.113.9"})
                assert st2 == 429
            finally:
                b2.stop()


def test_admin_ops_ui_bundled():
    web_html = (ROOT / "dist" / "web.html").read_text(encoding="utf-8")
    m_js = re.search(r"/assets/(app\.[a-f0-9]+\.js)", web_html)
    assert m_js
    js = (ROOT / "dist" / "assets" / m_js.group(1)).read_text(encoding="utf-8")
    assert APP_VERSION in js
    assert "/api/metrics" in js
    assert "/api/audit?limit=40" in js
    assert "refresh-server-ops" in js


if __name__ == "__main__":
    test_login_rate_limit_persists_across_restart()
    test_admin_ops_ui_bundled()
    print("[OK] v1.3.2 standalone verification passed (2/2)")
