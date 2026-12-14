"""Dashboard data contracts, module isolation, nightly inventory and preferences."""
import copy
import json
from pathlib import Path
import sys
import urllib.request
import urllib.error
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server'))
from domains.dashboard_stats import build_project_dashboard
from domains.dashboard_details import primary_leg, scope_dashboard_board, filter_dashboard_payload
from business_policy import dashboard_modules, dashboard_layout
from storage import WorkdeskStorage
from web_bridge import LocalWebBridge, SESSION_COOKIE_NAME
from agent_runtime import resolve_agent_llm_config


def board():
    return {
        'selected_day':'2026-12-15',
        'guests':[{'guest_id':f'g{i}','name':f'人员{i}','dept':'很长很长的公益一部三局','is_staff':i==1,
                   'vip_level':'VIP' if i<3 else '', 'assigned_hotel_id':'a' if i<3 else 'b',
                   'diet_note':'清真，花生过敏' if i==1 else '素食' if i==2 else '',
                   'attendance_status':'cancelled' if i==4 else 'confirmed'} for i in range(1,5)],
        'trips':[
            {'guest_id':'g1','direction':'arrival','trip_date':'2026-12-15','trip_time':'08:00-10:00','transport_no':'CA1','route':'北京-上海'},
            {'guest_id':'g2','direction':'arrival','trip_date':'2026-12-15','trip_time':'08:00-10:00','transport_no':'CA1','route':'北京-上海'},
            {'guest_id':'g1','direction':'departure','trip_date':'2026-12-17','trip_time':'19:00-21:00','transport_no':'CA2','route':'上海-北京'},
            {'guest_id':'g3','direction':'arrival','trip_date':'2026-12-15','trip_time':'08:00-10:00','transport_no':'CA3/CA4','review_state':'agent_pending','route':'深圳-上海'},
            {'guest_id':'g4','direction':'arrival','trip_date':'2026-12-15','trip_time':'08:00-10:00','transport_no':'CA1','route':'北京-上海'}],
        'rooms':[{'room_id':'ra','hotel_id':'a','room_no':'101','capacity':3}, {'room_id':'rb','hotel_id':'b','room_no':'201','capacity':2}],
        'room_stays':[
            {'guest_id':'g1','room_id':'ra','check_in':'2026-12-15','check_out':'2026-12-17','checked_in_days':['2026-12-15']},
            {'guest_id':'g1','room_id':'ra','check_in':'2026-12-15','check_out':'2026-12-16','checked_in_days':['2026-12-15']},
            {'guest_id':'g2','room_id':'ra','check_in':'2026-12-16','check_out':'2026-12-17'},
            {'guest_id':'g4','room_id':'ra','check_in':'2026-12-15','check_out':'2026-12-17'},
            {'guest_id':'g3','room_id':'rb','check_in':'2026-12-15','check_out':'2026-12-17','status':'cancelled'}],
        'hotels_config':[{'id':'a','name':'A酒店'}, {'id':'b','name':'B酒店'}],
        'closed_days_by_hotel':{'a':['2026-12-15']},
        'transfer_fleet':[{'id':'bus','name':'接驳车','seats':1}],
        'transfer_plans':{'2026-12-15|arrival|上海|CA1':{'mode':'bus','bus_ids':['bus']}},
        'meals':[{'table_no':'1','slots':[{'type':'guest','guest_id':'g1'}]}],
        'conflicts':[{'id':'c1','module':'rooms','target_id':'ra','desc':'房间冲突'}, {'id':'c2','module':'meals','target_id':'m','desc':'餐桌冲突'}],
    }


def test_bidirectional_peaks_and_exclusive_people():
    result=build_project_dashboard(board(),project_id='p')
    k=result['kpi']
    assert (k['total_guests'],k['roundtrip_ready_count'],k['missing_dep_trip_count'])==(3,1,2)
    assert result['arrival_peaks'][0]['count']==3
    assert result['departure_peaks'][0]['hour']=='19:00'
    assert result['departure_peaks'][0]['count']==1
    assert k['multileg_review_count']==1
    assert sum(p['count'] for p in result['demographics']['people_split'])==3
    assert [p['count'] for p in result['demographics']['people_split']]==[1,1,1]
    assert {p['label']:p['count'] for p in result['diet_breakdown']}=={'清真':1,'过敏':1,'素食':1}
    assert len(result['drilldowns']['trips:missing_dep_trip'])==2


def test_nightly_beds_dedup_cancelled_and_closure():
    b=board()
    result=build_project_dashboard(b,project_id='p')
    hotel=result['hotels'][0]
    assert (hotel['inventory_beds'],hotel['occupied_beds'],hotel['checked_in_beds'],hotel['available_beds'])==(3,1,1,2)
    assert hotel['closed'] is True
    assert result['kpi']['room_assigned_count']==2
    assert result['kpi']['needs_room_count']==3
    b['selected_day']='2026-12-16'
    hotel=build_project_dashboard(b,project_id='p')['hotels'][0]
    assert (hotel['occupied_beds'],hotel['checked_in_beds'],hotel['awaiting_beds'])==(2,0,2)
    assert hotel['closed'] is False
    assert [p['date'] for p in result['room_timeline']]==['2026-12-15','2026-12-16']
    assert [p['occupied_beds'] for p in result['room_timeline']]==[1,2]
    assert result['room_period']['occupied_beds']==3  # bed-nights, not unique people
    assert result['room_period']['inventory_beds']==10


def test_room_cycle_includes_unassigned_nights_gaps_and_checkout_exclusion():
    b=board()
    b['trips'][2]['trip_date']='2026-12-19'
    result=build_project_dashboard(b,project_id='p')
    assert result['room_period']['nights']==4
    assert result['room_timeline'][-1]['date']=='2026-12-18'
    assert result['room_timeline'][-1]['occupied_beds']==0
    assert result['room_timeline'][-1]['available_beds']==5
    assert result['room_period']['occupied_beds']==3


def test_room_cycle_does_not_truncate_long_valid_stays():
    b=board()
    b['trips']=[]
    b['room_stays']=[{'guest_id':'g1','room_id':'ra','check_in':'2026-01-01','check_out':'2026-05-01'}]
    result=build_project_dashboard(b,project_id='p')
    assert len(result['room_timeline'])==120
    assert result['room_period']['occupied_beds']==120
    assert result['room_timeline'][-1]['date']=='2026-04-30'


def test_transfer_counts_real_batches_overcap_and_overrides():
    b=board()
    result=build_project_dashboard(b,project_id='p')
    k=result['kpi']
    assert (k['transfer_batch_count'],k['transfer_assigned_batch_count'])==(3,1)
    p=next(p for p in result['transfer_scatter_points'] if p['code']=='CA1')
    assert p['count']==2 and p['status']=='conflict' and p['overcapacity']
    b['transfer_guest_overrides']={p['id']+'::g1':{'mode':'self'}}
    p=next(p for p in build_project_dashboard(b,project_id='p')['transfer_scatter_points'] if p['code']=='CA1')
    assert p['riders']==1 and p['status']=='assigned'


def test_midnight_primary_leg_and_departure_clock():
    tr={'transport_no':'CA1/CA2','trip_date':'2026-12-15','trip_time':'18:00-19:00 / 23:00-01:00','route':'A-B / B-C'}
    leg=primary_leg(tr)
    assert (leg['date'],leg['time'],leg['code'],leg['station'])==('2026-12-16','01:00','CA2','C')
    leg=primary_leg({**tr,'direction':'departure'})
    assert (leg['date'],leg['time'],leg['code'],leg['station'])==('2026-12-15','18:00','CA1','A')


def test_module_filter_removes_cross_module_joins_and_ids():
    result=build_project_dashboard(board(),project_id='p')
    filter_dashboard_payload(result,['master'])
    assert 'hotels' not in result and 'flight_groups' not in result and 'diet_breakdown' not in result
    assert 'room_assigned_count' not in result['kpi'] and 'missing_dep_trip_count' not in result['kpi']
    assert 'room_timeline' not in result and 'room_period' not in result
    assert all('hotel' not in g and 'bus' not in g and 'flight' not in g for g in result['demographics']['vip_list'])
    assert all(key.startswith('master:') for key in result['drilldowns'])
    assert result['kpi']['conflicts_count']==0


def test_hotel_scope_excludes_global_people_and_capacity():
    b=board();original=copy.deepcopy(b)
    scoped=scope_dashboard_board(b,{'allowed_hotels':['a']})
    result=filter_dashboard_payload(build_project_dashboard(scoped,project_id='p'),['rooms'])
    assert [h['name'] for h in result['hotels']]==['A酒店']
    assert result['kpi']['needs_room_count']==2
    assert len(result['conflict_details'])==1
    assert '人员3' not in json.dumps(result,ensure_ascii=False)
    assert 'B酒店' not in json.dumps(result,ensure_ascii=False)
    assert all(p['inventory_beds']==3 for p in result['room_timeline'])
    assert b==original


def test_layout_normalization_and_explicit_denies():
    account={'permissions':{'master':'edit'},'action_permissions':{'rooms.read':False}}
    mods=dashboard_modules(account)
    assert 'rooms' not in mods
    layout=dashboard_layout([{'id':'rooms_donut','enabled':True},{'id':'flight_spline','span':3},{'id':'flight_spline'}, {'id':['invalid']}],modules=mods)
    assert not any(w['id']=='rooms_donut' for w in layout)
    assert len([w for w in layout if w['id']=='flight_spline'])==1
    assert layout[0]['span']==6
    saved=dashboard_layout([{'id':'rooms_donut','chart':'scatter'},{'id':'people_meals','chart':['bad']}])
    assert saved[0]['chart']=='scatter'
    assert saved[1]['chart']=='donut'
    assert next(w for w in dashboard_layout() if w['id']=='rooms_donut')['chart']=='line'


def test_preferences_http_owner_is_session_not_body(tmp_path):
    st=WorkdeskStorage(tmp_path)
    cfg=st.save_lan_access_config(enabled=True,accounts=[{'id':'one','username':'one','password':'Test-only-password-987!','permissions':{'rooms':'read'}}, {'id':'two','username':'two','password':'Test-only-password-987!','permissions':{'master':'edit'}}])
    bridge=LocalWebBridge(html_path=ROOT/'dist/app.html',tool_registry={},storage=st,data_dir=tmp_path,preferred_port=0)
    bridge.server_mode=True
    bridge.start()
    def request(owner=None):
        headers={'Content-Type':'application/json'}
        if owner:
            headers['Cookie']=f'{SESSION_COOKIE_NAME}={bridge._sign_session(owner)}'
        return urllib.request.urlopen(urllib.request.Request(f'http://127.0.0.1:{bridge.port}/api/dashboard/preferences',headers=headers,
            data=json.dumps({'owner':'two','layout':[{'id':'rooms_donut','enabled':False,'span':12,'chart':'scatter'},{'id':'flight_spline'}]}).encode()),timeout=5)
    try:
        try:
            request()
            assert False,'unauthenticated preference write accepted'
        except urllib.error.HTTPError as exc:
            assert exc.code==401
        with request('one') as response:
            result=json.load(response)
        assert result['ok']
        assert result['layout'][0]['chart']=='scatter'
        assert 'flight_spline' not in [w['id'] for w in result['layout']]
        assert st.get_dashboard_preferences('one')==result['layout']
        assert st.get_dashboard_preferences('two') is None
    finally:
        bridge.stop()


def test_server_and_agent_share_environment_configuration(tmp_path):
    st=WorkdeskStorage(tmp_path)
    with patch.dict('os.environ',{'OPENAI_API_KEY':'test-key','OPENAI_BASE_URL':'https://example.invalid/v1','OPENAI_MODEL':'test-model'}):
        runtime=resolve_agent_llm_config(st)
        bridge=LocalWebBridge(html_path=ROOT/'dist/app.html',tool_registry={},storage=st,data_dir=tmp_path,preferred_port=0)
        cfg=bridge._get_chat_runtime_config()
        assert cfg['api_configured']==runtime['configured'] is True
        assert cfg['default_model']==runtime['main_model']
