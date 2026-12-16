"""Tests for v2 approval & collaboration workflow: row-level removal conflict checks,
semantic impact tiers, zero-echo origin skip, and admin force-close."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

try:
    import pytest
except ImportError:
    pytest = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server'))
from business_service import BusinessService
from domains.logistics import LogisticsStore


def _make_env(base_path: Path):
    store = LogisticsStore(base_path)
    svc = BusinessService(SimpleNamespace(logistics=store))
    pid = 'p1'
    gids = []
    for name, gender, staff in [('朱琳', '女', 0), ('员工甲', '男', 1)]:
        gids.append(
            store.upsert_master_guest(
                pid,
                {
                    'name': name,
                    'dept': '公益四部',
                    'gender': gender,
                    'is_staff': staff,
                    'mobile': '13800001111',
                    'arr_date': '2026-12-24',
                    'arr_flight': 'CA1234',
                    'dep_date': '2026-12-26',
                },
            )['guest_id']
        )
    with store._connect(pid) as c:
        c.execute(
            "INSERT INTO rooms(room_id,hotel_id,hotel_name,room_type,room_no,capacity,slots_json,updated_at) VALUES (?,?,?,?,?,2,'[]','seed')",
            ('r1', 'h1', '希尔顿', '标间', '302'),
        )
    return store, svc, pid, gids


if pytest is not None:
    @pytest.fixture
    def env(tmp_path):
        return _make_env(tmp_path)


def test_master_remove_not_blocked_by_unrelated_guest_edit(env):
    store, svc, pid, gids = env
    p = svc.prepare(pid, 'master_remove', {'guest_ids': [gids[0]]}, account={}, is_admin=True)
    store.upsert_master_guest(pid, {'guest_id': gids[1], 'name': '员工甲', 'source_note': '其他变动'})
    done = svc.execute(pid, p['id'], account={}, is_admin=True, human_review=True)
    assert done['status'] == 'applied'
    with store._connect(pid) as c:
        assert c.execute('SELECT status FROM guests WHERE guest_id=?', (gids[0],)).fetchone()[0] == 'archived'


def test_master_remove_blocks_if_same_guest_already_modified(env):
    store, svc, pid, gids = env
    p = svc.prepare(pid, 'master_remove', {'guest_ids': [gids[0]]}, account={}, is_admin=True)
    store.upsert_master_guest(pid, {'guest_id': gids[0], 'name': '朱琳', 'source_note': '刚改了备注'})
    try:
        svc.execute(pid, p['id'], account={}, is_admin=True, human_review=True)
        raise AssertionError('Expected ValueError')
    except ValueError as exc:
        assert '过期' in str(exc)


def test_precise_impact_and_modes_on_remove_and_fyi_update(env):
    store, svc, pid, gids = env
    store.room_action(pid, 'place_guest_stay', {'guest_id': gids[0], 'room_id': 'r1', 'check_in': '2026-12-24', 'check_out': '2026-12-26'})
    with store._connect(pid) as c:
        c.execute(
            "INSERT INTO meals(meal_id,table_no,capacity,slots_json,updated_at) VALUES ('m1','1号桌',10,?,'seed')",
            (json.dumps([{'type': 'guest', 'guest_id': gids[0]}]),),
        )
    p = svc.prepare(pid, 'master_remove', {'guest_ids': [gids[0]]}, account={}, is_admin=True, notification_mode='notify')
    done = svc.execute(pid, p['id'], account={}, is_admin=True, human_review=True)
    assert done['action_type'] == 'remove'
    assert done['impact_tier'] == 'high'
    assert done['module_modes']['rooms'] == 'execute'
    assert done['module_modes']['meals'] == 'execute'
    assert done['module_modes']['trips'] == 'fyi'

    p2 = svc.prepare(pid, 'master_upsert', {'guest': {'guest_id': gids[1], 'name': '员工甲', 'source_note': '仅改备注'}}, account={}, is_admin=True, notification_mode='notify')
    done2 = svc.execute(pid, p2['id'], account={}, is_admin=True)
    assert done2['impact_tier'] == 'fyi'
    assert set(done2['followups'].keys()) == {'trips'}
    assert done2['module_modes']['trips'] == 'fyi'


def test_sub_module_proposal_skips_origin_module_zero_echo(env):
    store, svc, pid, gids = env
    rooms_acc = {'id': 'u_rooms', 'display_name': '住宿负责人', 'permissions': {'rooms': 'edit', 'master': 'read'}, 'allowed_projects': [pid]}
    p = svc.prepare(
        pid,
        'master_upsert',
        {'guest': {'guest_id': gids[0], 'name': '朱琳', 'attendance_status': 'cancelled'}},
        account=rooms_acc,
        is_admin=False,
        notification_mode='notify',
    )
    assert p['requires_review'] is True
    assert p['origin_module'] == 'rooms'
    assert '未成行并释放关联安排' in p['review_reasons']

    done = svc.execute(pid, p['id'], account={}, is_admin=True, human_review=True)
    assert done['status'] == 'applied'
    assert 'rooms' not in done['followups']
    assert 'transfers' in done['followups'] and 'meals' in done['followups']


def test_admin_force_close_completes_remaining_followups(env):
    store, svc, pid, gids = env
    p = svc.prepare(pid, 'master_remove', {'guest_ids': [gids[0]]}, account={}, is_admin=True, notification_mode='notify')
    done = svc.execute(pid, p['id'], account={}, is_admin=True, human_review=True)
    assert any(v == 'pending' for v in done['followups'].values())

    rooms_acc = {'id': 'u_rooms', 'permissions': {'rooms': 'edit'}, 'allowed_projects': [pid]}
    try:
        svc.force_close(pid, p['id'], account=rooms_acc, is_admin=False)
        raise AssertionError('Expected PermissionError')
    except PermissionError:
        pass

    closed = svc.force_close(pid, p['id'], account={}, is_admin=True)
    assert all(v == 'completed' for v in closed['followups'].values())
    assert closed['force_closed_by']




def test_master_remove_rollback_and_archived_restore(env):
    store, svc, pid, gids = env
    # 1. Remove guest -> can_rollback is True -> rollback restores active status & trips
    p = svc.prepare(pid, 'master_remove', {'guest_ids': [gids[0]]}, account={}, is_admin=True)
    done = svc.execute(pid, p['id'], account={}, is_admin=True, human_review=True)
    assert done['can_rollback'] is True
    archived = svc.list_archived_guests(pid, account={}, is_admin=True)
    assert any(g['guest_id'] == gids[0] for g in archived)

    rb = svc.rollback(pid, p['id'], account={}, is_admin=True)
    assert rb['status'] == 'rolled_back'
    assert rb['rollback_summary']['restored_count'] == 1
    with store._connect(pid) as c:
        assert c.execute('SELECT status FROM guests WHERE guest_id=?', (gids[0],)).fetchone()[0] == 'active'
        trip_statuses = [r[0] for r in c.execute('SELECT status FROM trips WHERE guest_id=?', (gids[0],)).fetchall()]
        assert trip_statuses and all(s != 'cancelled' for s in trip_statuses)

    # 2. Remove again -> restore via restore_guest()
    p2 = svc.prepare(pid, 'master_remove', {'guest_ids': [gids[0]]}, account={}, is_admin=True)
    svc.execute(pid, p2['id'], account={}, is_admin=True, human_review=True)
    res = svc.restore_guest(pid, gids[0], account={}, is_admin=True)
    assert res['restored'] is True
    assert svc.list_archived_guests(pid, account={}, is_admin=True) == []
    with store._connect(pid) as c:
        assert c.execute('SELECT status FROM guests WHERE guest_id=?', (gids[0],)).fetchone()[0] == 'active'


if __name__ == '__main__':
    for fn in (
        test_master_remove_not_blocked_by_unrelated_guest_edit,
        test_master_remove_blocks_if_same_guest_already_modified,
        test_precise_impact_and_modes_on_remove_and_fyi_update,
        test_sub_module_proposal_skips_origin_module_zero_echo,
        test_admin_force_close_completes_remaining_followups,
        test_master_remove_rollback_and_archived_restore,
    ):
        with tempfile.TemporaryDirectory() as td:
            fn(_make_env(Path(td)))
    print('ALL_V2_CHECKS_OK')
