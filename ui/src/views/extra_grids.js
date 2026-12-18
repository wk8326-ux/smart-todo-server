/**
 * Secondary Tabulator grids with unified Feishu Bitable-style single-row headers:
 * 1. Standard Sheet Preview Drawer (#sheetDrawerTabulatorHost)
 * 2. Transfers Scatter/Special Guests Table (#transferScatterTabulatorHost)
 */
import { TabulatorFull as Tabulator } from 'tabulator-tables';
import { canEditSubTab, esc, state } from '../state.js';
import { buildTransferModel } from './transfers.js';
import {
  attachSyncedHorizontalScroll,
  closeAllGridPopovers,
  countFilledBottomCalc,
  createFeishuGridController,
  makeFeishuHeaderTitleFormatter,
  smartCellTooltip,
  zhSorter,
} from './tabulator_base.js';

const MODE_SHORT = { bus: '大巴', car: '专车', host: '邀请人', self: '自行' };

function fmtShortDay(ymd) {
  const s = String(ymd || '').trim();
  const m = s.match(/^\d{4}-(\d{2})-(\d{2})$/);
  return m ? `${Number(m[1])}/${Number(m[2])}` : s;
}

function fmtInviterText(g) {
  const n = String(g?.inviter || '').trim();
  const p = String(g?.inviter_phone || '').trim();
  return [n, p].filter(Boolean).join(' ');
}

// =========================================================================
// 1. Standard Sheet Preview Drawer Grid
// =========================================================================
let _sheetGrid = null;

function buildSheetDrawerData() {
  const sd = state.sheetDrawer;
  if (!sd || !sd.open || sd.loading || !sd.data) return null;
  const data = sd.data;
  const reqCols = Array.isArray(data.required_columns) ? data.required_columns : [];
  const optCols = Array.isArray(data.optional_columns) ? data.optional_columns : [];
  const cols = Array.isArray(data.columns) ? data.columns : [...reqCols, ...optCols];
  const allRows = Array.isArray(data.rows) ? data.rows : [];
  const q = String(sd.search || '').trim().toLowerCase();
  const filtered = q
    ? allRows.filter((r) => Object.values(r).some((v) => String(v ?? '').toLowerCase().includes(q)))
    : allRows;
  const rows = filtered.map((r, idx) => ({ _idx: idx + 1, ...r }));
  return { cols, rows, sig: `${sd.projectId}:${sd.module}:${cols.join('|')}` };
}

export function destroySheetDrawerGrid() {
  closeAllGridPopovers();
  if (!_sheetGrid) return;
  try {
    _sheetGrid.table?.destroy();
  } catch {}
  _sheetGrid = null;
}

export function mountOrUpdateSheetDrawerGrid() {
  const host = document.getElementById('sheetDrawerTabulatorHost');
  const payload = buildSheetDrawerData();
  if (!host || !payload) {
    destroySheetDrawerGrid();
    return;
  }
  if (_sheetGrid && _sheetGrid.el === host && _sheetGrid.sig === payload.sig) {
    _sheetGrid.table.replaceData(payload.rows);
    _sheetGrid.ctrl.updateRows(payload.rows);
    return;
  }
  destroySheetDrawerGrid();

  const ctrl = createFeishuGridController({
    scopeKey: `sheet:${payload.sig}`,
    filterChipsHostId: 'sheetDrawerFilterChips',
  });
  const colMeta = payload.cols.map((c) => ({ field: c, label: c }));
  const columns = payload.cols.map((colName, idx) => ({
    title: colName,
    field: colName,
    frozen: idx === 0,
    width: idx === 0 ? 124 : 132,
    minWidth: 80,
    resizable: true,
    headerSort: false,
    sorter: zhSorter,
    titleFormatter: makeFeishuHeaderTitleFormatter(colName, idx === 0 ? 'person' : 'text', (f) => ctrl.getHeaderState(f)),
    headerClick: (ev, col) => ctrl.onHeaderClick(ev, col),
    bottomCalc: idx === 0 ? (values) => `共 ${values.length} 条` : countFilledBottomCalc,
    tooltip: smartCellTooltip,
    formatter: (cell) => {
      const v = String(cell.getValue() ?? '').trim();
      return v ? esc(v) : '<span class="meta-caption">—</span>';
    },
  }));

  const table = new Tabulator(host, {
    data: payload.rows,
    index: '_idx',
    columns,
    layout: 'fitData',
    height: '100%',
    nestedFieldSeparator: false,
    renderVertical: 'virtual',
    renderHorizontal: 'basic',
    renderVerticalBuffer: 260,
    movableColumns: true,
    resizableColumnGuide: true,
    columnDefaults: { headerTooltip: false },
    placeholder: '<div class="mv-tab-empty">无匹配表单记录</div>',
  });

  table.on('tableBuilt', () => {
    ctrl.bindTable(table, payload.rows, colMeta);
    attachSyncedHorizontalScroll(host, table);
  });

  table.on('columnResized', () => {
    ctrl.markResized();
  });

  _sheetGrid = { el: host, table, sig: payload.sig, ctrl };
}

export function updateSheetDrawerGridInPlace() {
  if (!_sheetGrid || !_sheetGrid.table) return false;
  const host = document.getElementById('sheetDrawerTabulatorHost');
  if (!host || host !== _sheetGrid.el) return false;
  const payload = buildSheetDrawerData();
  if (!payload || payload.sig !== _sheetGrid.sig) return false;
  _sheetGrid.table.replaceData(payload.rows);
  _sheetGrid.ctrl.updateRows(payload.rows);
  return true;
}

// =========================================================================
// 2. Transfers Scatter / Special Guests Table
// =========================================================================
let _scatterGrid = null;
const _preservedScatterView = new Map();

export function destroyTransferScatterGrid() {
  closeAllGridPopovers();
  if (!_scatterGrid) return;
  try {
    const holder = _scatterGrid.el?.querySelector('.tabulator-tableholder');
    _preservedScatterView.set(_scatterGrid.pid, {
      scrollTop: holder ? holder.scrollTop : 0,
      scrollLeft: holder ? holder.scrollLeft : 0,
      feishuSnap: _scatterGrid.ctrl?.getSnapshot() || {},
    });
    _scatterGrid.table?.destroy();
  } catch {}
  _scatterGrid = null;
}

export function mountOrUpdateTransferScatterGrid(project) {
  const host = document.getElementById('transferScatterTabulatorHost');
  if (!host || !project?.id) {
    destroyTransferScatterGrid();
    return;
  }
  const pid = project.id;
  const board = state.logisticsBoards?.[pid];
  if (!board) {
    destroyTransferScatterGrid();
    return;
  }
  const model = buildTransferModel(pid, board);
  const canEdit = canEditSubTab('transfers');
  const rows = (model.scatterItems || []).map((it, idx) => ({
    id: `${it.blockId}:${it.guestId}:${idx}`,
    day: it.day || '',
    day_short: fmtShortDay(it.day),
    direction: it.direction === 'arrival' ? '接机' : '送机',
    code: it.code || '',
    station: it.station || '',
    guest_name: String(it.guest?.name || '').trim(),
    mobile: String(it.guest?.mobile || '').trim(),
    dept: String(it.guest?.dept || '').trim(),
    is_staff: Number(it.guest?.is_staff || 0) === 1,
    hotel: it.hotel || '',
    inviter: fmtInviterText(it.guest),
    mode: it.mode || '',
    mode_label: it.mode ? (MODE_SHORT[it.mode] || it.mode) : '待安排',
    note: it.note || '',
    reason: it.reason || '',
    _it: it,
  }));

  const sig = `${pid}|ed:${canEdit}`;
  if (_scatterGrid && _scatterGrid.el === host && _scatterGrid.sig === sig) {
    _scatterGrid.table.replaceData(rows);
    _scatterGrid.ctrl.updateRows(rows);
    return;
  }
  destroyTransferScatterGrid();

  const preserved = _preservedScatterView.get(pid) || null;
  const ctrl = createFeishuGridController({
    scopeKey: `scatter:${pid}`,
    filterChipsHostId: 'scatterFilterChips',
  });
  if (preserved?.feishuSnap) ctrl.restoreSnapshot(preserved.feishuSnap);

  const hdr = (label, type) => ({
    headerSort: false,
    sorter: zhSorter,
    titleFormatter: makeFeishuHeaderTitleFormatter(label, type, (f) => ctrl.getHeaderState(f)),
    headerClick: (ev, col) => ctrl.onHeaderClick(ev, col),
  });

  const colMeta = [
    { field: 'guest_name', label: '姓名/手机' },
    { field: 'day_short', label: '日期' },
    { field: 'direction', label: '方向' },
    { field: 'code', label: '航班/站点' },
    { field: 'hotel', label: '酒店' },
    { field: 'inviter', label: '邀请人' },
    { field: 'mode_label', label: '处理方式' },
    { field: 'note', label: '派车/备注' },
  ];

  const columns = [
    {
      title: '姓名 / 手机',
      field: 'guest_name',
      frozen: true,
      width: 142,
      minWidth: 108,
      resizable: true,
      ...hdr('姓名 / 手机', 'person'),
      bottomCalc: (values) => `共 ${values.length} 人`,
      formatter: (cell) => {
        const d = cell.getRow().getData();
        if (!d) return '';
        const sub = d.mobile
          ? `<div class="meta-caption tabular">${esc(d.mobile)}</div>`
          : (d.dept ? `<div class="meta-caption">${esc(d.dept)}</div>` : '');
        return `<div class="lg-leg-list"><div><strong>${esc(d.guest_name)}</strong>${d.is_staff ? ' <span class="tf-role-tag">员工</span>' : ''}</div>${sub}</div>`;
      },
    },
    {
      title: '日期',
      field: 'day_short',
      width: 84,
      minWidth: 68,
      resizable: true,
      cssClass: 'tabular',
      ...hdr('日期', 'date'),
    },
    {
      title: '方向',
      field: 'direction',
      width: 84,
      minWidth: 68,
      resizable: true,
      ...hdr('方向', 'select'),
    },
    {
      title: '航班/站点',
      field: 'code',
      width: 138,
      minWidth: 100,
      resizable: true,
      ...hdr('航班/站点', 'flight'),
      formatter: (cell) => {
        const d = cell.getRow().getData();
        if (!d) return '';
        const it = d._it;
        return `<div class="lg-leg-list">
          <button type="button" class="tf-link-btn tabular" data-action="tf-drill-block" data-id="${esc(pid)}" data-day="${esc(it.day)}" data-block="${esc(it.blockId)}" data-tip="定位到该批次">${esc(d.code)}</button>
          ${d.station ? `<div class="meta-caption">${esc(d.station)}</div>` : ''}
        </div>`;
      },
    },
    {
      title: '酒店',
      field: 'hotel',
      width: 132,
      minWidth: 92,
      resizable: true,
      ...hdr('酒店', 'hotel'),
      formatter: (cell) => {
        const v = String(cell.getValue() || '').trim();
        return v ? `<span class="tf-hotel-mini">${esc(v)}</span>` : '<span class="meta-caption">未分店</span>';
      },
    },
    {
      title: '邀请人',
      field: 'inviter',
      width: 130,
      minWidth: 92,
      resizable: true,
      cssClass: 'tabular',
      ...hdr('邀请人', 'person'),
      formatter: (cell) => {
        const v = String(cell.getValue() || '').trim();
        return v ? `<span class="tf-host-inline tabular">${esc(v)}</span>` : '<span class="meta-caption">—</span>';
      },
    },
    {
      title: '处理方式',
      field: 'mode_label',
      width: 134,
      minWidth: 112,
      resizable: true,
      ...hdr('处理方式', 'select'),
      formatter: (cell) => {
        const d = cell.getRow().getData();
        const it = d?._it;
        if (!it) return '';
        const isBlockLevel = !it.isOverride && Boolean(it.mode);
        const firstOpt = isBlockLevel
          ? (it.blockCount === 1
            ? '<option value="clear_block">待安排（清除）</option>'
            : `<option value="follow" selected>跟随批次(${esc(MODE_SHORT[it.mode] || it.mode)})</option>`)
          : `<option value="follow" ${!it.mode ? 'selected' : ''}>待安排</option>`;
        return `<select class="tf-guest-sel" ${!canEdit ? 'disabled' : ''} data-tf-guest-ov="1" data-id="${esc(pid)}" data-block="${esc(it.blockId)}" data-gid="${esc(it.guestId)}">
          ${firstOpt}
          <option value="self" ${it.mode === 'self' && (!isBlockLevel || it.blockCount === 1) ? 'selected' : ''}>自行安排</option>
          <option value="car" ${it.mode === 'car' && (!isBlockLevel || it.blockCount === 1) ? 'selected' : ''}>单独派车</option>
          <option value="host" ${it.mode === 'host' && (!isBlockLevel || it.blockCount === 1) ? 'selected' : ''}>交由邀请人</option>
        </select>`;
      },
    },
    {
      title: '派车 / 备注',
      field: 'note',
      width: 196,
      minWidth: 130,
      resizable: true,
      ...hdr('派车 / 备注', 'text'),
      formatter: (cell) => {
        const d = cell.getRow().getData();
        const it = d?._it;
        if (!it) return '';
        if (it.mode && canEdit) {
          return `<input type="text" class="tf-input tf-ov-note-input" data-tf-guest-note="1" data-id="${esc(pid)}" data-block="${esc(it.blockId)}" data-gid="${esc(it.guestId)}" data-mode="${esc(it.mode)}" value="${esc(it.note || '')}" placeholder="${it.mode === 'car' ? '车牌/司机电话' : '备注'}" />`;
        }
        return `<span class="meta-caption">${esc(it.note || it.reason || '—')}</span>`;
      },
    },
  ];

  const table = new Tabulator(host, {
    data: rows,
    index: 'id',
    columns,
    layout: 'fitData',
    height: '100%',
    nestedFieldSeparator: false,
    renderVertical: 'virtual',
    renderHorizontal: 'basic',
    renderVerticalBuffer: 220,
    resizableColumnGuide: true,
    columnDefaults: { headerTooltip: false },
    placeholder: '<div class="mv-tab-empty">当前暂无零散或特殊例外人员</div>',
  });

  table.on('tableBuilt', () => {
    ctrl.bindTable(table, rows, colMeta);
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

  _scatterGrid = { pid, el: host, table, sig, ctrl };
}
