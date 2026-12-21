"""Regression tests for P2: split hashed static assets, immutable caching, zero inline script in web.html, and v1.2.1."""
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


def _get(port: int, path: str):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", path)
    resp = conn.getresponse()
    result = (resp.status, resp.headers, resp.read())
    conn.close()
    return result


def test_split_assets_and_version_built():
    assert APP_VERSION.startswith(("v1.", "v2."))
    web_html = (ROOT / "dist" / "web.html").read_text(encoding="utf-8")
    assets_dir = ROOT / "dist" / "assets"
    m_js = re.search(r"/assets/(app\.[a-f0-9]+\.js)", web_html)
    m_css = re.search(r"/assets/(app\.[a-f0-9]+\.css)", web_html)
    assert m_js and m_css, "Missing hashed JS/CSS references in dist/web.html"
    js_file = assets_dir / m_js.group(1)
    css_file = assets_dir / m_css.group(1)
    assert js_file.is_file(), f"Missing referenced JS asset: {js_file}"
    assert css_file.is_file(), f"Missing referenced CSS asset: {css_file}"
    # web.html must have zero inline script bodies and zero inline style tags
    assert "<style>" not in web_html
    assert re.search(r"<script(?![^>]*\bsrc=)[^>]*>", web_html) is None
    assert APP_VERSION in js_file.read_text(encoding="utf-8")
    assert (ROOT / "ui" / "src" / "styles" / "06-mobile-field.css").exists()


def test_web_bridge_serves_split_assets_with_immutable_cache_and_blocks_traversal():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        storage = WorkdeskStorage(tmp / "data")
        storage.ensure_admin_account("admin", "very-strong-password-123")
        with patch.dict("os.environ", {"WORKDESK_SERVER_MODE": "1", "WORKDESK_PUBLIC_ORIGIN": "https://test.example"}):
            bridge = LocalWebBridge(
                ROOT / "dist" / "app.html",
                {"app_get_state": lambda: {"ok": True}},
                storage=storage,
                data_dir=tmp / "data",
                preferred_port=0,
            )
            bridge.start(bind_host="127.0.0.1")
            try:
                # Root / serves V2 SPA (with zero inline script and hashed assets)
                st_root, hdrs_root, body_root = _get(bridge.port, "/")
                assert st_root == 200
                html_root = body_root.decode("utf-8")
                assert 'name="zywoo-runtime"' in html_root
                assert 'data-server-mode="1"' in html_root
                assert re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html_root) is None
                assert "no-cache" in hdrs_root.get("Cache-Control", "")
                m_v2_js = re.search(r"/assets/(index-[a-zA-Z0-9_-]+\.js)", html_root)
                assert m_v2_js, "Root / must reference built V2 index chunk"
                st_v2_js, h_v2_js, b_v2_js = _get(bridge.port, f"/assets/{m_v2_js.group(1)}")
                assert st_v2_js == 200
                assert "immutable" in h_v2_js.get("Cache-Control", "")
                assert len(b_v2_js) > 1000

                # Legacy /v2/ redirects permanently to /
                st_redir, h_redir, _ = _get(bridge.port, "/v2/")
                assert st_redir == 308
                assert h_redir.get("Location") == "/"

                # Legacy V1 fallback at /v1/
                st, hdrs, body = _get(bridge.port, "/v1/")
                assert st == 200
                html = body.decode("utf-8")
                assert 'name="zywoo-runtime"' in html
                assert 'data-server-mode="1"' in html
                assert re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html) is None
                assert "no-cache" in hdrs.get("Cache-Control", "")

                m_js = re.search(r"/assets/(app\.[a-f0-9]+\.js)", html)
                m_css = re.search(r"/assets/(app\.[a-f0-9]+\.css)", html)
                assert m_js and m_css

                st_js, h_js, b_js = _get(bridge.port, f"/assets/{m_js.group(1)}")
                assert st_js == 200
                assert "immutable" in h_js.get("Cache-Control", "")
                assert "javascript" in h_js.get("Content-Type", "")
                assert len(b_js) > 1000

                st_css, h_css, b_css = _get(bridge.port, f"/assets/{m_css.group(1)}")
                assert st_css == 200
                assert "immutable" in h_css.get("Cache-Control", "")
                assert "text/css" in h_css.get("Content-Type", "")
                assert len(b_css) > 1000

                # Path traversal must be rejected
                assert _get(bridge.port, "/assets/..%2Fapp.html")[0] in (400, 404)
                assert _get(bridge.port, "/assets/nonexistent.js")[0] == 404

                # Healthz reports v1.2.1
                st_h, _, body_h = _get(bridge.port, "/healthz")
                assert st_h == 200
                assert json.loads(body_h)["version"] == APP_VERSION
            finally:
                bridge.stop()


if __name__ == "__main__":
    test_split_assets_and_version_built()
    test_web_bridge_serves_split_assets_with_immutable_cache_and_blocks_traversal()
    print("[OK] P2 standalone verification passed (2/2)")
