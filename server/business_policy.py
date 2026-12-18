"""One capability vocabulary shared by HTTP, human UI and the business agent."""
from __future__ import annotations
from typing import Any

ACTION_LABELS = {
    'master.read': '查看总表', 'master.create': '新增人员', 'master.update': '修改总表字段',
    'master.remove': '移出人员并核减安排', 'master.approve': '审批总表变更',
    'rooms.read': '查看住宿', 'rooms.assign': '分酒店与房间', 'rooms.move': '调整已有住宿',
    'rooms.inventory': '维护真实房间库存', 'rooms.checkin': '登记入住',
    'rooms.exception': '审核同住例外', 'rooms.close': '封账', 'rooms.reopen': '解锁封账',
    'transfers.read': '查看接送', 'transfers.edit': '安排车辆与接送',
    'meals.read': '查看餐食', 'meals.edit': '安排餐食', 'trips.read': '核实行程',
    'changes.propose': '提出总表变更', 'collaboration.complete': '完成模块跟进',
    'exports.download': '导出授权数据',
}
ROOM_ACTIONS = {
    'assign_guests_hotel': 'rooms.assign', 'assign_hotel_batch': 'rooms.assign',
    'place_guest': 'rooms.assign', 'place_guest_stay': 'rooms.assign', 'rough_assign': 'rooms.assign', 'set_room_pref': 'rooms.assign',
    'swap_guests': 'rooms.move', 'split_stay': 'rooms.move', 'update_stay_dates': 'rooms.move',
    'align_stay_to_trip': 'rooms.move', 'remove_stay': 'rooms.move', 'remove_slot': 'rooms.move',
    'transfer_guest_hotel': 'rooms.move', 'repack_room_type': 'rooms.move',
    'toggle_stay_day_checkin': 'rooms.checkin', 'toggle_checkin': 'rooms.checkin', 'batch_checkin': 'rooms.checkin',
    'resolve_stay_conflict': 'rooms.exception', 'close_day': 'rooms.close', 'day_close': 'rooms.close',
    'reopen_day': 'rooms.reopen',
}

def capabilities(account: dict[str, Any], *, is_admin: bool = False) -> dict[str, Any]:
    perms = account.get('permissions') or {}
    actions = set()
    # Legacy administrators keep their existing business privileges. Business roles
    # are independently assignable to members; system_only disables the legacy grant.
    legacy_admin = is_admin and not account.get('system_only', False)
    if legacy_admin or perms.get('master') == 'edit':
        actions.update(ACTION_LABELS)
    else:
        for mod in ('master', 'rooms', 'transfers', 'meals', 'trips'):
            if perms.get(mod) in ('read', 'edit'):
                actions.add(f'{mod}.read')
        if perms.get('rooms') == 'edit':
            actions.update({'rooms.assign', 'rooms.move', 'rooms.inventory', 'rooms.checkin'})
        for mod in ('transfers', 'meals'):
            if perms.get(mod) == 'edit':
                actions.add(f'{mod}.edit')
        if any(perms.get(m) == 'edit' for m in ('trips', 'rooms', 'transfers', 'meals')):
            actions.update({'changes.propose', 'collaboration.complete'})
        if actions:
            actions.add('exports.download')
    overrides = account.get('action_permissions')
    for action, allowed in (overrides if isinstance(overrides, dict) else {}).items():
        if action in ACTION_LABELS:
            if allowed is True:
                actions.add(action)
            elif allowed is False:
                actions.discard(action)
    if not legacy_admin and account.get('allowed_hotels'):
        actions.difference_update({'master.create', 'master.update', 'master.remove', 'master.approve'})
    return {
        'actions': sorted(actions), 'labels': ACTION_LABELS,
        'projects': [] if legacy_admin else (account.get('allowed_projects') or []),
        'hotels': [] if legacy_admin else (account.get('allowed_hotels') or []),
        'rules': ['所有住宿夜晚校验容量、同住与封账', '复杂计划及破例需人工审核', '静默仍同步数据和审计', '执行时重新校验权限与版本'],
    }

def require(account: dict[str, Any], project_id: str, action: str, *, is_admin: bool = False) -> None:
    if project_id not in (account.get('allowed_projects') or []) and not (is_admin and not account.get('system_only')):
        raise PermissionError('当前账号无权访问此项目')
    if action not in capabilities(account, is_admin=is_admin)['actions']:
        raise PermissionError('权限不足：' + ACTION_LABELS.get(action, action))

def room_action_permission(action: str, payload: dict | None = None) -> str:
    if action == 'resolve_stay_conflict':
        mode = (payload or {}).get('mode')
        return {'approve_mixed_gender': 'rooms.exception', 'extra_bed': 'rooms.inventory',
                'move_whole': 'rooms.move', 'split_night': 'rooms.move'}.get(mode, 'rooms.exception')
    return ROOM_ACTIONS.get(action, 'rooms.inventory')


DASHBOARD_WIDGETS = (
    ('kpi_overview', 12), ('risk_radar', 6), ('flight_spline', 6),
    ('transfer_scatter', 6), ('rooms_donut', 6), ('people_meals', 12),
)
DASHBOARD_CHARTS = {'line', 'area', 'scatter', 'bar', 'donut', 'table'}
DASHBOARD_DEFAULT_CHARTS = {'flight_spline': 'area', 'transfer_scatter': 'scatter',
                            'rooms_donut': 'line', 'people_meals': 'donut'}


def _dashboard_widget(wid, enabled, span, chart=None):
    result = {'id': wid, 'enabled': enabled, 'span': span}
    if wid in DASHBOARD_DEFAULT_CHARTS:
        result['chart'] = chart if isinstance(chart, str) and chart in DASHBOARD_CHARTS else DASHBOARD_DEFAULT_CHARTS[wid]
    return result


def dashboard_modules(account: dict, *, is_admin: bool = False) -> list[str]:
    actions = set(capabilities(account, is_admin=is_admin)['actions'])
    return [m for m in ('master', 'trips', 'transfers', 'rooms', 'meals') if m + '.read' in actions]


def dashboard_layout(value=None, *, modules=None) -> list[dict]:
    """Allowlisted, bounded preferences; saved layout never grants data access."""
    mods = set(modules if modules is not None else ('master', 'trips', 'transfers', 'rooms', 'meals'))
    allowed = {'kpi_overview', 'risk_radar'} if mods else set()
    allowed.update(w for w, m in (('flight_spline', 'trips'), ('transfer_scatter', 'transfers'),
                                 ('rooms_donut', 'rooms')) if m in mods)
    if mods & {'master', 'meals'}:
        allowed.add('people_meals')
    defaults = dict(DASHBOARD_WIDGETS)
    result, seen = [], set()
    for item in (value[:6] if isinstance(value, list) else []):
        if not isinstance(item, dict):
            continue
        wid = item.get('id')
        if not isinstance(wid, str) or wid not in allowed or wid in seen:
            continue
        seen.add(wid)
        result.append(_dashboard_widget(wid, item.get('enabled') is not False,
                       item.get('span') if item.get('span') in (6, 12) else defaults[wid], item.get('chart')))
    result.extend(_dashboard_widget(wid, True, span) for wid, span in DASHBOARD_WIDGETS if wid in allowed and wid not in seen)
    return result
