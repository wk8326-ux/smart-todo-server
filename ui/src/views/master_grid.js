/**
 * Master Table powered by native Tabulator (virtual scroll, column groups,
 * native header sorting/filtering, frozen name/ops columns, resizable & movable
 * columns, bottom summary bar, and double-click inline editing).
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
  state,
} from '../state.js';
import {
  buildMasterDataset,
  formatTripCell,
} from './master_data.js';

// --- Active Tabulator instance & state preservation across full renders ---
let _activeGrid = null;
const _preservedViewByProject = new Map();

function zhSorter(a, b) {
  const sa = String(a ?? '').trim();
  const sb = String(b ?? '').trim();
  if (!sa && !sb) return 0;
  if (!sa) return 1;
  if (!sb) return -1;
  return sa.localeCompare(sb, 'zh-Hans-CN', { numeric: true });
}

function listHeaderFilterFunc(headerValue, rowValue) {
  if (headerValue == null || headerValue === '') return true;
  const rv = String(rowValue ?? '').trim();
  if (Array.isArray(headerValue)) {
    if (headerValue.length === 0) return true;
    return headerValue.some((hv) => (hv === '__EMPTY__' ? rv === '' : rv === String(hv)));
  }
  return headerValue === '__EMPTY__' ? rv === '' : rv === String(headerValue);
}

function buildColumnDefs(dataset, opts) {
  const { pid, visibleCols, activeGroups } = dataset;
  const { canEditMaster, canRemoveMaster, headerFilterOpen } = opts;
  const savedWidths = getMasterColWidths(pid);
  const groupById = new Map(activeGroups.map((g) => [g.id, g]));

  const isCellEditable = (cell) => {
    if (!canEditMaster) return false;
    const d = cell.getRow().getData();
    return Boolean(d && !d._isCancelled);
  };

  const countFilledCalc = (values) => {
    const total = values.length;
    let filled = 0;
    for (const v of values) {
      if (String(v ?? '').trim() !== '') filled += 1;
    }
    const empty = total - filled;
    return empty > 0 ? `已填 ${filled} · 空 ${empty}` : `已填 ${filled}`;
  };

  const nameCol = {
    title: '姓名',
    field: 'name',
    frozen: true,
    width: savedWidths.name || 138,
    minWidth: 100,
    resizable: true,
    sorter: zhSorter,
    headerFilter: headerFilterOpen ? 'input' : false,
    headerFilterPlaceholder: '筛姓名…',
    headerFilterLiveFilter: true,
    bottomCalc: (values) => `共 ${values.length} 人`,
    formatter: (cell) => {
      const d = cell.getRow().getData();
      if (!d) return '';
      return `<div class="mv-name-cell"><strong>${esc(d.name || '')}</strong>${d._isVip ? '<span class="mv-tag is-vip">VIP</span>' : ''}${d._hasConflict ? `<span class="mv-tag is-err" title="${esc(d._cfTip)}">冲突</span>` : ''}${d._isCancelled ? '<span class="mv-tag is-err">已退出</span>' : ''}</div>`;
    },
  };

  const buildDataCol = (col) => {
    const def = {
      title: col.label,
      field: col.key,
      width: savedWidths[col.key] || col.width || 128,
      minWidth: 72,
      resizable: true,
      sorter: zhSorter,
      cssClass: col.tabular ? 'tabular' : '',
      bottomCalc: countFilledCalc,
      tooltip: (e, cell) => {
        const v = String(cell.getValue() ?? '').trim();
        return v.length > 14 ? v : false;
      },
    };

    if (headerFilterOpen) {
      if (col.filterKind === 'list') {
        def.headerFilter = 'list';
        def.headerFilterParams = {
          valuesLookup: true,
          clearable: true,
          multiselect: true,
          autocomplete: true,
          listOnEmpty: true,
          sort: 'asc',
          emptyPlaceholder: '(空白)',
        };
        def.headerFilterFunc = listHeaderFilterFunc;
        def.headerFilterPlaceholder = '多选筛选…';
      } else {
        def.headerFilter = 'input';
        def.headerFilterPlaceholder = '筛选…';
        def.headerFilterLiveFilter = true;
      }
    }

    if (col.editable === 'input') {
      def.editor = 'input';
      def.editable = isCellEditable;
      def.cssClass = `${def.cssClass} mv-editable-cell`.trim();
    } else if (col.editable === 'gender') {
      def.editor = 'list';
      def.editorParams = { values: { '': '(清空)', 男: '男', 女: '女' }, clearable: true };
      def.editable = isCellEditable;
      def.cssClass = `${def.cssClass} mv-editable-cell`.trim();
    }

    // Custom display formatters preserving domain visual cues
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

  // Assemble native Tabulator column groups from contiguous visible columns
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
        middleDefs.push({
          title: grp?.label || gid,
          _groupId: gid,
          headerHozAlign: 'center',
          columns: [colDef],
        });
      }
    } else {
      middleDefs.push(colDef);
    }
  }

  const opsCol = {
    title: '操作',
    field: '_ops',
    frozen: true,
    width: 148,
    minWidth: 112,
    hozAlign: 'right',
    headerHozAlign: 'right',
    headerSort: false,
    resizable: false,
    cssClass: 'mv-ops-cell',
    formatter: (cell) => {
      const d = cell.getRow().getData();
      if (!d) return '';
      const gid = esc(d._gid);
      const pidEsc = esc(pid);
      const entity = esc(`${d.name || ''}${d.dept ? `（${d.dept}）` : ''}`);
      if (d._isCancelled) {
        return canEditMaster
          ? `<button type="button" class="btn-ghost-danger btn-xs" data-action="master-remove" data-id="${pidEsc}" data-gid="${gid}" data-tip="彻底清除并归档此已退出人员">彻底清除</button>`
          : '<span class="meta-caption">—</span>';
      }
      const parts = [];
      if (canEditMaster) {
        parts.push(`<button type="button" class="btn-ghost-xs" data-action="open-master-edit" data-id="${pidEsc}" data-gid="${gid}" data-tip="编辑完整信息并同步至各模块">编辑</button>`);
      }
      if (canRemoveMaster) {
        parts.push(`<button type="button" class="btn-ghost-danger btn-xs" data-action="master-remove" data-id="${pidEsc}" data-gid="${gid}">移出</button>`);
      }
      parts.push(`<button type="button" class="btn-ghost-xs" data-action="master-propose-collab" data-id="${pidEsc}" data-entity="${entity}" data-tip="发起变更协同知会">协同</button>`);
      return `<div class="mv-ops-wrap">${parts.join('')}</div>`;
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
    const extraName = field.slice(6);
    payloadGuest.extra_fields[extraName] = newVal;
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
    // Refresh row metadata & toolbar counters in-place without destroying the grid
    const proj = (state.tasks || []).find((t) => t.id === pid) || { id: pid };
    const refreshed = buildMasterDataset(proj);
    syncToolbarCountersInPlace(refreshed);
    const updatedRow = refreshed.rows.find((r) => r.id === rowData.id);
    if (updatedRow) {
      cell.getRow().update(updatedRow);
    }
  } catch (err) {
    cellEl?.classList.remove('is-cell-saving');
    cell.restoreOldValue();
    callbacks?.showToast?.(`网络异常：${err?.message || '保存失败'}`, 'warn');
  }
}

function updateClearFilterButton(table) {
  const btn = document.getElementById('masterClearHdrFilterBtn');
  if (!btn || !table) return;
  const cnt = (table.getHeaderFilters() || []).length;
  btn.style.display = cnt > 0 ? '' : 'none';
  const lbl = btn.querySelector('.mv-clr-cnt');
  if (lbl) lbl.textContent = cnt > 0 ? `(${cnt})` : '';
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

function captureGridViewState() {
  if (!_activeGrid?.table || !_activeGrid?.pid) return;
  try {
    const holder = _activeGrid.el?.querySelector('.tabulator-tableholder');
    const sorters = (_activeGrid.table.getSorters() || []).map((s) => ({ column: s.field, dir: s.dir }));
    const headerFilters = (_activeGrid.table.getHeaderFilters() || []).map((f) => ({ field: f.field, value: f.value }));
    _preservedViewByProject.set(_activeGrid.pid, {
      scrollTop: holder ? holder.scrollTop : 0,
      scrollLeft: holder ? holder.scrollLeft : 0,
      sorters,
      headerFilters,
    });
  } catch {}
}

export function destroyMasterGrid() {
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
  const headerFilterOpen = state.masterHeaderFilterOpen !== false;
  const colSig = `${dataset.visibleCols.map((c) => `${c.key}:${c.group || ''}`).join('|')}|hf:${headerFilterOpen}|ed:${canEditMaster}|rm:${canRemoveMaster}`;

  // Reuse live instance if DOM node wasn't replaced
  if (_activeGrid && _activeGrid.el === host && _activeGrid.pid === project.id) {
    if (_activeGrid.colSig !== colSig) {
      _activeGrid.colSig = colSig;
      _activeGrid.table.setColumns(buildColumnDefs(dataset, { canEditMaster, canRemoveMaster, headerFilterOpen }));
    }
    _activeGrid.table.replaceData(dataset.rows);
    updateClearFilterButton(_activeGrid.table);
    return;
  }

  // Otherwise capture old scroll/sort/filter state, destroy old instance, and mount cleanly
  destroyMasterGrid();

  const preserved = _preservedViewByProject.get(project.id) || null;
  const columns = buildColumnDefs(dataset, { canEditMaster, canRemoveMaster, headerFilterOpen });

  const table = new Tabulator(host, {
    data: dataset.rows,
    index: 'id',
    columns,
    layout: 'fitData',
    height: '100%',
    nestedFieldSeparator: false,
    renderVertical: 'virtual',
    renderVerticalBuffer: 320,
    movableColumns: true,
    editTriggerEvent: 'dblclick',
    columnDefaults: {
      headerTooltip: true,
    },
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
    if (preserved) {
      try {
        if (preserved.headerFilters?.length && headerFilterOpen) {
          for (const hf of preserved.headerFilters) {
            if (table.getColumn(hf.field)) table.setHeaderFilterValue(hf.field, hf.value);
          }
        }
        if (preserved.sorters?.length) {
          const validSorters = preserved.sorters.filter((s) => table.getColumn(s.column));
          if (validSorters.length) table.setSort(validSorters);
        }
        requestAnimationFrame(() => {
          const holder = host.querySelector('.tabulator-tableholder');
          if (holder) {
            holder.scrollTop = preserved.scrollTop || 0;
            holder.scrollLeft = preserved.scrollLeft || 0;
          }
        });
      } catch {}
    }
    updateClearFilterButton(table);
  });

  table.on('dataFiltered', () => {
    updateClearFilterButton(table);
  });

  table.on('columnResized', (column) => {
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

  _activeGrid = {
    pid: project.id,
    el: host,
    table,
    colSig,
  };
}

/**
 * In-place data refresh for search input & triage filter clicks (zero full DOM rebuild,
 * preserves IME composition, input focus, scroll position and active header filters).
 */
export function updateMasterGridInPlace(project) {
  if (!_activeGrid || !_activeGrid.table || !project?.id || _activeGrid.pid !== project.id) {
    return false;
  }
  const host = document.getElementById('masterTabulatorHost');
  if (!host || host !== _activeGrid.el) return false;
  const dataset = buildMasterDataset(project);
  syncToolbarCountersInPlace(dataset);
  _activeGrid.table.replaceData(dataset.rows);
  updateClearFilterButton(_activeGrid.table);
  // Keep mobile clear button synced
  const searchBox = document.querySelector('.mv-triage-bar .search-box');
  if (searchBox) {
    const q = String(state.masterSearch?.[project.id] || '');
    const clearBtn = searchBox.querySelector('.search-clear');
    if (clearBtn) clearBtn.style.display = q ? '' : 'none';
  }
  return true;
}

export function clearMasterGridHeaderFilters() {
  if (_activeGrid?.table) {
    _activeGrid.table.clearHeaderFilter();
    updateClearFilterButton(_activeGrid.table);
  }
  if (_activeGrid?.pid && _preservedViewByProject.has(_activeGrid.pid)) {
    const prev = _preservedViewByProject.get(_activeGrid.pid);
    if (prev) prev.headerFilters = [];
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
