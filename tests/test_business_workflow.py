"""Business invariants exercised on disposable SQLite databases, without model/network calls."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'server'))
from business_service import BusinessService
from business_policy import capabilities
from domains.logistics import LogisticsStore
from storage import WorkdeskStorage

@pytest.fixture
def env(tmp_path):
    store=LogisticsStore(tmp_path)
    svc=BusinessService(SimpleNamespace(logistics=store))
    pid='p1'
    gids=[]
    for name,gender,staff in [('员工甲','男',1),('客户乙','女',0)]:
        gids.append(store.upsert_master_guest(pid,{'name':name,'dept':'测试部','gender':gender,'is_staff':staff,'mobile':'13800001111','arr_date':'2026-12-24','arr_flight':'TEST1','dep_date':'2026-12-26'})['guest_id'])
    with store._connect(pid) as c:
        for rid,hid in [('r1','a'),('r2','b')]:
            c.execute("INSERT INTO rooms(room_id,hotel_id,hotel_name,room_type,room_no,capacity,slots_json,updated_at) VALUES (?,?,?,?,?,1,'[]','seed')",(rid,hid,hid,'大床房',rid))
    return store,svc,pid,gids

def test_permissions_preserve_master_and_default_no_write():
    assert WorkdeskStorage._normalize_lan_permissions({'master':'edit'})['master']=='edit'
    assert all(p!='edit' for p in WorkdeskStorage._default_lan_permissions().values())
    caps=capabilities({'permissions':{'rooms':'edit'}})['actions']
    assert 'rooms.assign' in caps and 'master.remove' not in caps and 'rooms.reopen' not in caps

def test_silent_updates_sync_without_feed_and_partial_fields_survive(env):
    store,svc,pid,gids=env
    p=svc.prepare(pid,'master_upsert',{'guest':{'guest_id':gids[0],'name':'员工甲','arr_date':'2026-12-23'}},account={},is_admin=True,notification_mode='silent')
    done=svc.execute(pid,p['id'],account={},is_admin=True)
    assert done['status']=='applied'
    with store._connect(pid) as c:
        assert c.execute('SELECT mobile FROM guests WHERE guest_id=?',(gids[0],)).fetchone()[0]=='13800001111'
        trip=c.execute("SELECT * FROM trips WHERE guest_id=? AND direction='arrival'",(gids[0],)).fetchone()
        assert trip['trip_date']=='2026-12-23' and trip['transport_no']=='TEST1'
    assert svc.feed(pid,account={},is_admin=True)==[]

def test_removal_requires_human_and_cascades(env):
    store,svc,pid,gids=env
    store.room_action(pid,'place_guest_stay',{'guest_id':gids[0],'room_id':'r1','check_in':'2026-12-24','check_out':'2026-12-26'})
    with store._connect(pid) as c:
        c.execute("INSERT INTO meals(meal_id,table_no,capacity,slots_json,updated_at) VALUES ('m1','1',2,?,'seed')",(json.dumps([{'type':'guest','guest_id':gids[0]}]),))
    p=svc.prepare(pid,'master_remove',{'guest_ids':[gids[0]]},account={},is_admin=True)
    assert svc.execute(pid,p['id'],account={},is_admin=True)['status']=='pending'
    done=svc.execute(pid,p['id'],account={},is_admin=True,human_review=True)
    assert done['status']=='applied'
    assert svc.execute(pid,p['id'],account={},is_admin=True,human_review=True)['status']=='applied'
    with store._connect(pid) as c:
        assert c.execute('SELECT status FROM guests WHERE guest_id=?',(gids[0],)).fetchone()[0]=='archived'
        assert c.execute('SELECT COUNT(*) FROM room_stays WHERE guest_id=?',(gids[0],)).fetchone()[0]==0
        assert c.execute("SELECT slots_json FROM meals WHERE meal_id='m1'").fetchone()[0]=='[]'

def test_rooms_agent_plans_full_interval_and_cannot_change_master(env):
    store,svc,pid,gids=env
    acc={'id':'hotel','permissions':{'rooms':'edit'},'allowed_projects':[pid],'allowed_hotels':['a','b']}
    p=svc.prepare(pid,'room_assign',{'guest_ids':gids,'staff_hotel_id':'a','client_hotel_id':'b','room_type':'大床房'},account=acc)
    assert not p['requires_review'] and not p['issues']
    assert svc.execute(pid,p['id'],account=acc)['status']=='applied'
    with store._connect(pid) as c:
        assert c.execute('SELECT COUNT(*) FROM room_stays').fetchone()[0]==2
    p=svc.prepare(pid,'master_upsert',{'guest':{'guest_id':gids[0],'name':'员工甲','arr_date':'2026-12-23'}},account=acc)
    assert p['requires_review']
    with pytest.raises(PermissionError): svc.execute(pid,p['id'],account=acc,human_review=True)

def test_capacity_guard_all_nights_and_boundary(env):
    store,svc,pid,gids=env
    store.room_action(pid,'place_guest_stay',{'guest_id':gids[0],'room_id':'r1','check_in':'2026-12-24','check_out':'2026-12-26'})
    with pytest.raises(ValueError):
        store.room_action(pid,'place_guest_stay',{'guest_id':gids[1],'room_id':'r1','check_in':'2026-12-23','check_out':'2026-12-25','check_cap':False})
    store.room_action(pid,'place_guest_stay',{'guest_id':gids[1],'room_id':'r1','check_in':'2026-12-23','check_out':'2026-12-24'})
    with store._connect(pid) as c:
        s=c.execute('SELECT stay_id FROM room_stays WHERE guest_id=?',(gids[1],)).fetchone()[0]
    with pytest.raises(ValueError): store.room_action(pid,'update_stay_dates',{'stay_id':s,'check_in':'2026-12-23','check_out':'2026-12-26'})

def test_stale_plan_does_not_overwrite_new_data(env):
    store,svc,pid,gids=env
    p=svc.prepare(pid,'master_upsert',{'guest':{'guest_id':gids[0],'name':'员工甲','source_note':'A'}},account={},is_admin=True)
    store.upsert_master_guest(pid,{'guest_id':gids[0],'name':'员工甲','source_note':'B'})
    with pytest.raises(ValueError,match='过期'): svc.execute(pid,p['id'],account={},is_admin=True)

def test_couple_exception_cannot_be_self_approved_by_agent(env):
    store,svc,pid,gids=env
    with store._connect(pid) as c: c.execute("UPDATE rooms SET capacity=2 WHERE room_id='r1'")
    p=svc.prepare(pid,'room_assign',{'guest_ids':gids,'hotel_id':'a','cohabit_groups':[gids]},account={},is_admin=True,origin='agent')
    assert p['requires_review'] and not p['issues']
    assert svc.execute(pid,p['id'],account={},is_admin=True)['status']=='pending'
    assert svc.execute(pid,p['id'],account={},is_admin=True,human_review=True)['status']=='applied'
    with store._connect(pid) as c:
        approvals=store._load_meta_json(c,'mixed_gender_approvals',{})
        assert next(iter(approvals.values()))['approved_by']=='local_admin'

def test_day_earlier_adds_night_without_destroying_trip(env):
    store,svc,pid,gids=env
    store.room_action(pid,'place_guest_stay',{'guest_id':gids[0],'room_id':'r1','check_in':'2026-12-24','check_out':'2026-12-26'})
    p=svc.prepare(pid,'master_upsert',{'guest':{'guest_id':gids[0],'name':'员工甲','arr_date':'2026-12-23'}},account={},is_admin=True)
    assert svc.execute(pid,p['id'],account={},is_admin=True)['status']=='applied'
    with store._connect(pid) as c:
        s=c.execute('SELECT * FROM room_stays WHERE guest_id=?',(gids[0],)).fetchone()
        assert s['check_in']=='2026-12-23' and s['check_out']=='2026-12-26'

def test_read_only_ai_and_cross_hotel_cannot_escape_scope(env):
    store,svc,pid,gids=env
    acc={'id':'a','permissions':{'rooms':'edit'},'allowed_projects':[pid],'allowed_hotels':['a']}
    with pytest.raises(PermissionError): svc.prepare(pid,'room_assign',{'guest_ids':[gids[0]],'hotel_id':'b'},account=acc)


def test_reviewer_explicit_deny_and_system_only_are_enforced(env):
    store, svc, pid, gids = env
    p = svc.prepare(pid, 'master_remove', {'guest_ids':[gids[0]]}, account={}, is_admin=True)
    denied = {'permissions':{'master':'edit'}, 'allowed_projects':[pid], 'action_permissions':{'master.remove':False}}
    with pytest.raises(PermissionError):
        svc.execute(pid, p['id'], account=denied, human_review=True)
    with pytest.raises(PermissionError):
        svc.prepare(pid, 'master_upsert', {'guest':{'name':'新人'}}, account={'system_only':True}, is_admin=True)
    from web_bridge import authorize_lan_tool_call
    assert authorize_lan_tool_call('app_logistics_room_action', {'task_id':pid,'action':'reopen_day'}, {'role':'admin','system_only':True})


def test_two_concurrent_plans_cannot_take_last_bed(env):
    from concurrent.futures import ThreadPoolExecutor
    store, svc, pid, gids = env
    plans = [svc.prepare(pid,'room_assign',{'guest_ids':[gid],'hotel_id':'a'},account={},is_admin=True) for gid in gids]
    def apply(p):
        try:
            return svc.execute(pid,p['id'],account={},is_admin=True)['status']
        except ValueError:
            return 'stale'
    with ThreadPoolExecutor(2) as pool:
        outcomes=list(pool.map(apply,plans))
    assert sorted(outcomes)==['applied','stale']
    with store._connect(pid) as c:
        assert c.execute("SELECT COUNT(*) FROM room_stays WHERE room_id='r1'").fetchone()[0]==1


def test_approval_dates_do_not_authorize_extra_nights(env):
    store,svc,pid,gids=env
    with store._connect(pid) as c: c.execute("UPDATE rooms SET capacity=2 WHERE room_id='r1'")
    p=svc.prepare(pid,'room_assign',{'guest_ids':gids,'hotel_id':'a','cohabit_groups':[gids]},account={},is_admin=True)
    svc.execute(pid,p['id'],account={},is_admin=True,human_review=True)
    with store._connect(pid) as c:
        stays=c.execute('SELECT * FROM room_stays').fetchall()
    store.room_action(pid,'update_stay_dates',{'stay_id':stays[0]['stay_id'],'check_in':'2026-12-23','check_out':'2026-12-26'})
    with pytest.raises(ValueError):
        store.room_action(pid,'update_stay_dates',{'stay_id':stays[1]['stay_id'],'check_in':'2026-12-23','check_out':'2026-12-26'})


def test_formula_provenance_and_no_uncached_overwrite(tmp_path):
    import io
    import openpyxl
    from tabular_reader import read_tables
    wb=openpyxl.Workbook()
    wb.active.append(['姓名','是否工作人员'])
    wb.active.append(['甲', '=1+0'])
    second=wb.create_sheet('第二页'); second.append(['姓名','部门']); second.append(['乙','二部'])
    buf=io.BytesIO(); wb.save(buf)
    headers,rows=read_tables(buf.getvalue(),'reference.xlsx')
    assert len(rows)==2 and rows[1]['__sheet__']=='第二页'
    assert '[未计算公式' in rows[0]['是否工作人员'] and 'expression' in rows[0]['__formulas__']
    with pytest.raises(ValueError,match='没有缓存'):
        read_tables(buf.getvalue(),'reference.xlsx',strict_formulas=True)


def test_revocation_invalidates_prepared_plan(tmp_path):
    storage=WorkdeskStorage(tmp_path/'data')
    pid=storage.create_task(title='测试')['id']
    config=storage.save_lan_access_config(enabled=True, accounts=[{'id':'worker','username':'worker','password':'test-pass-123','allowed_projects':[pid],'permissions':{'master':'edit'}}])
    actor=config['accounts'][0]
    svc=BusinessService(storage)
    p=svc.prepare(pid,'master_upsert',{'guest':{'name':'新人'}},account=actor)
    storage.save_lan_access_config(accounts=[])
    with pytest.raises(PermissionError, match='不存在'):
        svc.execute(pid,p['id'],account=actor)


def test_opening_board_and_feed_does_not_expire_review(env):
    store,svc,pid,gids=env
    store.get_board(pid)
    p=svc.prepare(pid,'master_remove',{'guest_ids':[gids[0]]},account={},is_admin=True)
    store.get_board(pid)
    svc.feed(pid,account={},is_admin=True)
    assert svc.execute(pid,p['id'],account={},is_admin=True,human_review=True)['status']=='applied'


def test_removal_keeps_sealed_history_but_releases_future(env):
    store,svc,pid,gids=env
    store.room_action(pid,'place_guest_stay',{'guest_id':gids[0],'room_id':'r1','check_in':'2026-12-24','check_out':'2026-12-26'})
    audit=store.room_action(pid,'close_day',{'day':'2026-12-24'})
    store.room_action(pid,'close_day',{'day':'2026-12-24','resolutions':{x['stay_id']:'checkin' for x in audit['unconfirmed']}})
    p=svc.prepare(pid,'master_remove',{'guest_ids':[gids[0]]},account={},is_admin=True)
    svc.execute(pid,p['id'],account={},is_admin=True,human_review=True)
    with store._connect(pid) as c:
        s=c.execute('SELECT * FROM room_stays WHERE guest_id=?',(gids[0],)).fetchone()
        assert s['check_in']=='2026-12-24' and s['check_out']=='2026-12-25'


def test_hotel_only_is_not_a_room_assignment():
    from domains.dashboard_stats import build_project_dashboard
    board={'guests':[{'guest_id':'a','name':'甲','dept':'一部','is_staff':0,'assigned_hotel_id':'h'}, {'guest_id':'b','name':'乙','dept':'一部','is_staff':1}], 'hotels_config':[{'id':'h','name':'酒店'}]}
    stats=build_project_dashboard(board,project_id='test')
    assert stats['kpi']['room_assigned_count']==0 and stats['kpi']['hotel_assigned_count']==1
    assert stats['demographics']['top_depts'][0]['clients']==1 and stats['demographics']['top_depts'][0]['staff']==1


def test_time_only_change_releases_obsolete_vehicle_seat(env):
    store,svc,pid,gids=env
    with store._connect(pid) as c:
        c.execute("INSERT INTO transfers(transfer_id,direction,capacity,slots_json,updated_at) VALUES ('v1','arrival',2,?,'seed')",(json.dumps([{'type':'guest','guest_id':gids[0]}]),))
    p=svc.prepare(pid,'master_upsert',{'guest':{'guest_id':gids[0],'name':'员工甲','arr_time':'10:00'}},account={},is_admin=True,notification_mode='silent')
    assert svc.execute(pid,p['id'],account={},is_admin=True)['status']=='applied'
    with store._connect(pid) as c:
        assert c.execute("SELECT slots_json FROM transfers WHERE transfer_id='v1'").fetchone()[0]=='[]'
    assert svc.feed(pid,account={},is_admin=True)==[]


def test_removal_releases_gap_between_protected_nights(env):
    store,svc,pid,gids=env
    store.room_action(pid,'place_guest_stay',{'guest_id':gids[0],'room_id':'r1','check_in':'2026-12-23','check_out':'2026-12-27'})
    with store._connect(pid) as c:
        store._save_meta_json(c,'closed_days_by_hotel',{'a':['2026-12-23','2026-12-25']})
    p=svc.prepare(pid,'master_remove',{'guest_ids':[gids[0]]},account={},is_admin=True)
    svc.execute(pid,p['id'],account={},is_admin=True,human_review=True)
    with store._connect(pid) as c:
        periods=[tuple(r) for r in c.execute('SELECT check_in,check_out FROM room_stays ORDER BY check_in')]
    assert periods==[('2026-12-23','2026-12-24'),('2026-12-25','2026-12-26')]


def test_http_policy_uses_actions_for_master_and_room_conflict_modes():
    from web_bridge import authorize_lan_tool_call
    master={'allowed_projects':['p'],'permissions':{'master':'edit'}}
    assert authorize_lan_tool_call('app_get_logistics_board',{'task_id':'p'},master) is None
    assert authorize_lan_tool_call('app_logistics_room_action',{'task_id':'p','action':'reopen_day'},master) is None
    mover={'allowed_projects':['p'],'permissions':{'rooms':'read'},'action_permissions':{'rooms.move':True}}
    args={'task_id':'p','action':'resolve_stay_conflict','payload_json':json.dumps({'mode':'move_whole'})}
    assert authorize_lan_tool_call('app_logistics_room_action',args,mover) is None
    args['payload_json']=json.dumps({'mode':'approve_mixed_gender'})
    assert authorize_lan_tool_call('app_logistics_room_action',args,mover)


def test_reference_formula_literals_mask_personal_identifiers():
    from agent_runtime import _mask_ref_row
    masked,_,_=_mask_ref_row({'__formulas__':json.dumps({'expression':'="13800001111"'})})
    assert '13800001111' not in masked['__formulas__'] and '138****1111' in masked['__formulas__']


def test_stale_workbook_cannot_resurrect_removed_or_cancel_online_added_person(env,tmp_path):
    import openpyxl
    store,svc,pid,gids=env
    p=svc.prepare(pid,'master_remove',{'guest_ids':[gids[0]]},account={},is_admin=True)
    svc.execute(pid,p['id'],account={},is_admin=True,human_review=True)
    p=svc.prepare(pid,'master_upsert',{'guest':{'name':'线上新增','dept':'测试部'}},account={},is_admin=True)
    new=svc.execute(pid,p['id'],account={},is_admin=True)['results'][0]['guest_id']
    wb=openpyxl.Workbook();wb.active.append(['姓名','部门']);wb.active.append(['员工甲','测试部']);wb.active.append(['客户乙','测试部'])
    path=tmp_path/'old.xlsx';wb.save(path)
    store.sync_guests_from_master(pid,path,allow_mass_change=True)
    with store._connect(pid) as c:
        assert c.execute('SELECT status FROM guests WHERE guest_id=?',(gids[0],)).fetchone()[0]=='archived'
        row=c.execute('SELECT status,attendance_status FROM guests WHERE guest_id=?',(new,)).fetchone()
        assert row['status']=='active' and row['attendance_status']!='cancelled'


def test_business_admin_ignores_stale_allowed_hotels_and_keeps_full_master_access(tmp_path):
    from business_policy import capabilities
    from storage import WorkdeskStorage

    st = WorkdeskStorage(tmp_path / 'data')
    st.save_lan_access_config(
        enabled=True,
        accounts=[
            {
                'id': 'admin_stale',
                'username': 'zhuoyuhan',
                'display_name': '卓钰涵',
                'role': 'admin',
                'password': 'test-pass-1234',
                'allowed_projects': ['tsk_1'],
                'allowed_hotels': ['h_1', 'h_2'],
                'permissions': {'overview': 'read', 'master': 'read', 'rooms': 'edit'},
                'ai_access': 'read',
            }
        ],
    )
    loaded = st.get_lan_account_by_id('admin_stale')
    assert loaded is not None
    assert loaded['role'] == 'admin'
    assert loaded['allowed_hotels'] == []
    assert loaded['allowed_projects'] == []
    assert loaded['ai_access'] == 'propose'
    assert loaded['permissions']['master'] == 'edit'

    # Even a raw in-memory admin dict carrying stale allowed_hotels retains master write capabilities
    raw_admin = {'id': 'admin_raw', 'role': 'admin', 'allowed_hotels': ['h_1']}
    acts = set(capabilities(raw_admin, is_admin=True)['actions'])
    assert {'master.create', 'master.update', 'master.remove', 'master.approve'}.issubset(acts)
