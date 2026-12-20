"""Deterministic dashboard facts. All counters use active people and explicit dates."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import copy
import json
import re


SELF_TRAVEL = re.compile(r'^(自驾|自行前往|自行到达|自行返程|自行返回|自行安排|自行打车|包车|拼车|顺风车|大巴|长途车|客车|汽车|班车|当地|本地|同城|市内|不用接|无需接|不用送|无需送|免接送)$')


def _list(value):
    if isinstance(value, list):
        return value
    try:
        result = json.loads(value or '[]')
        return result if isinstance(result, list) else []
    except (ValueError, TypeError):
        return []


def _minutes(value):
    match = re.search(r'(\d{1,2})[:：](\d{2})', str(value or ''))
    if match and int(match[1]) < 24 and int(match[2]) < 60:
        return int(match[1]) * 60 + int(match[2])
    return None


def primary_leg(tr):
    """Same grouping contract as transfers.js: actual arrival / first departure leg."""
    direction = 'departure' if tr.get('direction') == 'departure' else 'arrival'
    dep = direction == 'departure'
    raw = str(tr.get('transport_no') or '').strip().upper()
    code, day = raw, str(tr.get('trip_date') or '')
    legs = _list(tr.get('legs') or tr.get('legs_json'))
    if legs:
        primary = next((l for l in legs if l.get('is_primary')), legs[0] if dep else legs[-1])
        code, day = str(primary.get('code') or code).upper(), str(primary.get('date') or day)
    else:
        codes = [c.strip() for c in re.split(r'[/、,，]+', raw) if c.strip()]
        if codes:
            code = codes[0] if dep else codes[-1]
    segments = [s for s in re.split(r'[/；;]+', str(tr.get('trip_time') or tr.get('eta') or '')) if s]
    seg = (segments[0] if dep else segments[-1]) if segments else ''
    times = re.findall(r'(\d{1,2})[:：](\d{2})', seg)
    tm = ''
    if times:
        h, m = times[0] if dep else times[-1]
        if int(h) < 24 and int(m) < 60:
            tm = f'{int(h):02d}:{m}'
    if not dep and day:
        off_match = re.search(r'\(\+(\d+)\)|(?<![0-9:])\+(\d+)\b', seg)
        offset = 0
        if off_match:
            offset = int(off_match[1] or off_match[2])
        elif len(times) >= 2:
            first, last = _minutes(':'.join(times[0])), _minutes(':'.join(times[-1]))
            if first is not None and last is not None:
                offset = int(last < first)
        if 0 < offset <= 7:
            try:
                day = (date.fromisoformat(day) + timedelta(days=offset)).isoformat()
            except ValueError:
                pass
    routes = [s for s in re.split(r'[/；;]+', str(tr.get('route') or '')) if s]
    route = (routes[0] if dep else routes[-1]) if routes else ''
    parts = [s.strip() for s in re.split(r'[-—–→>至到]+', route) if s.strip()]
    station = ((parts[0] if dep else parts[-1]) if parts else str(tr.get('terminal') or ''))[:18]
    self_travel = bool(SELF_TRAVEL.fullmatch(raw))
    station = station or ('自行安排' if self_travel else '高铁/火车站' if re.match(r'^(?:[GDCZK]\d+|[TVNYSL]\d{2,})', code) else '机场' if code else '待定站点')
    return {'date': day, 'direction': direction, 'code': code or '未填车次', 'time': tm,
            'station': station, 'self_travel': self_travel, 'multileg': len(legs) > 1 or bool(re.search(r'[/、,，]', raw))}


def scope_dashboard_board(board, account):
    """Do not include the global unassigned pool in a hotel-scoped dashboard."""
    b = copy.deepcopy(board or {})
    allowed = set(account.get('allowed_hotels') or [])
    if not allowed:
        return b
    rooms = [r for r in b.get('rooms', []) if r.get('hotel_id') in allowed]
    rids = {r.get('room_id') for r in rooms}
    stays = [s for s in b.get('room_stays', []) if s.get('room_id') in rids and s.get('status') != 'cancelled']
    ids = {s.get('guest_id') for s in stays}
    ids.update(s.get('guest_id') for r in rooms for s in r.get('slots', []) if s.get('type') == 'guest')
    ids.update(g.get('guest_id') for g in b.get('guests', []) if g.get('assigned_hotel_id') in allowed)
    b.update(rooms=rooms, room_stays=stays, guests=[g for g in b.get('guests', []) if g.get('guest_id') in ids],
             trips=[t for t in b.get('trips', []) if t.get('guest_id') in ids],
             hotels_config=[h for h in b.get('hotels_config', []) if h.get('id') in allowed])
    # Global capacity, meal lists and vehicle plans cannot be interpreted as hotel facts.
    scoped_targets = ids | rids | allowed
    conflicts = [c for c in b.get('conflicts',[]) if c.get('module')=='rooms' and c.get('target_id') in scoped_targets]
    b.update(transfers=[], transfer_plans={}, transfer_guest_overrides={}, transfer_fleet=[], meals=[], conflicts=conflicts, counts={})
    return b


def filter_dashboard_payload(payload, modules):
    """Explicit field allowlist; UI customization cannot reveal unauthorized facts."""
    mods = set(modules)
    fields = {
        'master': {'total_guests','staff_count','client_count','vip_count','missing_phone_count'},
        'trips': {'trip_ready_count','trip_ready_pct','missing_trip_count','missing_dep_trip_count','roundtrip_ready_count','roundtrip_ready_pct','multileg_review_count'},
        'rooms': {'room_assigned_count','room_assigned_pct','hotel_assigned_count','unassigned_room_count','needs_room_count'},
        'transfers': {'transfer_assigned_count','transfer_batch_count','transfer_assigned_batch_count','transfer_coverage_pct','scatter_people_count'},
        'meals': {'meal_assigned_count','meal_pending_count','diet_special_count'},
    }
    allowed = {'pending_collab_count', 'conflicts_count'} | set().union(*(fields[m] for m in mods))
    payload['kpi'] = {k:v for k,v in payload['kpi'].items() if k in allowed}
    for module, keys in {'master':['demographics'], 'trips':['arrival_peaks','departure_peaks','flight_groups'],
                         'rooms':['hotels','room_waterline','occupancy_day','occupancy_days','room_timeline','room_period','room_timeline_warning'],
                         'transfers':['transfer_schedule','transfer_scatter_points'], 'meals':['diet_summary','diet_breakdown']}.items():
        if module not in mods:
            for key in keys:
                payload.pop(key, None)
    payload['drilldowns'] = {k:v for k,v in payload.get('drilldowns',{}).items() if k.split(':')[0] in mods}
    if 'master' in mods:
        # The legacy VIP summary joins several modules; prune each join independently.
        for guest in payload.get('demographics',{}).get('vip_list',[]):
            for module, field in (('trips','flight'), ('rooms','hotel'), ('transfers','bus')):
                if module not in mods:
                    guest.pop(field, None)
    payload['conflict_details'] = [c for c in payload.get('conflict_details',[]) if c.get('module') in mods]
    payload['kpi']['conflicts_count'] = len(payload['conflict_details'])
    payload['modules'] = list(modules)
    return payload


def enrich_dashboard(payload, board, is_vip, is_staff):
    b = board or {}
    guests = {str(g.get('guest_id')):g for g in b.get('guests',[]) if g.get('name') and g.get('attendance_status') != 'cancelled' and g.get('status','active') == 'active'}
    brief = lambda gid: {'guest_id':gid,'name':guests[gid]['name'],'dept':guests[gid].get('dept',''), 'is_vip':is_vip(guests[gid])}
    k = payload['kpi']
    ids = set(guests)
    groups, by_guest = {}, defaultdict(dict)
    review_ids = set()
    for tr in b.get('trips',[]):
        gid = str(tr.get('guest_id'))
        if gid not in ids:
            continue
        leg = primary_leg(tr)
        by_guest[gid][leg['direction']] = leg
        if leg['multileg'] and tr.get('review_state') != 'confirmed':
            review_ids.add(gid)
        if not leg['date']:
            continue
        bid = '|'.join(leg[f] for f in ('date','direction','station','code'))
        group = groups.setdefault(bid, {**leg, 'id':bid, 'guest_ids':set()})
        group['guest_ids'].add(gid)
    # Imported master-only rows remain visible before the first logistics materialization.
    for gid,g in guests.items():
        for direction, prefix in (('arrival','arr'), ('departure','dep')):
            if direction not in by_guest[gid]:
                nested = g.get(direction) if isinstance(g.get(direction),dict) else {}
                raw = g.get(prefix+'_flight') or nested.get('flight') or nested.get('code')
                if raw:
                    by_guest[gid][direction] = primary_leg({'direction':direction,'transport_no':raw,'trip_date':g.get(prefix+'_date') or nested.get('date'),'trip_time':g.get(prefix+'_time') or nested.get('time')})
    ready = {d:{gid for gid in ids if by_guest[gid].get(d,{}).get('code') not in (None,'','未填车次')} for d in ('arrival','departure')}
    pct = lambda n,d: round(n*100/d) if d else 0
    missing_phone = {gid for gid,g in guests.items() if not str(g.get('mobile') or g.get('phone') or '').strip()}
    k.update(missing_trip_count=len(ids-ready['arrival']),missing_dep_trip_count=len(ids-ready['departure']),roundtrip_ready_count=len(ready['arrival'] & ready['departure']),
             roundtrip_ready_pct=pct(len(ready['arrival'] & ready['departure']),len(ids)),missing_phone_count=len(missing_phone),multileg_review_count=len(review_ids))
    drill = {'master:all':ids,'master:missing_phone':missing_phone,'trips:missing_trip':ids-ready['arrival'],
             'trips:missing_dep_trip':ids-ready['departure'],'trips:incomplete':ids-(ready['arrival'] & ready['departure']), 'trips:multileg':review_ids}
    for direction in ('arrival','departure'):
        peaks = {}
        for group in groups.values():
            if group['direction'] != direction or not group['time'] or group['self_travel']:
                continue
            key = (group['date'],group['time'][:2]+':00')
            peak = peaks.setdefault(key, {'date':key[0],'hour':key[1],'ids':set(),'flights':[]})
            peak['ids'].update(group['guest_ids'])
            peak['flights'].append({'id':group['id'],'code':group['code'],'time':group['time'],'count':len(group['guest_ids']), 'guests':[brief(g) for g in sorted(group['guest_ids'])]})
        payload[direction+'_peaks'] = [{'date':p['date'],'hour':p['hour'],'count':len(p['ids']),'guests':[guests[g]['name'] for g in sorted(p['ids'])], 'flights':p['flights']} for _,p in sorted(peaks.items())]
    fleet = {str(f.get('id')):f for f in b.get('transfer_fleet',[])}
    plans, overrides = b.get('transfer_plans') or {}, b.get('transfer_guest_overrides') or {}
    points = []
    for bid,group in groups.items():
        plan_key = bid
        if bid not in plans:
            # Older exports used the terminal in place of the route station. Only unambiguous matches are safe.
            candidates = [key for key in plans if len(key.split('|'))==4 and key.split('|')[0:2]==[group['date'],group['direction']] and key.split('|')[3]==group['code']]
            if len(candidates)==1:
                plan_key = candidates[0]
        plan = plans.get(plan_key) or {}
        buses = list(dict.fromkeys(i for i in plan.get('bus_ids',[]) if i in fleet))
        mode = plan.get('mode') or ('self' if group['self_travel'] else '')
        assigned = mode in ('self','host','car') or (mode=='bus' and bool(buses or str(plan.get('custom_vehicle') or '').strip()))
        overridden = {gid for gid in group['guest_ids'] if (overrides.get(f'{plan_key}::{gid}') or {}).get('mode') in ('car','host','self')}
        riders = len(group['guest_ids']-overridden)
        vehicle = ' + '.join([str(fleet[i].get('name') or i) for i in buses]+([str(plan['custom_vehicle'])] if plan.get('custom_vehicle') else []))
        points.append({**{f:group[f] for f in ('id','date','direction','time','code','station')},
                       'count':len(group['guest_ids']), 'riders':riders, 'override_count':len(overridden), 'mode':mode,
                       'assigned':bool(assigned or riders==0), 'vehicle':vehicle or {'car':'专车','host':'邀请人','self':'自行安排'}.get(mode,'待派车'),
                       'depart_time':str(plan.get('depart_time') or ''), 'bus_ids':buses,
                       'seats':sum(int(fleet[i].get('seats') or 0) for i in buses),
                       'guests':[brief(g) for g in sorted(group['guest_ids'])]})
    for point in points:
        pooled, collision = point['riders'], False
        a = _minutes(point['depart_time'] or point['time'])
        for other in points:
            if other is point or other['date'] != point['date'] or not set(point['bus_ids']) & set(other['bus_ids']):
                continue
            z = _minutes(other['depart_time'] or other['time'])
            if (a is None or z is None) or abs(a-z)<=90:
                same_flight = point['code'] not in ('', '未填车次') and other['code'] == point['code']
                if other['direction']==point['direction'] and (other['station']==point['station'] or same_flight):
                    pooled += other['riders']
                else:
                    collision = True
        overcap = bool(point['bus_ids']) and pooled>point['seats']
        point.update(pooled_riders=pooled, overcapacity=overcap, schedule_conflict=collision,
                     status='conflict' if overcap or collision else 'assigned' if point['assigned'] else 'pending')
    payload['transfer_scatter_points'] = sorted(points,key=lambda p:(p['date'],p['time'],p['id']))
    k.update(transfer_batch_count=len(points),transfer_assigned_batch_count=sum(p['assigned'] for p in points),
             transfer_coverage_pct=pct(sum(p['assigned'] for p in points),len(points)),
             scatter_people_count=sum(p['riders'] for p in points if not p['assigned'] and p['riders']<6))
    conflicts = [{k:c.get(k,'') for k in ('id','module','target_id','desc')} for c in b.get('conflicts',[]) if isinstance(c,dict)]
    conflicts.extend({'id':'tf_wave:'+p['id'],'module':'transfers','target_id':p['id'],
                      'desc':f"{p['date']} {p['code']}：" + ' / '.join(x for x in ('车辆超载' if p['overcapacity'] else '', '车辆时段冲突' if p['schedule_conflict'] else '') if x)} for p in points if p['status']=='conflict')
    payload['conflict_details'] = list({(c['module'],c['id'] or c['desc']):c for c in conflicts}.values())
    # Preserve legacy summaries for internal callers without conflict records. The
    # HTTP permission filter always counts the authorized detail records.
    if 'conflicts' in b:
        k['conflicts_count'] = len(payload['conflict_details'])
    else:
        k['conflicts_count'] = max(k.get('conflicts_count',0),len(payload['conflict_details']))
    # Exclusive people composition: staff wins over VIP for the donut only.
    staff = {gid for gid,g in guests.items() if is_staff(g)}
    vip = {gid for gid,g in guests.items() if is_vip(g)}-staff
    payload['demographics']['people_split'] = [{'label':label,'count':len(gids),'key':key} for label,gids,key in [('普通嘉宾',ids-staff-vip,'ordinary'),('VIP',vip,'vip'),('工作人员',staff,'staff')]]
    for key,gids in [('ordinary',ids-staff-vip),('vip',vip),('staff',staff)]:
        drill['master:'+key] = gids
    for dept in payload['demographics']['top_depts']:
        drill['master:dept:'+dept['name']] = {gid for gid,g in guests.items() if (g.get('dept') or g.get('department') or '未分组')==dept['name']}
    diets = defaultdict(set)
    for gid,g in guests.items():
        note = str(g.get('diet_note') or g.get('diet') or g.get('meal_note') or '').strip()
        matched = False
        for label,pattern in [('清真',r'清真|穆斯林|不吃猪'),('素食',r'素食|吃素|全素|蛋奶素'),('过敏',r'过敏|敏感')]:
            if re.search(pattern,note,re.I):
                diets[label].add(gid)
                matched = True
        if not matched and note and note not in ('无','正常','正常饮食','-'):
            diets['其他忌口'].add(gid)
    payload['diet_breakdown'] = [{'label':label,'count':len(gids),'guests':[brief(g) for g in sorted(gids)]} for label,gids in diets.items()]
    meal_ids = {s.get('guest_id') for m in b.get('meals',[]) for s in m.get('slots',[]) if s.get('type')=='guest'}
    meal_ids |= {gid for gid,g in guests.items() if g.get('meal_table') or g.get('table_no')}
    k['meal_pending_count'] = len(ids-meal_ids)
    drill['meals:pending'] = ids-meal_ids
    for label,gids in diets.items():
        drill['meals:diet:'+label] = gids
    _room_facts(payload,b,guests,by_guest,drill,pct)
    payload['drilldowns'] = {key:[brief(g) for g in sorted(gids) if g in guests] for key,gids in drill.items()}
    return payload


def _room_facts(payload,b,guests,by_guest,drill,pct):
    ids = set(guests)
    rooms = {r['room_id']:r for r in b.get('rooms',[]) if r.get('room_id') and str(r.get('room_no') or '').strip()}
    stays = [s for s in b.get('room_stays',[]) if s.get('guest_id') in ids and s.get('room_id') in rooms and s.get('status') != 'cancelled']
    days = set()
    def add_interval(start, end):
        length = (end-start).days
        if length > 3660:
            payload['room_timeline_warning'] = '住宿日期跨度超过十年，请核对日期；该异常区间未纳入逐晚统计。'
            return
        days.update((start+timedelta(days=i)).isoformat() for i in range(max(0,length)))
    for s in stays:
        try:
            start,end = date.fromisoformat(s['check_in']),date.fromisoformat(s['check_out'])
            add_interval(start,end)
        except (ValueError,KeyError,TypeError):
            pass
    # Infer unassigned accommodation nights too; departure is an exclusive checkout.
    for directions in by_guest.values():
        try:
            arrival = date.fromisoformat(directions.get('arrival', {}).get('date', ''))
            departure = date.fromisoformat(directions.get('departure', {}).get('date', ''))
            if departure > arrival:
                add_interval(arrival,departure)
            else:
                days.add(arrival.isoformat())
        except (ValueError, TypeError):
            try:
                days.add(date.fromisoformat(directions.get('arrival', {}).get('date', '')).isoformat())
            except (ValueError, TypeError):
                pass
    if days:
        first, last = date.fromisoformat(min(days)), date.fromisoformat(max(days))
        if (last-first).days <= 3660:
            days = {(first + timedelta(days=i)).isoformat() for i in range((last-first).days+1)}
        else:
            payload['room_timeline_warning'] = '项目日期跨度超过十年，请核对日期；仅展示有业务记录的日期。'
    today = datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
    day = str(b.get('selected_day') or (today if today in days else min(days) if days else ''))
    payload.update(occupancy_day=day,occupancy_days=sorted(days))
    # No accommodation exemption field is defined by the master schema. Every active
    # person needs a room unless an explicit supported import exemption is present.
    needs = {gid for gid,g in guests.items() if g.get('needs_accommodation') not in (False,0,'否','无需住宿')}
    assigned = {s['guest_id'] for s in stays}
    # Legacy slots only apply when no dated stays exist for that person.
    legacy = {s.get('guest_id') for r in rooms.values() for s in r.get('slots',[]) if s.get('type')=='guest' and s.get('guest_id') in ids}-assigned
    assigned |= legacy
    payload['kpi'].update(needs_room_count=len(needs), room_assigned_count=len(assigned & needs), room_assigned_pct=pct(len(assigned & needs),len(needs)),unassigned_room_count=len(needs-assigned))
    drill['rooms:pending'] = needs-assigned
    names = {str(h.get('id')):str(h.get('name') or h.get('id')) for h in b.get('hotels_config',[])}
    hotel_rooms = defaultdict(list)
    for r in rooms.values():
        hid = str(r.get('hotel_id') or r.get('hotel_name') or r.get('hotel') or '未命名酒店')
        names.setdefault(hid,str(r.get('hotel_name') or r.get('hotel') or hid))
        hotel_rooms[hid].append(r)
    def snapshot(hid, name, stock, night):
        rids = {r['room_id'] for r in stock}
        active = [s for s in stays if s['room_id'] in rids and night and s.get('check_in','')<=night<s.get('check_out','')]
        bed_people = {(s['room_id'],s['guest_id']) for s in active}
        checked = {(s['room_id'],s['guest_id']) for s in active if night in _list(s.get('checked_in_days') or s.get('checked_in_days_json')) or s.get('status')=='checked_in'}
        placeholders = 0
        for r in stock:
            for slot in r.get('slots',[]):
                if slot.get('type')=='guest' and slot.get('guest_id') in legacy:
                    bed_people.add((r['room_id'],slot['guest_id']))
                elif slot.get('type')=='placeholder':
                    placeholders += 1
        beds = sum(max(0,int(r.get('capacity') or 0)+int(r.get('extra_cap') or 0)) for r in stock)
        closure = (b.get('closed_days_by_hotel') or b.get('closes_by_hotel') or {}).get(hid, {})
        closed = bool(night and (night in (b.get('closed_days') or b.get('closes') or {}) or night in closure))
        return {'id':hid,'name':name,'inventory_rooms':len(stock),'inventory_beds':beds,
                'occupied_rooms':len({rid for rid,gid in bed_people}),'occupied_beds':len(bed_people),
                'checked_in_beds':len(checked),'awaiting_beds':len(bed_people-checked), 'reserved_beds':placeholders,
                'available_beds':max(0,beds-len(bed_people)-placeholders), 'overbooked_beds':max(0,len(bed_people)+placeholders-beds),
                'occupancy_day':night,'closed':closed,'pct':pct(len(bed_people)+placeholders,beds)}

    hotels = []
    for hid,name in names.items():
        stock = hotel_rooms.get(hid,[])
        rids = {r['room_id'] for r in stock}
        assigned_ids = {s['guest_id'] for s in stays if s['room_id'] in rids} | {slot.get('guest_id') for r in stock for slot in r.get('slots',[]) if slot.get('guest_id') in legacy}
        hotels.append({**snapshot(hid,name,stock,day), 'assigned_people':len(assigned_ids),
                       'guests':len(assigned_ids),'rooms':len({s['room_id'] for s in stays if s['room_id'] in rids})})
        drill['rooms:hotel:'+hid] = assigned_ids | {gid for gid,g in guests.items() if g.get('assigned_hotel_id')==hid}
    payload['hotels'] = hotels
    payload['room_waterline'] = [{'label':label,'count':sum(h[field] for h in hotels),'key':key} for label,field,key in [('已分入住中','checked_in_beds','checked_in'),('已分待入住','awaiting_beds','awaiting'),('空余可调床位','available_beds','available'),('预留床位','reserved_beds','reserved')]]
    fields = ('inventory_beds','occupied_beds','checked_in_beds','awaiting_beds','reserved_beds','available_beds','overbooked_beds')
    timeline = []
    for night in sorted(days):
        facts = [snapshot(hid,name,hotel_rooms.get(hid,[]),night) for hid,name in names.items()]
        timeline.append({'date':night, 'hotels':facts, **{field:sum(h[field] for h in facts) for field in fields}})
    payload['room_timeline'] = timeline
    payload['room_period'] = {'start':min(days) if days else '', 'end':max(days) if days else '', 'nights':len(days),
                              **{field:sum(t[field] for t in timeline) for field in fields}}
