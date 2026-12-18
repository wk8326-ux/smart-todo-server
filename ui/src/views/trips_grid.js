/**
 * Trips List View powered by Tabulator + Feishu Bitable-style single-row headers,
 * 4-in-1 multi-select checkbox filter popover, frozen name & compact vertical-dots ops.
 */
import { TabulatorFull as Tabulator } from 'tabulator-tables';
import { icon } from '../icons.js';
import { canEditSubTab, esc, state } from '../state.js';
import {
  attachSyncedHorizontalScroll,
  closeAllGridPopovers,
  computeRowsSignature,
  countFilledBottomCalc,
  createFeishuGridController,
  ICON_MORE_VERTICAL,
  makeFeishuHeaderTitleFormatter,
  openRowActionMenu,
  smartCellTooltip,
  zhSorter,
} from './tabulator_base.js';

function addDays(ymd, delta) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(ymd || '').trim());
  if (!m || !delta) return ymd || '';
  const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + Number(delta)));
  return d.toISOString().slice(0, 10);
}

function legOffset(seg) {
  const s = String(seg || '').trim();
  if (!s) return 0;
  const ex = /\(\+(\d+)\)|(?<![0-9:])\+(\d+)\b/.exec(s);
  if (ex) {
    const v = parseInt(ex[1] || ex[2] || '0', 10);
    if (v >= 0 && v <= 7) return v;
  }
  const ms = Array.from(s.matchAll(/(\d{1,2})[:：](\d{2})/g));
  if (ms.length >= 2) {
    const dM = parseInt(ms[0][1], 10) * 60 + parseInt(ms[0][2], 10);
    const aM = parseInt(ms[ms.length - 1][1], 10) * 60 + parseInt(ms[ms.length - 1][2], 10);
    if (aM < dM) return 1;
  }
  return 0;
}

function fmtTimeSeg(seg) {
  const s = String(seg || '').trim();
  if (!s || /\(\+\d+\)/.test(s)) return s;
  const off = legOffset(s);
  return off > 0 ? `${s}(+${off})` : s;
}

function splitSegDateAndTime(seg, baseDate) {
  const s = String(seg || '').trim();
  if (!s) return { date: '', time: '' };
  const fullM = s.match(/^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\s+(.+)$/);
  if (fullM) {
    return { date: `${fullM[1]}-${fullM[2].padStart(2, '0')}-${fullM[3].padStart(2, '0')}`, time: fullM[4].trim() };
  }
  const shortM = s.match(/^(\d{1,2})[-/.](\d{1,2})\s+(.+)$/);
  if (shortM) {
    const yr = String(baseDate || '').slice(0, 4) || String(new Date().getFullYear());
    return { date: `${yr}-${shortM[1].padStart(2, '0')}-${shortM[2].padStart(2, '0')}`, time: shortM[3].trim() };
  }
  return { date: '', time: s };
}

function buildTripsDataset(project) {
  const pid = project.id;
  const board = state.logisticsBoards?.[pid];
  if (!board) return { pid, dir: 'arrival', dirLabel: '去程', rows: [] };

  const guests = Array.isArray(board.guests) ? board.guests : [];
  const trips = Array.isArray(board.trips) ? board.trips : [];
  const transfers = Array.isArray(board.transfers) ? board.transfers : [];
  const conflicts = Array.isArray(board.conflicts) ? board.conflicts : [];
  const dir = state.logisticsTripsDir?.[pid] || 'arrival';
  const dirLabel = dir === 'departure' ? '返程' : '去程';
  const filterKey = state.logisticsFilter?.[pid] || 'all';
  const searchQ = String(state.logisticsSearch?.[pid] || '').trim().toLowerCase();

  const tripMap = {};
  for (const tr of trips) {
    if (dir === 'departure' && tr.direction === 'departure') tripMap[tr.guest_id] = tr;
    else if (dir !== 'departure' && tr.direction !== 'departure') tripMap[tr.guest_id] = tr;
  }
  const tfMap = {};
  for (const tf of transfers) {
    const isMatch = dir === 'departure' ? tf.direction === 'dropoff' : tf.direction !== 'dropoff';
    if (!isMatch) continue;
    for (const sl of (tf.slots || [])) {
      if (sl.type === 'guest') tfMap[sl.guest_id] = tf;
    }
  }
  const assignedTfSet = new Set(Array.isArray(board.transfer_assigned_gids?.[dir]) ? board.transfer_assigned_gids[dir] : []);
  const conflictsByTarget = {};
  for (const c of conflicts) {
    if (!conflictsByTarget[c.target_id]) conflictsByTarget[c.target_id] = [];
    conflictsByTarget[c.target_id].push(c.desc);
  }

  const allRows = guests.map((g) => {
    const tr = tripMap[g.guest_id] || null;
    const tf = tfMap[g.guest_id] || null;
    const att = g.attendance_status || 'confirmed';
    const missingTrip = att !== 'cancelled' && (!tr || !tr.transport_no);
    const hasTf = Boolean(tf || assignedTfSet.has(g.guest_id));
    const missingTransfer = att !== 'cancelled' && !missingTrip && !hasTf;
    const isDirty = att !== 'cancelled' && Boolean(tr && tr.parse_status === 'dirty' && !tr.transport_no);
    const isPendingTicket = att !== 'cancelled' && Boolean(tr && tr.parse_status === 'pending_ticket' && !tr.transport_no);
    const cfMsgs = [
      ...(conflictsByTarget[g.guest_id] || []),
      ...(tf ? (conflictsByTarget[tf.transfer_id] || []) : []),
    ];
    const hasConflict = cfMsgs.length > 0;

    const legs = Array.isArray(tr?.legs) ? tr.legs : [];
    const hasMultiLegs = legs.length > 1;
    const rawTimeStr = String(tr?.trip_time || '').trim();
    const timeSegs = rawTimeStr ? rawTimeStr.split(/[/；;]+/).map((x) => x.trim()).filter(Boolean) : [];
    const parsedTimeSegs = timeSegs.map((seg, idx) => {
      const baseD = (legs[idx] && legs[idx].date) || tr?.trip_date || '';
      const sp = splitSegDateAndTime(seg, baseD);
      return { date: sp.date, time: fmtTimeSeg(sp.time) };
    });
    const displayTimeStr = parsedTimeSegs.length ? parsedTimeSegs.map((x) => x.time).filter(Boolean).join(' / ') : '';
    const routeVal = String(tr?.route || tr?.terminal || '').trim();
    const rk = String(tr?.remark || '').trim();
    const rw = String(tr?.raw_text || '').trim();
    const noteTip = rk && rw && rk !== rw ? `备注：${rk} ｜ 原文：${rw}` : (rk || rw);
    const statusLabel = tr?.transport_no ? '已识别' : (isPendingTicket ? '待出票' : (isDirty ? '待清洗' : '未填'));
    const attLabel = att === 'delayed' ? '晚到' : (att === 'cancelled' ? '未成行' : '正常');

    return {
      id: g.guest_id,
      name: String(g.name || '').trim(),
      dept: String(g.dept || '').trim(),
      trip_date: String(tr?.trip_date || '').trim(),
      transport_no: String(tr?.transport_no || '').trim(),
      parse_state: statusLabel,
      trip_time: displayTimeStr,
      route: routeVal,
      contact: [g.mobile || '', g.inviter ? `邀：${g.inviter}${g.inviter_phone ? ` ${g.inviter_phone}` : ''}` : ''].filter(Boolean).join(' '),
      att,
      att_label: attLabel,
      note: noteTip,
      _g: g,
      _tr: tr,
      _legs: legs,
      _hasMultiLegs: hasMultiLegs,
      _parsedTimeSegs: parsedTimeSegs,
      _rawTimeStr: rawTimeStr,
      _missingTrip: missingTrip,
      _missingTransfer: missingTransfer,
      _isDirty: isDirty,
      _isPendingTicket: isPendingTicket,
      _hasConflict: hasConflict,
      _cfTip: cfMsgs.join('；'),
    };
  });

  const drill = state.dashboard.drillByProject?.[pid];
  const rows = allRows.filter((r) => {
    if (drill?.module === 'trips' && !drill.ids.includes(r.id)) return false;
    if (filterKey === 'all' && r.att === 'cancelled') return false;
    if (filterKey === 'missing_trip' && !r._missingTrip) return false;
    if (filterKey === 'missing_transfer' && !r._missingTransfer) return false;
    if (filterKey === 'dirty' && !r._isDirty) return false;
    if (filterKey === 'pending_ticket' && !r._isPendingTicket) return false;
    if (filterKey === 'conflict' && !r._hasConflict) return false;
    if (filterKey === 'cancelled' && r.att !== 'cancelled') return false;
    if (searchQ) {
      const hay = `${r.name} ${r.dept} ${r.transport_no} ${r.route} ${r.note} ${r.contact}`.toLowerCase();
      if (!hay.includes(searchQ)) return false;
    }
    return true;
  });

  return { pid, dir, dirLabel, rows };
}

let _activeTripsGrid = null;
const _preservedTripsView = new Map();

function buildTripsColumns(pid, dir, dirLabel, canEditTrips, ctrl) {
  const hdr = (label, type) => ({
    headerSort: false,
    sorter: zhSorter,
    titleFormatter: makeFeishuHeaderTitleFormatter(label, type, (f) => ctrl.getHeaderState(f)),
    headerClick: (ev, col) => ctrl.onHeaderClick(ev, col),
  });

  const cols = [
    {
      title: '姓名',
      field: 'name',
      frozen: true,
      width: 124,
      minWidth: 96,
      resizable: true,
      ...hdr('姓名', 'person'),
      bottomCalc: (values) => `共 ${values.length} 人`,
      formatter: (cell) => {
        const d = cell.getRow().getData();
        if (!d) return '';
        return `<div class="mv-name-cell">${d._hasConflict ? `<span class="lg-dot" style="background:var(--danger);" data-tip="${esc(d._cfTip)}"></span>` : ''}<strong>${esc(d.name)}</strong></div>`;
      },
    },
    {
      title: '部门',
      field: 'dept',
      width: 132,
      minWidth: 84,
      resizable: true,
      ...hdr('部门', 'select'),
      bottomCalc: countFilledBottomCalc,
      formatter: (cell) => esc(cell.getValue() || '—'),
    },
    {
      title: `${dirLabel}日期`,
      field: 'trip_date',
      width: 118,
      minWidth: 96,
      resizable: true,
      cssClass: 'tabular',
      ...hdr(`${dirLabel}日期`, 'date'),
      bottomCalc: countFilledBottomCalc,
      formatter: (cell) => {
        const d = cell.getRow().getData();
        if (!d) return '—';
        if (d._hasMultiLegs) {
          return `<div class="lg-leg-list">${d._legs.map((lg, idx) => {
            const segInfo = d._parsedTimeSegs[idx] || { date: '', time: '' };
            const effDate = segInfo.date || lg.date || '';
            const off = legOffset(segInfo.time);
            const arrD = off > 0 && effDate ? addDays(effDate, off) : '';
            const badge = off > 0 ? `<span class="lg-day-plus" data-tip="跨天到达：${esc(arrD || `+${off}天`)}">+${off}</span>` : '';
            return `<div class="lg-leg-line ${lg.is_primary ? 'is-primary' : 'is-transit'}">${esc(effDate || '—')}${badge}</div>`;
          }).join('')}</div>`;
        }
        const seg0 = d._parsedTimeSegs[0] || { date: '', time: d._rawTimeStr };
        const dStr = seg0.date || d.trip_date || '';
        const off = legOffset(seg0.time);
        const arrD = off > 0 && dStr ? addDays(dStr, off) : '';
        const badge = off > 0 ? `<span class="lg-day-plus" data-tip="跨天到达：${esc(arrD || `+${off}天`)}">+${off}</span>` : '';
        return `${esc(dStr || '—')}${badge}`;
      },
    },
    {
      title: '航班/车次',
      field: 'transport_no',
      width: 124,
      minWidth: 94,
      resizable: true,
      cssClass: 'tabular',
      ...hdr('航班/车次', 'flight'),
      bottomCalc: countFilledBottomCalc,
      formatter: (cell) => {
        const d = cell.getRow().getData();
        if (!d) return '—';
        if (d._hasMultiLegs) {
          return `<div class="lg-leg-list">${d._legs.map((lg) => `<div class="lg-leg-line ${lg.is_primary ? 'is-primary' : 'is-transit'}">${esc(lg.code || '—')}</div>`).join('')}</div>`;
        }
        const isSelfNo = /^(自驾|自行前往|自行安排|包车|大巴|当地|无需接送)$/.test(d.transport_no);
        if (d.transport_no) return isSelfNo ? `<span class="lg-self-tag">${esc(d.transport_no)}</span>` : `<strong>${esc(d.transport_no)}</strong>`;
        if (d._isDirty) return '<span class="lg-dirty-tag">待清洗</span>';
        if (d._isPendingTicket) return '<span class="lg-pending-tag">待出票</span>';
        return '<span class="meta-caption">未填</span>';
      },
    },
    {
      title: '解析状态',
      field: 'parse_state',
      width: 98,
      minWidth: 80,
      resizable: true,
      ...hdr('解析状态', 'tag'),
      formatter: (cell) => {
        const v = cell.getValue();
        if (v === '已识别') return '<span class="mv-tag">已识别</span>';
        if (v === '待清洗') return '<span class="lg-dirty-tag">待清洗</span>';
        if (v === '待出票') return '<span class="lg-pending-tag">待出票</span>';
        return '<span class="meta-caption">未填</span>';
      },
    },
    {
      title: '时间',
      field: 'trip_time',
      width: 128,
      minWidth: 94,
      resizable: true,
      cssClass: 'tabular',
      ...hdr('时间', 'clock'),
      formatter: (cell) => {
        const d = cell.getRow().getData();
        if (!d) return '—';
        if (d._hasMultiLegs && d._parsedTimeSegs.length >= d._legs.length) {
          return `<div class="lg-leg-list">${d._legs.map((lg, idx) => `<div class="lg-leg-line ${lg.is_primary ? 'is-primary' : 'is-transit'}">${esc((d._parsedTimeSegs[idx] && d._parsedTimeSegs[idx].time) || '—')}</div>`).join('')}</div>`;
        }
        return esc(d.trip_time || '—');
      },
    },
    {
      title: '出发-到达',
      field: 'route',
      width: 168,
      minWidth: 112,
      resizable: true,
      ...hdr('出发-到达', 'text'),
      tooltip: smartCellTooltip,
      formatter: (cell) => {
        const d = cell.getRow().getData();
        if (!d) return '—';
        const routeSegs = d.route ? d.route.split(/[/；;]+/).map((x) => x.trim()).filter(Boolean) : [];
        if (d._hasMultiLegs && routeSegs.length >= d._legs.length) {
          return `<div class="lg-leg-list">${d._legs.map((lg, idx) => `<div class="lg-leg-line ${lg.is_primary ? 'is-primary' : 'is-transit'}">${esc(routeSegs[idx] || '—')}</div>`).join('')}</div>`;
        }
        return esc(d.route || '—');
      },
    },
    {
      title: '联系 / 邀请人',
      field: 'contact',
      width: 158,
      minWidth: 110,
      resizable: true,
      cssClass: 'tabular',
      ...hdr('联系 / 邀请人', 'phone'),
      formatter: (cell) => {
        const d = cell.getRow().getData();
        const g = d?._g;
        if (!g) return '<span class="meta-caption">—</span>';
        const parts = [];
        if (g.mobile) parts.push(`<div class="lg-sub-line">${esc(g.mobile)}</div>`);
        if (g.inviter) parts.push(`<div class="meta-caption">邀：${esc(g.inviter)}${g.inviter_phone ? ` ${esc(g.inviter_phone)}` : ''}</div>`);
        return parts.length ? `<div class="lg-leg-list">${parts.join('')}</div>` : '<span class="meta-caption">—</span>';
      },
    },
  ];

  if (canEditTrips) {
    cols.push({
      title: '到场状态',
      field: 'att_label',
      width: 104,
      minWidth: 88,
      resizable: false,
      ...hdr('到场状态', 'select'),
      formatter: (cell) => {
        const d = cell.getRow().getData();
        if (!d) return '';
        return `<select class="tf-guest-sel" data-att-guest="${esc(d.id)}" data-id="${esc(pid)}">
          <option value="confirmed" ${d.att === 'confirmed' ? 'selected' : ''}>正常</option>
          <option value="delayed" ${d.att === 'delayed' ? 'selected' : ''}>晚到</option>
          <option value="cancelled" ${d.att === 'cancelled' ? 'selected' : ''}>未成行</option>
        </select>`;
      },
    });
  }

  cols.push({
    title: '备注',
    field: 'note',
    width: 72,
    minWidth: 58,
    hozAlign: 'center',
    resizable: true,
    ...hdr('备注', 'text'),
    formatter: (cell) => {
      const tip = String(cell.getValue() || '').trim();
      return tip ? `<span class="lg-remark-ico" data-tip="${esc(tip)}">${icon('file')}</span>` : '<span class="meta-caption">—</span>';
    },
  });

  if (canEditTrips) {
    cols.push({
      title: '',
      field: '_ops',
      frozen: true,
      width: 46,
      minWidth: 44,
      maxWidth: 52,
      hozAlign: 'center',
      headerHozAlign: 'center',
      headerSort: false,
      resizable: false,
      cssClass: 'mv-ops-cell is-compact-ops',
      formatter: () => `<button type="button" class="mv-row-more-btn" aria-label="行程操作" title="操作">${ICON_MORE_VERTICAL}</button>`,
      cellClick: (ev, cell) => {
        const btn = ev.target?.closest?.('.mv-row-more-btn');
        if (!btn) return;
        ev.stopPropagation();
        const d = cell.getRow().getData();
        if (!d) return;
        openRowActionMenu(btn, [
          {
            label: `编辑${dirLabel}行程`,
            action: 'open-trip-edit-modal',
            attrs: { id: pid, gid: d.id, dir },
            tip: `手动修正该人员的${dirLabel}信息`,
          },
          {
            label: '打开完整人员卡',
            action: 'open-master-edit',
            attrs: { id: pid, gid: d.id },
          },
        ]);
      },
    });
  }

  return cols;
}

function captureTripsView() {
  if (!_activeTripsGrid?.table) return;
  try {
    const holder = _activeTripsGrid.el?.querySelector('.tabulator-tableholder');
    _preservedTripsView.set(_activeTripsGrid.scopeKey, {
      scrollTop: holder ? holder.scrollTop : 0,
      scrollLeft: holder ? holder.scrollLeft : 0,
      feishuSnap: _activeTripsGrid.ctrl?.getSnapshot() || {},
    });
  } catch {}
}

export function destroyTripsGrid() {
  closeAllGridPopovers();
  if (!_activeTripsGrid) return;
  captureTripsView();
  try {
    _activeTripsGrid.table?.destroy();
  } catch {}
  _activeTripsGrid = null;
}

export function mountOrUpdateTripsGrid(project) {
  const host = document.getElementById('tripsTabulatorHost');
  if (!host || !project?.id) {
    destroyTripsGrid();
    return;
  }
  const dataset = buildTripsDataset(project);
  const canEditTrips = canEditSubTab('trips');
  const scopeKey = `${project.id}:${dataset.dir}`;
  const colSig = `${scopeKey}|ed:${canEditTrips}`;
  const colMeta = [
    { field: 'name', label: '姓名' },
    { field: 'dept', label: '部门' },
    { field: 'trip_date', label: `${dataset.dirLabel}日期` },
    { field: 'transport_no', label: '航班/车次' },
    { field: 'parse_state', label: '解析状态' },
    { field: 'trip_time', label: '时间' },
    { field: 'route', label: '出发-到达' },
    { field: 'contact', label: '联系/邀请人' },
    { field: 'att_label', label: '到场状态' },
    { field: 'note', label: '备注' },
  ];

  if (_activeTripsGrid && _activeTripsGrid.el === host && _activeTripsGrid.scopeKey === scopeKey) {
    if (_activeTripsGrid.colSig !== colSig) {
      _activeTripsGrid.colSig = colSig;
      _activeTripsGrid.table.setColumns(buildTripsColumns(project.id, dataset.dir, dataset.dirLabel, canEditTrips, _activeTripsGrid.ctrl));
    }
    _activeTripsGrid.table.replaceData(dataset.rows);
    _activeTripsGrid.ctrl.bindTable(_activeTripsGrid.table, dataset.rows, colMeta);
    return;
  }

  destroyTripsGrid();
  const preserved = _preservedTripsView.get(scopeKey) || null;
  const ctrl = createFeishuGridController({
    scopeKey: `trips:${scopeKey}`,
    filterChipsHostId: 'tripsFilterChips',
  });
  if (preserved?.feishuSnap) ctrl.restoreSnapshot(preserved.feishuSnap);

  const dataSig = computeRowsSignature(dataset.rows);
  const table = new Tabulator(host, {
    data: dataset.rows,
    index: 'id',
    columns: buildTripsColumns(project.id, dataset.dir, dataset.dirLabel, canEditTrips, ctrl),
    layout: 'fitData',
    height: '100%',
    nestedFieldSeparator: false,
    renderVertical: 'virtual',
    renderHorizontal: 'basic',
    renderVerticalBuffer: 260,
    movableColumns: true,
    resizableColumnGuide: true,
    columnDefaults: { headerTooltip: false },
    placeholder: '<div class="mv-tab-empty">当前筛选条件下暂无人员</div>',
    rowFormatter: (row) => {
      const d = row.getData();
      const el = row.getElement();
      if (!d || !el) return;
      el.classList.toggle('is-conflict-row', Boolean(d._hasConflict));
      el.classList.toggle('is-cancelled-row', d.att === 'cancelled');
    },
  });

  table.on('tableBuilt', () => {
    ctrl.bindTable(table, dataset.rows, colMeta);
    attachSyncedHorizontalScroll(host, table);
    if (preserved) {
      requestAnimationFrame(() => {
        const holder = host.querySelector('.tabulator-tableholder');
        const headerContents = host.querySelector('.tabulator-header-contents');
        const footerCalcs = host.querySelector('.tabulator-footer .tabulator-calcs-holder');
        if (holder) {
          holder.scrollTop = preserved.scrollTop || 0;
          const sl = preserved.scrollLeft || 0;
          holder.scrollLeft = sl;
          if (headerContents) headerContents.scrollLeft = sl;
          if (footerCalcs) footerCalcs.scrollLeft = sl;
        }
      });
    }
  });

  table.on('columnResized', () => {
    ctrl.markResized();
  });

  _activeTripsGrid = { scopeKey, pid: project.id, el: host, table, colSig, dataSig, ctrl };
}

export function updateTripsGridInPlace(project) {
  if (!_activeTripsGrid || !_activeTripsGrid.table || !project?.id || _activeTripsGrid.pid !== project.id) {
    return false;
  }
  const host = document.getElementById('tripsTabulatorHost');
  if (!host || host !== _activeTripsGrid.el) return false;
  const dataset = buildTripsDataset(project);
  if (`${project.id}:${dataset.dir}` !== _activeTripsGrid.scopeKey) return false;
  const nextSig = computeRowsSignature(dataset.rows);
  if (nextSig !== _activeTripsGrid.dataSig) {
    _activeTripsGrid.dataSig = nextSig;
    _activeTripsGrid.table.replaceData(dataset.rows);
    _activeTripsGrid.ctrl.updateRows(dataset.rows);
  }
  return true;
}

export function clearTripsGridHeaderFilters() {
  _activeTripsGrid?.ctrl?.clearAllFilters();
  if (_activeTripsGrid?.scopeKey && _preservedTripsView.has(_activeTripsGrid.scopeKey)) {
    const p = _preservedTripsView.get(_activeTripsGrid.scopeKey);
    if (p?.feishuSnap) p.feishuSnap.filters = {};
  }
}
