"""Tests for SSE disconnect decoupling, active_run polling, and /api/chat/stop."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest

from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

from storage import WorkdeskStorage
from web_bridge import LocalWebBridge


class ChatDisconnectAndStopTests(unittest.TestCase):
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
                    "id": "acc_admin_chat",
                    "username": "admin_chat",
                    "password": "AdminPass!123",
                    "display_name": "管理员",
                    "role": "admin",
                    "enabled": True,
                }
            ],
        )
        self.admin_acc = lan_cfg["accounts"][0]

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_sse_disconnect_does_not_set_cancel_event_and_stop_sets_it(self) -> None:
        """SSE disconnect must NOT set cancel_event; /api/chat/stop MUST set cancel_event."""
        import web.routes_chat as rc_mod

        thr = self.bridge._chat_store.create_thread(
            owner_account_id="acc_admin_chat",
            scope="ephemeral",
            title="断连与停止测试",
        )
        thr_id = thr["thread_id"]
        started = threading.Event()
        release = threading.Event()
        observed_cancel_after_disconnect = []

        def fake_stream(*, deps, **_kwargs):
            started.set()
            yield {"type": "delta", "delta": "第一段"}
            release.wait(timeout=3.0)
            observed_cancel_after_disconnect.append(deps.cancel_event.is_set())
            for _ in range(50):
                if deps.cancel_event.is_set():
                    break
                time.sleep(0.02)
            yield {"type": "done", "text": "完成", "tool_calls": [], "usage": {}}

        orig_stream = rc_mod.stream_workdesk_agent
        rc_mod.stream_workdesk_agent = fake_stream
        try:
            client = TestClient(self.app, base_url="https://testserver")
            r_login = client.post("/api/auth/login", json={"username": "admin_chat", "password": "AdminPass!123"})
            self.assertEqual(r_login.status_code, 200)

            def _run_stream():
                try:
                    with client.stream(
                        "POST",
                        "/api/chat/send_stream",
                        json={"thread_id": thr_id, "scope": "ephemeral", "content": "你好"},
                    ) as resp:
                        for line in resp.iter_lines():
                            if "delta" in line:
                                break
                except Exception:
                    pass

            t = threading.Thread(target=_run_stream, daemon=True)
            t.start()
            self.assertTrue(started.wait(timeout=3.0))
            time.sleep(0.05)

            r_msgs = client.get(f"/api/chat/messages?thread_id={thr_id}")
            self.assertEqual(r_msgs.status_code, 200)
            self.assertTrue(r_msgs.json().get("active_run", {}).get("running"))

            release.set()
            time.sleep(0.05)
            self.assertEqual(observed_cancel_after_disconnect, [False])

            r_stop = client.post("/api/chat/stop", json={"thread_id": thr_id})
            self.assertEqual(r_stop.status_code, 200)
            self.assertTrue(r_stop.json().get("stopped"))

            t.join(timeout=3.0)
            time.sleep(0.15)

            r_after = client.get(f"/api/chat/messages?thread_id={thr_id}")
            self.assertEqual(r_after.status_code, 200)
            assistant_msgs = [m for m in r_after.json()["messages"] if m["role"] == "assistant"]
            self.assertTrue(any("已手动停止生成" in m["content"] for m in assistant_msgs))
        finally:
            rc_mod.stream_workdesk_agent = orig_stream


if __name__ == "__main__":
    unittest.main()
