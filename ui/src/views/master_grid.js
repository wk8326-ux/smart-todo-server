/**
 * Master Table powered by Tabulator + Feishu Bitable-style single-row headers,
 * 4-in-1 multi-select checkbox filter popover, colored group bands, frozen name
 * & 46px vertical-dots ops menu, virtual scroll, and double-click inline editing.
 */
import { TabulatorFull as Tabulator } from 'tabulator-tables';
import {
  esc,
  getMasterColWidths,
  hasBusinessAction,
  resetMasterColOrder,
  resetMasterColWidths,
  saveMasterColOrder,
  saveMasterColWidth,
  saveMasterHiddenCols,
  state,
} from '../state.js';
import {
  buildMasterDataset,
  formatTripCell,
} from './master_data.js';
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

const GROUP_COLORS = {
  basic: '#3370FF',
  trips: '#00B42A',
  logistics: '#FF7D00',
};
const FALLBACK_GRP_COLORS = ['#722ED1', '#14C9C9', '#F53F3F', '#3370FF'];

const FIELD_ICON_TYPE = {
  name: 'person',
  dept: 'select',
  gender: 'select',
  mobile: 'phone',
  id_card: 'number',
  is_staff: 'tag',
  vip_level: 'tag',
  inviter: 'person',
  arr_date: 'date',
  arr_flight: 'flight',
  arr_time: 'clock',
  dep_date: 'date',
  dep_flight: 'flight',
  dep_time: 'clock',
  hotel: 'hotel',
  diet: 'tag',
  note: 'text',
};

let _activeGrid = null;
const _preservedViewByProject = new Map();

function getGroupColor(gid, idx = 0) {
  return GROUP_COLORS[gid] || FALLBACK_GRP_COLORS[idx % FALLBACK_GRP_COLORS.length];
}

function getGroupCssClass(gid, idx = 0) {
  if (gid === 'basic' || gid === 'trips' || gid === 'logistics') return `fs-grp-${gid}`;
  return `fs-grp-c${idx % FALLBACK_GRP_COLORS.length}`;
}

function buildColumnDefs(dataset, opts, ctrl) {
  const { pid, visibleCols, activeGroups } = dataset;
  const { canEditMaster, canRemoveMaster } = opts;
  const savedWidths = getMasterColWidths(pid);
  const groupById = new Map(activeGroups.map((g, i) => [g.id, { ...g, color: getGroupColor(g.id, i), cssCls: getGroupCssClass(g.id, i) }]));

  const isCellEditable = (cell) => {
    if (!canEditMaster) return false;
    const d = cell.getRow().getData();
    return Boolean(d && !d._isCancelled);
  };

  const nameCol = {
    title: '姓名',
    field: 'name',
    frozen: true,
    width: savedWidths.name || 138,
    minWidth: 100,
    resizable: true,
    headerSort: false,
    sorter: zhSorter,
    titleFormatter: makeFeishuHeaderTitleFormatter('姓名', 'person', (f) => ctrl.getHeaderState(f)),
    headerClick: (ev, col) => ctrl.onHeaderClick(ev, col),
    bottomCalc: (values) => `共 ${values.length} 人`,
    formatter: (cell) => {
      const d = cell.getRow().getData();
      if (!d) return '';
      return `<div class="mv-name-cell"><strong>${esc(d.name || '')}</strong>${d._isVip ? '<span class="mv-tag is-vip">VIP</span>' : ''}${d._hasConflict ? `<span class="mv-tag is-err" title="${esc(d._cfTip)}">冲突</span>` : ''}${d._isCancelled ? '<span class="mv-tag is-err">已退出</span>' : ''}</div>`;
    },
  };

  const buildDataCol = (col) => {
    const fType = FIELD_ICON_TYPE[col.key] || 'text';
    const colEditable = canEditMaster && Boolean(col.editable);
    const def = {
      title: col.label,
      field: col.key,
      width: savedWidths[col.key] || col.width || 128,
      minWidth: 72,
      resizable: true,
      headerSort: false,
      sorter: zhSorter,
      titleFormatter: makeFeishuHeaderTitleFormatter(col.label, fType, (f) => ctrl.getHeaderState(f), { editable: colEditable }),
      headerClick: (ev, c) => ctrl.onHeaderClick(ev, c),
      cssClass: col.tabular ? 'tabular' : '',
      bottomCalc: countFilledBottomCalc,
      tooltip: smartCellTooltip,
    };

    if (col.editable === 'input') {
      def.editor = 'input';
      def.editable = isCellEditable;
      def.cssClass = `${def.cssClass} ${canEditMaster ? 'mv-editable-cell' : 'mv-readonly-cell'}`.trim();
    } else if (col.editable === 'gender') {
      def.editor = 'list';
      def.editorParams = { values: { '': '(清空)', 男: '男', 女: '女' }, clearable: true };
      def.editable = isCellEditable;
      def.cssClass = `${def.cssClass} ${canEditMaster ? 'mv-editable-cell' : 'mv-readonly-cell'}`.trim();
    } else if (canEditMaster) {
      def.cssClass = `${def.cssClass} mv-readonly-cell`.trim();
    }

    if (col.key === 'mobile') {
      def.formatter = (cell) => {
        const v = String(cell.getValue() || '').trim();
        return v ? esc(v) : '<span class="mv-miss-txt">待补</span>';
      };
    } else if (col.key === 'is_staff') {
      def.formatter = (cell) => (cell.getValue() === '员工'
        ? '<span class="mv-tag">员工</span>'
        : '<span class="meta-caption">嘉宾</span>');
    } else if (col.key === 'vip_level') {
      def.formatter = (cell) => {
        const v = String(cell.getValue() || '').trim();
        const d = cell.getRow().getData();
        return v ? `<span class="mv-tag ${d?._isVip ? 'is-vip' : ''}">${esc(v)}</span>` : '<span class="meta-caption">—</span>';
      };
    } else if (col.key === 'inviter') {
      def.formatter = (cell) => {
        const d = cell.getRow().getData();
        const v = String(cell.getValue() || '').trim();
        if (!v && !d?._inviterPhone) return '<span class="meta-caption">—</span>';
        return `${esc(v || '—')}${d?._inviterPhone ? ` <span class="meta-caption tabular">${esc(d._inviterPhone)}</span>` : ''}`;
      };
    } else if (['arr_date', 'arr_flight', 'arr_time', 'dep_date', 'dep_flight', 'dep_time'].includes(col.key)) {
      def.formatter = (cell) => formatTripCell(cell.getRow().getData(), col.key);
    } else if (col.key === 'hotel') {
      def.formatter = (cell) => {
        const d = cell.getRow().getData();
        const v = String(cell.getValue() || '').trim();
        if (v) return esc(v);
        return d?._isCancelled ? '<span class="meta-caption">—</span>' : '<span class="mv-miss-txt">待分房</span>';
      };
    } else if (col.key === 'diet') {
      def.formatter = (cell) => {
        const v = String(cell.getValue() || '').trim();
        return v ? `<span class="mv-tag is-diet">${esc(v)}</span>` : '<span class="meta-caption">—</span>';
      };
    } else {
      def.formatter = (cell) => {
        const v = String(cell.getValue() || '').trim();
        return v ? esc(v) : '<span class="meta-caption">—</span>';
      };
    }
    return def;
  };

  const middleDefs = [];
  for (const col of visibleCols) {
    const colDef = buildDataCol(col);
    const gid = col.group && groupById.has(col.group) ? col.group : '';
    if (gid) {
      const prev = middleDefs[middleDefs.length - 1];
      if (prev && prev._groupId === gid && Array.isArray(prev.columns)) {
        prev.columns.push(colDef);
      } else {
        const grp = groupById.get(gid);
        const gColor = grp?.color || '#3370FF';
        middleDefs.push({
          title: grp?.label || gid,
          _groupId: gid,
          cssClass: grp?.cssCls || 'fs-grp-basic',
          headerHozAlign: 'left',
          titleFormatter: () => `<span class="fs-grp-band-title"><span class="fs-grp-dot" style="background:${gColor}"></span><span>${esc(grp?.label || gid)}</span></span>`,
          columns: [colDef],
        });
      }
    } else {
      middleDefs.push(colDef);
    }
  }

  const opsCol = {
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
    formatter: (cell) => {
      const d = cell.getRow().getData();
      if (!d) return '';
      if (d._isCancelled && !canEditMaster) return '<span class="meta-caption">—</span>';
      return `<button type="button" class="mv-row-more-btn" aria-label="更多操作" title="操作">${ICON_MORE_VERTICAL}</button>`;
    },
    cellClick: (ev, cell) => {
      const btn = ev.target?.closest?.('.mv-row-more-btn');
      if (!btn) return;
      ev.stopPropagation();
      const d = cell.getRow().getData();
      if (!d) return;
      const entity = `${d.name || ''}${d.dept ? `（${d.dept}）` : ''}`;
      const items = [];
      if (d._isCancelled) {
        if (canEditMaster) {
          items.push({
            label: '彻底清除',
            action: 'master-remove',
            danger: true,
            attrs: { id: pid, gid: d._gid },
            tip: '彻底清除并归档此已退出人员',
          });
        }
      } else {
        if (canEditMaster) {
          items.push({
            label: '编辑信息',
            action: 'open-master-edit',
            attrs: { id: pid, gid: d._gid },
            tip: '编辑完整信息并同步至各模块',
          });
        }
        items.push({
          label: '发起协同',
          action: 'master-propose-collab',
          attrs: { id: pid, entity },
          tip: '发起变更协同知会',
        });
        if (canRemoveMaster) {
          items.push({
            label: '移出名单',
            action: 'master-remove',
            danger: true,
            attrs: { id: pid, gid: d._gid },
          });
        }
      }
      openRowActionMenu(btn, items);
    },
  };

  return [nameCol, ...middleDefs, opsCol];
}

async function persistInlineCellEdit(pid, cell, callbacks) {
  const field = cell.getField();
  const newVal = String(cell.getValue() ?? '').trim();
  const oldVal = String(cell.getOldValue() ?? '').trim();
  if (newVal === oldVal) return;

  const rowData = cell.getRow().getData();
  const g = rowData?._g;
  if (!g || !rowData?._gid) {
    cell.restoreOldValue();
    return;
  }

  const extraFields = g.extra_fields && typeof g.extra_fields === 'object' ? { ...g.extra_fields } : {};
  const payloadGuest = {
    guest_id: rowData._gid,
    name: String(g.name || '').trim(),
    dept: String(g.dept || g.department || '').trim(),
    gender: String(g.gender || g.sex || '').trim(),
    mobile: String(g.mobile || g.phone || '').trim(),
    id_card: String(g.id_card || '').trim(),
    is_staff: Number(g.is_staff || 0) === 1 ? 1 : 0,
    vip_level: String(g.vip_level || g.role || g.title || '').trim(),
    inviter: String(g.inviter || '').trim(),
    inviter_phone: String(g.inviter_phone || '').trim(),
    diet_note: String(g.diet_note || g.diet || '').trim(),
    attendance_status: g.attendance_status || 'confirmed',
    source_note: String(g.source_note || g.note || g.remarks || '').trim(),
    arr_date: rowData.arr_date || '',
    arr_flight: rowData.arr_flight || '',
    arr_time: rowData.arr_time || '',
    arr_route: rowData._arrRoute || '',
    arr_remark: rowData._arrRemark || '',
    dep_date: rowData.dep_date || '',
    dep_flight: rowData.dep_flight || '',
    dep_time: rowData.dep_time || '',
    dep_route: rowData._depRoute || '',
    dep_remark: rowData._depRemark || '',
    extra_fields: extraFields,
  };

  if (field.startsWith('extra:')) {
    payloadGuest.extra_fields[field.slice(6)] = newVal;
  } else if (field === 'dept') {
    payloadGuest.dept = newVal;
  } else if (field === 'gender') {
    payloadGuest.gender = newVal;
  } else if (field === 'mobile') {
    payloadGuest.mobile = newVal;
  } else if (field === 'vip_level') {
    payloadGuest.vip_level = newVal;
  } else if (field === 'diet') {
    payloadGuest.diet_note = newVal;
  } else if (field === 'note') {
    payloadGuest.source_note = newVal;
    if (Object.prototype.hasOwnProperty.call(payloadGuest.extra_fields, '备注')) {
      payloadGuest.extra_fields['备注'] = newVal;
    }
  } else {
    cell.restoreOldValue();
    return;
  }

  const cellEl = cell.getElement();
  cellEl?.classList.add('is-cell-saving');
  try {
    const resp = await fetch('/api/master/guest/upsert', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({
        project_id: pid,
        notification_mode: 'notify',
        guest: payloadGuest,
      }),
    });
    const data = await resp.json().catch(() => ({}));
    cellEl?.classList.remove('is-cell-saving');
    if (!resp.ok || !data.ok) {
      cell.restoreOldValue();
      callbacks?.showToast?.(data.error || '保存失败', 'warn');
      return;
    }
    if (data.logistics_board) {
      state.logisticsBoards[pid] = data.logistics_board;
    }
    if (data.needs_review) {
      cell.restoreOldValue();
      callbacks?.showToast?.('已生成变更协同计划，请在协同抽屉确认', 'check');
      callbacks?.onNeedsReview?.(pid);
      return;
    }
    callbacks?.showToast?.('已保存', 'check');
    const proj = (state.tasks || []).find((t) => t.id === pid) || { id: pid };
    const refreshed = buildMasterDataset(proj);
    syncToolbarCountersInPlace(refreshed);
    _activeGrid?.ctrl?.updateRows(refreshed.rows);
    const updatedRow = refreshed.rows.find((r) => r.id === rowData.id);
    if (updatedRow) cell.getRow().update(updatedRow);
  } catch (err) {
    cellEl?.classList.remove('is-cell-saving');
    cell.restoreOldValue();
    callbacks?.showToast?.(`网络异常：${err?.message || '保存失败'}`, 'warn');
  }
}

function syncToolbarCountersInPlace(dataset) {
  const bar = document.querySelector('.mv-triage-bar');
  if (!bar) return;
  for (const btn of bar.querySelectorAll('[data-action="master-set-filter"]')) {
    const fk = btn.getAttribute('data-filter') || 'all';
    btn.classList.toggle('is-active', fk === dataset.filterKey);
    const cntEl = btn.querySelector('.cnt');
    if (cntEl && Object.prototype.hasOwnProperty.call(dataset.stats, fk)) {
      cntEl.textContent = String(dataset.stats[fk]);
    }
  }
}

function applyGroupBandColors(host, activeGroups) {
  if (!host) return;
  const colorByLabel = new Map(activeGroups.map((g, i) => [g.label, getGroupColor(g.id, i)]));
  host.querySelectorAll('.tabulator-col.tabulator-col-group').forEach((el) => {
    const txt = (el.querySelector('.fs-grp-band-title')?.textContent || '').trim();
    const color = colorByLabel.get(txt);
    if (color) el.style.setProperty('--fs-grp-color', color);
  });
}

function captureGridViewState() {
  if (!_activeGrid?.table || !_activeGrid?.pid) return;
  try {
    const holder = _activeGrid.el?.querySelector('.tabulator-tableholder');
    const snap = _activeGrid.ctrl?.getSnapshot() || {};
    _preservedViewByProject.set(_activeGrid.pid, {
      scrollTop: holder ? holder.scrollTop : 0,
      scrollLeft: holder ? holder.scrollLeft : 0,
      feishuSnap: snap,
    });
  } catch {}
}

export function destroyMasterGrid() {
  closeAllGridPopovers();
  if (!_activeGrid) return;
  captureGridViewState();
  try {
    _activeGrid.table?.destroy();
  } catch {}
  _activeGrid = null;
}

export function mountOrUpdateMasterGrid(project, callbacks = {}) {
  const host = document.getElementById('masterTabulatorHost');
  if (!host || !project?.id) {
    destroyMasterGrid();
    return;
  }

  const dataset = buildMasterDataset(project);
  const canEditMaster = hasBusinessAction('master.update');
  const canRemoveMaster = hasBusinessAction('master.remove');
  const colSig = `${dataset.visibleCols.map((c) => `${c.key}:${c.group || ''}`).join('|')}|ed:${canEditMaster}|rm:${canRemoveMaster}`;
  const colMeta = [
    { field: 'name', label: '姓名', hideable: false },
    ...dataset.visibleCols.map((c) => ({ field: c.key, label: c.label, hideable: true })),
  ];

  if (_activeGrid && _activeGrid.el === host && _activeGrid.pid === project.id) {
    if (_activeGrid.colSig !== colSig) {
      _activeGrid.colSig = colSig;
      _activeGrid.table.setColumns(buildColumnDefs(dataset, { canEditMaster, canRemoveMaster }, _activeGrid.ctrl));
      applyGroupBandColors(host, dataset.activeGroups);
    }
    const nextSig = computeRowsSignature(dataset.rows);
    if (_activeGrid.dataSig !== nextSig) {
      _activeGrid.dataSig = nextSig;
      _activeGrid.table.replaceData(dataset.rows);
    }
    _activeGrid.ctrl.bindTable(_activeGrid.table, dataset.rows, colMeta);
    return;
  }

  destroyMasterGrid();

  const preserved = _preservedViewByProject.get(project.id) || null;
  const ctrl = createFeishuGridController({
    scopeKey: `master:${project.id}`,
    filterChipsHostId: 'masterFilterChips',
    onHideColumn: (field) => {
      const cur = new Set(Array.isArray(state.masterHiddenCols) ? state.masterHiddenCols : []);
      cur.add(field);
      saveMasterHiddenCols(Array.from(cur));
      callbacks?.onRerender?.();
    },
  });
  if (preserved?.feishuSnap) {
    ctrl.restoreSnapshot(preserved.feishuSnap);
  }

  const columns = buildColumnDefs(dataset, { canEditMaster, canRemoveMaster }, ctrl);

  const dataSig = computeRowsSignature(dataset.rows);

  const table = new Tabulator(host, {
    data: dataset.rows,
    index: 'id',
    columns,
    layout: 'fitData',
    height: '100%',
    nestedFieldSeparator: false,
    renderVertical: 'virtual',
    renderHorizontal: 'basic',
    renderVerticalBuffer: 320,
    movableColumns: true,
    resizableColumnGuide: true,
    editTriggerEvent: 'dblclick',
    columnDefaults: { headerTooltip: false },
    placeholder: '<div class="mv-tab-empty">当前筛选条件下无匹配人员</div>',
    rowFormatter: (row) => {
      const d = row.getData();
      const el = row.getElement();
      if (!d || !el) return;
      el.classList.toggle('is-conflict-row', Boolean(d._hasConflict));
      el.classList.toggle('is-cancelled-row', Boolean(d._isCancelled));
    },
  });

  table.on('tableBuilt', () => {
    applyGroupBandColors(host, dataset.activeGroups);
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

  table.on('columnResized', (column) => {
    ctrl.markResized();
    const field = column.getField();
    if (field && field !== '_ops') {
      saveMasterColWidth(project.id, field, column.getWidth());
    }
  });

  table.on('columnMoved', (_column, columnsAfter) => {
    const orderedKeys = [];
    for (const c of (columnsAfter || [])) {
      const f = c.getField?.();
      if (f && f !== 'name' && f !== '_ops') orderedKeys.push(f);
    }
    if (orderedKeys.length) {
      saveMasterColOrder(project.id, orderedKeys);
    }
  });

  table.on('cellEdited', (cell) => {
    persistInlineCellEdit(project.id, cell, callbacks);
  });

  _activeGrid = { pid: project.id, el: host, table, colSig, dataSig, ctrl };
}

export function updateMasterGridInPlace(project) {
  if (!_activeGrid || !_activeGrid.table || !project?.id || _activeGrid.pid !== project.id) {
    return false;
  }
  const host = document.getElementById('masterTabulatorHost');
  if (!host || host !== _activeGrid.el) return false;
  const dataset = buildMasterDataset(project);
  syncToolbarCountersInPlace(dataset);
  const nextSig = computeRowsSignature(dataset.rows);
  if (nextSig !== _activeGrid.dataSig) {
    _activeGrid.dataSig = nextSig;
    _activeGrid.table.replaceData(dataset.rows);
    _activeGrid.ctrl.updateRows(dataset.rows);
  }
  const searchBox = document.querySelector('.mv-triage-bar .search-box');
  if (searchBox) {
    const q = String(state.masterSearch?.[project.id] || '');
    const clearBtn = searchBox.querySelector('.search-clear');
    if (clearBtn) clearBtn.style.display = q ? '' : 'none';
  }
  return true;
}

export function clearMasterGridHeaderFilters() {
  _activeGrid?.ctrl?.clearAllFilters();
  if (_activeGrid?.pid && _preservedViewByProject.has(_activeGrid.pid)) {
    const prev = _preservedViewByProject.get(_activeGrid.pid);
    if (prev?.feishuSnap) prev.feishuSnap.filters = {};
  }
}

export function resetMasterGridLayout(pid) {
  resetMasterColWidths(pid);
  resetMasterColOrder(pid);
  if (_preservedViewByProject.has(pid)) {
    _preservedViewByProject.delete(pid);
  }
  destroyMasterGrid();
}
