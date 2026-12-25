"""Versioned business plans: deterministic validation, human review and atomic execution.

Plans/events live in the project business database, so audit and writes commit together.
No model-supplied `approved` flag is accepted. Only the human HTTP review route can
call execute(human_review=True), and it must have the relevant reviewer capability.
"""
from __future__ import annotations
from datetime import date, timedelta
import hashlib
import json
import secrets
import time
import re
from typing import Any

from business_policy import capabilities, require
from domains.logistics import _iter_iso_dates, _normalize_slots, _now_iso
from domains.room_number_sync import (
    execute_room_number_sync,
    plan_room_number_sync,
    rollback_room_number_sync,
)


def _guest_row_hash(row: dict | None) -> str:
    if not row:
        return ''
    clean = {k: v for k, v in row.items() if k not in {'updated_at'}}
    raw = json.dumps(clean, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]



_FIELD_LABELS_ZH: dict[str, str] = {
    'name': '姓名',
    'dept': '部门',
    'gender': '性别',
    'mobile': '手机号',
    'id_card': '身份证号',
    'is_staff': '工作人员',
    'self_travel': '行程自理',
    'source_note': '来源备注',
    'diet_note': '饮食备注',
    'attendance_status': '参会状态',
    'role': '角色/职务',
    'note': '备注',
    'assigned_hotel_id': '分配酒店',
    'arr_date': '去程日期',
    'arr_flight': '去程航班/车次',
    'arr_time': '去程时刻',
    'arr_route': '去程航线',
    'dep_date': '返程日期',
    'dep_flight': '返程航班/车次',
    'dep_time': '返程时刻',
    'dep_route': '返程航线',
    'room_pref_mode': '住宿偏好',
    'room_type_pref': '房型偏好',
    'room_no': '房号',
    'room_type': '房型',
}


def _field_label_zh(field: str) -> str:
    f = str(field or '').strip()
    return _FIELD_LABELS_ZH.get(f, f)


def _fmt_val_zh(val: Any, *, is_before: bool = False) -> str:
    if val is None or val == '':
        return '（空）' if is_before else '（已清空）'
    if isinstance(val, bool):
        return '是' if val else '否'
    if isinstance(val, dict):
        parts = []
        if val.get('hotel'):
            parts.append(str(val['hotel']))
        if val.get('room'):
            parts.append(str(val['room']))
        if val.get('check_in') or val.get('check_out'):
            parts.append(f"{val.get('check_in', '')}~{val.get('check_out', '')}")
        return ' '.join(parts) if parts else json.dumps(val, ensure_ascii=False)
    if isinstance(val, list):
        if not val:
            return '（空）' if is_before else '（已清空）'
        return '；'.join(_fmt_val_zh(x, is_before=is_before) for x in val[:3])
    return str(val)


def _humanize_plan_feed(p: dict[str, Any]) -> tuple[str, str]:
    """Generate human-readable (title, summary) for a business_plan in collab feed."""
    kind = str(p.get('kind') or '')
    diffs = p.get('diffs') if isinstance(p.get('diffs'), list) else []
    n = len(diffs)
    reasons = [str(r).strip() for r in (p.get('review_reasons') or []) if str(r).strip()]

    names = [str(d.get('name') or '').strip() for d in diffs if isinstance(d, dict) and str(d.get('name') or '').strip()]
    if len(names) == 0:
        who = f'{n} 项'
    elif len(names) <= 2:
        who = '、'.join(names)
    else:
        who = f"{'、'.join(names[:2])} 等 {len(names)} 人"

    if kind == 'master_remove':
        title = f"移出人员：{who}" if names else f"移出 {n} 位人员"
        summary = '；'.join(reasons) if reasons else f"已从人员总表移出 {who}，并同步清理关联的住宿与接送安排"
        return title, summary

    if kind == 'room_number_sync':
        pm = p.get('preview_meta') or {}
        mrows = pm.get('mapping_rows') if isinstance(pm.get('mapping_rows'), list) else []
        if mrows:
            preview_bits = []
            for mr in mrows[:2]:
                act = str(mr.get('action') or '')
                fr = str(mr.get('from_room_no') or '')
                to = str(mr.get('to_room_no') or '')
                occ = mr.get('occupants') or []
                occ_lbl = str(occ[0]).split('(')[0] if occ else ''
                if fr and to and fr != to:
                    preview_bits.append(f"{occ_lbl + ' ' if occ_lbl else ''}{fr}→{to}")
                elif to:
                    preview_bits.append(f"{occ_lbl + ' ' if occ_lbl else ''}{act}{to}")
            suffix = f" 等 {len(mrows)} 项" if len(mrows) > 2 else ''
            title = f"房号/落位同步：{'、'.join(preview_bits)}{suffix}" if preview_bits else f"房号/落位同步（{len(mrows)} 项）"
            summary = '；'.join(reasons) if reasons else '；'.join(preview_bits) + (f"（共 {len(mrows)} 项）" if len(mrows) > 2 else '')
            return title, summary or '已完成房号与住客落位同步'
        title = f"房号/落位同步（{n} 项）"
        summary = '；'.join(reasons) if reasons else '已完成房号与住客落位同步'
        return title, summary

    if kind == 'room_assign':
        title = f"调整住宿：{who}" if names else f"调整 {n} 项住宿安排"
        summary = '；'.join(reasons) if reasons else f"已更新 {who} 的住宿房间排期"
        return title, summary

    if kind == 'transfer_action':
        title = '更新接送排车方案'
        summary = '；'.join(reasons) if reasons else '接送机/站排车安排已更新'
        return title, summary

    if kind == 'meal_update':
        title = f"调整餐食排桌（{n} 项）"
        summary = '；'.join(reasons) if reasons else '餐食桌次安排已更新'
        return title, summary

    # Default: master_upsert
    all_new = bool(diffs) and all(isinstance(d, dict) and d.get('is_new') for d in diffs)
    if all_new:
        title = f"新增人员：{who}"
        summary = '；'.join(reasons) if reasons else f"向人员总表新增 {who}，请各下游板块关注并安排"
        return title, summary

    all_fields: list[str] = []
    for d in diffs:
        if not isinstance(d, dict):
            continue
        for ch in (d.get('changes') or []):
            if isinstance(ch, dict):
                fn = str(ch.get('field') or '').strip()
                if fn and fn not in all_fields:
                    all_fields.append(fn)

    arr_set = {'arr_date', 'arr_flight', 'arr_time', 'arr_route'}
    dep_set = {'dep_date', 'dep_flight', 'dep_time', 'dep_route'}
    ticket_set = {'去程出票', '去程实际航班', '去程票号', '返程出票', '返程实际航班', '返程票号'}
    fset = set(all_fields)
    cats: list[str] = []
    if (fset & arr_set) and (fset & dep_set):
        cats.append('往返行程')
    elif fset & arr_set:
        cats.append('去程行程')
    elif fset & dep_set:
        cats.append('返程行程')
    if fset & ticket_set:
        cats.append('票务信息')
    other_fields = [f for f in all_fields if f not in (arr_set | dep_set | ticket_set)]
    if other_fields:
        if not cats:
            cats.append('、'.join(_field_label_zh(f) for f in other_fields[:2]))
        elif len(cats) == 1:
            cats.append(_field_label_zh(other_fields[0]))

    cat_str = '、'.join(cats[:2]) if cats else '人员信息'
    title = f"更新 {who} {cat_str}"

    if reasons:
        summary = '；'.join(reasons)
    else:
        brief_parts: list[str] = []
        for d in diffs[:2]:
            if not isinstance(d, dict):
                continue
            dname = str(d.get('name') or '').strip()
            chs = [c for c in (d.get('changes') or []) if isinstance(c, dict)]
            if not chs:
                continue
            c0 = chs[0]
            flbl = _field_label_zh(str(c0.get('field') or ''))
            b_txt = _fmt_val_zh(c0.get('before'), is_before=True)
            a_txt = _fmt_val_zh(c0.get('after'), is_before=False)
            extra_cnt = f" 等 {len(chs)} 项" if len(chs) > 1 else ''
            brief_parts.append(f"{dname}：{flbl} {b_txt}→{a_txt}{extra_cnt}")
        if brief_parts:
            summary = '；'.join(brief_parts) + (f"（共 {n} 人）" if n > 2 else '')
        else:
            summary = f"已更新 {who} 的 {cat_str}"
    return title, summary


class BusinessService:
    def __init__(self, storage: Any):
        self.storage = storage
        self.store = storage.logistics

    @staticmethod
    def _tables(conn):
        conn.execute('CREATE TABLE IF NOT EXISTS business_plans (id TEXT PRIMARY KEY, owner TEXT NOT NULL, payload TEXT NOT NULL, created_at INTEGER NOT NULL)')

    @staticmethod
    def _revision(conn) -> str:
        snapshot = {}
        for table in ('guests', 'trips', 'rooms', 'room_stays', 'transfers', 'meals'):
            snapshot[table] = [dict(r) for r in conn.execute(f'SELECT * FROM {table} ORDER BY 1')]
        snapshot['meta'] = [dict(r) for r in conn.execute("SELECT * FROM meta WHERE key NOT IN ('room_undo_stack') ORDER BY key")]
        return hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def _actor(self, account, is_admin):
        # Re-resolve real accounts at every call; revoked/disabled users cannot use old plans.
        aid = str(account.get('id') or '')
        if aid and hasattr(self.storage, 'get_lan_account_by_id'):
            fresh = self.storage.get_lan_account_by_id(aid)
            if fresh is None or not fresh.get('enabled', True):
                raise PermissionError('账号已停用或不存在')
            return fresh, str(fresh.get('role') or '') == 'admin'
        return account, is_admin

    def _read_plan(self, conn, plan_id):
        self._tables(conn)
        row = conn.execute('SELECT payload FROM business_plans WHERE id = ?', (plan_id,)).fetchone()
        if row is None:
            raise ValueError('变更计划不存在')
        return json.loads(row[0])

    def _save(self, conn, plan):
        self._tables(conn)
        conn.execute('INSERT INTO business_plans VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',
                     (plan['id'], plan['owner'], json.dumps(plan, ensure_ascii=False), plan['created_at']))

    @staticmethod
    def _public(plan):
        # Review previews intentionally omit phone/ID and arbitrary attached file contents.
        def redact(value):
            if isinstance(value, dict):
                return {k: redact(v) for k,v in value.items()}
            if isinstance(value, list):
                return [redact(v) for v in value]
            if isinstance(value, str):
                value = re.sub(r'(?<!\d)(\d{3})\d{11}(\d{3}[\dXx])(?!\d)', r'\1***********\2', value)
                return re.sub(r'(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)', r'\1****\2', value)
            return value
        pub = {k: v for k, v in plan.items() if k not in {'operations', 'revision', 'undo_snapshot', 'before_hashes'}}
        pub['can_rollback'] = bool(plan.get('undo_snapshot')) and plan.get('status') == 'applied'
        return redact(pub)

    def prepare(self, project_id: str, kind: str, data: dict, *, account: dict,
                is_admin: bool = False, notification_mode: str = 'notify', origin: str = 'human') -> dict:
        account, is_admin = self._actor(account, is_admin)
        task_meta = self.storage.get_task(project_id) if hasattr(self.storage, 'get_task') else None
        if hasattr(self.storage, 'get_task') and not task_meta:
            raise ValueError('项目不存在')
        allow_agent_new_extra = bool((task_meta or {}).get('allow_agent_new_extra_cols', False))
        if notification_mode not in {'notify', 'silent'}:
            raise ValueError('通知选项必须为 notify 或 silent')
        if kind not in {'master_upsert', 'master_remove', 'room_assign', 'room_number_sync', 'transfer_action', 'meal_update'}:
            raise ValueError('不支持的业务操作')
        if account.get('allowed_hotels') and kind in {'transfer_action','meal_update'}:
            raise PermissionError('单酒店账号不具备全局车次或餐次调配范围')
        mod = 'master' if kind.startswith('master_') else ('rooms' if kind in {'room_assign', 'room_number_sync'} else ('transfers' if kind == 'transfer_action' else 'meals'))
        action = {'master_upsert': 'master.update', 'master_remove': 'master.remove', 'room_assign': 'rooms.assign', 'room_number_sync': 'rooms.assign', 'transfer_action': 'transfers.edit', 'meal_update': 'meals.edit'}[kind]
        caps = set(capabilities(account, is_admin=is_admin)['actions'])
        proposal = mod == 'master' and not ({'master.create','master.update'} & caps) if kind == 'master_upsert' else mod == 'master' and action not in caps
        # An explicit deny is never converted into a proposal/approval bypass.
        if kind != 'master_upsert' and (account.get('action_permissions') or {}).get(action) is False:
            require(account, project_id, action, is_admin=is_admin)
        require(account, project_id, 'changes.propose' if proposal else ('master.create' if kind == 'master_upsert' and 'master.update' not in caps else action), is_admin=is_admin)
        with self.store.transaction(project_id) as conn:
            guests = {r['guest_id']: dict(r) for r in conn.execute("SELECT * FROM guests WHERE status='active'")}
            scoped_ids = set(guests)
            if account.get('allowed_hotels'):
                hotels = set(account['allowed_hotels'])
                scoped_ids = {g['guest_id'] for g in guests.values() if g.get('assigned_hotel_id') in hotels}
                scoped_ids.update(r['guest_id'] for r in conn.execute('SELECT s.guest_id,r.hotel_id FROM room_stays s JOIN rooms r ON r.room_id=s.room_id') if r['hotel_id'] in hotels)
            operations, diffs, reasons, issues, before_hashes, extra_preview = [], [], [], [], {}, {}
            if kind == 'master_upsert':
                rows = data.get('rows') or [data.get('guest', data)]
                if not isinstance(rows, list) or not 1 <= len(rows) <= 200:
                    raise ValueError('每批仅支持 1–200 行人员数据')
                for row in rows:
                    if not isinstance(row, dict) or not str(row.get('name') or '').strip():
                        raise ValueError('人员姓名必填')
                    gid = str(row.get('guest_id') or '')
                    old = guests.get(gid)
                    if gid and old is None:
                        raise ValueError('人员不在当前有效名单中，请刷新后重试')
                    if not gid:
                        matches = [g for g in guests.values() if g['name'] == row['name'] and (not row.get('dept') or g['dept'] == row['dept'])]
                        if len(matches) > 1:
                            cands = '；'.join(f"{m['name']}({m.get('dept') or '未填部门'}, guest_id={m['guest_id']})" for m in matches[:6])
                            raise ValueError(f'存在同名人员「{row["name"]}」，请指定 guest_id：{cands}')
                        if matches:
                            old = matches[0]
                            row = {**row, 'guest_id': old['guest_id']}
                    if old:
                        if old['guest_id'] not in scoped_ids:
                            raise PermissionError('该人员不在授权酒店范围')
                        require(account, project_id, 'changes.propose' if proposal else 'master.update', is_admin=is_admin)
                    if not old:
                        require(account, project_id, 'changes.propose' if proposal else 'master.create', is_admin=is_admin)
                    allowed = {'guest_id', 'name', 'dept', 'gender', 'mobile', 'id_card', 'is_staff', 'vip_level', 'diet_note', 'inviter', 'inviter_phone', 'attendance_status', 'source_note', 'extra_fields'} | {f'{p}_{s}' for p in ('arr','dep') for s in ('date','flight','time','route','remark')}
                    bad_keys = sorted(set(row) - allowed)
                    if bad_keys:
                        raise ValueError(f"含有不支持的总表字段：{', '.join(bad_keys)}；自定义列请放进 extra_fields 字典，标准字段支持：{', '.join(sorted(allowed))}")
                    changes = []
                    has_overwrite = False
                    for key, val in row.items():
                        if key == 'guest_id':
                            continue
                        if key == 'extra_fields' and isinstance(val, dict):
                            from domains.logistics import (
                                DEPRECATED_TICKET_EXTRA_KEYS,
                                DUPLICATE_CORE_EXTRA_KEYS,
                                STANDARD_TICKET_EXTRA_COLS,
                                order_master_extra_columns,
                            )
                            is_agent_req = str(origin or '').strip().lower() == 'agent'
                            cur_ec = order_master_extra_columns(self.store._load_meta_json(conn, 'master_extra_columns', []))
                            allowed_ef = set(cur_ec) | set(STANDARD_TICKET_EXTRA_COLS)
                            raw_old_ef = (old or {}).get('extra_fields_json') or (old or {}).get('extra_fields') or '{}'
                            try:
                                old_ef = json.loads(raw_old_ef) if isinstance(raw_old_ef, str) else (raw_old_ef if isinstance(raw_old_ef, dict) else {})
                            except Exception:
                                old_ef = {}
                            for ek, ev in val.items():
                                ek_s = str(ek or '').strip()
                                ev_s = str(ev or '').strip()
                                if is_agent_req and ev_s:
                                    if ek_s in DEPRECATED_TICKET_EXTRA_KEYS:
                                        raise ValueError(
                                            f"禁止写入笼统旧票务列「{ek_s}」，请改用标准 6 列：{' / '.join(STANDARD_TICKET_EXTRA_COLS)}"
                                        )
                                    if ek_s not in DUPLICATE_CORE_EXTRA_KEYS and (not allow_agent_new_extra) and ek_s not in allowed_ef:
                                        allowed_preview = '、'.join(order_master_extra_columns(list(allowed_ef)))
                                        raise ValueError(
                                            f"当前项目已锁定表头，禁止 AI 新建扩展列「{ek_s}」。允许写入的扩展列：{allowed_preview}（如需新增列请在项目设置中开启「允许 AI 自动新增扩展列」）"
                                        )
                                prev_ev = old_ef.get(ek, '')
                                if str(prev_ev or '') != str(ev or ''):
                                    ov = bool(str(prev_ev or '').strip())
                                    if ov:
                                        has_overwrite = True
                                    changes.append({'field': str(ek), 'before': prev_ev, 'after': ev, 'is_overwrite': ov})
                            continue
                        previous = (old or {}).get(key, '')
                        if key.startswith(('arr_', 'dep_')) and old:
                            prefix, suffix = key.split('_', 1)
                            tr = conn.execute('SELECT * FROM trips WHERE guest_id=? AND direction=?', (old['guest_id'], 'departure' if prefix == 'dep' else 'arrival')).fetchone()
                            col = {'date':'trip_date','flight':'transport_no','time':'trip_time','route':'route','remark':'remark'}[suffix]
                            previous = tr[col] if tr else ''
                            if suffix == 'date' and tr:
                                try:
                                    legs_raw = json.loads(tr['legs_json'] or '[]')
                                    if isinstance(legs_raw, list) and len(legs_raw) > 1:
                                        leg_ds = [str(lg.get('date') or tr['trip_date'] or '').strip() for lg in legs_raw if isinstance(lg, dict)]
                                        if len(leg_ds) > 1:
                                            previous = ' / '.join(leg_ds)
                                except Exception:
                                    pass
                        if key in {'arr_date', 'dep_date'} and ' / ' in str(previous or '') and ' / ' not in str(val or ''):
                            prev_parts = [x.strip() for x in str(previous).split('/') if x.strip()]
                            prev_primary = prev_parts[0] if key.startswith('dep_') else (prev_parts[-1] if prev_parts else '')
                            if prev_primary == str(val or '').strip():
                                continue
                        if str(previous or '') != str(val or ''):
                            ov = bool(str(previous or '').strip())
                            if ov:
                                has_overwrite = True
                            changes.append({
                                'field': key,
                                'before': '***' if key in {'mobile','id_card','inviter_phone'} else previous,
                                'after': '***' if key in {'mobile','id_card','inviter_phone'} else val,
                                'is_overwrite': ov,
                            })
                    if changes:
                        diffs.append({
                            'guest_id': row.get('guest_id',''),
                            'name': row['name'],
                            'is_new': old is None,
                            'has_overwrite': has_overwrite,
                            'changes': changes,
                        })
                        if old and old.get('guest_id'):
                            before_hashes[str(old['guest_id'])] = _guest_row_hash(dict(old))
                        operations.append({'kind': kind, 'data': row})
                if len(rows) > 20:
                    reasons.append('大批量总表变更')
                if any(r.get('attendance_status') == 'cancelled' for r in rows):
                    reasons.append('未成行并释放关联安排')
            elif kind == 'master_remove':
                gids = data.get('guest_ids') or [data.get('guest_id')]
                if not isinstance(gids, list) or not 1 <= len(gids) <= 100 or len(set(gids)) != len(gids):
                    raise ValueError('请选择 1–100 位不重复人员')
                all_transfers = [dict(r) for r in conn.execute('SELECT transfer_id, slots_json FROM transfers').fetchall()]
                all_meals = [dict(r) for r in conn.execute('SELECT meal_id, slots_json FROM meals').fetchall()]
                overrides_map = self.store._load_meta_json(conn, 'transfer_guest_overrides', {}) or {}
                for gid in gids:
                    if gid not in guests:
                        raise ValueError('人员不在当前有效名单中')
                    if gid not in scoped_ids:
                        raise PermissionError('该人员不在授权酒店范围')
                    g = guests[gid]
                    before_hashes[str(gid)] = _guest_row_hash(dict(g))
                    tr_cnt = sum(1 for v in all_transfers if any(s.get('guest_id') == gid for s in _normalize_slots(v.get('slots_json'))))
                    tr_cnt += sum(1 for k in overrides_map if isinstance(k, str) and k.endswith('::' + gid))
                    ml_cnt = sum(1 for m in all_meals if any(s.get('guest_id') == gid for s in _normalize_slots(m.get('slots_json'))))
                    counts = {
                        'trips': conn.execute('SELECT COUNT(*) FROM trips WHERE guest_id=?', (gid,)).fetchone()[0],
                        'room_stays': conn.execute("SELECT COUNT(*) FROM room_stays WHERE guest_id=? AND status!='cancelled'", (gid,)).fetchone()[0],
                        'transfers': tr_cnt,
                        'meals': ml_cnt,
                    }
                    diffs.append({'guest_id':gid,'name':g['name'],'dept':g.get('dept',''),'changes':[{'field':'在册状态','before':'在册','after':'已移出'}], 'impact':counts})
                    rm_reason = str(data.get('reason') or '').strip()
                    operations.append({'kind': kind, 'data': {'guest_id':gid, 'name':g['name'], 'reason':rm_reason}})
                reasons.append('移出人员并释放行程、住宿、接送及餐食')
            elif kind == 'room_assign':
                operations, diffs, reasons, issues = self._plan_rooms(conn, {**data, '_project_id': project_id}, account, is_admin)
            elif kind == 'room_number_sync':
                operations, diffs, reasons, issues, extra_preview = plan_room_number_sync(
                    self.store, conn, data, account=account, is_admin=is_admin
                )
            elif kind == 'transfer_action':
                if data.get('action') not in {'save_block_plan','set_guest_override','batch_guest_override'}:
                    raise ValueError('Agent 仅可操作派车方案及人员安排；车队删除等须人工维护')
                operations = [{'kind': kind, 'data': data}]
                reasons.append('派车方案需人工核对车辆容量、时间及司机安排')
                diffs = [{'name':'接送安排', 'changes':[{'field':data['action'], 'before':'当前方案','after':data.get('payload',{})}]}]
            else:
                mid = str(data.get('meal_id') or '')
                meal = conn.execute('SELECT * FROM meals WHERE meal_id=?', (mid,)).fetchone()
                gids = data.get('guest_ids') or []
                if not meal or not isinstance(gids, list) or not gids or any(g not in guests for g in gids):
                    raise ValueError('餐次或人员无效')
                if any(guests[g].get('attendance_status') == 'cancelled' for g in gids):
                    raise ValueError('未成行人员不可分配餐食')
                if meal['meal_date']:
                    trips = [dict(r) for r in conn.execute('SELECT * FROM trips')]
                    windows, _ = self.store._compute_guest_trip_windows(list(guests.values()),trips,[])
                    for gid in gids:
                        w = windows[gid]
                        if not w.get('has_trip_dates') or not w['check_in'] <= meal['meal_date'] <= w['check_out']:
                            raise ValueError('餐次日期不在明确参会行程范围内')
                for other in conn.execute('SELECT * FROM meals WHERE meal_date=? AND meal_slot=? AND meal_id!=?',(meal['meal_date'],meal['meal_slot'],mid)):
                    if set(gids) & {s.get('guest_id') for s in _normalize_slots(other['slots_json'])}:
                        raise ValueError('同餐次人员已安排在另一桌，请先调整原安排')
                slots = _normalize_slots(meal['slots_json'])
                merged = slots + [{'type':'guest','guest_id':g} for g in dict.fromkeys(gids) if not any(s.get('guest_id') == g for s in slots)]
                if len(merged) > int(meal['capacity'] or 10):
                    raise ValueError('该桌容量不足')
                before_hashes[str(mid)] = _guest_row_hash(dict(meal))
                operations = [{'kind':kind, 'data':{'meal_id':mid,'slots':merged}}]
                diffs = [{'name':str(meal['table_no'] or mid),'changes':[{'field':'增加席位','before':len(slots),'after':len(merged)}]}]
            if kind == 'master_upsert' and operations and all(not op['data'].get('guest_id') for op in operations):
                action = 'master.create'
            if proposal:
                reasons.append('总表负责人确认后生效')
            if issues:
                for _iss in issues:
                    if isinstance(_iss, str):
                        reasons.append(_iss)
                    elif isinstance(_iss, dict):
                        _msg = str(_iss.get('reason') or _iss.get('message') or '').strip()
                        if _msg:
                            reasons.append(_msg)
            origin_mod = ''
            if not is_admin:
                perms_map = account.get('permissions') or {}
                for cand_m in ('rooms', 'transfers', 'meals', 'trips'):
                    if perms_map.get(cand_m) == 'edit' and perms_map.get('master') != 'edit':
                        origin_mod = cand_m
                        break
            if kind == 'master_remove':
                act_type = 'remove'
                imp_tier = 'high'
            elif kind == 'master_upsert':
                if any((op.get('data') or {}).get('attendance_status') == 'cancelled' for op in operations):
                    act_type = 'remove'
                    imp_tier = 'high'
                elif diffs and all(isinstance(df, dict) and df.get('is_new') for df in diffs):
                    act_type = 'add'
                    imp_tier = 'medium'
                else:
                    act_type = 'update'
                    trip_or_sched_keys = {'arr_date','arr_flight','arr_time','arr_route','dep_date','dep_flight','dep_time','dep_route','diet_note','attendance_status'}
                    has_sched_change = any(
                        c.get('field') in trip_or_sched_keys
                        for df in diffs if isinstance(df, dict)
                        for c in (df.get('changes') or [])
                    )
                    imp_tier = 'medium' if has_sched_change else 'fyi'
            elif kind in {'room_assign', 'room_number_sync'}:
                act_type = 'room'
                imp_tier = 'medium'
            elif kind == 'transfer_action':
                act_type = 'transfer'
                imp_tier = 'medium'
            else:
                act_type = 'meal'
                imp_tier = 'medium'
            plan = {'id': 'bp_'+secrets.token_hex(10), 'project_id':project_id,
                    'owner':str(account.get('id') or 'local_admin'), 'proposer_name':str(account.get('display_name') or account.get('username') or '本机管理员'),
                    'kind':kind,'module':mod,'action':action,'action_type':act_type,'impact_tier':imp_tier,'origin_module':origin_mod,
                    'status':'pending','requires_review':bool(reasons),
                    'review_reasons':reasons,'issues':issues,'diffs':diffs,'operations':operations,
                    'revision':self._revision(conn),'before_hashes':before_hashes,'notification_mode':notification_mode,'origin':origin,
                    'overwrite_count': sum(1 for df in diffs if isinstance(df, dict) and df.get('has_overwrite')), 'expires_at': 0, 'created_at':int(time.time()),'updated_at':int(time.time()),'results':[]}
            if extra_preview:
                plan['preview_meta'] = extra_preview
            self._save(conn, plan)
        return self._public(plan)

    def _plan_rooms(self, conn, data, account, is_admin):
        guests = {g['guest_id']:dict(g) for g in conn.execute("SELECT * FROM guests WHERE status='active' AND attendance_status!='cancelled'")}
        rooms = [dict(r) for r in conn.execute('SELECT * FROM rooms ORDER BY hotel_id, room_no')]
        trips = [dict(r) for r in conn.execute('SELECT * FROM trips')]
        stays = [dict(r) for r in conn.execute("SELECT * FROM room_stays WHERE status!='cancelled'")]
        windows, _ = self.store._compute_guest_trip_windows(list(guests.values()), trips, stays)
        gids = data.get('guest_ids') or list(guests)
        if not isinstance(gids, list) or not 1 <= len(gids) <= 200 or len(set(gids)) != len(gids):
            raise ValueError('请选择 1–200 位不重复人员')
        allowed_hotels = set(account.get('allowed_hotels') or [])
        operations, diffs, reasons, issues = [], [], [], []
        if len(gids) > 20:
            reasons.append('大批量住宿安排')
        virtual = list(stays)
        requested_pairs = data.get('cohabit_groups') or []
        hotel_config = {h['id']:h for h in self.store._load_meta_json(conn, 'hotels_config', [])}
        gid_set = set(gids)
        batch_name_to_gids: dict[str, list[str]] = {}
        for gid in gids:
            g_obj = guests.get(gid)
            if g_obj:
                nm = str(g_obj.get('name') or '').strip()
                if nm:
                    batch_name_to_gids.setdefault(nm, []).append(gid)
        pair_index = {}
        for raw_group in requested_pairs:
            if not isinstance(raw_group, list) or len(raw_group) != 2:
                raise ValueError('同住组合必须明确指定两位本批人员')
            group: list[str] = []
            for token in raw_group:
                tok = str(token or '').strip()
                if tok in gid_set:
                    group.append(tok)
                else:
                    matched_ids = batch_name_to_gids.get(tok) or []
                    if len(matched_ids) == 1:
                        group.append(matched_ids[0])
                    elif len(matched_ids) > 1:
                        raise ValueError(f'同住组合中的姓名「{tok}」在本批存在重名，请改传 guest_id')
                    else:
                        raise ValueError('同住组合必须明确指定两位本批人员')
            if len(set(group)) != 2:
                raise ValueError('同住组合必须明确指定两位本批人员')
            require(account, str(data.get('_project_id') or ''), 'changes.propose', is_admin=is_admin)
            reasons.append('夫妻/家属同住需人工确认具体人员及日期')
            for gid in group:
                pair_index[gid] = group
        assigned_pair_rooms = {}
        for gid in gids:
            if gid not in guests:
                raise ValueError('名单中存在无效人员')
            g = guests[gid]
            if not g.get('gender'):
                reasons.append(f"{g['name']} 性别信息缺失，需人工核对同住安排")
            w = windows[gid]
            ci = str(data.get('check_in') or w['check_in'])
            co = str(data.get('check_out') or w['check_out'])
            try:
                span = (date.fromisoformat(co)-date.fromisoformat(ci)).days
            except (ValueError, TypeError):
                raise ValueError('入住、退房日期无效')
            if not 1 <= span <= 90:
                raise ValueError('住宿期应为 1–90 晚')
            travel_dates = {t['direction']: t.get('trip_date') for t in trips if t['guest_id'] == gid}
            if not ((data.get('check_in') or travel_dates.get('arrival')) and (data.get('check_out') or travel_dates.get('departure'))):
                issues.append(f"{g['name']} 缺少明确住宿日期")
                continue
            hid = str((data.get('hotel_by_guest') or {}).get(gid) or data.get('staff_hotel_id' if g['is_staff'] else 'client_hotel_id') or data.get('hotel_id') or g.get('assigned_hotel_id') or '')
            if allowed_hotels and hid not in allowed_hotels:
                raise PermissionError('超出授权酒店范围，请指定本账号可调配的酒店')
            room_type = str((data.get('room_type_by_guest') or {}).get(gid) or data.get('room_type') or '')
            existing = [s for s in stays if s['guest_id'] == gid]
            if any(s['room_id'] not in {r['room_id'] for r in rooms if not allowed_hotels or r['hotel_id'] in allowed_hotels} for s in existing):
                raise PermissionError('人员在其他酒店有住宿段，需跨酒店负责人处理')
            if existing:
                require(account, str(data.get('_project_id') or ''), 'rooms.move', is_admin=is_admin)
                reasons.append(f"调整 {g['name']} 已有住宿安排")
            pair = pair_index.get(gid)
            pair_key = '|'.join(sorted(pair)) if pair else ''
            candidates = [r for r in rooms if not int(r.get('locked') or 0) and r.get('room_no') and (not hid or r['hotel_id']==hid) and (not room_type or room_type in {r['room_type'], r.get('room_type_id')}) and (not allowed_hotels or r['hotel_id'] in allowed_hotels)]
            if pair_key in assigned_pair_rooms:
                candidates = [r for r in candidates if r['room_id'] == assigned_pair_rooms[pair_key]]
            chosen = None
            for rm in candidates:
                h = hotel_config.get(rm['hotel_id'], {})
                if (h.get('active_from') and ci < h['active_from']) or (h.get('active_to') and co > (date.fromisoformat(h['active_to']) + timedelta(days=1)).isoformat()):
                    continue
                if set(_iter_iso_dates(ci,co)) & self.store._get_closed_days_for_room(conn,rm['room_id']):
                    continue
                cap = int(rm['capacity'] or 2)+int(rm.get('extra_cap') or 0)
                occupied = [s for s in virtual if s['guest_id'] != gid and s['room_id']==rm['room_id'] and s['check_in']<co and ci<s['check_out']]
                ph = sum(s['type']=='placeholder' for s in _normalize_slots(rm['slots_json']))
                if any(sum(s['check_in']<=day<s['check_out'] for s in occupied)+ph+1 > cap for day in _iter_iso_dates(ci,co)):
                    continue
                if pair and cap < 2:
                    continue
                if any((guests.get(s['guest_id']) or {}).get('gender') and g['gender'] and guests[s['guest_id']]['gender'] != g['gender'] and (not pair or s['guest_id'] not in pair) for s in occupied):
                    continue
                if pair and any(s['guest_id'] not in pair for s in occupied):
                    continue
                chosen = rm
                break
            if chosen is None:
                issues.append(f"{g['name']} 无全住宿期可用的授权房间（{ci} 至 {co}）")
                continue
            rid = chosen['room_id']
            if pair_key:
                assigned_pair_rooms[pair_key] = rid
            virtual = [s for s in virtual if s['guest_id'] != gid]
            virtual.append({'guest_id':gid,'room_id':rid,'check_in':ci,'check_out':co})
            operations.append({'kind':'room_assign','data':{'guest_id':gid,'room_id':rid,'hotel_id':chosen['hotel_id'],'check_in':ci,'check_out':co,'pair':pair or []}})
            diffs.append({'guest_id':gid,'name':g['name'],'changes':[{'field':'住宿安排','before':[{'room_id':s['room_id'],'check_in':s['check_in'],'check_out':s['check_out']} for s in existing], 'after':{'hotel':chosen['hotel_name'],'room':chosen['room_no'],'check_in':ci,'check_out':co}}]})
        # An unresolved batch never commits a misleading partial plan.
        return operations, diffs, list(dict.fromkeys(reasons)), issues

    def execute(self, project_id: str, plan_id: str, *, account: dict, is_admin=False,
                human_review=False, reject=False) -> dict:
        account, is_admin = self._actor(account, is_admin)
        with self.store.transaction(project_id) as conn:
            plan = self._read_plan(conn, plan_id)
            if not human_review and plan['requires_review'] and plan['status'] == 'pending':
                if str(account.get('id') or 'local_admin') != plan['owner']:
                    raise PermissionError('只能执行自己的计划')
                require(account, project_id, 'changes.propose' if plan['module'] == 'master' and plan['action'] not in capabilities(account, is_admin=is_admin)['actions'] else plan['action'], is_admin=is_admin)
                return {**self._public(plan), 'needs_review': True}
            require(account, project_id, plan['action'], is_admin=is_admin)
            if plan['kind'] == 'room_assign' and any('已有住宿安排' in reason for reason in plan['review_reasons']):
                require(account, project_id, 'rooms.move', is_admin=is_admin)
            if human_review and plan['module'] == 'master':
                require(account, project_id, 'master.approve', is_admin=is_admin)
            if any(op['data'].get('pair') for op in plan['operations']):
                require(account, project_id, 'rooms.exception', is_admin=is_admin)
            if any(op['kind'] == 'master_upsert' and not op['data'].get('guest_id') for op in plan['operations']):
                require(account, project_id, 'master.create', is_admin=is_admin)
            if not human_review and str(account.get('id') or 'local_admin') != plan['owner']:
                raise PermissionError('只能执行自己的计划')
            if plan['status'] in {'applied','rejected','rolled_back'}:
                return self._public(plan)
            if reject:
                if not human_review:
                    raise PermissionError('仅人工审核可驳回')
                plan['status']='rejected'
            else:
                if plan['issues']:
                    raise ValueError('存在未解决问题，请修改条件后重新规划：'+'；'.join(str(x.get('reason') or x.get('message') or x) if isinstance(x, dict) else str(x) for x in plan['issues'][:4]))
                if plan['requires_review'] and not human_review:
                    return {**self._public(plan), 'needs_review':True}
                if self._revision(conn) != plan['revision']:
                    expected_hashes = plan.get('before_hashes') or {}
                    if plan['kind'] == 'master_upsert':
                        if not expected_hashes and any(op['data'].get('guest_id') for op in plan['operations']):
                            raise ValueError('业务数据已变化，此计划已过期，请重新预检')
                        for op in plan['operations']:
                            gid_chk = str(op['data'].get('guest_id') or '')
                            if gid_chk:
                                cur_row = conn.execute('SELECT * FROM guests WHERE guest_id=?', (gid_chk,)).fetchone()
                                cur_hash = _guest_row_hash(dict(cur_row) if cur_row is not None else None)
                                if expected_hashes.get(gid_chk) != cur_hash:
                                    gname = str(op['data'].get('name') or (dict(cur_row).get('name') if cur_row else gid_chk))
                                    raise ValueError(f'人员「{gname}」在预览后已被他人修改，此计划已过期（为防脏写已拦截），请重新预览')
                    elif plan['kind'] == 'master_remove':
                        for op in plan['operations']:
                            gid_chk = str(op['data'].get('guest_id') or '')
                            if gid_chk:
                                cur_row = conn.execute('SELECT * FROM guests WHERE guest_id=?', (gid_chk,)).fetchone()
                                gname = str(op['data'].get('name') or (dict(cur_row).get('name') if cur_row else gid_chk))
                                if cur_row is None or cur_row['status'] != 'active':
                                    raise ValueError(f'人员「{gname}」已被移出，此计划已过期')
                                if expected_hashes.get(gid_chk) and expected_hashes.get(gid_chk) != _guest_row_hash(dict(cur_row)):
                                    raise ValueError(f'人员「{gname}」在预览后已被他人修改，此计划已过期，请重新预览')
                    elif plan['kind'] == 'meal_update':
                        for op in plan['operations']:
                            mid_chk = str(op['data'].get('meal_id') or '')
                            if mid_chk and expected_hashes.get(mid_chk):
                                cur_m = conn.execute('SELECT * FROM meals WHERE meal_id=?', (mid_chk,)).fetchone()
                                if cur_m is None or expected_hashes.get(mid_chk) != _guest_row_hash(dict(cur_m)):
                                    raise ValueError('该餐桌安排在预览后已被他人修改，此计划已过期，请重新预览')
                    elif plan['kind'] == 'transfer_action':
                        pass
                    else:
                        raise ValueError('业务数据已变化，此计划已过期，请重新预检')
                results=[]
                undo_snapshot=[]
                before_guard = self.store._room_guard_state(conn)
                # Authorize pairing only via the trusted human review endpoint.
                if plan['kind'] == 'room_number_sync':
                    require(account, project_id, 'rooms.assign', is_admin=is_admin)
                    sync_results, sync_snap = execute_room_number_sync(
                        self.store,
                        conn,
                        project_id,
                        plan['operations'],
                        account=account,
                        is_admin=is_admin,
                    )
                    results.extend(sync_results)
                    undo_snapshot.extend(sync_snap)
                for op in ([] if plan['kind'] == 'room_number_sync' else plan['operations']):
                    d=op['data']
                    if op['kind']=='room_assign' and d.get('pair'):
                        key=self.store._mixed_pair_key(d['room_id'],d['pair'])
                        aps=self.store._load_meta_json(conn,'mixed_gender_approvals',{})
                        aps[key]={'guest_ids':sorted(d['pair']),'room_id':d['room_id'],'check_in':d['check_in'],'check_out':d['check_out'],'approved_by':account.get('id','local_admin'),'approved_at':_now_iso(),'note':'人工审核同住计划'}
                        self.store._save_meta_json(conn,'mixed_gender_approvals',aps)
                for op in ([] if plan['kind'] == 'room_number_sync' else plan['operations']):
                    d=op['data']
                    if op['kind']=='master_upsert':
                        old = conn.execute('SELECT * FROM guests WHERE guest_id=?',(d.get('guest_id',''),)).fetchone()
                        before_row = dict(old) if old is not None else None
                        old_trips=[dict(r) for r in conn.execute('SELECT * FROM trips WHERE guest_id=?',(d.get('guest_id',''),))]
                        task_meta_exec = self.storage.get_task(project_id) if hasattr(self.storage, 'get_task') else None
                        allow_new_ec_exec = bool((task_meta_exec or {}).get('allow_agent_new_extra_cols', False))
                        r=self.store.upsert_master_guest(
                            project_id,
                            d,
                            actor=plan['proposer_name'],
                            origin=str(plan.get('origin') or 'human'),
                            allow_new_extra_cols=allow_new_ec_exec,
                        )
                        authority=self.store._load_meta_json(conn,'online_master_authority',{})
                        authority[r['guest_id']]='active'
                        self.store._save_meta_json(conn,'online_master_authority',authority)
                        r['effects']=self._sync_trip_effects(conn,project_id,r['guest_id'],old_trips,d)
                        if d.get('attendance_status') == 'cancelled':
                            self._clear_meal_slots(conn, r['guest_id'])
                        after_row_q = conn.execute('SELECT * FROM guests WHERE guest_id=?',(r['guest_id'],)).fetchone()
                        undo_snapshot.append({
                            'guest_id': r['guest_id'],
                            'name': str(d.get('name') or (before_row or {}).get('name') or ''),
                            'created': before_row is None,
                            'before_row': before_row,
                            'after_hash': _guest_row_hash(dict(after_row_q) if after_row_q is not None else None),
                        })
                    elif op['kind']=='master_remove':
                        gid=d['guest_id']
                        before_g = conn.execute('SELECT * FROM guests WHERE guest_id=?', (gid,)).fetchone()
                        before_row = dict(before_g) if before_g is not None else None
                        before_trips = [dict(t) for t in conn.execute('SELECT * FROM trips WHERE guest_id=?', (gid,)).fetchall()]
                        authority=self.store._load_meta_json(conn,'online_master_authority',{})
                        authority[gid]='archived'
                        self.store._save_meta_json(conn,'online_master_authority',authority)
                        # Preserve protected historical stays, clear current allocations.
                        trip_cnt_before = sum(1 for t in before_trips if t.get('status') != 'cancelled')
                        released=self.store._release_guest_unsealed_assignments_conn(conn,gid,_now_iso())
                        cleared_meals = self._clear_meal_slots(conn, gid)
                        rm_reason = str(d.get('reason') or '').strip()
                        if rm_reason:
                            raw_ef = (before_row or {}).get('extra_fields_json') or '{}'
                            try:
                                ef_obj = json.loads(raw_ef) if isinstance(raw_ef, str) else (dict(raw_ef) if isinstance(raw_ef, dict) else {})
                            except Exception:
                                ef_obj = {}
                            if not isinstance(ef_obj, dict):
                                ef_obj = {}
                            ef_obj['移出原因'] = rm_reason
                            conn.execute(
                                "UPDATE guests SET status='archived', attendance_status='cancelled', assigned_hotel_id='', extra_fields_json=?, updated_at=? WHERE guest_id=?",
                                (json.dumps(ef_obj, ensure_ascii=False), _now_iso(), gid),
                            )
                        else:
                            conn.execute("UPDATE guests SET status='archived', attendance_status='cancelled', assigned_hotel_id='', updated_at=? WHERE guest_id=?",(_now_iso(),gid))
                        conn.execute("UPDATE trips SET status='cancelled', updated_at=? WHERE guest_id=?",(_now_iso(),gid))
                        after_g = conn.execute('SELECT * FROM guests WHERE guest_id=?', (gid,)).fetchone()
                        undo_snapshot.append({
                            'guest_id': gid,
                            'name': str(d.get('name') or (before_row or {}).get('name') or ''),
                            'removed': True,
                            'before_row': before_row,
                            'before_trips': before_trips,
                            'after_hash': _guest_row_hash(dict(after_g) if after_g is not None else None),
                        })
                        r={'guest_id':gid,'archived':True,'released_transfers':released[0],'released_rooms':released[1],'released_meals':cleared_meals,'cancelled_trips':trip_cnt_before}
                    elif op['kind']=='room_assign':
                        require(account,project_id,'rooms.assign',is_admin=is_admin)
                        if account.get('allowed_hotels') and d['hotel_id'] not in account['allowed_hotels']:
                            raise PermissionError('酒店权限已变化')
                        # Exact planned interval; do not let legacy movement infer different dates.
                        for s in conn.execute('SELECT * FROM room_stays WHERE guest_id=?',(d['guest_id'],)).fetchall():
                            if set(_iter_iso_dates(s['check_in'],s['check_out'])) & self.store._get_closed_days_for_room(conn,s['room_id']):
                                raise ValueError('存在封账住宿，不可自动移动')
                            conn.execute('DELETE FROM room_stays WHERE stay_id=?',(s['stay_id'],))
                            self.store._sync_room_slots_from_stays(conn,s['room_id'],_now_iso())
                        r=self.store.room_action(project_id,'place_guest_stay',{k:v for k,v in d.items() if k not in {'pair','hotel_id'}})
                        conn.execute('UPDATE guests SET assigned_hotel_id=?, updated_at=? WHERE guest_id=?',(d['hotel_id'],_now_iso(),d['guest_id']))
                    elif op['kind']=='transfer_action':
                        r=self.store.transfer_action(project_id,d['action'],d.get('payload') or {})
                    else:
                        conn.execute('UPDATE meals SET slots_json=?,updated_at=? WHERE meal_id=?',(json.dumps(d['slots']),_now_iso(),d['meal_id']))
                        r={'meal_id':d['meal_id'],'count':len(d['slots'])}
                    results.append(r)
                after_guard = self.store._room_guard_state(conn)
                if any(k not in before_guard or value[0] > before_guard[k][0] for k,value in after_guard.items()):
                    raise ValueError('变更未保存：会产生新的容量、重复分房或同住冲突，请调整安排后重新预检')
                plan['results']=results
                if undo_snapshot:
                    plan['undo_snapshot']=undo_snapshot
                cnt_row = conn.execute(
                    "SELECT COUNT(*) AS total_active, SUM(CASE WHEN is_staff=1 THEN 1 ELSE 0 END) AS staff_count FROM guests WHERE status='active'"
                ).fetchone()
                tot_act = int((cnt_row['total_active'] if cnt_row else 0) or 0)
                stf_cnt = int((cnt_row['staff_count'] if cnt_row else 0) or 0)
                plan['board_counts'] = {
                    'total_active': tot_act,
                    'staff_count': stf_cnt,
                    'guest_count': max(0, tot_act - stf_cnt),
                }
                plan['status']='applied'
            plan['reviewed_by']=str(account.get('id') or 'local_admin') if human_review else ''
            plan['updated_at']=int(time.time())
            if plan['notification_mode'] == 'notify' and plan['status'] == 'applied':
                fups, m_modes, m_details, calc_tier = self._compute_plan_followups(plan)
                plan['followups'] = fups
                plan['module_modes'] = m_modes
                plan['module_details'] = m_details
                if calc_tier:
                    plan['impact_tier'] = calc_tier
            else:
                plan['followups'] = {}
                plan['module_modes'] = {}
                plan['module_details'] = {}
            self._save(conn,plan)
            return self._public(plan)

    @staticmethod
    def _clear_meal_slots(conn, gid):
        cleared = 0
        for meal in conn.execute('SELECT meal_id,slots_json FROM meals').fetchall():
            orig = _normalize_slots(meal['slots_json'])
            slots = [s for s in orig if s.get('guest_id') != gid]
            if len(slots) != len(orig):
                cleared += (len(orig) - len(slots))
                conn.execute('UPDATE meals SET slots_json=?,updated_at=? WHERE meal_id=?',
                             (json.dumps(slots), _now_iso(), meal['meal_id']))
        return cleared

    def _sync_trip_effects(self,conn,pid,gid,old_trips,patch):
        effects=[]
        for prefix,direction,edge in [('arr','arrival','check_in'),('dep','departure','check_out')]:
            changed_fields = {'date':'trip_date','flight':'transport_no','time':'trip_time','route':'route'}
            old_trip = next((t for t in old_trips if t['direction'] == direction), {})
            if not any(f'{prefix}_{key}' in patch and str(patch[f'{prefix}_{key}'] or '') != str(old_trip.get(column) or '') for key,column in changed_fields.items()):
                continue
            old=next((t.get('trip_date') for t in old_trips if t['direction']==direction),'')
            new=patch.get(f'{prefix}_date', old)
            for s in (conn.execute('SELECT * FROM room_stays WHERE guest_id=?',(gid,)).fetchall() if old and new and old != new else []):
                if s[edge]!=old:
                    effects.append('人工特殊住宿期保持，需核对新行程')
                    continue
                ci=new if edge=='check_in' else s['check_in']
                co=new if edge=='check_out' else s['check_out']
                # Savepoint preserves authoritative trip changes when resources cannot fit.
                conn.execute('SAVEPOINT trip_stay')
                try:
                    self.store.room_action(pid,'update_stay_dates',{'stay_id':s['stay_id'],'check_in':ci,'check_out':co})
                    effects.append('住宿日期已按行程同步')
                    conn.execute('RELEASE trip_stay')
                except ValueError as exc:
                    conn.execute('ROLLBACK TO trip_stay')
                    conn.execute('RELEASE trip_stay')
                    message = '行程已更新，住宿需处理：'+str(exc)
                    effects.append(message)
                    alerts = self.store._load_meta_json(conn,'master_sync_alerts',[])
                    guest = conn.execute('SELECT name,dept FROM guests WHERE guest_id=?',(gid,)).fetchone()
                    alerts.append({'id':'effect_'+secrets.token_hex(6),'kind':'resource_conflict','guest_id':gid,'direction':direction,'name':guest['name'],'dept':guest['dept'],'old_val':old,'new_val':new,'summary':message,'created_at':_now_iso(),'resolved':False})
                    self.store._save_meta_json(conn,'master_sync_alerts',alerts[-200:])
            # Vehicle overrides tied to an old trip block are no longer valid.
            overrides=self.store._load_meta_json(conn,'transfer_guest_overrides',{})
            if isinstance(overrides,dict):
                self.store._save_meta_json(conn,'transfer_guest_overrides',{k:v for k,v in overrides.items() if not k.endswith('::'+gid)})
            # Legacy fixed vehicle seats cannot silently survive a travel change.
            for vehicle in conn.execute('SELECT transfer_id,slots_json FROM transfers').fetchall():
                slots = [s for s in _normalize_slots(vehicle['slots_json']) if s.get('guest_id') != gid]
                conn.execute('UPDATE transfers SET slots_json=?,updated_at=? WHERE transfer_id=?',
                             (json.dumps(slots), _now_iso(), vehicle['transfer_id']))
            actual = {r['direction']:r['trip_date'] for r in conn.execute('SELECT * FROM trips WHERE guest_id=?',(gid,))}
            for meal in conn.execute('SELECT * FROM meals').fetchall():
                day = meal['meal_date']
                if day and ((actual.get('arrival') and day < actual['arrival']) or (actual.get('departure') and day > actual['departure'])):
                    slots = [s for s in _normalize_slots(meal['slots_json']) if s.get('guest_id') != gid]
                    conn.execute('UPDATE meals SET slots_json=?,updated_at=? WHERE meal_id=?',(json.dumps(slots),_now_iso(),meal['meal_id']))
            effects.append('已清理旧接送安排及行程外餐位；新增餐次和具体车次仍需安排')
        return effects

    @staticmethod
    def _compute_plan_followups(plan: dict) -> tuple[dict, dict, dict, str]:
        kind = plan.get('kind') or ''
        diffs = plan.get('diffs') or []
        results = plan.get('results') or []
        origin_mod = str(plan.get('origin_module') or '')
        modes: dict[str, str] = {}
        details: dict[str, str] = {}
        tier = str(plan.get('impact_tier') or 'medium')

        if kind == 'master_remove':
            rel_rooms = sum(int(r.get('released_rooms') or 0) for r in results if isinstance(r, dict))
            rel_tr = sum(int(r.get('released_transfers') or 0) for r in results if isinstance(r, dict))
            rel_meals = sum(int(r.get('released_meals') or 0) for r in results if isinstance(r, dict))
            cn_trips = sum(int(r.get('cancelled_trips') or 0) for r in results if isinstance(r, dict))
            if cn_trips > 0:
                modes['trips'] = 'fyi'
                details['trips'] = f'已自动取消 {cn_trips} 条行程记录'
            if rel_tr > 0:
                modes['transfers'] = 'execute'
                details['transfers'] = f'已释放 {rel_tr} 趟接送席位，请核对空座/派车'
            elif cn_trips > 0:
                modes['transfers'] = 'fyi'
                details['transfers'] = '人员已移出，原行程未绑固定车辆'
            if rel_rooms > 0:
                modes['rooms'] = 'execute'
                details['rooms'] = f'已释放 {rel_rooms} 间未封账住宿，请核对空房'
            if rel_meals > 0:
                modes['meals'] = 'execute'
                details['meals'] = f'已释放 {rel_meals} 个餐食席位，请核对桌次'
            if not modes:
                modes['trips'] = 'fyi'
                details['trips'] = '人员已移出名单（无已排期住宿/接送/餐食）'
            tier = 'high' if (rel_rooms or rel_tr or rel_meals) else 'medium'
        elif kind == 'master_upsert':
            all_fields = {
                str(c.get('field') or '')
                for df in diffs if isinstance(df, dict)
                for c in (df.get('changes') or [])
            }
            all_effects = [
                str(e) for r in results if isinstance(r, dict)
                for e in (r.get('effects') or [])
            ]
            is_cancel = any(
                (op.get('data') or {}).get('attendance_status') == 'cancelled'
                for op in (plan.get('operations') or [])
            )
            is_all_new = bool(diffs) and all(isinstance(df, dict) and df.get('is_new') for df in diffs)
            has_room_conflict = any('住宿需处理' in e or '特殊住宿期保持' in e for e in all_effects)
            trip_fields = {'arr_date','arr_flight','arr_time','arr_route','dep_date','dep_flight','dep_time','dep_route'}
            if is_cancel:
                tier = 'high'
                modes['trips'] = 'fyi'
                details['trips'] = '人员已标记未成行'
                modes['transfers'] = 'execute'
                details['transfers'] = '未成行，请核对接送安排并取消派车'
                modes['rooms'] = 'execute'
                details['rooms'] = '未成行，请核对并释放未封账排房'
                modes['meals'] = 'execute'
                details['meals'] = '已自动清理餐位，请核对桌次'
            elif is_all_new:
                has_trip = bool(all_fields & trip_fields)
                tier = 'medium' if has_trip else 'fyi'
                modes['trips'] = 'fyi' if has_trip else 'fyi'
                details['trips'] = f'新增 {len(diffs)} 位人员' + ('（含行程信息）' if has_trip else '（暂未填行程）')
                if has_trip:
                    modes['transfers'] = 'execute'
                    details['transfers'] = f'新增 {len(diffs)} 人行程，请安排接送机'
                    modes['rooms'] = 'execute'
                    details['rooms'] = f'新增 {len(diffs)} 人，请安排住宿房间'
                    modes['meals'] = 'execute'
                    details['meals'] = f'新增 {len(diffs)} 人，请安排餐食桌次'
            elif all_fields & trip_fields:
                tier = 'high' if has_room_conflict else 'medium'
                modes['trips'] = 'fyi'
                details['trips'] = '行程时刻/日期已同步更新'
                modes['transfers'] = 'execute'
                details['transfers'] = '旧接送安排已清理，请按新行程重新派车'
                if any(f in all_fields for f in ('arr_date', 'dep_date')) or has_room_conflict:
                    modes['rooms'] = 'execute'
                    details['rooms'] = next((e for e in all_effects if '住宿' in e), '入住/退房日期变动，请核对房间排期')
                if any(f in all_fields for f in ('arr_date', 'dep_date')):
                    modes['meals'] = 'execute'
                    details['meals'] = '行程日期变动，已清理超期餐位，请核对新增餐次'
            elif 'diet_note' in all_fields:
                tier = 'medium'
                modes['meals'] = 'execute'
                details['meals'] = '饮食忌口备注已更新，请核对餐食安排'
            else:
                tier = 'fyi'
                modes['trips'] = 'fyi'
                details['trips'] = '基础档案字段已更新，无需调整排期'
        elif kind in {'room_assign', 'room_number_sync'}:
            tier = 'medium'
            modes['rooms'] = 'fyi'
            details['rooms'] = f'已完成 {len(diffs)} 项真实房号/排房同步'
        elif kind == 'transfer_action':
            tier = 'medium'
            modes['transfers'] = 'fyi'
            details['transfers'] = '派车方案已更新'
        elif kind == 'meal_update':
            tier = 'medium'
            modes['meals'] = 'fyi'
            details['meals'] = '餐食桌次已更新'

        if origin_mod and origin_mod in modes:
            modes.pop(origin_mod, None)
            details.pop(origin_mod, None)

        followups = {m: 'pending' for m in modes}
        return followups, modes, details, tier

    def _module_owners(self, project_id: str) -> dict[str, list[str]]:
        owners: dict[str, list[str]] = {}
        if hasattr(self.storage, 'get_lan_access_config'):
            try:
                cfg = self.storage.get_lan_access_config() or {}
                for acc in (cfg.get('accounts') or []):
                    if not acc.get('enabled', True) or str(acc.get('role') or '') == 'admin':
                        continue
                    allowed = acc.get('allowed_projects') or []
                    if project_id not in allowed:
                        continue
                    perms = acc.get('permissions') or {}
                    label = str(acc.get('display_name') or acc.get('username') or '协作者')
                    for m in ('trips', 'transfers', 'rooms', 'meals'):
                        if perms.get(m) == 'edit':
                            owners.setdefault(m, [])
                            if label not in owners[m]:
                                owners[m].append(label)
            except Exception:
                pass
        return owners

    def feed(self, project_id, *, account, is_admin=False):
        account,is_admin=self._actor(account,is_admin)
        if not (is_admin and not account.get('system_only')) and project_id not in (account.get('allowed_projects') or []):
            raise PermissionError('无权访问此项目')
        caps=set(capabilities(account,is_admin=is_admin)['actions'])
        mod_owners = self._module_owners(project_id)
        assigned_mods = sorted(mod_owners.keys())
        with self.store._connect(project_id) as conn:
            self._tables(conn)
            plans=[json.loads(r[0]) for r in conn.execute('SELECT payload FROM business_plans ORDER BY created_at DESC LIMIT 200')]
        out=[]
        for p in plans:
            # Hotel accounts cannot see unrelated master or cross-hotel records.
            if account.get('allowed_hotels') and (p['module']!='rooms' or any(op['data'].get('hotel_id') not in account['allowed_hotels'] for op in p['operations'])):
                continue
            if p['notification_mode']=='silent' and p['status']!='pending':
                continue
            if p['status']=='pending' and not p['requires_review']:
                continue
            can_review = p['action'] in caps and (p['module'] != 'master' or 'master.approve' in caps) and (not any(op['data'].get('pair') for op in p['operations']) or 'rooms.exception' in caps)
            if p['kind'] == 'room_assign' and any('已有住宿安排' in reason for reason in p['review_reasons']):
                can_review = can_review and 'rooms.move' in caps
            if p['owner']!=str(account.get('id') or 'local_admin') and not can_review and p['module']+'.read' not in caps and not (p['status']=='applied' and p['module']=='master' and any(m+'.read' in caps for m in ('trips','rooms','transfers','meals'))):
                continue
            q=self._public(p)
            m_modes = p.get('module_modes') or {}
            m_details = p.get('module_details') or {}
            act_type = p.get('action_type') or ('remove' if p.get('kind')=='master_remove' else ('add' if p.get('diffs') and all(isinstance(d,dict) and d.get('is_new') for d in p['diffs']) else 'update'))
            imp_tier = p.get('impact_tier') or ('high' if act_type=='remove' else 'medium')
            q.update({
                'req_id': p['id'],
                'impact_level': 'PLAN',
                'action_type': act_type,
                'impact_tier': imp_tier,
                'module_modes': m_modes,
                'module_details': m_details,
                'assigned_modules': assigned_mods,
                'module_owners': mod_owners,
                'target_entity': _humanize_plan_feed(p)[0],
                'summary': _humanize_plan_feed(p)[1],
                'can_review': can_review,
                'can_execute': not p['issues'],
                'approvals': [
                    {
                        'module': m,
                        'status': 'approved' if s == 'completed' else s,
                        'mode': m_modes.get(m, 'execute'),
                        'detail': m_details.get(m, ''),
                        'approver': '',
                    }
                    for m, s in p.get('followups', {}).items()
                ],
            })
            out.append(q)
        return out

    def force_close(self, project_id: str, plan_id: str, *, account: dict, is_admin: bool = False) -> dict:
        account, is_admin = self._actor(account, is_admin)
        if not is_admin:
            require(account, project_id, 'master.approve', is_admin=is_admin)
        with self.store.transaction(project_id) as conn:
            p = self._read_plan(conn, plan_id)
            if p.get('status') != 'applied':
                raise ValueError('仅已生效的变更支持代结归档')
            fups = p.get('followups') or {}
            now_ts = int(time.time())
            actors = p.setdefault('followup_actors', {})
            for m, st in list(fups.items()):
                if st not in {'completed', 'acknowledged'}:
                    fups[m] = 'completed'
                    actors[m] = {'id': account.get('id', 'local_admin'), 'at': now_ts, 'state': 'completed', 'force_closed': True}
            p['followups'] = fups
            p['force_closed_by'] = str(account.get('display_name') or account.get('username') or '系统管理员')
            p['updated_at'] = now_ts
            self._save(conn, p)
            return self._public(p)

    def approve_all_pending(self, project_id: str, *, account: dict, is_admin: bool = False) -> dict:
        """Admin 1-click approve all pending review plans and force-close all pending module followups."""
        account, is_admin = self._actor(account, is_admin)
        if not is_admin:
            raise PermissionError('仅系统管理员可执行一键审核')
        admin_name = str(account.get('display_name') or account.get('username') or '系统管理员')
        actor_id = str(account.get('id') or 'local_admin')

        with self.store._connect(project_id) as conn:
            self._tables(conn)
            all_plans = [json.loads(r[0]) for r in conn.execute("SELECT payload FROM business_plans ORDER BY created_at ASC")]
        pending_ids = [p['id'] for p in all_plans if p.get('status') in {'pending', 'pending_review'}]

        approved_plans = 0
        skipped_plans: list[dict] = []
        for pid_plan in pending_ids:
            try:
                self.execute(project_id, pid_plan, human_review=True, account=account, is_admin=True)
                approved_plans += 1
            except Exception as exc:
                skipped_plans.append({'plan_id': pid_plan, 'reason': str(exc)})

        closed_followups = 0
        now_ts = int(time.time())
        with self.store.transaction(project_id) as conn:
            self._tables(conn)
            applied_rows = conn.execute("SELECT payload FROM business_plans ORDER BY created_at ASC").fetchall()
            for r in applied_rows:
                p = json.loads(r[0])
                if p.get('status') != 'applied':
                    continue
                fups = p.get('followups') or {}
                dirty = False
                actors = p.setdefault('followup_actors', {})
                for m, st in list(fups.items()):
                    if st not in {'completed', 'acknowledged'}:
                        fups[m] = 'completed'
                        actors[m] = {'id': actor_id, 'at': now_ts, 'state': 'completed', 'force_closed': True}
                        dirty = True
                if dirty:
                    p['followups'] = fups
                    p['force_closed_by'] = admin_name
                    p['updated_at'] = now_ts
                    self._save(conn, p)
                    closed_followups += 1

        return {
            'approved_plans': approved_plans,
            'closed_followups': closed_followups,
            'skipped_plans': skipped_plans,
        }

    def followup(self,project_id,plan_id,module,state,*,account,is_admin=False):
        account,is_admin=self._actor(account,is_admin)
        if state not in {'acknowledged','completed'} or module not in {'trips','transfers','rooms','meals'}:
            raise ValueError('无效跟进动作')
        require(account,project_id,'collaboration.complete',is_admin=is_admin)
        if not is_admin and (account.get('permissions') or {}).get(module)!='edit' and 'master.approve' not in capabilities(account,is_admin=is_admin)['actions']:
            raise PermissionError('仅该模块负责人可处理')
        with self.store.transaction(project_id) as conn:
            p=self._read_plan(conn,plan_id)
            if p['status']!='applied' or module not in p.get('followups',{}):
                raise ValueError('该变更未生效或没有该模块跟进任务')
            if account.get('allowed_hotels') and (p['module']!='rooms' or any(o['data'].get('hotel_id') not in account['allowed_hotels'] for o in p['operations'])):
                raise PermissionError('超出酒店范围')
            if p['followups'][module]!='completed':
                p['followups'][module]=state
            p.setdefault('followup_actors',{})[module]={'id':account.get('id','local_admin'),'at':int(time.time()),'state':state}
            self._save(conn,p)
            return self._public(p)

    def preview(self, project_id: str, plan_id: str, *, account: dict, is_admin: bool = False) -> dict:
        account, is_admin = self._actor(account, is_admin)
        with self.store.transaction(project_id) as conn:
            plan = self._read_plan(conn, plan_id)
            if not is_admin and str(account.get('id') or '') != plan.get('owner'):
                require(account, project_id, 'master.approve' if plan.get('module') == 'master' else plan.get('action', 'master.update'), is_admin=is_admin)
            diffs = plan.get('diffs') if isinstance(plan.get('diffs'), list) else []
            now = int(time.time())
            exp = int(plan.get('expires_at') or 0)
            return {
                'plan_id': plan['id'],
                'kind': plan.get('kind', ''),
                'status': plan.get('status', ''),
                'expired': bool(exp and now > exp and plan.get('status') == 'pending'),
                'expires_at': exp,
                'total': len(diffs),
                'overwrite_count': sum(1 for d in diffs if isinstance(d, dict) and d.get('has_overwrite')),
                'can_rollback': bool(plan.get('undo_snapshot')) and plan.get('status') == 'applied',
                'items': [
                    {
                        **d,
                        'changes': [
                            {**ch, 'field_label': _field_label_zh(str(ch.get('field') or ''))}
                            if isinstance(ch, dict)
                            else ch
                            for ch in (d.get('changes') or [])
                        ],
                    }
                    if isinstance(d, dict)
                    else d
                    for d in diffs[:30]
                ],
                'truncated': len(diffs) > 30,
            }

    def rollback(self, project_id: str, plan_id: str, *, account: dict, is_admin: bool = False) -> dict:
        account, is_admin = self._actor(account, is_admin)
        with self.store.transaction(project_id) as conn:
            plan = self._read_plan(conn, plan_id)
            if plan.get('kind') == 'room_number_sync':
                require(account, project_id, 'rooms.assign', is_admin=is_admin)
            else:
                require(account, project_id, 'master.update', is_admin=is_admin)
                if not is_admin and str(account.get('id') or 'local_admin') != plan.get('owner'):
                    require(account, project_id, 'master.approve', is_admin=is_admin)
            if plan.get('status') == 'rolled_back':
                return {**self._public(plan), 'already_rolled_back': True, 'rollback_summary': plan.get('rollback_summary') or {}}
            if plan.get('status') != 'applied':
                raise ValueError('仅已执行的计划可撤销')
            snap = plan.get('undo_snapshot')
            if not isinstance(snap, list) or not snap:
                raise ValueError('该计划未保存撤销快照，无法回滚')
            if plan.get('kind') == 'room_number_sync':
                summary = rollback_room_number_sync(self.store, conn, snap)
                plan['status'] = 'rolled_back'
                plan['rolled_back_at'] = int(time.time())
                plan['rollback_summary'] = summary
                plan['updated_at'] = int(time.time())
                self._save(conn, plan)
                return {**self._public(plan), 'rollback_summary': summary}
            restored = 0
            skipped_dirty_names: list[str] = []
            now_iso = _now_iso()
            for item in snap:
                gid = str(item.get('guest_id') or '')
                if not gid:
                    continue
                cur = conn.execute('SELECT * FROM guests WHERE guest_id=?', (gid,)).fetchone()
                cur_dict = dict(cur) if cur is not None else None
                # Dirty-write check: skip rows modified by others since this batch ran
                if _guest_row_hash(cur_dict) != str(item.get('after_hash') or ''):
                    skipped_dirty_names.append(str(item.get('name') or gid))
                    continue
                if item.get('created'):
                    conn.execute(
                        "UPDATE guests SET status='archived', attendance_status='cancelled', updated_at=? WHERE guest_id=?",
                        (now_iso, gid),
                    )
                    restored += 1
                else:
                    before_row = item.get('before_row')
                    if isinstance(before_row, dict):
                        cols = [k for k in before_row.keys() if k != 'guest_id']
                        set_sql = ', '.join(f'"{c}"=?' for c in cols)
                        vals = [before_row[c] for c in cols] + [gid]
                        conn.execute(f'UPDATE guests SET {set_sql} WHERE guest_id=?', vals)
                        if item.get('removed'):
                            authority = self.store._load_meta_json(conn, 'online_master_authority', {})
                            authority[gid] = 'active'
                            self.store._save_meta_json(conn, 'online_master_authority', authority)
                            for tr in (item.get('before_trips') or []):
                                if isinstance(tr, dict) and tr.get('trip_id'):
                                    conn.execute(
                                        'UPDATE trips SET status=?, updated_at=? WHERE trip_id=?',
                                        (tr.get('status') or 'active', now_iso, tr['trip_id']),
                                    )
                        restored += 1
            summary = {
                'restored_count': restored,
                'skipped_dirty_count': len(skipped_dirty_names),
                'skipped_dirty_names': skipped_dirty_names[:20],
            }
            plan['status'] = 'rolled_back'
            plan['rolled_back_at'] = int(time.time())
            plan['rollback_summary'] = summary
            plan['updated_at'] = int(time.time())
            self._save(conn, plan)
            return {**self._public(plan), 'rollback_summary': summary}

    def list_archived_guests(self, project_id: str, *, account: dict, is_admin: bool = False) -> list[dict]:
        account, is_admin = self._actor(account, is_admin)
        require(account, project_id, 'master.update', is_admin=is_admin)
        with self.store._connect(project_id) as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(guests)").fetchall()}
            has_ef = 'extra_fields_json' in cols
            has_mob = 'mobile' in cols
            has_idc = 'id_card' in cols
            sel = (
                "guest_id, name, dept, gender, is_staff, vip_level, attendance_status, updated_at"
                + (", mobile" if has_mob else "")
                + (", id_card" if has_idc else "")
                + (", extra_fields_json" if has_ef else "")
            )
            rows = conn.execute(
                f"SELECT {sel} FROM guests WHERE status='archived' ORDER BY updated_at DESC LIMIT 200"
            ).fetchall()
            gids = [str(r['guest_id']) for r in rows]
            trips_by_gid: dict[str, list[dict[str, Any]]] = {}
            if gids:
                t_cols = {r[1] for r in conn.execute("PRAGMA table_info(trips)").fetchall()}
                t_sel = "guest_id, direction, transport_no, eta" + (", trip_date" if 'trip_date' in t_cols else "") + (", trip_time" if 'trip_time' in t_cols else "") + (", route" if 'route' in t_cols else "")
                ph = ",".join("?" for _ in gids)
                for tr in conn.execute(f"SELECT {t_sel} FROM trips WHERE guest_id IN ({ph})", gids).fetchall():
                    td = dict(tr)
                    trips_by_gid.setdefault(str(td.pop('guest_id', '')), []).append(td)
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            raw_ef = d.pop('extra_fields_json', None)
            ef: dict[str, Any] = {}
            if isinstance(raw_ef, str) and raw_ef.strip():
                try:
                    parsed_ef = json.loads(raw_ef)
                    if isinstance(parsed_ef, dict):
                        ef = parsed_ef
                except Exception:
                    ef = {}
            d['status'] = 'archived'
            d['extra_fields'] = ef
            d['removed_reason'] = str(ef.get('移出原因') or '')
            d['trips'] = trips_by_gid.get(str(d.get('guest_id') or ''), [])
            out.append(d)
        return out

    def restore_guest(self, project_id: str, guest_id: str, *, account: dict, is_admin: bool = False) -> dict:
        account, is_admin = self._actor(account, is_admin)
        require(account, project_id, 'master.update', is_admin=is_admin)
        gid = str(guest_id or '').strip()
        if not gid:
            raise ValueError('缺少 guest_id')
        now_iso = _now_iso()
        with self.store.transaction(project_id) as conn:
            row = conn.execute('SELECT * FROM guests WHERE guest_id=?', (gid,)).fetchone()
            if row is None:
                raise ValueError('人员不存在')
            if row['status'] == 'active':
                return {'guest_id': gid, 'name': row['name'], 'already_active': True}
            conn.execute(
                "UPDATE guests SET status='active', attendance_status='confirmed', updated_at=? WHERE guest_id=?",
                (now_iso, gid),
            )
            conn.execute(
                "UPDATE trips SET status='active', updated_at=? WHERE guest_id=? AND status='cancelled'",
                (now_iso, gid),
            )
            authority = self.store._load_meta_json(conn, 'online_master_authority', {})
            authority[gid] = 'active'
            self.store._save_meta_json(conn, 'online_master_authority', authority)
            return {'guest_id': gid, 'name': row['name'], 'dept': row['dept'], 'restored': True}
