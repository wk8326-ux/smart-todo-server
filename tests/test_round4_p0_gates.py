"""Regression tests for Round 4 / Audit 3 P0 gates (F1, F4, F5)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

from storage import WorkdeskStorage
from web.auth import authorize_lan_tool_call
from web_bridge import LocalWebBridge


class Round4P0GateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.storage = WorkdeskStorage(self.root / "data")
        html_path = self.root / "index.html"
        html_path.write_text("<html></html>", encoding="utf-8")
        self.bridge = LocalWebBridge(
            html_path,
            {"app_get_state": lambda: {"ok": True}},
            storage=self.storage,
            data_dir=self.root / "data",
            preferred_port=0,
        )
        self.bridge.server_mode = True
        self.app = self.bridge.create_asgi_app()
        lan_cfg = self.storage.save_lan_access_config(
            enabled=True,
            accounts=[
                {
                    "id": "acc_admin_r4",
                    "username": "admin_r4",
                    "password": "AdminPass!123",
                    "display_name": "管理员",
                    "role": "admin",
                    "enabled": True,
                },
                {
                    "id": "acc_collab_r4",
                    "username": "collab_r4",
                    "password": "CollabPass!123",
                    "display_name": "协作者",
                    "role": "collaborator",
                    "enabled": True,
                },
            ],
        )
        self.admin_acc = next(a for a in lan_cfg["accounts"] if a["username"] == "admin_r4")
        self.collab_acc = next(a for a in lan_cfg["accounts"] if a["username"] == "collab_r4")
        self.task = self.storage.create_task(title="黑河测试", workspace_dir=str(self.root))

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_f1_preview_mode_false_on_normal_login_true_on_admin_preview(self) -> None:
        """F1: Normal password login must return preview_mode=False; admin preview must return preview_mode=True."""
        client = TestClient(self.app, base_url="https://testserver")
        r_login = client.post(
            "/api/auth/login",
            json={"username": "admin_r4", "password": "AdminPass!123"},
        )
        self.assertEqual(r_login.status_code, 200)
        self.assertFalse(r_login.json().get("preview_mode", False))

        r_me = client.get("/api/auth/me")
        self.assertEqual(r_me.status_code, 200)
        self.assertTrue(r_me.json()["authenticated"])
        self.assertFalse(r_me.json()["preview_mode"])

        r_prev = client.post("/api/auth/preview", json={"account_id": self.collab_acc["id"]})
        self.assertEqual(r_prev.status_code, 200)
        self.assertTrue(r_prev.json().get("preview_mode"))

        r_me_prev = client.get("/api/auth/me")
        self.assertEqual(r_me_prev.status_code, 200)
        self.assertTrue(r_me_prev.json()["authenticated"])
        self.assertTrue(r_me_prev.json()["preview_mode"])
        self.assertEqual(r_me_prev.json()["account"]["id"], self.collab_acc["id"])

    def test_f4_dashboard_preferences_accepts_preferences_and_persists(self) -> None:
        """F4: POST /api/dashboard/preferences accepts preferences dict, returns 200, and GET returns it."""
        client = TestClient(self.app, base_url="https://testserver")
        r_login = client.post(
            "/api/auth/login",
            json={"username": "admin_r4", "password": "AdminPass!123"},
        )
        self.assertEqual(r_login.status_code, 200)

        r_post = client.post(
            "/api/dashboard/preferences",
            json={
                "project_id": self.task["id"],
                "preferences": {
                    "palette_id": "sunset",
                    "custom_colors": {"c1": "#ff5500"},
                    "kpi_style": "bar",
                },
            },
        )
        self.assertEqual(r_post.status_code, 200, r_post.text)
        body = r_post.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["preferences"]["palette_id"], "sunset")
        self.assertEqual(body["preferences"]["custom_colors"]["c1"], "#ff5500")

        r_get = client.get(f"/api/project/dashboard?project_id={self.task['id']}")
        self.assertEqual(r_get.status_code, 200)
        d_body = r_get.json()
        self.assertEqual(d_body["preferences"]["palette_id"], "sunset")
        self.assertEqual(d_body["preferences"]["kpi_style"], "bar")

    def test_f5_single_hotel_account_blocked_from_stealing_other_hotel_locked_guest(self) -> None:
        """F5: Single-hotel account calling place_guest_stay on a guest locked in another hotel is denied."""
        tid = self.task["id"]
        self.storage.logistics.save_hotels_config(
            tid,
            [
                {"id": "h_a", "name": "酒店A", "room_types": [{"name": "标间", "count": 2, "capacity": 2, "price": 300}]},
                {"id": "h_b", "name": "酒店B", "room_types": [{"name": "标间", "count": 2, "capacity": 2, "price": 300}]},
            ],
        )
        self.storage.logistics.room_action(tid, "add_one_room", {"hotel_id": "h_a", "room_type": "标间", "capacity": 2})
        self.storage.logistics.room_action(tid, "add_one_room", {"hotel_id": "h_b", "room_type": "标间", "capacity": 2})
        self.storage.logistics.upsert_items(
            tid,
            "guests",
            [{"guest_id": "g_lock", "name": "锁房嘉宾", "dept": "一部", "gender": "男"}],
            actor="human",
        )
        board = self.storage.get_logistics_board(tid)
        room_a = next(r for r in board["rooms"] if r["hotel_id"] == "h_a")
        room_b = next(r for r in board["rooms"] if r["hotel_id"] == "h_b")

        self.storage.logistics.room_action(
            tid,
            "place_guest_stay",
            {"room_id": room_a["room_id"], "guest_id": "g_lock", "check_in": "2026-12-24", "check_out": "2026-12-26"},
        )
        self.storage.logistics.room_action(tid, "toggle_lock", {"room_id": room_a["room_id"], "locked": True})

        hotel_b_acc = {
            "id": "acc_hb",
            "username": "hotel_b_mgr",
            "role": "collaborator",
            "allowed_projects": [tid],
            "allowed_hotels": ["h_b"],
            "permissions": {"rooms": "edit"},
        }
        err = authorize_lan_tool_call(
            "app_logistics_room_action",
            {
                "task_id": tid,
                "action": "place_guest_stay",
                "payload_json": json.dumps({
                    "room_id": room_b["room_id"],
                    "guest_id": "g_lock",
                    "from_day": "2026-12-24",
                }),
            },
            hotel_b_acc,
            storage=self.storage,
        )
        self.assertIsNotNone(err)
        self.assertIn("已被锁房", err or "")


if __name__ == "__main__":
    unittest.main()
