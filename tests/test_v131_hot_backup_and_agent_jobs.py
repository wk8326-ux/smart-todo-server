"""Regression tests for v1.3.1: zero-downtime hot backup, upload disk quota, and server-side AI Agent job queue."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import sqlite3
import sys
import tarfile
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from storage import WorkdeskStorage  # noqa: E402
from store.hot_backup import create_hot_backup  # noqa: E402
from web_bridge import APP_VERSION, LocalWebBridge  # noqa: E402


def _req(port: int, path: str, body=None, cookie: str = "", headers=None, method: str = "POST"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    h = {"Content-Type": "application/json", **(headers or {})}
    if cookie:
        h["Cookie"] = cookie
    raw = body if isinstance(body, (bytes, bytearray)) else (json.dumps(body).encode() if body is not None else b"")
    conn.request(method, path, raw if method != "GET" else None, h)
    resp = conn.getresponse()
    result = (resp.status, dict(resp.getheaders()), resp.read())
    conn.close()
    return result


def test_zero_downtime_hot_backup_preserves_wal_sqlite():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        data_dir = tmp / "data"
        backups_dir = tmp / "backups"
        data_dir.mkdir()
        (data_dir / "sample.json").write_text('{"ok":true}', encoding="utf-8")

        db = data_dir / "live.db"
        conn = sqlite3.connect(str(db))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO items (name) VALUES ('alice'), ('bob')")
        conn.commit()
        # Keep connection open while taking hot backup
        try:
            archive = create_hot_backup(data_dir, backups_dir, keep_days=14)
        finally:
            conn.close()

        assert archive.is_file()
        restore_dir = tmp / "restored"
        with tarfile.open(archive, "r:gz") as tf:
            tf.extractall(restore_dir)
        restored_db = restore_dir / "data" / "live.db"
        assert restored_db.is_file()
        rconn = sqlite3.connect(str(restored_db))
        try:
            assert rconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            rows = [r[0] for r in rconn.execute("SELECT name FROM items ORDER BY id").fetchall()]
            assert rows == ["alice", "bob"]
        finally:
            rconn.close()


def test_agent_job_queue_and_upload_quota():
    assert APP_VERSION.startswith(("v1.", "v2."))
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        data_dir = tmp / "data"
        storage = WorkdeskStorage(data_dir)
        storage.ensure_admin_account("admin", "very-strong-password-123")
        task = storage.create_task(title="agent-test-proj")

        env = {
            "WORKDESK_SERVER_MODE": "1",
            "WORKDESK_PUBLIC_ORIGIN": "https://test.example",
            "WORKDESK_AGENT_TOKEN": "agent-secret-token-xyz",
            "WORKDESK_MAX_UPLOADS_MB": "1",
        }
        with patch.dict("os.environ", env):
            bridge = LocalWebBridge(
                ROOT / "dist" / "app.html",
                {"app_get_state": lambda: {"ok": True}},
                storage=storage,
                data_dir=data_dir,
                preferred_port=0,
            )
            bridge.start(bind_host="127.0.0.1")
            try:
                # Login admin
                st, hdrs, _ = _req(bridge.port, "/api/auth/login", {"username": "admin", "password": "very-strong-password-123"})
                assert st == 200
                admin_cookie = hdrs["Set-Cookie"].split(";")[0]

                # Admin enqueues an AI agent job
                st_q, _, body_q = _req(
                    bridge.port,
                    "/api/agent/jobs",
                    {"task_id": task["id"], "kind": "clean_trips", "prompt": "清洗未识别航班", "payload": {"count": 3}},
                    cookie=admin_cookie,
                )
                assert st_q == 201
                job = json.loads(body_q)["job"]
                assert job["status"] == "queued"

                # Worker claim without valid Bearer token -> 401
                assert _req(bridge.port, "/api/agent/claim", {"worker_id": "w1"})[0] == 401
                assert _req(bridge.port, "/api/agent/claim", {"worker_id": "w1"}, headers={"Authorization": "Bearer wrong"})[0] == 401

                # Worker claims atomically with valid Bearer token
                auth_h = {"Authorization": "Bearer agent-secret-token-xyz"}
                st_c1, _, body_c1 = _req(bridge.port, "/api/agent/claim", {"worker_id": "agent-1"}, headers=auth_h)
                assert st_c1 == 200
                claimed = json.loads(body_c1)["job"]
                assert claimed["job_id"] == job["job_id"]
                assert claimed["status"] == "claimed"

                # Second claim sees empty queue
                st_c2, _, body_c2 = _req(bridge.port, "/api/agent/claim", {"worker_id": "agent-2"}, headers=auth_h)
                assert st_c2 == 200
                assert json.loads(body_c2)["job"] is None

                # Worker completes job
                st_done, _, body_done = _req(
                    bridge.port,
                    "/api/agent/complete",
                    {"job_id": job["job_id"], "status": "completed", "result": {"cleaned": 3}},
                    headers=auth_h,
                )
                assert st_done == 200
                assert json.loads(body_done)["job"]["status"] == "completed"

                # Admin lists jobs and sees completed result
                st_list, _, body_list = _req(bridge.port, f"/api/agent/jobs?task_id={task['id']}", cookie=admin_cookie, method="GET")
                assert st_list == 200
                listed = json.loads(body_list)["jobs"]
                assert len(listed) == 1
                assert listed[0]["result"]["cleaned"] == 3

                # Upload quota check: 1MB quota, declare 1.2MB upload -> server rejects early with 413
                conn = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=5)
                conn.putrequest("POST", f"/api/upload/master?task_id={task['id']}&filename=big.csv")
                conn.putheader("Cookie", admin_cookie)
                conn.putheader("Content-Type", "application/octet-stream")
                conn.putheader("Content-Length", str(1300 * 1024))
                conn.endheaders()
                resp_up = conn.getresponse()
                body_up = resp_up.read()
                conn.close()
                assert resp_up.status == 413
                assert "存储已达上限" in body_up.decode("utf-8")
            finally:
                bridge.stop()


if __name__ == "__main__":
    test_zero_downtime_hot_backup_preserves_wal_sqlite()
    test_agent_job_queue_and_upload_quota()
    print("[OK] v1.3.1 standalone verification passed (2/2)")
