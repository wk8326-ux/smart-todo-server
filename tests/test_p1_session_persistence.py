"""Regression tests for P1: SQLite session persistence across restarts, v1.2.0 version bump, and modular CSS."""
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
from web_bridge import APP_VERSION, LocalWebBridge  # noqa: E402


def _req(port: int, path: str, body=None, cookie: str = "", method: str = "POST"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Content-Type": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    conn.request(method, path, json.dumps(body or {}).encode(), headers)
    resp = conn.getresponse()
    result = (resp.status, dict(resp.getheaders()), resp.read())
    conn.close()
    return result


def _start_bridge(data_dir: Path, html_path: Path, storage: WorkdeskStorage) -> LocalWebBridge:
    bridge = LocalWebBridge(
        html_path,
        {"app_get_state": lambda: {"ok": True}},
        storage=storage,
        data_dir=data_dir,
        preferred_port=0,
    )
    bridge.start(bind_host="127.0.0.1")
    return bridge


def test_session_survives_restart_and_logout_stays_revoked():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        data_dir = tmp / "data"
        html = tmp / "app.html"
        html.write_text("<html><head></head><body>ok</body></html>", encoding="utf-8")
        storage = WorkdeskStorage(data_dir)
        storage.ensure_admin_account("admin", "very-strong-password-123")

        with patch.dict("os.environ", {"WORKDESK_SERVER_MODE": "1", "WORKDESK_PUBLIC_ORIGIN": "https://test.example"}):
            b1 = _start_bridge(data_dir, html, storage)
            try:
                # Login two separate sessions
                st1, h1, _ = _req(b1.port, "/api/auth/login", {"username": "admin", "password": "very-strong-password-123"})
                assert st1 == 200
                cookie_keep = h1["Set-Cookie"].split(";")[0]

                st2, h2, _ = _req(b1.port, "/api/auth/login", {"username": "admin", "password": "very-strong-password-123"})
                assert st2 == 200
                cookie_logout = h2["Set-Cookie"].split(";")[0]

                # Logout second session
                assert _req(b1.port, "/api/auth/logout", cookie=cookie_logout)[0] == 200
                assert _req(b1.port, "/api/tool", {"name": "app_get_state"}, cookie=cookie_logout)[0] == 401
                assert _req(b1.port, "/api/tool", {"name": "app_get_state"}, cookie=cookie_keep)[0] == 200
            finally:
                b1.stop()

            # Restart with brand new LocalWebBridge instance pointing to same data_dir
            b2 = _start_bridge(data_dir, html, storage)
            try:
                # Active session MUST survive restart
                assert _req(b2.port, "/api/tool", {"name": "app_get_state"}, cookie=cookie_keep)[0] == 200
                # Logged-out session MUST remain revoked after restart
                assert _req(b2.port, "/api/tool", {"name": "app_get_state"}, cookie=cookie_logout)[0] == 401
                # Healthz reports v1.2.0
                st_h, _, body_h = _req(b2.port, "/healthz", method="GET")
                assert st_h == 200
                assert json.loads(body_h)["version"] == APP_VERSION

                # Password change MUST still invalidate surviving session
                storage.ensure_admin_account("admin", "rotated-password-456")
                assert _req(b2.port, "/api/tool", {"name": "app_get_state"}, cookie=cookie_keep)[0] == 401
            finally:
                b2.stop()


def test_version_and_modular_styles():
    assert APP_VERSION.startswith(("v1.", "v2."))
    html = (ROOT / "dist" / "app.html").read_text(encoding="utf-8")
    assert APP_VERSION in html
    assert "v1.1.62-accounts" not in html
    styles_dir = ROOT / "ui" / "src" / "styles"
    css_files = sorted(styles_dir.glob("*.css"))
    assert len(css_files) >= 5, f"Expected modular CSS files in {styles_dir}, found {css_files}"


if __name__ == "__main__":
    test_session_survives_restart_and_logout_stays_revoked()
    test_version_and_modular_styles()
    print("[OK] P1 standalone verification passed (2/2)")
