"""Regression tests for v1.4.0: Gemini-style dual-space chat workspace, per-user thread isolation, and cross-module change requests."""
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

from store.chat_store import ChatStore  # noqa: E402
from web_bridge import APP_VERSION, LocalWebBridge  # noqa: E402


class _FakeStorage:
    def __init__(self) -> None:
        self._accounts = {
            "u_admin": {
                "id": "u_admin",
                "username": "admin",
                "display_name": "管理员",
                "role": "admin",
                "active": True,
                "allowed_projects": ["proj_1"],
                "permissions": {"trips": "edit", "transfers": "edit", "rooms": "edit", "meals": "edit"},
            },
            "u_trip": {
                "id": "u_trip",
                "username": "trip_owner",
                "display_name": "行程负责人",
                "role": "collaborator",
                "active": True,
                "allowed_projects": ["proj_1"],
                "permissions": {"trips": "edit", "transfers": "read", "rooms": "read", "meals": "none"},
            },
            "u_other": {
                "id": "u_other",
                "username": "hotel_owner",
                "display_name": "住宿负责人",
                "role": "collaborator",
                "active": True,
                "allowed_projects": ["proj_1"],
                "permissions": {"trips": "read", "transfers": "none", "rooms": "edit", "meals": "none"},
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
        return {
            "tasks": [{"id": "proj_1", "title": "2026 年度峰会保障", "project_stage": "L2", "ai_summary": "测试项目摘要"}],
            "playbooks": [],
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


def test_chat_store_per_user_isolation_and_collab() -> None:
    assert APP_VERSION.startswith(("v1.", "v2."))
    with tempfile.TemporaryDirectory() as td:
        store = ChatStore(Path(td) / "chat.db")
        t_a = store.create_thread(owner_account_id="u_trip", owner_username="trip_owner", scope="project", project_id="proj_1")
        t_b = store.create_thread(owner_account_id="u_other", owner_username="hotel_owner", scope="project", project_id="proj_1")
        assert t_a["thread_id"] != t_b["thread_id"]

        # Strict isolation: u_other cannot see, read, update, or delete u_trip's thread
        assert store.get_thread(t_a["thread_id"], owner_account_id="u_other") is None
        assert store.list_messages(t_a["thread_id"], owner_account_id="u_other") is None
        assert store.delete_thread(t_a["thread_id"], owner_account_id="u_other") is False
        assert len(store.list_threads(owner_account_id="u_trip")) == 1
        assert len(store.list_threads(owner_account_id="u_other")) == 1

        # Auto-title on first user message
        msg = store.add_message(t_a["thread_id"], owner_account_id="u_trip", role="user", content="张三航班改签到明晚八点")
        assert msg is not None
        refreshed = store.get_thread(t_a["thread_id"], owner_account_id="u_trip")
        assert refreshed is not None and "张三航班改签" in refreshed["title"]

        # L0 silent change vs L1 multi-module approval
        cr0 = store.create_change_request(
            project_id="proj_1",
            proposer_id="u_admin",
            proposer_name="管理员",
            target_entity="李四",
            summary="修正手机号",
            impact_level="L0",
            affected_modules=["trips"],
        )
        assert cr0["status"] == "auto_applied"

        cr1 = store.create_change_request(
            project_id="proj_1",
            proposer_id="u_admin",
            proposer_name="管理员",
            target_entity="张三",
            summary="航班延误至 20:00，需同步调整接机和住宿",
            impact_level="L1",
            affected_modules=["trips", "rooms"],
        )
        assert cr1["status"] == "pending"
        cr1_step1 = store.decide_change_request(cr1["req_id"], module="trips", decision="approved", approver_name="行程负责人")
        assert cr1_step1 is not None and cr1_step1["status"] == "pending"
        cr1_step2 = store.decide_change_request(cr1["req_id"], module="rooms", decision="approved", approver_name="住宿负责人")
        assert cr1_step2 is not None and cr1_step2["status"] == "approved"


def test_http_chat_isolation_and_collab_rbac() -> None:
    with tempfile.TemporaryDirectory() as td:
        dd = Path(td)
        storage = _FakeStorage()
        with mock.patch.dict(os.environ, {"WORKDESK_SERVER_MODE": "1"}, clear=False):
            bridge = LocalWebBridge(
                html_path=REPO_ROOT / "dist" / "app.html",
                tool_registry={},
                storage=storage,
                data_dir=dd,
                preferred_port=0,
            )
            bridge.start()
            try:
                port = bridge.port
                # Login as trip_owner and hotel_owner
                st1, h1, _ = _http_req(port, "POST", "/api/auth/login", body={"username": "trip_owner", "password": "secret"})
                assert st1 == 200
                cookie_trip = h1.get("Set-Cookie", "").split(";")[0]

                st2, h2, _ = _http_req(port, "POST", "/api/auth/login", body={"username": "hotel_owner", "password": "secret"})
                assert st2 == 200
                cookie_hotel = h2.get("Set-Cookie", "").split(";")[0]

                # trip_owner sends a project chat message (falls back cleanly to agent_jobs queue)
                st_s, _, d_s = _http_req(
                    port,
                    "POST",
                    "/api/chat/send",
                    cookie=cookie_trip,
                    body={"scope": "project", "project_id": "proj_1", "content": "帮我查看张三的航班状态", "model": "gpt-4o-mini", "effort": "deep"},
                )
                assert st_s == 200 and d_s["ok"] is True
                thr_id = d_s["thread"]["thread_id"]
                assert d_s["assistant_message"]["status"] == "queued"

                # hotel_owner CANNOT read trip_owner's thread
                st_f, _, _ = _http_req(port, "GET", f"/api/chat/messages?thread_id={thr_id}", cookie=cookie_hotel)
                assert st_f == 404

                # Create L1 collab request affecting trips & rooms
                st_cr, _, d_cr = _http_req(
                    port,
                    "POST",
                    "/api/collab/requests",
                    cookie=cookie_trip,
                    body={"project_id": "proj_1", "target_entity": "张三", "summary": "到达时间推迟 4 小时", "impact_level": "L1", "affected_modules": ["trips", "rooms"]},
                )
                assert st_cr == 201 and d_cr["request"]["status"] == "pending"
                req_id = d_cr["request"]["req_id"]

                # trip_owner cannot approve rooms (read-only on rooms), must return 403
                st_403, _, _ = _http_req(
                    port,
                    "POST",
                    "/api/collab/requests/decide",
                    cookie=cookie_trip,
                    body={"req_id": req_id, "module": "rooms", "decision": "approved"},
                )
                assert st_403 == 403

                # trip_owner approves trips -> still pending; hotel_owner approves rooms -> approved
                st_a1, _, d_a1 = _http_req(
                    port,
                    "POST",
                    "/api/collab/requests/decide",
                    cookie=cookie_trip,
                    body={"req_id": req_id, "module": "trips", "decision": "approved"},
                )
                assert st_a1 == 200 and d_a1["request"]["status"] == "pending"

                st_a2, _, d_a2 = _http_req(
                    port,
                    "POST",
                    "/api/collab/requests/decide",
                    cookie=cookie_hotel,
                    body={"req_id": req_id, "module": "rooms", "decision": "approved"},
                )
                assert st_a2 == 200 and d_a2["request"]["status"] == "approved"
            finally:
                bridge.stop()


def test_dist_contains_v140_chat_and_collab_assets() -> None:
    web_html = (REPO_ROOT / "dist" / "web.html").read_text(encoding="utf-8")
    m_js = re.search(r'src="/assets/(app\.[a-f0-9]+\.js)"', web_html)
    m_css = re.search(r'href="/assets/(app\.[a-f0-9]+\.css)"', web_html)
    assert m_js and m_css
    js = (REPO_ROOT / "dist" / "assets" / m_js.group(1)).read_text(encoding="utf-8")
    css = (REPO_ROOT / "dist" / "assets" / m_css.group(1)).read_text(encoding="utf-8")
    assert APP_VERSION in js
    assert "/api/chat/send" in js
    assert "/api/collab/requests" in js
    assert "chat-composer-card" in css
    assert "collab-card" in css


if __name__ == "__main__":
    test_chat_store_per_user_isolation_and_collab()
    test_http_chat_isolation_and_collab_rbac()
    test_dist_contains_v140_chat_and_collab_assets()
    print("[OK] v1.4.0 standalone verification passed (3/3)")
