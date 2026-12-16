"""Regression tests for v1.5.0: 5 peer modules, module-scoped system prompts, slide-over sheet/collab drawers, and UI declutter."""
from __future__ import annotations

import http.client
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "server"))

from domains.module_specs import MODULE_SPECS, PEER_MODULES  # noqa: E402
from web_bridge import APP_VERSION, LocalWebBridge  # noqa: E402


class _FakeStorage:
    def __init__(self) -> None:
        self._accounts = {
            "u_room": {
                "id": "u_room",
                "username": "room_mgr",
                "display_name": "住宿负责人",
                "role": "collaborator",
                "active": True,
                "allowed_projects": ["proj_1"],
                "permissions": {"master": "read", "trips": "read", "transfers": "none", "rooms": "edit", "meals": "none"},
            },
        }

    def get_lan_account_by_id(self, acc_id: str):
        return self._accounts.get(acc_id)

    def verify_lan_account(self, username: str, password: str):
        if password != "secret":
            return None
        for acc in self._accounts.values():
            if acc["username"] == username:
                return acc
        return None

    def get_lan_access_config(self, include_hashes: bool = False):
        return {"enabled": True, "accounts": list(self._accounts.values())}

    def _load_settings(self):
        return {"prompt_optimizer": {"base_url": "", "api_key": "", "model": "gpt-4o-mini"}}

    def get_full_state(self):
        return {"tasks": [{"id": "proj_1", "title": "峰会保障"}], "playbooks": []}

    def get_logistics_board(self, task_id: str):
        return {
            "counts": {"total": 2, "missing_trip": 1, "unassigned_room": 0, "conflicts": 0},
            "guests": [
                {
                    "name": "张三",
                    "dept": "研发部",
                    "sex": "男",
                    "phone": "13800000001",
                    "hotel": "希尔顿酒店",
                    "room_type": "大床房",
                    "room_no": "802",
                    "arrival": {"date": "2026-12-15", "flight": "CA1234", "time": "14:30"},
                },
                {
                    "name": "李四",
                    "dept": "市场部",
                    "sex": "女",
                    "phone": "13800000002",
                    "hotel": "希尔顿酒店",
                    "room_type": "双床房",
                    "room_no": "805",
                },
            ],
        }


def _http_req(port: int, method: str, path: str, *, cookie: str = "", body: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Host": f"127.0.0.1:{port}"}
    if cookie:
        headers["Cookie"] = cookie
    raw = b""
    if body is not None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
        headers["Origin"] = f"http://127.0.0.1:{port}"
    conn.request(method, path, body=raw if body is not None else None, headers=headers)
    resp = conn.getresponse()
    txt = resp.read().decode("utf-8", errors="replace")
    hdrs = dict(resp.getheaders())
    conn.close()
    return resp.status, hdrs, json.loads(txt) if txt.strip().startswith("{") else txt


def test_five_peer_module_specs() -> None:
    assert APP_VERSION.startswith(("v1.", "v2."))
    assert PEER_MODULES == ("master", "trips", "transfers", "rooms", "meals")
    for mod in PEER_MODULES:
        spec = MODULE_SPECS[mod]
        assert spec["required_columns"], f"{mod} missing required_columns"
        assert spec["system_prompt"], f"{mod} missing system_prompt"


def test_module_sheet_api_and_rbac() -> None:
    with tempfile.TemporaryDirectory() as td:
        storage = _FakeStorage()
        with mock.patch.dict(os.environ, {"WORKDESK_SERVER_MODE": "1"}, clear=False):
            bridge = LocalWebBridge(
                html_path=REPO_ROOT / "dist" / "app.html",
                tool_registry={},
                storage=storage,
                data_dir=Path(td),
                preferred_port=0,
            )
            bridge.start()
            try:
                port = bridge.port
                st, hdrs, _ = _http_req(port, "POST", "/api/auth/login", body={"username": "room_mgr", "password": "secret"})
                assert st == 200
                cookie = hdrs.get("Set-Cookie", "").split(";")[0]

                # rooms: edit -> 200 + can_edit=True + structured rows
                st_r, _, d_r = _http_req(port, "GET", "/api/module/sheet?project_id=proj_1&module=rooms", cookie=cookie)
                assert st_r == 200 and d_r["ok"] is True
                assert d_r["can_edit"] is True
                assert d_r["total"] == 2
                assert d_r["rows"][0]["酒店名称"] == "希尔顿酒店"
                assert "酒店名称" in d_r["required_columns"]

                # trips: read -> 200 + can_edit=False
                st_t, _, d_t = _http_req(port, "GET", "/api/module/sheet?project_id=proj_1&module=trips", cookie=cookie)
                assert st_t == 200 and d_t["can_edit"] is False
                assert d_t["rows"][0]["去程航班/车次"] == "CA1234"

                # meals: none -> 403 forbidden
                st_m, _, _ = _http_req(port, "GET", "/api/module/sheet?project_id=proj_1&module=meals", cookie=cookie)
                assert st_m == 403
            finally:
                bridge.stop()


def test_v150_ui_declutter_and_dist_assets() -> None:
    proj_src = (REPO_ROOT / "ui" / "src" / "views" / "project.js").read_text(encoding="utf-8")
    assert "copy-connect-doorbell" not in proj_src
    assert "switch-project-stage" not in proj_src
    assert "open-project-drawer" not in proj_src
    assert "open-sheet-drawer" in proj_src
    assert "open-collab-drawer" in proj_src

    web_html = (REPO_ROOT / "dist" / "web.html").read_text(encoding="utf-8")
    m_js = re.search(r'src="/assets/(app\.[a-f0-9]+\.js)"', web_html)
    m_css = re.search(r'href="/assets/(app\.[a-f0-9]+\.css)"', web_html)
    assert m_js and m_css
    js = (REPO_ROOT / "dist" / "assets" / m_js.group(1)).read_text(encoding="utf-8")
    css = (REPO_ROOT / "dist" / "assets" / m_css.group(1)).read_text(encoding="utf-8")
    assert APP_VERSION in js
    assert "/api/module/sheet" in js
    assert "open-sheet-drawer" in js
    assert "slide-drawer" in css
    assert "proj-mgmt-tab" in css


if __name__ == "__main__":
    test_five_peer_module_specs()
    test_module_sheet_api_and_rbac()
    test_v150_ui_declutter_and_dist_assets()
    print("[OK] v1.5.0 standalone verification passed (3/3)")
