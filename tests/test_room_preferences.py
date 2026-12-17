import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "server")):
    if p not in sys.path:
        sys.path.insert(0, p)

from server.storage import WorkdeskStorage
from server.store.chat_store import ChatStore

try:
    from server.agent_runtime import (
        _WORKDESK_AGENT,
        _get_module_summary_impl,
        WorkdeskAgentDeps,
    )
    HAS_PYDANTIC_AI = True
except ImportError:
    HAS_PYDANTIC_AI = False


def _seed_guests(st: WorkdeskStorage) -> tuple[str, dict[str, str]]:
    task = st.create_task(title="住宿偏好回归测试")
    pid = task["id"]
    st.save_lan_access_config(
        enabled=True,
        accounts=[{"id": "admin1", "username": "admin", "role": "admin", "password": "test-pass-1234"}],
    )
    ids: dict[str, str] = {}
    for key, name, gender, dept in [
        ("a", "胡世武", "男", "市场部"),
        ("b", "王芳", "女", "市场部"),
        ("c", "赵国庆", "男", "运营部"),
        ("c_cancelled", "赵国庆", "男", "旧名单"),
    ]:
        res = st.logistics.upsert_master_guest(
            pid,
            {"name": name, "gender": gender, "dept": dept, "is_staff": 0},
        )
        ids[key] = str(res.get("guest_id") or (res.get("guest") or {}).get("guest_id") or "")
    st.logistics.update_guest_attendance(pid, ids["c_cancelled"], "cancelled")
    return pid, ids


def test_agent_set_guest_room_preferences_and_summary():
    if not HAS_PYDANTIC_AI:
        return
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        cs = ChatStore(Path(td) / "data" / "chat.db")
        pid, ids = _seed_guests(st)

        deps = WorkdeskAgentDeps(
            storage=st,
            chat_store=cs,
            account_id="admin1",
            username="admin",
            is_admin=True,
            account={"id": "admin1", "role": "admin"},
            project_id=pid,
        )
        ctx = SimpleNamespace(deps=deps)
        fn = _WORKDESK_AGENT._function_toolset.tools["set_guest_room_preferences"].function

        # 1. Paired + solo (with cancelled duplicate name "赵国庆" ignored)
        res = fn(
            ctx,
            items=[
                {"guest_names": ["胡世武", "王芳"], "mode": "paired", "room_type_pref": "大床"},
                {"guest_names": ["赵国庆"], "mode": "solo", "room_type_pref": "套房"},
            ],
        )
        assert res.get("ok") is True, res
        assert res["updated_count"] == 2
        assert res["errors"] == []

        # 2. Verify rooms module summary exposes room_preferences and excludes cancelled
        summary = _get_module_summary_impl(deps, module="rooms")
        rp = summary.get("room_preferences") or {}
        assert rp["counts"]["paired_groups"] == 1
        assert rp["counts"]["paired_guests"] == 2
        assert rp["counts"]["solo_guests"] == 1
        assert sorted(rp["paired_groups"][0]["members"]) == ["王芳", "胡世武"]
        assert rp["solo_guests"][0]["name"] == "赵国庆"
        assert rp["solo_guests"][0]["room_type_pref"] == "套房"


def test_dissolve_singleton_ignores_cancelled_members():
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td) / "data")
        pid, ids = _seed_guests(st)

        # Pair a + b + c_cancelled (cancelled) initially, then switch a to solo.
        # Only 1 active non-cancelled member (b) remains, so the group must dissolve.
        st.logistics_room_action(
            pid,
            "set_room_pref",
            {"guest_ids": [ids["a"], ids["b"], ids["c_cancelled"]], "mode": "paired"},
        )
        st.logistics_room_action(
            pid,
            "set_room_pref",
            {"guest_id": ids["a"], "mode": "solo"},
        )
        board = st.get_logistics_board(pid)
        g_by_id = {g["guest_id"]: g for g in board["guests"]}
        assert g_by_id[ids["a"]]["room_pref_mode"] == "solo"
        assert g_by_id[ids["b"]]["room_group_id"] == ""
        assert g_by_id[ids["b"]]["room_pref_mode"] == ""
