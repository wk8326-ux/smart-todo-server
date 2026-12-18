/**
 * Shared Tabulator helpers + Feishu Bitable-style single-row column headers,
 * 4-in-1 column popover (sort + multi-select checkbox filter + hide column),
 * filter chips bar, and compact vertical-dots row action menu.
 */
import { esc } from '../state.js';

export const EMPTY_VAL = '__EMPTY__';
export const ICON_MORE_VERTICAL = '<svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="12" cy="5" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="12" cy="19" r="1.8"/></svg>';
const ICON_CHEVRON_DOWN = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>';
const ICON_FILTER_MINI = '<svg width="9" height="9" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/></svg>';
const ICON_CLOSE_XS = '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>';
const ICON_EDIT_MINI = '<svg class="fs-th-edit-ico" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 1 1 3 3L7 19l-4 1 1-4Z"/></svg>';

export function smartCellTooltip(_e, cell) {
  const v = String(cell.getValue() ?? '').trim();
  if (!v) return undefined;
  const el = cell.getElement?.();
  if (el && el.scrollWidth > el.clientWidth + 2) return v;
  return v.length > 20 ? v : undefined;
}

export function computeRowsSignature(rows) {
  if (!Array.isArray(rows) || rows.length === 0) return '0';
  let h = rows.length;
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    if (!r || typeof r !== 'object') continue;
    for (const k of Object.keys(r)) {
      if (k.startsWith('_')) continue;
      const val = r[k];
      if (val === undefined || val === null || val === '') continue;
      const s = String(val);
      for (let j = 0; j < s.length; j++) {
        h = ((h << 5) - h + s.charCodeAt(j)) | 0;
      }
    }
  }
  return `${rows.length}:${h}`;
}

/**
 * Lock horizontal scroll between Tabulator body (.tabulator-tableholder),
 * header (.tabulator-header-contents) and footer calcs (.tabulator-calcs-holder)
 * in the exact same paint frame so Chromium compositor scroll never leaves
 * the header lagging behind the body by 1-2 frames.
 */
export function attachSyncedHorizontalScroll(hostEl, table) {
  if (!hostEl || hostEl.dataset.syncHScrollBound === '1') return;
  const holder = hostEl.querySelector('.tabulator-tableholder');
  const headerContents = hostEl.querySelector('.tabulator-header-contents');
  if (!holder || !headerContents) return;
  hostEl.dataset.syncHScrollBound = '1';

  const getFooterCalcs = () => hostEl.querySelector('.tabulator-footer .tabulator-calcs-holder');

  const syncAllHorizontal = (targetLeft) => {
    const maxLeft = Math.max(0, holder.scrollWidth - holder.clientWidth);
    const clamped = Math.max(0, Math.min(maxLeft, Math.round(targetLeft)));
    if (holder.scrollLeft !== clamped) holder.scrollLeft = clamped;
    if (headerContents.scrollLeft !== clamped) headerContents.scrollLeft = clamped;
    const footerCalcs = getFooterCalcs();
    if (footerCalcs && footerCalcs.scrollLeft !== clamped) footerCalcs.scrollLeft = clamped;
    try {
      if (table?.rowManager) table.rowManager.scrollLeft = clamped;
      if (table?.columnManager) table.columnManager.scrollLeft = clamped;
    } catch {}
  };

  const onWheelHorizontal = (ev) => {
    const dx = ev.deltaX !== 0 ? ev.deltaX : (ev.shiftKey && ev.deltaY !== 0 ? ev.deltaY : 0);
    if (!dx) return;
    if (holder.scrollWidth <= holder.clientWidth + 1) return;
    ev.preventDefault();
    const scale = ev.deltaMode === 1 ? 32 : (ev.deltaMode === 2 ? holder.clientWidth * 0.85 : 1);
    syncAllHorizontal(holder.scrollLeft + dx * scale);
    if (!ev.shiftKey && ev.deltaY !== 0) {
      holder.scrollTop += ev.deltaY * scale;
    }
  };

  holder.addEventListener('wheel', onWheelHorizontal, { passive: false });
  headerContents.addEventListener('wheel', onWheelHorizontal, { passive: false });
  holder.addEventListener('scroll', () => {
    const left = holder.scrollLeft;
    if (headerContents.scrollLeft !== left) headerContents.scrollLeft = left;
    const footerCalcs = getFooterCalcs();
    if (footerCalcs && footerCalcs.scrollLeft !== left) footerCalcs.scrollLeft = left;
  }, { passive: true });
}

export function getFieldIconSVG(type) {
  const cls = 'fs-col-type-ico';
  switch (type) {
    case 'person':
      return `<svg class="${cls}" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="8" r="4"/><path d="M20 21a8 8 0 1 0-16 0"/></svg>`;
    case 'select':
      return `<svg class="${cls}" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="m9 12 2 2 4-4"/></svg>`;
    case 'tag':
      return `<svg class="${cls}" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2H2v10l9.29 9.29c.94.94 2.48.94 3.42 0l6.58-6.58c.94-.94.94-2.48 0-3.42L12 2Z"/><path d="M7 7h.01"/></svg>`;
    case 'date':
      return `<svg class="${cls}" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="18" x="3" y="4" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>`;
    case 'phone':
      return `<svg class="${cls}" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect width="14" height="20" x="5" y="2" rx="2"/><path d="M12 18h.01"/></svg>`;
    case 'number':
      return `<svg class="${cls}" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><line x1="4" y1="9" x2="20" y2="9"/><line x1="4" y1="15" x2="20" y2="15"/><line x1="10" y1="3" x2="8" y2="21"/><line x1="16" y1="3" x2="14" y2="21"/></svg>`;
    case 'flight':
      return `<svg class="${cls}" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M17.8 19.2 16 11l3.5-3.5C21 6 21.5 4 21 3c-1-.5-3 0-4.5 1.5L13 8 4.8 6.2c-.5-.1-.9.1-1.1.5l-.3.5c-.2.5-.1 1 .3 1.3L9 12l-2 3H4l-1 1 3 2 2 3 1-1v-3l3-2 3.5 5.3c.3.4.8.5 1.3.3l.5-.2c.4-.3.6-.7.5-1.2z"/></svg>`;
    case 'clock':
      return `<svg class="${cls}" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/></svg>`;
    case 'hotel':
      return `<svg class="${cls}" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M3 21h18"/><path d="M5 21V7l8-4v18"/><path d="M19 21V11l-6-4"/></svg>`;
    default:
      return `<svg class="${cls}" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 7 4 4 20 4 20 7"/><line x1="9" y1="20" x2="15" y2="20"/><line x1="12" y1="4" x2="12" y2="20"/></svg>`;
  }
}

export function zhSorter(a, b) {
  const sa = String(a ?? '').trim();
  const sb = String(b ?? '').trim();
  if (!sa && !sb) return 0;
  if (!sa) return 1;
  if (!sb) return -1;
  return sa.localeCompare(sb, 'zh-Hans-CN', { numeric: true });
}

export function countFilledBottomCalc(values) {
  const total = values.length;
  let filled = 0;
  for (const v of values) {
    if (String(v ?? '').trim() !== '') filled += 1;
  }
  const empty = total - filled;
  return empty > 0 ? `已填 ${filled} · 空 ${empty}` : `已填 ${filled}`;
}

// =========================================================================
// Global Fixed Popovers (Row Action Menu & Feishu 4-in-1 Column Popover)
// =========================================================================
let _menuEl = null;
let _menuAnchor = null;
let _colPopEl = null;
let _colPopAnchor = null;
let _colPopKey = '';
let _globalBound = false;

export function closeRowActionMenu() {
  if (_menuEl) {
    _menuEl.remove();
    _menuEl = null;
  }
  if (_menuAnchor) {
    _menuAnchor.classList.remove('is-open');
    _menuAnchor = null;
  }
}

export function closeColumnPopover() {
  if (_colPopEl) {
    _colPopEl.remove();
    _colPopEl = null;
  }
  if (_colPopAnchor) {
    _colPopAnchor.classList.remove('is-menu-open');
    _colPopAnchor = null;
  }
  _colPopKey = '';
}

export function closeAllGridPopovers() {
  closeRowActionMenu();
  closeColumnPopover();
}

function ensureGlobalDismissListeners() {
  if (_globalBound || typeof document === 'undefined') return;
  _globalBound = true;
  document.addEventListener('mousedown', (ev) => {
    if (_menuEl && !_menuEl.contains(ev.target) && !(_menuAnchor && _menuAnchor.contains(ev.target))) {
      closeRowActionMenu();
    }
    if (_colPopEl && !_colPopEl.contains(ev.target) && !(_colPopAnchor && _colPopAnchor.contains(ev.target))) {
      closeColumnPopover();
    }
  }, true);
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') closeAllGridPopovers();
  });
  window.addEventListener('resize', closeAllGridPopovers);
}

export function openRowActionMenu(anchorEl, items) {
  if (!anchorEl || !Array.isArray(items) || items.length === 0) {
    closeRowActionMenu();
    return;
  }
  ensureGlobalDismissListeners();
  closeColumnPopover();
  if (_menuAnchor === anchorEl && _menuEl) {
    closeRowActionMenu();
    return;
  }
  closeRowActionMenu();

  const menu = document.createElement('div');
  menu.className = 'tab-row-menu';
  menu.setAttribute('role', 'menu');
  menu.innerHTML = items.map((it) => {
    const attrs = Object.entries(it.attrs || {})
      .map(([k, v]) => `data-${esc(k)}="${esc(String(v ?? ''))}"`)
      .join(' ');
    const cls = `tab-row-menu-item${it.danger ? ' is-danger' : ''}`;
    const titleAttr = it.tip ? ` title="${esc(it.tip)}"` : '';
    return `<button type="button" class="${cls}" role="menuitem" data-action="${esc(it.action)}" ${attrs}${titleAttr}>${esc(it.label)}</button>`;
  }).join('');

  menu.addEventListener('click', () => setTimeout(closeRowActionMenu, 0));

  document.body.appendChild(menu);
  const rect = anchorEl.getBoundingClientRect();
  const mw = menu.offsetWidth || 124;
  const mh = menu.offsetHeight || 110;
  let left = rect.right - mw;
  if (left < 8) left = 8;
  if (left + mw > window.innerWidth - 8) left = Math.max(8, window.innerWidth - mw - 8);
  let top = rect.bottom + 4;
  if (top + mh > window.innerHeight - 10) top = Math.max(8, rect.top - mh - 4);
  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(top)}px`;

  _menuEl = menu;
  _menuAnchor = anchorEl;
  anchorEl.classList.add('is-open');
}

// =========================================================================
// Feishu Bitable Column Filter + Sort Controller (shared by all 4 grids)
// =========================================================================

export function makeFeishuHeaderTitleFormatter(label, fieldType = 'text', getStateFn = null, headerOpts = {}) {
  const isEditable = Boolean(headerOpts?.editable);
  return (cell) => {
    const col = cell.getColumn();
    const field = col.getField();
    const st = typeof getStateFn === 'function' ? getStateFn(field) : { sortDir: '', filterCount: 0 };
    const sortBadge = st.sortDir
      ? `<span class="fs-th-sort-badge" title="${st.sortDir === 'asc' ? '升序' : '降序'}">${st.sortDir === 'asc' ? '↑' : '↓'}</span>`
      : '';
    const filterDot = st.filterCount > 0
      ? `<span class="fs-th-filter-dot" title="已筛选 ${st.filterCount} 项"></span>`
      : '';
    const editMark = isEditable
      ? `<span class="fs-th-edit-wrap" title="可直接在单元格双击编辑">${ICON_EDIT_MINI}</span>`
      : '';
    return `<div class="fs-th-wrap${isEditable ? ' is-editable-col' : ''}">
      <div class="fs-th-left">
        ${getFieldIconSVG(fieldType)}
        <span class="fs-th-title">${esc(label)}</span>
        ${editMark}
        ${sortBadge}
      </div>
      ${filterDot}
      <span class="fs-th-trigger" aria-hidden="true">${ICON_CHEVRON_DOWN}</span>
    </div>`;
  };
}

export function createFeishuGridController(opts = {}) {
  const filters = new Map(); // field -> Set<string> (normalized values, EMPTY_VAL for '')
  let sortState = null; // { field, dir: 'asc' | 'desc' }
  let tableRef = null;
  let allRowsRef = [];
  let colLabelMap = new Map();
  let colHideableSet = new Set();
  let lastResizeAt = 0;

  const normVal = (v) => {
    const s = String(v ?? '').trim();
    return s === '' ? EMPTY_VAL : s;
  };

  const rowMatchesFilters = (rowData, excludeField = '') => {
    for (const [field, allowedSet] of filters.entries()) {
      if (field === excludeField || !allowedSet || allowedSet.size === 0) continue;
      const nv = normVal(rowData?.[field]);
      if (!allowedSet.has(nv)) return false;
    }
    return true;
  };

  const syncColumnHeaderVisuals = () => {
    if (!tableRef) return;
    try {
      for (const col of tableRef.getColumns()) {
        const field = col.getField();
        if (!field || field === '_ops') continue;
        const el = col.getElement();
        if (!el) continue;
        const isSorted = Boolean(sortState && sortState.field === field);
        const fSet = filters.get(field);
        const fCnt = fSet ? fSet.size : 0;
        const active = isSorted || fCnt > 0;
        el.classList.toggle('fs-col-active', active);
        el.classList.toggle('fs-col-filtered', fCnt > 0);

        const wrap = el.querySelector('.fs-th-wrap');
        if (!wrap) continue;
        const leftBox = wrap.querySelector('.fs-th-left');
        if (leftBox) {
          const oldSort = leftBox.querySelector('.fs-th-sort-badge');
          if (isSorted) {
            const arrow = sortState.dir === 'asc' ? '↑' : '↓';
            if (oldSort) {
              oldSort.textContent = arrow;
              oldSort.title = sortState.dir === 'asc' ? '升序' : '降序';
            } else {
              leftBox.insertAdjacentHTML('beforeend', `<span class="fs-th-sort-badge" title="${sortState.dir === 'asc' ? '升序' : '降序'}">${arrow}</span>`);
            }
          } else if (oldSort) {
            oldSort.remove();
          }
        }
        const oldDot = wrap.querySelector('.fs-th-filter-dot');
        if (fCnt > 0) {
          if (oldDot) {
            oldDot.title = `已筛选 ${fCnt} 项`;
          } else {
            wrap.insertAdjacentHTML('beforeend', `<span class="fs-th-filter-dot" title="已筛选 ${fCnt} 项"></span>`);
          }
        } else if (oldDot) {
          oldDot.remove();
        }
      }
    } catch {}
  };

  const renderFilterChips = () => {
    const hostId = opts.filterChipsHostId;
    if (!hostId) return;
    const host = document.getElementById(hostId);
    if (!host) return;
    const activeEntries = Array.from(filters.entries()).filter(([, set]) => set && set.size > 0);
    if (activeEntries.length === 0) {
      host.style.display = 'none';
      host.innerHTML = '';
      return;
    }
    host.style.display = '';
    const chipsHtml = activeEntries.map(([field, set]) => {
      const label = colLabelMap.get(field) || field;
      const vals = Array.from(set).map((v) => (v === EMPTY_VAL ? '(空白)' : v));
      const preview = vals.length <= 2 ? vals.join('、') : `${vals.slice(0, 2).join('、')} +${vals.length - 2}`;
      return `<span class="fs-filter-chip">
        <span class="fs-fc-lbl">${esc(label)}:</span>
        <span class="fs-fc-val">${esc(preview)}</span>
        <button type="button" class="fs-fc-rm" data-fs-rm-col="${esc(field)}" title="移除此列筛选" aria-label="移除${esc(label)}筛选">${ICON_CLOSE_XS}</button>
      </span>`;
    }).join('');
    host.innerHTML = `
      <div class="fs-chips-inner">
        <span class="fs-chips-prefix">${ICON_FILTER_MINI}<span>筛选条件</span></span>
        <div class="fs-chips-list">${chipsHtml}</div>
        <button type="button" class="fs-chips-clear" data-fs-clear-all="1">清除全部</button>
      </div>
    `;
    host.querySelectorAll('[data-fs-rm-col]').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const f = btn.getAttribute('data-fs-rm-col');
        if (f) {
          filters.delete(f);
          applyFiltersAndSort();
        }
      });
    });
    const clr = host.querySelector('[data-fs-clear-all]');
    if (clr) {
      clr.addEventListener('click', (e) => {
        e.stopPropagation();
        filters.clear();
        applyFiltersAndSort();
      });
    }
  };

  const applyFiltersAndSort = () => {
    if (!tableRef) return;
    if (filters.size === 0) {
      tableRef.clearFilter(true);
    } else {
      tableRef.setFilter((rowData) => rowMatchesFilters(rowData));
    }
    if (sortState && tableRef.getColumn(sortState.field)) {
      tableRef.setSort([{ column: sortState.field, dir: sortState.dir }]);
    } else {
      tableRef.clearSort();
    }
    syncColumnHeaderVisuals();
    renderFilterChips();
    opts.onStateChange?.({ filtersCount: filters.size, sort: sortState });
  };

  const openColumnPopover = (field, anchorEl) => {
    ensureGlobalDismissListeners();
    closeRowActionMenu();
    const popKey = `${opts.scopeKey || ''}:${field}`;
    if (_colPopEl && _colPopKey === popKey) {
      closeColumnPopover();
      return;
    }
    closeColumnPopover();

    const label = colLabelMap.get(field) || field;
    const baseRows = allRowsRef.filter((r) => rowMatchesFilters(r, field));
    const countMap = new Map();
    for (const r of baseRows) {
      const nv = normVal(r?.[field]);
      countMap.set(nv, (countMap.get(nv) || 0) + 1);
    }
    const activeSet = filters.get(field);
    if (activeSet) {
      for (const v of activeSet) {
        if (!countMap.has(v)) countMap.set(v, 0);
      }
    }
    const entries = Array.from(countMap.entries()).sort((a, b) => {
      if (a[0] === EMPTY_VAL) return 1;
      if (b[0] === EMPTY_VAL) return -1;
      if (b[1] !== a[1]) return b[1] - a[1];
      return a[0].localeCompare(b[0], 'zh-Hans-CN', { numeric: true });
    });

    const panel = document.createElement('div');
    panel.className = 'fs-col-popover';
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-label', `${label} 列操作`);

    let searchVal = '';
    let searchComposing = false;
    let shown = entries;
    const canHide = colHideableSet.has(field) && typeof opts.onHideColumn === 'function';

    // Build static popover shell ONCE so the search <input> is NEVER destroyed during typing / IME composition
    panel.innerHTML = `
      <div class="fs-pop-section fs-pop-sort-sec">
        <button type="button" class="fs-pop-act" data-fs-sort="asc">
          <span>升序排列</span><span class="fs-pop-hint">A → Z</span>
        </button>
        <button type="button" class="fs-pop-act" data-fs-sort="desc">
          <span>降序排列</span><span class="fs-pop-hint">Z → A</span>
        </button>
      </div>
      <div class="fs-pop-divider"></div>
      <div class="fs-pop-section">
        <div class="fs-pop-filter-head">
          <span class="fs-pop-sec-title">按「${esc(label)}」多选筛选</span>
          <span class="fs-pop-sec-cnt tabular" data-fs-cnt="1"></span>
        </div>
        <div class="fs-pop-search-wrap">
          <input type="text" class="fs-pop-search" data-fs-search="1" value="" placeholder="搜索选项…" />
        </div>
        <div class="fs-pop-quick-bar">
          <button type="button" class="fs-pop-qbtn" data-fs-q="all">全选当前</button>
          <button type="button" class="fs-pop-qbtn" data-fs-q="clear">清空</button>
          <button type="button" class="fs-pop-qbtn" data-fs-q="nonempty">仅非空</button>
          <button type="button" class="fs-pop-qbtn" data-fs-q="empty">仅空白</button>
        </div>
        <div class="fs-pop-list" data-fs-list="1"></div>
      </div>
      ${canHide ? `
        <div class="fs-pop-divider"></div>
        <div class="fs-pop-section fs-pop-foot-sec">
          <button type="button" class="fs-pop-act" data-fs-hide="1"><span>隐藏此列</span></button>
        </div>
      ` : ''}
    `;

    const listHost = panel.querySelector('[data-fs-list]');
    const cntEl = panel.querySelector('[data-fs-cnt]');
    const sortBtns = panel.querySelectorAll('[data-fs-sort]');

    const renderDynamicParts = () => {
      const curSortDir = sortState && sortState.field === field ? sortState.dir : '';
      sortBtns.forEach((btn) => {
        btn.classList.toggle('is-active', btn.getAttribute('data-fs-sort') === curSortDir);
      });

      const curSet = filters.get(field); // undefined/empty => all checked visually (no active filter)
      const hasActiveFilter = Boolean(curSet && curSet.size > 0);
      if (cntEl) {
        cntEl.textContent = hasActiveFilter ? `已选 ${curSet.size}` : `${entries.length} 项`;
      }

      const q = searchVal.trim().toLowerCase();
      shown = q
        ? entries.filter(([v]) => (v === EMPTY_VAL ? '(空白)' : v).toLowerCase().includes(q))
        : entries;

      if (!listHost) return;
      listHost.innerHTML = shown.length === 0
        ? '<div class="fs-pop-empty">无匹配选项</div>'
        : shown.map(([v, cnt]) => {
            const disp = v === EMPTY_VAL ? '(空白)' : v;
            const checked = hasActiveFilter ? curSet.has(v) : false;
            return `<div class="fs-pop-opt-row ${checked ? 'is-checked' : ''}">
              <label class="fs-pop-opt-lbl">
                <input type="checkbox" class="feishu-checkbox" data-fs-val="${esc(v)}" ${checked ? 'checked' : ''} />
                <span class="fs-pop-opt-txt ${v === EMPTY_VAL ? 'is-empty' : ''}" title="${esc(disp)}">${esc(disp)}</span>
                <span class="fs-pop-opt-cnt tabular">${cnt}</span>
              </label>
              <button type="button" class="fs-pop-only-btn" data-fs-only="${esc(v)}" title="仅看「${esc(disp)}」">仅看</button>
            </div>`;
          }).join('');

      // Bind checkboxes (multi-select!)
      listHost.querySelectorAll('input[data-fs-val]').forEach((cb) => {
        cb.addEventListener('change', () => {
          const val = cb.getAttribute('data-fs-val');
          const next = new Set(filters.get(field) || []);
          if (cb.checked) next.add(val);
          else next.delete(val);
          if (next.size === 0) filters.delete(field);
          else filters.set(field, next);
          applyFiltersAndSort();
          renderDynamicParts();
        });
      });

      // Bind "only this value"
      listHost.querySelectorAll('[data-fs-only]').forEach((btn) => {
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          const val = btn.getAttribute('data-fs-only');
          filters.set(field, new Set([val]));
          applyFiltersAndSort();
          closeColumnPopover();
        });
      });
    };

    // Bind sort once
    sortBtns.forEach((btn) => {
      btn.addEventListener('click', () => {
        const dir = btn.getAttribute('data-fs-sort');
        if (sortState && sortState.field === field && sortState.dir === dir) {
          sortState = null;
        } else {
          sortState = { field, dir };
        }
        applyFiltersAndSort();
        renderDynamicParts();
      });
    });

    // Bind search once with full IME composition protection
    const searchInp = panel.querySelector('[data-fs-search]');
    if (searchInp) {
      searchInp.addEventListener('compositionstart', () => {
        searchComposing = true;
      });
      searchInp.addEventListener('compositionend', (e) => {
        searchComposing = false;
        searchVal = e.target.value;
        renderDynamicParts();
      });
      searchInp.addEventListener('input', (e) => {
        if (searchComposing || e.isComposing) return;
        searchVal = e.target.value;
        renderDynamicParts();
      });
    }

    // Bind quick actions once
    panel.querySelectorAll('[data-fs-q]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const act = btn.getAttribute('data-fs-q');
        if (act === 'clear') {
          filters.delete(field);
        } else if (act === 'all') {
          filters.set(field, new Set(shown.map(([v]) => v)));
        } else if (act === 'nonempty') {
          const ne = entries.map(([v]) => v).filter((v) => v !== EMPTY_VAL);
          if (ne.length) filters.set(field, new Set(ne));
          else filters.delete(field);
        } else if (act === 'empty') {
          filters.set(field, new Set([EMPTY_VAL]));
        }
        applyFiltersAndSort();
        renderDynamicParts();
      });
    });

    // Bind hide column once
    const hideBtn = panel.querySelector('[data-fs-hide]');
    if (hideBtn && typeof opts.onHideColumn === 'function') {
      hideBtn.addEventListener('click', () => {
        closeColumnPopover();
        opts.onHideColumn(field);
      });
    }

    renderDynamicParts();
    document.body.appendChild(panel);

    const rect = anchorEl.getBoundingClientRect();
    const pw = panel.offsetWidth || 268;
    const ph = panel.offsetHeight || 360;
    let left = rect.left;
    if (left + pw > window.innerWidth - 10) left = Math.max(10, rect.right - pw);
    let top = rect.bottom + 4;
    if (top + ph > window.innerHeight - 10) top = Math.max(10, rect.top - ph - 4);
    panel.style.left = `${Math.round(left)}px`;
    panel.style.top = `${Math.round(top)}px`;

    _colPopEl = panel;
    _colPopAnchor = anchorEl;
    _colPopKey = popKey;
    anchorEl.classList.add('is-menu-open');
  };

  return {
    bindTable(table, rows, colMetaList) {
      tableRef = table;
      allRowsRef = Array.isArray(rows) ? rows : [];
      colLabelMap = new Map();
      colHideableSet = new Set();
      for (const c of (colMetaList || [])) {
        if (c?.field) {
          colLabelMap.set(c.field, c.label || c.field);
          if (c.hideable) colHideableSet.add(c.field);
        }
      }
      if (filters.size > 0 || Boolean(sortState)) {
        applyFiltersAndSort();
      } else {
        syncColumnHeaderVisuals();
        renderFilterChips();
      }
    },
    markResized() {
      lastResizeAt = Date.now();
    },
    updateRows(rows) {
      allRowsRef = Array.isArray(rows) ? rows : [];
      if (tableRef) {
        syncColumnHeaderVisuals();
        renderFilterChips();
      }
    },
    getHeaderState(field) {
      const fSet = filters.get(field);
      return {
        sortDir: sortState && sortState.field === field ? sortState.dir : '',
        filterCount: fSet ? fSet.size : 0,
      };
    },
    onHeaderClick(ev, column) {
      if (Date.now() - lastResizeAt < 240) return;
      const field = column.getField();
      if (!field || field === '_ops') return;
      if (ev.target?.closest?.('.tabulator-col-resize-handle')) return;
      ev.stopPropagation();
      openColumnPopover(field, column.getElement());
    },
    clearAllFilters() {
      filters.clear();
      applyFiltersAndSort();
    },
    getSnapshot() {
      const fObj = {};
      for (const [k, s] of filters.entries()) {
        if (s && s.size > 0) fObj[k] = Array.from(s);
      }
      return {
        filters: fObj,
        sort: sortState ? { ...sortState } : null,
      };
    },
    restoreSnapshot(snap) {
      filters.clear();
      if (snap?.filters && typeof snap.filters === 'object') {
        for (const [k, arr] of Object.entries(snap.filters)) {
          if (Array.isArray(arr) && arr.length > 0) filters.set(k, new Set(arr));
        }
      }
      sortState = snap?.sort && snap.sort.field ? { ...snap.sort } : null;
    },
    hasActiveFilters() {
      return filters.size > 0;
    },
  };
}
