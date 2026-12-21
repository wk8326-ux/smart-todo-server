"""Regression tests for:
1. Locked extra-column schema for agent writes + per-project toggle `allow_agent_new_extra_cols`
2. Standard 6-column ticket grouping & ordering (`order_master_extra_columns`)
3. Directional ticket audit no longer falling back to legacy `出票状态`
4. Lightweight node monitor heartbeat auth, masked IP, offline detection, and admin-only `/api/ops/nodes`
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from agent.reconcile import _is_marked_ticketed  # noqa: E402
from business_service import BusinessService  # noqa: E402
from domains.logistics import order_master_extra_columns  # noqa: E402
from storage import WorkdeskStorage  # noqa: E402
from web_bridge import LocalWebBridge  # noqa: E402


def test_order_master_extra_columns_groups_six_ticket_cols_first():
    raw = [
        "民族",
        "去程出票",
        "返程出票",
        "身份证号",
        "去程实际航班",
        "手机号",
        "备注",
        "去程票号",
        "是否特殊返程",
        "返程实际航班",
        "单位全称",
        "是否特殊去程",
        "返程票号",
        "邀请人 （电话）",
    ]
    ordered = order_master_extra_columns(raw)
    assert ordered[:6] == [
        "去程出票",
        "去程实际航班",
        "去程票号",
        "返程出票",
        "返程实际航班",
        "返程票号",
    ]
    assert ordered[6:8] == ["是否特殊去程", "是否特殊返程"]
    assert "身份证号" not in ordered
    assert "手机号" not in ordered
    assert ordered[-1] == "备注"


def test_is_marked_ticketed_does_not_fallback_when_directional_key_present():
    ef = {
        "去程出票": "已出票",
        "出票状态": "已出票",
    }
    arr_ok, _ = _is_marked_ticketed(ef, "arrival")
    dep_ok, _ = _is_marked_ticketed(ef, "departure")
    assert arr_ok is True
    assert dep_ok is False


def test_agent_new_extra_column_locked_by_default_and_controlled_by_toggle(tmp_path: Path):
    storage = WorkdeskStorage(tmp_path / "data")
    task = storage.create_task(title="表头锁测试", force_dedicated=True)
    pid = task["id"]
    # Seed a guest by human with an existing extra column "民族"
    storage.logistics.upsert_master_guest(
        pid,
        {"name": "郑红兵", "dept": "公益四部", "extra_fields": {"民族": "汉族", "去程出票": "已出票"}},
        origin="human",
    )
    svc = BusinessService(storage)
    admin_acc = storage.ensure_admin_account("admin", "very-strong-pass-123")

    # 1. Agent writing an existing column or standard 6 ticket column succeeds
    plan_ok = svc.prepare(
        pid,
        "master_upsert",
        {"rows": [{"name": "郑红兵", "dept": "公益四部", "extra_fields": {"去程票号": "784-123", "民族": "汉"}}]},
        account=admin_acc,
        is_admin=True,
        origin="agent",
    )
    assert plan_ok["status"] in ("pending", "ready", "pending_review")

    # 2. Agent writing deprecated directionless ticket column is always blocked
    with pytest.raises(ValueError, match="禁止写入笼统旧票务列"):
        svc.prepare(
            pid,
            "master_upsert",
            {"rows": [{"name": "郑红兵", "dept": "公益四部", "extra_fields": {"出票状态": "已出票"}}]},
            account=admin_acc,
            is_admin=True,
            origin="agent",
        )

    # 3. Agent creating an arbitrary new column is blocked by default
    with pytest.raises(ValueError, match="禁止 AI 新建扩展列"):
        svc.prepare(
            pid,
            "master_upsert",
            {"rows": [{"name": "郑红兵", "dept": "公益四部", "extra_fields": {"自造新列": "测试"}}]},
            account=admin_acc,
            is_admin=True,
            origin="agent",
        )

    # 4. Clearing a legacy key with empty string is allowed even when locked
    plan_clear = svc.prepare(
        pid,
        "master_upsert",
        {"rows": [{"name": "郑红兵", "dept": "公益四部", "extra_fields": {"票号": ""}}]},
        account=admin_acc,
        is_admin=True,
        origin="agent",
    )
    assert plan_clear["status"] in ("pending", "ready", "pending_review")

    # 5. Turning ON allow_agent_new_extra_cols allows creating a new custom column
    storage.update_task_meta(pid, allow_agent_new_extra_cols=True)
    plan_allowed = svc.prepare(
        pid,
        "master_upsert",
        {"rows": [{"name": "郑红兵", "dept": "公益四部", "extra_fields": {"自造新列": "允许"}}]},
        account=admin_acc,
        is_admin=True,
        origin="agent",
    )
    assert plan_allowed["status"] in ("pending", "ready", "pending_review")
    res = svc.execute(pid, plan_allowed["id"], account=admin_acc, is_admin=True)
    assert res["status"] in ("applied", "completed")
    board = storage.get_logistics_board(pid)
    assert "自造新列" in (board.get("master_extra_columns") or [])


def test_node_probe_heartbeat_auth_and_admin_snapshot(tmp_path: Path):
    storage = WorkdeskStorage(tmp_path / "data")
    storage.ensure_admin_account("admin", "very-strong-pass-123")
    with patch.dict(
        os.environ,
        {
            "WORKDESK_SERVER_MODE": "1",
            "WORKDESK_PUBLIC_ORIGIN": "https://work.test",
            "WORKDESK_PROBE_TOKEN": "super-secret-probe-token",
        },
    ):
        bridge = LocalWebBridge(
            ROOT / "dist" / "app.html",
            {},
            storage=storage,
            data_dir=tmp_path / "data",
            preferred_port=0,
        )
        from web.app import create_starlette_app

        app = create_starlette_app(bridge)
        client = TestClient(app, base_url="https://work.test")

        # Heartbeat without valid token -> 403
        r_bad = client.post(
            "/api/ops/node-heartbeat",
            json={"node_id": "frontend-hk", "name": "HK-YUN", "cpu_pct": 12.5, "mem_pct": 48.0},
        )
        assert r_bad.status_code == 403

        # Heartbeat with valid token -> 200 & masks IP
        r_ok = client.post(
            "/api/ops/node-heartbeat",
            headers={"X-Workdesk-Probe-Token": "super-secret-probe-token"},
            json={
                "node_id": "frontend-hk",
                "name": "HK-YUN",
                "role": "frontend",
                "region": "HK",
                "ip_masked": "142.248.148.61",
                "cpu_pct": 18.4,
                "mem_pct": 49.5,
                "mem_used_mb": 209.0,
                "mem_total_mb": 422.0,
                "load1": 0.12,
            },
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["node"]["ip_masked"] == "142.248.***.61"

        # Unauthenticated GET /api/ops/nodes -> 401
        assert client.get("/api/ops/nodes").status_code == 401

        # Admin login -> GET /api/ops/nodes -> 200 with frontend node
        r_login = client.post(
            "/api/auth/login",
            headers={"Origin": "https://work.test"},
            json={"username": "admin", "password": "very-strong-pass-123"},
        )
        assert r_login.status_code == 200
        r_nodes = client.get("/api/ops/nodes")
        assert r_nodes.status_code == 200
        nodes = r_nodes.json()["nodes"]
        hk = next((n for n in nodes if n["node_id"] == "frontend-hk"), None)
        assert hk is not None
        assert hk["online"] is True
        assert hk["cpu_pct"] == 18.4
        assert hk["mem_pct"] == 49.5
        assert hk["cpu_history"] == [18.4]

        # Stale heartbeat marks node offline
        bridge._node_monitor.record_heartbeat(
            node_id="frontend-hk",
            name="HK-YUN",
            role="frontend",
            region="HK",
            ip_masked="142.248.***.61",
            cpu_pct=10.0,
            mem_pct=45.0,
            ts=time.time() - 120.0,
        )
        nodes2 = client.get("/api/ops/nodes").json()["nodes"]
        hk2 = next(n for n in nodes2 if n["node_id"] == "frontend-hk")
        assert hk2["online"] is False
