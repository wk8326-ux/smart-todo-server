/**
 * Pure (DOM-free) dataset builder and column metadata for the Master Table.
 * Shared by chat.js (toolbar + mobile cards) and master_grid.js (Tabulator).
 */
import {
  esc,
  getMasterColGroupConfig,
  getMasterColOrder,
  state,
} from '../state.js';

export const MASTER_COL_GROUPS = [
  { id: 'basic', label: '基础信息', short: '基础', keys: ['dept', 'gender', 'mobile', 'id_card', 'is_staff', 'vip_level', 'inviter'] },
  { id: 'trips', label: '行程信息', short: '行程', keys: ['arr_date', 'arr_flight', 'arr_time', 'dep_date', 'dep_flight', 'dep_time'] },
  { id: 'logistics', label: '住餐状态', short: '住餐', keys: ['hotel', 'diet', 'note'] },
];

export const MASTER_COLUMNS = [
  { key: 'dept', label: '部门', group: 'basic', width: 136, filterKind: 'list', editable: 'input' },
  { key: 'gender', label: '性别', group: 'basic', width: 88, filterKind: 'list', editable: 'gender' },
  { key: 'mobile', label: '手机号', group: 'basic', width: 132, filterKind: 'input', editable: 'input', tabular: true },
  { key: 'id_card', label: '身份证号', group: 'basic', width: 176, filterKind: 'input', tabular: true },
  { key: 'is_staff', label: '人员类型', group: 'basic', width: 102, filterKind: 'list' },
  { key: 'vip_level', label: '身份/VIP', group: 'basic', width: 112, filterKind: 'list', editable: 'input' },
  { key: 'inviter', label: '邀请人', group: 'basic', width: 120, filterKind: 'input' },
  { key: 'arr_date', label: '去程日期', group: 'trips', width: 112, filterKind: 'input', tabular: true },
  { key: 'arr_flight', label: '去程航班', group: 'trips', width: 112, filterKind: 'input', tabular: true },
  { key: 'arr_time', label: '去程时刻', group: 'trips', width: 124, filterKind: 'input', tabular: true },
  { key: 'dep_date', label: '返程日期', group: 'trips', width: 112, filterKind: 'input', tabular: true },
  { key: 'dep_flight', label: '返程航班', group: 'trips', width: 112, filterKind: 'input', tabular: true },
  { key: 'dep_time', label: '返程时刻', group: 'trips', width: 124, filterKind: 'input', tabular: true },
  { key: 'hotel', label: '酒店/房号', group: 'logistics', width: 154, filterKind: 'list' },
  { key: 'diet', label: '忌口', group: 'logistics', width: 110, filterKind: 'list', editable: 'input' },
  { key: 'note', label: '备注', group: 'logistics', width: 190, filterKind: 'input', editable: 'input' },
];

export function buildEffectiveMasterGroupConfig(pid, allMasterCols) {
  const saved = getMasterColGroupConfig(pid);
  if (saved && Array.isArray(saved.groups)) {
    const validIds = new Set(saved.groups.map((g) => g.id));
    const colMap = saved.colMap && typeof saved.colMap === 'object' ? saved.colMap : {};
    const groups = saved.groups.map((g) => ({
      id: String(g.id),
      label: String(g.label || g.id).trim() || String(g.id),
      short: String(g.short || g.label || g.id).trim().slice(0, 4) || String(g.id),
    }));
    const cols = allMasterCols.map((c) => {
      if (Object.prototype.hasOwnProperty.call(colMap, c.key)) {
        const assigned = String(colMap[c.key] || '');
        return { ...c, group: assigned && validIds.has(assigned) ? assigned : '' };
      }
      return { ...c, group: c.group && validIds.has(c.group) ? c.group : '' };
    });
    return { groups, cols, isCustom: true };
  }
  const groups = MASTER_COL_GROUPS.map((g) => ({ id: g.id, label: g.label, short: g.short || g.label.slice(0, 4) }));
  const cols = allMasterCols.map((c) => ({ ...c, group: c.group || '' }));
  return { groups, cols, isCustom: false };
}

function cleanTripTime(tr, fb) {
  const v = String(tr?.trip_time || fb || '').trim();
  if (v && !/^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}$/.test(v)) return v;
  const eta = String(tr?.eta || '').trim();
  const m = eta.match(/^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\s+(.+)$/);
  return (m && m[1] && !/^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}$/.test(m[1].trim())) ? m[1].trim() : '';
}

function parseTripLegs(baseDate, rawFlight, rawTime, isDep) {
  const fSegs = rawFlight ? rawFlight.split(/[/；;]+/).map((s) => s.trim()).filter(Boolean) : [];
  const tSegs = rawTime ? rawTime.split(/[/；;]+/).map((s) => s.trim()).filter(Boolean) : [];
  const legCount = Math.max(fSegs.length, tSegs.length, 1);
  const hasMulti = fSegs.length > 1 || tSegs.length > 1;
  const splitDT = (seg) => {
    const s = String(seg || '').trim();
    if (!s) return { date: '', time: '' };
    const fm = s.match(/^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\s+(.+)$/);
    if (fm) return { date: `${fm[1]}-${fm[2].padStart(2, '0')}-${fm[3].padStart(2, '0')}`, time: fm[4].trim() };
    const sm = s.match(/^(\d{1,2})[-/.](\d{1,2})\s+(.+)$/);
    if (sm) {
      const yr = String(baseDate || '').slice(0, 4) || String(new Date().getFullYear());
      return { date: `${yr}-${sm[1].padStart(2, '0')}-${sm[2].padStart(2, '0')}`, time: sm[3].trim() };
    }
    return { date: '', time: s };
  };
  const calcOff = (tStr) => {
    const s = String(tStr || '').trim();
    const pm = s.match(/\(\+(\d+)\)/);
    if (pm) return parseInt(pm[1], 10) || 0;
    const ms = [...s.matchAll(/(\d{1,2}):(\d{2})/g)];
    if (ms.length >= 2) {
      const dM = parseInt(ms[0][1], 10) * 60 + parseInt(ms[0][2], 10);
      const aM = parseInt(ms[ms.length - 1][1], 10) * 60 + parseInt(ms[ms.length - 1][2], 10);
      if (aM < dM) return 1;
    }
    return 0;
  };
  const legs = Array.from({ length: legCount }, (_, idx) => {
    const sp = splitDT(tSegs[idx] || '');
    const off = calcOff(sp.time);
    const cleanT = sp.time && !/\(\+\d+\)/.test(sp.time) && off > 0 ? `${sp.time}(+${off})` : sp.time;
    return {
      date: sp.date || baseDate || '',
      flight: fSegs[idx] || '',
      time: cleanT,
      off,
      isPrimary: isDep ? idx === 0 : idx === legCount - 1,
    };
  });
  return { legs, hasMulti };
}

export function formatTripCell(row, key) {
  const isDep = key.startsWith('dep_');
  const kind = key.slice(4);
  const { legs, hasMulti } = parseTripLegs(
    isDep ? row.dep_date : row.arr_date,
    isDep ? row.dep_flight : row.arr_flight,
    isDep ? row.dep_time : row.arr_time,
    isDep,
  );
  if (!hasMulti) {
    const lg = legs[0];
    if (kind === 'date') {
      const badge = lg.off > 0 ? `<span class="lg-day-plus">+${lg.off}</span>` : '';
      return `${esc(lg.date || '—')}${badge}`;
    }
    if (kind === 'flight') {
      return lg.flight
        ? `<strong>${esc(lg.flight)}</strong>`
        : (isDep || row._isCancelled ? '<span class="meta-caption">—</span>' : '<span class="mv-miss-txt">待补</span>');
    }
    return esc(lg.time || '—');
  }
  return `<div class="lg-leg-list">${legs.map((lg) => {
    const cls = lg.isPrimary ? 'is-primary' : 'is-transit';
    if (kind === 'date') {
      const badge = lg.off > 0 ? `<span class="lg-day-plus">+${lg.off}</span>` : '';
      return `<div class="lg-leg-line ${cls}">${esc(lg.date || '—')}${badge}</div>`;
    }
    if (kind === 'flight') return `<div class="lg-leg-line ${cls}">${esc(lg.flight || '—')}</div>`;
    return `<div class="lg-leg-line ${cls}">${esc(lg.time || '—')}</div>`;
  }).join('')}</div>`;
}

export function buildMasterDataset(project) {
  const pid = project.id;
  const board = state.logisticsBoards?.[pid] || null;
  const guests = Array.isArray(board?.guests) ? board.guests : [];
  const trips = Array.isArray(board?.trips) ? board.trips : [];
  const rooms = Array.isArray(board?.rooms) ? board.rooms : [];
  const conflicts = Array.isArray(board?.conflicts) ? board.conflicts : [];
  const syncAlerts = Array.isArray(board?.master_sync_alerts) ? board.master_sync_alerts : [];

  const arrTripByGuest = {};
  const depTripByGuest = {};
  for (const tr of trips) {
    if (!tr || !tr.guest_id) continue;
    if (tr.direction === 'departure') depTripByGuest[tr.guest_id] = tr;
    else arrTripByGuest[tr.guest_id] = tr;
  }
  const hotelNameById = {};
  for (const h of (board?.hotels_config || board?.hotels || [])) {
    if (h?.id && h?.name) hotelNameById[h.id] = h.name;
  }
  const roomByGuest = {};
  for (const rm of rooms) {
    const lbl = [rm.hotel_name || rm.hotel || hotelNameById[rm.hotel_id] || '', rm.room_no || ''].filter(Boolean).join(' · ');
    for (const sl of (rm.slots || [])) {
      if (sl.type === 'guest' && sl.guest_id) roomByGuest[sl.guest_id] = lbl || '已分房';
    }
  }
  const conflictDescByGuest = {};
  for (const c of conflicts) {
    if (c && c.target_id) {
      if (!conflictDescByGuest[c.target_id]) conflictDescByGuest[c.target_id] = [];
      conflictDescByGuest[c.target_id].push(c.desc || c.message || '存在异常');
    }
  }

  const extraColNames = Array.isArray(board?.master_extra_columns)
    ? board.master_extra_columns.map((c) => String(c || '').trim()).filter(Boolean)
    : [];
  const coreLabels = new Set(MASTER_COLUMNS.map((c) => c.label));
  const dynamicExtraCols = extraColNames
    .filter((lbl) => !coreLabels.has(lbl))
    .map((lbl) => ({ key: `extra:${lbl}`, label: lbl, extraName: lbl, width: 136, filterKind: 'input', editable: 'input' }));
  const rawAllMasterCols = [...MASTER_COLUMNS, ...dynamicExtraCols];
  const { groups: activeGroups, cols: groupedMasterCols } = buildEffectiveMasterGroupConfig(pid, rawAllMasterCols);
  const savedOrder = getMasterColOrder(pid);
  const allMasterCols = (() => {
    if (!savedOrder.length) return groupedMasterCols;
    const byKey = new Map(groupedMasterCols.map((c) => [c.key, c]));
    const ordered = [];
    const seen = new Set();
    for (const k of savedOrder) {
      if (byKey.has(k) && !seen.has(k)) {
        seen.add(k);
        ordered.push(byKey.get(k));
      }
    }
    for (const c of groupedMasterCols) {
      if (!seen.has(c.key)) ordered.push(c);
    }
    return ordered;
  })();

  const enriched = guests.map((g) => {
    const gid = g.guest_id || g.id || '';
    const phone = String(g.mobile || g.phone || '').trim();
    const arrTr = arrTripByGuest[gid] || null;
    const depTr = depTripByGuest[gid] || null;
    const arrDate = String(arrTr?.trip_date || g.arrival?.date || g.arr_date || '').trim();
    const arrF = String(arrTr?.transport_no || g.arrival?.flight || g.arr_flight || '').trim();
    const arrTime = cleanTripTime(arrTr, g.arrival?.time || g.arr_time || '');
    const depDate = String(depTr?.trip_date || g.departure?.date || g.dep_date || '').trim();
    const depF = String(depTr?.transport_no || g.departure?.flight || g.dep_flight || '').trim();
    const depTime = cleanTripTime(depTr, g.departure?.time || g.dep_time || '');
    const hasTrip = Boolean(arrF || g.self_travel);
    const hotelLbl = String(roomByGuest[gid] || g.hotel || g.hotel_name || hotelNameById[g.assigned_hotel_id] || '').trim();
    const hasRoom = Boolean(hotelLbl);
    const hasPhone = Boolean(phone);
    const dept = String(g.dept || g.department || '').trim();
    const hasDept = Boolean(dept);
    const vipText = String(g.vip_level || g.role || g.title || '').trim();
    const isVip = Boolean(g.is_vip || /vip|重要|领导/i.test(`${vipText} ${g.tags || ''}`));
    const diet = String(g.diet_note || g.diet || '').trim();
    const cfList = conflictDescByGuest[gid] || [];
    const hasConflict = cfList.length > 0;
    const isCancelled = (g.attendance_status || 'confirmed') === 'cancelled';
    const extraObj = g.extra_fields && typeof g.extra_fields === 'object' ? g.extra_fields : {};
    const noteVal = String(extraObj['备注'] || g.source_note || g.note || g.remarks || '').trim();

    const missing = [];
    if (!hasPhone) missing.push('缺手机');
    if (!hasDept) missing.push('缺部门');
    if (!isCancelled && !hasTrip) missing.push('缺航班');
    if (!isCancelled && !hasRoom) missing.push('缺分房');
    const score = 4 - missing.length;

    const row = {
      id: gid,
      name: String(g.name || '').trim(),
      dept,
      gender: String(g.gender || g.sex || '').trim(),
      mobile: phone,
      id_card: String(g.id_card || '').trim(),
      is_staff: Number(g.is_staff || 0) === 1 ? '员工' : '嘉宾',
      vip_level: vipText,
      inviter: String(g.inviter || '').trim(),
      arr_date: arrDate,
      arr_flight: arrF,
      arr_time: arrTime,
      dep_date: depDate,
      dep_flight: depF,
      dep_time: depTime,
      hotel: hotelLbl,
      diet,
      note: noteVal,
      _g: g,
      _gid: gid,
      _inviterPhone: String(g.inviter_phone || '').trim(),
      _arrRoute: String(arrTr?.route || g.arr_route || '').trim(),
      _arrRemark: String(arrTr?.remark || g.arr_remark || '').trim(),
      _depRoute: String(depTr?.route || g.dep_route || '').trim(),
      _depRemark: String(depTr?.remark || g.dep_remark || '').trim(),
      _hasTrip: hasTrip,
      _hasRoom: hasRoom,
      _hasPhone: hasPhone,
      _isVip: isVip,
      _hasConflict: hasConflict,
      _cfTip: cfList.join('；'),
      _isCancelled: isCancelled,
      _score: score,
      _extraSearch: Object.values(extraObj).join(' '),
    };
    for (const col of dynamicExtraCols) {
      row[col.key] = String(extraObj[col.extraName] ?? '').trim();
    }
    return row;
  });

  const activeList = enriched.filter((x) => !x._isCancelled);
  const cancelledList = enriched.filter((x) => x._isCancelled);
  const stats = {
    all: activeList.length,
    missing_trip: activeList.filter((x) => !x._hasTrip).length,
    missing_room: activeList.filter((x) => !x._hasRoom).length,
    missing_phone: activeList.filter((x) => !x._hasPhone).length,
    conflict: activeList.filter((x) => x._hasConflict).length,
    vip: activeList.filter((x) => x._isVip).length,
    diet: activeList.filter((x) => Boolean(x.diet)).length,
    cancelled: cancelledList.length,
  };

  const filterKey = state.masterFilter?.[pid] || 'all';
  const q = String(state.masterSearch?.[pid] || '').trim().toLowerCase();
  const drill = state.dashboard.drillByProject?.[pid];

  const rows = enriched.filter((x) => {
    if (drill?.module === 'master' && !drill.ids.includes(x._gid)) return false;
    if (filterKey === 'cancelled') {
      if (!x._isCancelled) return false;
    } else if (x._isCancelled) {
      return false;
    }
    if (filterKey === 'missing_trip' && x._hasTrip) return false;
    if (filterKey === 'missing_room' && x._hasRoom) return false;
    if (filterKey === 'missing_phone' && x._hasPhone) return false;
    if (filterKey === 'vip' && !x._isVip) return false;
    if (filterKey === 'diet' && !x.diet) return false;
    if (filterKey === 'conflict' && !x._hasConflict) return false;
    if (q) {
      const hay = `${x.name} ${x.dept} ${x.mobile} ${x.arr_flight} ${x.dep_flight} ${x.hotel} ${x.inviter} ${x.vip_level} ${x.diet} ${x.note} ${x._extraSearch}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  rows.sort((a, b) => {
    if (a._hasConflict !== b._hasConflict) return a._hasConflict ? -1 : 1;
    if (a._score !== b._score) return a._score - b._score;
    return a.name.localeCompare(b.name, 'zh-Hans-CN');
  });

  const hiddenSet = new Set(Array.isArray(state.masterHiddenCols) ? state.masterHiddenCols : []);
  const activeGroupIds = new Set(activeGroups.map((g) => g.id));
  const foldedGroups = new Set(
    (Array.isArray(state.masterFoldedGroups) ? state.masterFoldedGroups : []).filter((gid) => activeGroupIds.has(gid)),
  );
  const visibleCols = allMasterCols.filter((c) => !hiddenSet.has(c.key) && !(c.group && foldedGroups.has(c.group)));

  return {
    pid,
    board,
    guests,
    syncAlerts,
    stats,
    filterKey,
    baseTotal: filterKey === 'cancelled' ? cancelledList.length : activeList.length,
    rows,
    allMasterCols,
    visibleCols,
    activeGroups,
    foldedGroups,
    hiddenSet,
  };
}
