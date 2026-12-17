/**
 * Shared Tabulator helpers (Chinese natural sorter, list header filter,
 * bottom summary counters, and fixed-position vertical-dots row action menu).
 */
import { esc } from '../state.js';

export const ICON_MORE_VERTICAL = '<svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="12" cy="5" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="12" cy="19" r="1.8"/></svg>';

export function zhSorter(a, b) {
  const sa = String(a ?? '').trim();
  const sb = String(b ?? '').trim();
  if (!sa && !sb) return 0;
  if (!sa) return 1;
  if (!sb) return -1;
  return sa.localeCompare(sb, 'zh-Hans-CN', { numeric: true });
}

export function listHeaderFilterFunc(headerValue, rowValue) {
  if (headerValue == null || headerValue === '') return true;
  const rv = String(rowValue ?? '').trim();
  if (Array.isArray(headerValue)) {
    if (headerValue.length === 0) return true;
    return headerValue.some((hv) => (hv === '__EMPTY__' ? rv === '' : rv === String(hv)));
  }
  return headerValue === '__EMPTY__' ? rv === '' : rv === String(headerValue);
}

export function makeListHeaderFilterParams(extra = {}) {
  return {
    valuesLookup: true,
    clearable: true,
    multiselect: true,
    autocomplete: true,
    listOnEmpty: true,
    sort: 'asc',
    emptyPlaceholder: '(空白)',
    ...extra,
  };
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

// --- Global fixed-position row action menu (never clipped by Tabulator overflow) ---
let _menuEl = null;
let _menuAnchor = null;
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

function ensureGlobalDismissListeners() {
  if (_globalBound || typeof document === 'undefined') return;
  _globalBound = true;
  document.addEventListener('mousedown', (ev) => {
    if (!_menuEl) return;
    if (_menuEl.contains(ev.target) || (_menuAnchor && _menuAnchor.contains(ev.target))) return;
    closeRowActionMenu();
  }, true);
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && _menuEl) closeRowActionMenu();
  });
  window.addEventListener('scroll', () => {
    if (_menuEl) closeRowActionMenu();
  }, true);
  window.addEventListener('resize', () => {
    if (_menuEl) closeRowActionMenu();
  });
}

/**
 * Open a compact floating menu anchored to a vertical-dots button.
 * Each item: { label, action, danger?, attrs?: Record<string, string>, tip? }
 */
export function openRowActionMenu(anchorEl, items) {
  if (!anchorEl || !Array.isArray(items) || items.length === 0) {
    closeRowActionMenu();
    return;
  }
  ensureGlobalDismissListeners();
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

  menu.addEventListener('click', () => {
    // Allow document-level [data-action] handler to receive the click, then close cleanly
    setTimeout(closeRowActionMenu, 0);
  });

  document.body.appendChild(menu);
  const rect = anchorEl.getBoundingClientRect();
  const mw = menu.offsetWidth || 124;
  const mh = menu.offsetHeight || 110;
  let left = rect.right - mw;
  if (left < 8) left = 8;
  if (left + mw > window.innerWidth - 8) left = Math.max(8, window.innerWidth - mw - 8);
  let top = rect.bottom + 4;
  if (top + mh > window.innerHeight - 10) {
    top = Math.max(8, rect.top - mh - 4);
  }
  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(top)}px`;

  _menuEl = menu;
  _menuAnchor = anchorEl;
  anchorEl.classList.add('is-open');
}
