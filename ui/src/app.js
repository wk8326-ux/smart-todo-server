import { App, applyHostStyleVariables } from '@modelcontextprotocol/ext-apps';
import { icon } from './icons.js';
import { applyDocumentTheme, applySnapshot, buildDiscussionPreview, clearChatThreadUnread, copyText, formatElapsed, getProjects, getQuickTasks, getSnapshotSig, canEditSubTab, getSubTabPerm, hasBusinessAction, getTask, getTaskMode, imeGuard, isLanGuest, markChatThreadUnread, renderMarkdownLite, renderRenamePreviewLocal, resetProjectTransientViewState, getMasterColGroupConfig, resetMasterColGroupConfig, getMasterColOrder, saveMasterColOrder, resetMasterColOrder, saveMasterColGroupConfig, saveMasterHeaderFilterOpen, saveMasterHiddenCols, saveMasterFoldedGroups, saveRoomPoolWidth, saveSidebarWidth, saveTextareaHeight, showToast, state, syncChatConfigFromOptimizer, todayIso, toggleProjSummaryDefaultExpanded, toggleSidebarCollapsed } from './state.js';
import { ensureProjectConfigDraft, renderDrawer, renderGlobalDropOverlay, renderLanLoginScreen, renderModal } from './views/overlays.js';
import { renderProjectView } from './views/project.js';
import { renderQuickView } from './views/quick.js';
import { MASTER_COL_GROUPS, MASTER_COLUMNS, renderChatView, renderCollabDrawer, renderSheetDrawer, buildMasterExportPreset } from './views/chat.js';
import { clearMasterGridHeaderFilters, destroyMasterGrid, mountOrUpdateMasterGrid, resetMasterGridLayout, updateMasterGridInPlace } from './views/master_grid.js';
import { clearTripsGridHeaderFilters, destroyTripsGrid, mountOrUpdateTripsGrid, updateTripsGridInPlace } from './views/trips_grid.js';
import { destroySheetDrawerGrid, destroyTransferScatterGrid, mountOrUpdateSheetDrawerGrid, mountOrUpdateTransferScatterGrid, updateSheetDrawerGridInPlace } from './views/extra_grids.js';
import { closeAllGridPopovers } from './views/tabulator_base.js';
import { getEffectiveHotels } from './views/logistics.js';
import { getMealUI, getActiveSeatingConfig, getDayPlan, getMealPresets, MEAL_SLOTS } from './views/meals.js';
import { buildDispatchWechatText, buildTransferModel, getBlockDraft } from './views/transfers.js';
import { renderSidebar } from './views/sidebar.js';
import { renderTodoListHtml, renderTodoView } from './views/todo.js';
import { accountStorageKey, restoreNavigation, readLocal, writeLocal } from './navigation.js';
import { defaultDashboardLayout } from './views/dashboard.js';
import {chartType} from './views/dashboard_charts.js';

let navigationReady = false;
let chatPendingScrollBottom = false;
let dashboardSaveChain = Promise.resolve();
let dashboardSaveRevision = 0;

const app = new App(
  { name: 'zywoo-node', version: '1.0.0' },
  {},
  { autoResize: false },
);

function cloneMasterGroupConfig(pid) {
  const saved = getMasterColGroupConfig(pid);
  if (saved && Array.isArray(saved.groups)) {
    return {
      groups: saved.groups.map((g) => ({ ...g })),
      colMap: { ...(saved.colMap || {}) },
    };
  }
  const colMap = {};
  for (const c of MASTER_COLUMNS) {
    if (c.group) colMap[c.key] = c.group;
  }
  return {
    groups: MASTER_COL_GROUPS.map((g) => ({ id: g.id, label: g.label, short: g.short || g.label.slice(0, 4) })),
    colMap,
  };
}

function syncSettingsFormFromDom() {
  const sf = state.settingsForm;
  if (!sf) return;
  document.querySelectorAll('.modal-card [data-set-field]').forEach((el) => {
    const key = el.getAttribute('data-set-field');
    if (!key) return;
    if (el.type === 'checkbox') {
      sf[key] = Boolean(el.checked);
    } else if (typeof el.value === 'string') {
      sf[key] = el.value;
    }
  });
}

function syncWorkerDraftFromDom() {
  const inputs = document.querySelectorAll('[data-worker-field]');
  if (!inputs.length) return;
  if (!state.logisticsWorkerDraft) {
    state.logisticsWorkerDraft = {
      worker_url: '',
      worker_token: '',
      train_worker_url: '',
      train_worker_token: '',
      proxy_url: '',
      enable_12306: false,
      insecure_ssl: false,
    };
  }
  inputs.forEach((el) => {
    const key = el.getAttribute('data-worker-field');
    if (!key) return;
    if (el.type === 'checkbox') {
      state.logisticsWorkerDraft[key] = Boolean(el.checked);
    } else if (typeof el.value === 'string') {
      state.logisticsWorkerDraft[key] = el.value;
    }
  });
}

function handleUnauthorized() {
  state.auth.authenticated = false;
  state.auth.account = null;
  state.tasks = [];
  state.logisticsBoards = {};
  state.dashboard.dataByProject = {};
  state.dashboard.layout = null;
  state.dashboard.drillByProject = {};
  state.dashboard.selectedDayByProject = {};
  state.dashboard.chartDaysByProject = {};
  state.dashboard.selection = null;
  navigationReady = false;
  state.moduleSheetByProject = {};
  state.lanAccess = null;
  if (state.chat) {
    state.chat.apiConfigLoaded = false;
    state.chat.loaded = false;
    state.chat.threads = [];
    state.chat.messagesByThread = {};
    state.chat.activeThreadId = '';
  }
  try { sessionStorage.clear(); } catch {}
  render();
}

async function callAppTool(name, args = {}) {
  let res;
  if (state.isStandaloneWeb) {
    const resp = await fetch('/api/tool', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, arguments: args || {} }),
    });
    if (!resp.ok) {
      const error = await resp.json().catch(() => ({}));
      if (resp.status === 401) { handleUnauthorized(); }
      throw new Error(error.error || error.content?.[0]?.text || `服务响应异常（HTTP ${resp.status}）`);
    }
    res = await resp.json();
  } else {
    res = await app.callServerTool({ name, arguments: args });
  }
  if (res?.isError) {
    const msg = res?.content?.[0]?.text || `操作失败：${name}`;
    throw new Error(msg);
  }
  if (res?.structuredContent) {
    applySnapshot(res.structuredContent);
    if (res.structuredContent.needs_review && args.task_id) {
      state.collabDrawer = {open:true, projectId:args.task_id};
      await loadCollabRequests(args.task_id);
    }
  }
  return res;
}

/* Global Singleton Viewport-Clamped Tooltip */
let currentTipTarget = null;

function hideTip() {
  currentTipTarget = null;
  const tip = document.getElementById('zywooTip');
  if (tip) tip.classList.remove('show');
}

function positionTip(target) {
  const tip = document.getElementById('zywooTip');
  if (!tip) return;
  const text = target?.getAttribute?.('data-tip');
  if (!text) {
    hideTip();
    return;
  }
  currentTipTarget = target;
  tip.textContent = text;
  tip.style.visibility = 'hidden';
  tip.style.left = '0px';
  tip.style.top = '0px';
  tip.classList.add('show');

  const rect = target.getBoundingClientRect();
  const tipRect = tip.getBoundingClientRect();
  const margin = 8;

  let left = rect.left + rect.width / 2 - tipRect.width / 2;
  left = Math.max(margin, Math.min(left, window.innerWidth - tipRect.width - margin));

  let top = rect.top - tipRect.height - 6;
  if (top < margin) {
    top = Math.min(rect.bottom + 6, window.innerHeight - tipRect.height - margin);
  }

  tip.style.left = `${Math.round(left)}px`;
  tip.style.top = `${Math.round(top)}px`;
  tip.style.visibility = '';
}

document.addEventListener('mouseover', (ev) => {
  const target = ev.target?.closest?.('[data-tip]');
  if (!target) {
    if (currentTipTarget) hideTip();
    return;
  }
  if (target !== currentTipTarget) positionTip(target);
});

document.addEventListener('mouseout', (ev) => {
  if (!currentTipTarget) return;
  const next = ev.relatedTarget?.closest?.('[data-tip]');
  if (!next) hideTip();
});

document.addEventListener('mousedown', hideTip, true);
window.addEventListener('scroll', hideTip, true);

/* Core Render */
function render() {
  hideTip();
  closeAllGridPopovers();
  const root = document.getElementById('appRoot');
  if (!root) return;
  if (state.isStandaloneWeb && !state.auth?.loaded) {
    root.innerHTML = `<div class="lan-login-page"><div class="lan-login-card"><div class="meta-caption" style="text-align:center;padding:24px 0;">正在校验登录状态…</div></div></div>`;
    return;
  }
  if (state.isStandaloneWeb && !state.auth?.authenticated) {
    root.innerHTML = renderLanLoginScreen();
    return;
  }

  const scrollSelectors = ['.rm2-canvas', '.rm2-pool-list', '.lg-table-scroll', '.main-canvas', '.chat-stream'];
  if (navigationReady) writeLocal(accountStorageKey(state.auth, 'navigation'), {activeView:state.activeView,activeProjectId:state.activeProjectId,projectSubTab:state.projectSubTab});
  if (navigationReady) {
    const url = new URL(window.location.href);
    if (state.activeView === 'project' && state.activeProjectId) {
      url.searchParams.set('project',state.activeProjectId);
      url.searchParams.set('tab',state.projectSubTab[state.activeProjectId] || 'dashboard');
    } else {url.searchParams.delete('project');url.searchParams.delete('tab');}
    if (url.href !== window.location.href) history.replaceState(null,'',url);
  }
  const savedScrolls = scrollSelectors.map((sel) => {
    const el = root.querySelector(sel);
    return el ? [sel, el.scrollTop, el.scrollLeft] : null;
  }).filter(Boolean);

  let mainHtml = '';
  if (state.activeView === 'chat') {
    mainHtml = renderChatView();
  } else if (state.activeView === 'todo') {
    mainHtml = renderTodoView();
  } else if (state.activeView === 'project') {
    mainHtml = renderProjectView();
  } else {
    mainHtml = renderQuickView();
  }

  const isChatView = state.activeView === 'chat';
  root.innerHTML = `
    <div class="workbench-shell ${isChatView ? 'is-chat-shell' : ''} ${state.drawerOpen && state.drawerPinned ? 'has-pinned-drawer' : ''}">
      ${renderSidebar()}
      <main class="main-canvas ${isChatView ? 'is-chat-canvas' : ''}">
        ${mainHtml}
      </main>
      ${renderDrawer()}
      ${renderSheetDrawer()}
      ${renderCollabDrawer()}
      ${renderModal()}
      ${renderGlobalDropOverlay()}
    </div>
  `;

  const actionRules = {
    'open-master-edit':'master.update', 'submit-master-edit':'master.update', 'master-remove':'master.remove',
    'rm2-close-day':'rooms.close', 'rm2-confirm-close-day':'rooms.close', 'rm2-reopen-day':'rooms.reopen', 'rm2-day-close':'rooms.close',
    'rm2-undo':'rooms.inventory', 'rm2-open-hotel-modal':'rooms.inventory', 'rm2-clear-exec':'rooms.move',
    'rm2-place-guest':'rooms.assign', 'rm2-assign-hotel-batch':'rooms.assign', 'rm2-rough-assign':'rooms.assign',
    'rm2-remove-stay':'rooms.move', 'rm2-split-stay':'rooms.move', 'rm2-resolve-conflict':'rooms.move',
    'rm2-toggle-checkin':'rooms.checkin', 'rm2-batch-checkin':'rooms.checkin', 'rm2-room-op':'rooms.inventory', 'rm2-batch-op':'rooms.inventory',
    'rm2-hotel-lock-all':'rooms.inventory', 'rm2-clear-hotel':'rooms.move',
  };
  for (const control of root.querySelectorAll('[data-action]')) {
    let required = actionRules[control.dataset.action];
    if (control.dataset.action === 'open-master-edit' && !control.dataset.gid) required='master.create';
    if (control.dataset.action === 'submit-master-edit' && state.masterEditModal?.isNew) required='master.create';
    if (control.dataset.action === 'rm2-room-op' && ['toggle_checkin','toggle_stay_day_checkin'].includes(control.dataset.op)) required='rooms.checkin';
    if (control.dataset.action === 'rm2-room-op' && ['delete_room','extra_bed','reduce_bed','rename_room','add_placeholder'].includes(control.dataset.op)) required='rooms.inventory';
    if (control.dataset.action === 'rm2-batch-op' && ['batch_checkin'].includes(control.dataset.op)) required='rooms.checkin';
    if (control.dataset.action === 'rm2-batch-op' && ['batch_delete'].includes(control.dataset.op)) required='rooms.inventory';
    if (control.dataset.action === 'rm2-resolve-conflict' && control.dataset.mode === 'approve_mixed_gender') required='rooms.exception';
    if (control.dataset.action === 'rm2-resolve-conflict' && ['move_whole','split_night'].includes(control.dataset.mode)) required='rooms.move';
    if (control.dataset.action === 'rm2-resolve-conflict' && control.dataset.mode === 'extra_bed') required='rooms.inventory';
    if (required && !hasBusinessAction(required)) {
      control.disabled = true;
      control.setAttribute('aria-disabled','true');
      control.title = '当前账号未获授权';
    }
  }

  for (const [sel, top, left] of savedScrolls) {
    const el = root.querySelector(sel);
    if (el) {
      el.scrollTop = top;
      el.scrollLeft = left;
    }
  }

  const chatBox = document.getElementById('chatStream');
  if (chatBox && !chatBox.dataset.scrollBound) {
    chatBox.dataset.scrollBound = '1';
    chatBox.addEventListener('scroll', syncChatScrollBottomBtn, { passive: true });
  }
  if (chatBox) {
    if (chatPendingScrollBottom) {
      chatPendingScrollBottom = false;
      chatBox.scrollTop = chatBox.scrollHeight;
      requestAnimationFrame(() => {
        const cur = document.getElementById('chatStream');
        if (cur) cur.scrollTop = cur.scrollHeight;
        syncChatScrollBottomBtn();
      });
    } else {
      requestAnimationFrame(syncChatScrollBottomBtn);
    }
  }
  autoResizeChatInput();

  // Mount or update native Tabulator grids across Master / Trips / Transfers Scatter / Sheet Drawer
  const activeProj = state.activeView === 'project' && state.activeProjectId ? getTask(state.activeProjectId) : null;
  const activeSub = activeProj ? (state.projectSubTab?.[activeProj.id] || 'overview') : '';
  if (activeProj && activeSub === 'master' && document.getElementById('masterTabulatorHost')) {
    mountOrUpdateMasterGrid(activeProj, {
      showToast,
      onRerender: () => render(),
      onNeedsReview: async (pid) => {
        state.collabDrawer = { open: true, projectId: pid };
        await loadCollabRequests(pid);
        render();
      },
    });
  } else {
    destroyMasterGrid();
  }

  const tripsMode = activeProj ? (state.tripsViewMode?.[activeProj.id] || 'cards') : 'cards';
  if (activeProj && activeSub === 'trips' && tripsMode === 'table' && document.getElementById('tripsTabulatorHost')) {
    mountOrUpdateTripsGrid(activeProj);
  } else {
    destroyTripsGrid();
  }

  if (activeProj && activeSub === 'transfers' && document.getElementById('transferScatterTabulatorHost')) {
    mountOrUpdateTransferScatterGrid(activeProj);
  } else {
    destroyTransferScatterGrid();
  }

  if (state.sheetDrawer?.open && !state.sheetDrawer?.loading && document.getElementById('sheetDrawerTabulatorHost')) {
    mountOrUpdateSheetDrawerGrid();
  } else {
    destroySheetDrawerGrid();
  }
}

/* Stable fingerprint for logistics_board so silent background polls skip no-op re-renders */
function computeLogisticsBoardSig(board) {
  if (!board || typeof board !== 'object') return '';
  try {
    return JSON.stringify({
      guests: board.guests || [],
      trips: board.trips || [],
      rooms: board.rooms || [],
      room_stays: board.room_stays || [],
      transfers: board.transfers || [],
      meals: board.meals || [],
      conflicts: board.conflicts || [],
      hotels: board.hotels || [],
      meta: board.meta || {},
    });
  } catch {
    return String(Date.now());
  }
}

/* Refresh State with IME Protection */
async function refreshState(silent = true) {
  if (state.isSyncing) return;
  state.isSyncing = true;
  try {
    const prevSig = getSnapshotSig();
    const activeTid = state.activeView === 'project' ? state.activeProjectId : '';
    const prevProj = activeTid ? getTask(activeTid) : null;
    const prevStatus = prevProj?.status || '';
    const prevSummary = String(prevProj?.ai_summary || '');

    await callAppTool('app_get_state', {});
    if (state.isStandaloneWeb && 'Notification' in window && Notification.permission === 'granted') {
      for (const reminder of state.dueReminders || []) {
        const key = 'notified:' + reminder.id + ':' + reminder.remind_at;
        if (!sessionStorage.getItem(key)) {
          new Notification(reminder.title || '待办提醒', { body: reminder.body || '该事项已到提醒时间' });
          sessionStorage.setItem(key, '1');
        }
      }
    }
    const newSig = getSnapshotSig();

    let boardReloaded = false;
    if (activeTid) {
      const activeSub = state.projectSubTab?.[activeTid] || 'overview';
      const curProj = getTask(activeTid);
      const finishedRun = prevStatus === 'running' && curProj?.status !== 'running';
      const summaryChanged = Boolean(curProj?.ai_summary) && String(curProj.ai_summary) !== prevSummary;
      if (activeSub === 'dashboard' && newSig !== prevSig && navigationReady) await loadProjectDashboard(activeTid);
      if (activeSub !== 'dashboard' && activeSub !== 'overview' && (finishedRun || summaryChanged || (state.isStandaloneWeb && newSig !== prevSig))) {
        try {
          const bRes = await callAppTool('app_get_logistics_board', { task_id: activeTid });
          const nextBoard = bRes?.structuredContent?.logistics_board;
          if (nextBoard) {
            const changed = computeLogisticsBoardSig(nextBoard) !== computeLogisticsBoardSig(state.logisticsBoards[activeTid]);
            state.logisticsBoards[activeTid] = nextBoard;
            if (changed) boardReloaded = true;
          }
        } catch {
          // ignore transient board reload errors
        }
      }
    }

    if (!silent || newSig !== prevSig || boardReloaded) {
      const ae = document.activeElement;
      const isFormInput = Boolean(ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA' || ae.tagName === 'SELECT' || ae.isContentEditable));
      const editingPersonal = isFormInput || Boolean(ae?.closest?.('.sb-card-editing, .suibi-composer, .cf-note-input, .lg-search-input, .lg-composer-input, .tabulator-editing, .tabulator-header-filter, .drawer-body input, .drawer-body textarea, .drawer-body select')) || Boolean(document.querySelector('.tabulator-popup-container, .tabulator-editing'));
      if (silent && (imeGuard.composing || editingPersonal)) {
        imeGuard.pendingRender = true;
      } else if (silent && newSig === prevSig && boardReloaded && activeTid) {
        const curProj = getTask(activeTid);
        const curSub = state.projectSubTab?.[activeTid] || 'overview';
        const updatedInPlace =
          (curSub === 'master' && curProj && updateMasterGridInPlace(curProj))
          || (curSub === 'trips' && curProj && updateTripsGridInPlace(curProj));
        imeGuard.pendingRender = false;
        if (!updatedInPlace) render();
      } else {
        imeGuard.pendingRender = false;
        render();
      }
    }
    if (!silent) showToast('已同步', 'refresh');
  } catch (err) {
    if (!silent) showToast(err?.message || '同步失败', 'alert');
  } finally {
    state.isSyncing = false;
  }
}

/* Real-time Auto-Save & Collapse Helpers for 载物随笔 */
let suibiSaveTimer = null;
let suibiDirty = false;

function setAutoSaveStatusText(text, stateCls = '') {
  const el = document.getElementById('suibiAutoSaveStatus');
  if (!el) return;
  el.textContent = text;
  el.className = `sb-autosave-status${stateCls ? ` ${stateCls}` : ''}`;
}

async function flushSuibiAutoSave({ rerender = false } = {}) {
  clearTimeout(suibiSaveTimer);
  suibiSaveTimer = null;
  const draft = state.todoEditDraft;
  if (!suibiDirty || !draft || !draft.id) return;
  const cleanTitle = (draft.title || '').trim();
  if (!cleanTitle) {
    setAutoSaveStatusText('标题不能为空', 'error');
    return;
  }
  suibiDirty = false;
  setAutoSaveStatusText('保存中…', 'saving');
  try {
    await callAppTool('app_update_task_meta', {
      task_id: draft.id,
      title: cleanTitle,
      body: draft.body || '',
      item_type: draft.item_type || 'todo',
      remind_at: draft.remind_at || '',
      pinned: Boolean(draft.pinned),
    });
    setAutoSaveStatusText('已自动保存', 'saved');
    if (rerender) render();
  } catch (err) {
    suibiDirty = true;
    setAutoSaveStatusText('保存失败', 'error');
    showToast(err?.message || '自动保存失败', 'alert');
  }
}

function scheduleSuibiAutoSave() {
  suibiDirty = true;
  setAutoSaveStatusText('编辑中…', 'saving');
  clearTimeout(suibiSaveTimer);
  suibiSaveTimer = setTimeout(() => {
    if (!imeGuard.composing) {
      void flushSuibiAutoSave({ rerender: false });
    }
  }, 600);
}

async function collapseSuibiEditor({ rerender = true } = {}) {
  await flushSuibiAutoSave({ rerender: false });
  state.todoExpandedId = '';
  state.todoEditDraft = null;
  suibiDirty = false;
  if (rerender) render();
}

/* Localized Todo List Refresh (Never disrupts search input IME) */
function updateTodoListDom() {
  const listRoot = document.getElementById('todoListRoot');
  if (!listRoot) return;
  listRoot.innerHTML = renderTodoListHtml();
}

function computeRemindPresetIso(preset) {
  const now = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  const fmt = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  if (preset === '30m') {
    return fmt(new Date(now.getTime() + 30 * 60 * 1000));
  }
  if (preset === '1h') {
    return fmt(new Date(now.getTime() + 60 * 60 * 1000));
  }
  if (preset === 'today1730') {
    const d = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 17, 30, 0);
    if (d.getTime() <= now.getTime()) d.setDate(d.getDate() + 1);
    return fmt(d);
  }
  if (preset === 'tomorrow0900') {
    const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 9, 0, 0);
    return fmt(d);
  }
  return '';
}

async function handleCreateSuibi() {
  const raw = state.todoNewText.trim();
  if (!raw) return;
  const lines = raw.split(/\r?\n/);
  const title = lines[0].trim();
  const body = lines.slice(1).join('\n').trim();
  if (!title) return;
  try {
    await callAppTool('app_create_task', {
      title,
      body,
      item_type: state.todoNewType || 'todo',
      due_at: state.todoNewDue || '',
      remind_at: state.todoNewRemindAt || '',
    });
    state.todoNewText = '';
    state.todoNewDue = '';
    state.todoNewRemindAt = '';
    state.todoRemindPopoverOpen = false;
    render();
    document.querySelector('[data-field="todo-new-text"]')?.focus();
  } catch (err) {
    showToast(err?.message || '记下失败', 'alert');
  }
}

/* Browser transfers avoid base64 inflation and the JSON request limit. */
async function uploadBrowserFile(file, purpose, params = {}) {
  if (!file.size || file.size > 15 * 1024 * 1024) throw new Error('文件为空或超过 15MB 限制');
  const query = new URLSearchParams({ ...params, filename: file.name });
  const response = await fetch('/api/upload/' + purpose + '?' + query, {
    method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file,
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok || !result.ok) throw new Error(result.error || '上传失败，请重新登录后重试');
  return result;
}

async function stageBrowserFile(file, taskId = '') {
  if (state.isStandaloneWeb) return (await uploadBrowserFile(file, 'stage', { task_id: taskId })).staged_file;
  const content_base64 = await readFileAsBase64(file);
  return (await callAppTool('app_stage_file', { filename: file.name, content_base64, task_id: taskId }))?.structuredContent?.staged_file;
}

async function downloadBrowserFile(url) {
  const response = await fetch(url);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.error || '下载失败');
  }
  const blob = await response.blob();
  const cd = response.headers.get('Content-Disposition') || '';
  const encoded = cd.match(/filename\*=UTF-8''([^;]+)/i);
  const plain = cd.match(/filename="?([^";]+)/i);
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = encoded ? decodeURIComponent(encoded[1]) : (plain?.[1] || 'download');
  document.body.appendChild(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 30000);
}

/* File Staging Helpers */
function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const raw = String(reader.result || '');
      const idx = raw.indexOf(',');
      resolve(idx >= 0 ? raw.slice(idx + 1) : raw);
    };
    reader.onerror = () => reject(new Error(`读取失败：${file.name}`));
    reader.readAsDataURL(file);
  });
}

async function stageFilesToQuick(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length) return;
  const optItems = files.map((f, i) => ({ id: `opt_q_${Date.now()}_${i}`, name: f.name }));
  state.drafts.quickOptimisticFiles.push(...optItems);
  render();

  const optIds = new Set(optItems.map((x) => x.id));
  try {
    const results = [];
    for (const f of files) {
      try { const staged = await stageBrowserFile(f); results.push(staged); if (staged) state.drafts.quickStagedFiles.push(staged); }
      catch (err) { showToast(f.name + '：' + err.message, 'alert'); }
    }
    const valid = results.filter(Boolean);

    if (valid.length > 0) showToast(`已载入 ${valid.length} 个文件`, 'paperclip');
  } catch (err) {
    showToast(err?.message || '文件读取失败', 'alert');
  } finally {
    state.drafts.quickOptimisticFiles = state.drafts.quickOptimisticFiles.filter((x) => !optIds.has(x.id));
    render();
    document.querySelector('[data-focus-key="quick-composer"]')?.focus();
  }
}

async function stageFilesToProject(taskId, fileList) {
  const files = Array.from(fileList || []);
  if (!files.length || !taskId) return;
  if (!state.drafts.projectOptimisticFiles[taskId]) state.drafts.projectOptimisticFiles[taskId] = [];
  if (!state.drafts.projectStagedFiles[taskId]) state.drafts.projectStagedFiles[taskId] = [];

  const optItems = files.map((f, i) => ({ id: `opt_p_${Date.now()}_${i}`, name: f.name }));
  state.drafts.projectOptimisticFiles[taskId].push(...optItems);
  render();

  const optIds = new Set(optItems.map((x) => x.id));
  try {
    const results = [];
    for (const f of files) {
      try { const staged = await stageBrowserFile(f, taskId); results.push(staged); if (staged) state.drafts.projectStagedFiles[taskId].push(staged); }
      catch (err) { showToast(f.name + '：' + err.message, 'alert'); }
    }
    const valid = results.filter(Boolean);

    if (valid.length > 0) showToast(`已载入 ${valid.length} 份分表`, 'paperclip');
  } catch (err) {
    showToast(err?.message || '分表读取失败', 'alert');
  } finally {
    state.drafts.projectOptimisticFiles[taskId] = (state.drafts.projectOptimisticFiles[taskId] || []).filter(
      (x) => !optIds.has(x.id),
    );
    render();
  }
}

/* Dispatch & Business Actions */
async function dispatchToQuickOrCopy(taskId) {
  if (state.quickRunnerOnline) {
    await callAppTool('app_ring_quick_runner', { task_id: taskId });
    showToast('已发给日常快办通用会话执行', 'send');
    render();
    return;
  }
  const prep = await callAppTool('app_prepare_dispatch', { task_id: taskId, attach_doorbell_loop: true });
  const promptText = prep?.structuredContent?.dispatch_prompt || '';
  if (state.canMessage && promptText) {
    try {
      await app.sendMessage({ role: 'user', content: [{ type: 'text', text: promptText }] });
      await callAppTool('app_mark_running', { task_id: taskId });
      showToast('已发送给当前会话', 'send');
      render();
      return;
    } catch {
      // Fallback to clipboard
    }
  }
  if (promptText) {
    await copyText(promptText, '快办会话当前离线，已复制任务指令（粘贴即可运行并挂起守护）');
  }
}

async function handleSubmitQuickComposer() {
  const d = state.drafts;
  const txt = d.quickText.trim();
  const staged = d.quickStagedFiles;
  if (!txt && staged.length === 0) {
    showToast('请先拖入文件或输入处理需求', 'alert');
    return;
  }

  let title = '';
  if (staged.length === 0) {
    title = txt
      ? txt.split('\n')[0].replace(/^(?:目标|任务)[:：]\s*/, '').trim().slice(0, 48)
      : '快捷处理任务';
  }

  try {
    const res = await callAppTool('app_create_task', {
      title: title,
      note: txt,
      staged_files: staged,
      linked_todo_id: d.quickLinkedTodoId || '',
      original_prompt: d.quickOriginalPrompt || '',
      file_route: d.quickRoute,
      force_quick: true,
    });
    const newId = res?.structuredContent?.created_task_id || '';
    d.quickText = '';
    d.quickOriginalPrompt = '';
    d.quickStagedFiles = [];
    d.quickLinkedTodoId = '';
    d.quickLinkedTodoTitle = '';
    render();

    if (newId) {
      await dispatchToQuickOrCopy(newId);
    }
  } catch (err) {
    showToast(err?.message || '提交失败', 'alert');
  }
}

async function handleQuickTweak(taskId) {
  const txt = (state.drafts.tweakDrafts[taskId] || '').trim();
  if (!txt) return;
  try {
    await callAppTool('app_add_note', { task_id: taskId, text: `微调要求：${txt}` });
    state.drafts.tweakDrafts[taskId] = '';
    await dispatchToQuickOrCopy(taskId);
  } catch (err) {
    showToast(err?.message || '发送微调失败', 'alert');
  }
}

async function handleSaveProjectAppend(taskId) {
  const txt = (state.drafts.projectNoteDrafts[taskId] || '').trim();
  const staged = state.drafts.projectStagedFiles[taskId] || [];
  if (!txt && staged.length === 0) return false;
  try {
    await callAppTool('app_add_note', { task_id: taskId, text: txt, staged_files: staged });
    state.drafts.projectNoteDrafts[taskId] = '';
    state.drafts.projectStagedFiles[taskId] = [];
    showToast('已加入项目时间轴', 'check');
    render();
    return true;
  } catch (err) {
    showToast(err?.message || '存入失败', 'alert');
    return false;
  }
}

async function handleDispatchProject(taskId) {
  const proj = getTask(taskId);
  if (!proj) return;
  const hasPendingDraft = Boolean((state.drafts.projectNoteDrafts[taskId] || '').trim())
    || (state.drafts.projectStagedFiles[taskId] || []).length > 0;
  if (hasPendingDraft) {
    const saved = await handleSaveProjectAppend(taskId);
    if (!saved) return;
  }

  try {
    if (getTask(taskId)?.doorbell_online) {
      await callAppTool('app_ring_doorbell', { task_id: taskId });
      showToast('已静默唤醒专属会话处理', 'bell');
      render();
      return;
    }
    const prep = await callAppTool('app_prepare_dispatch', { task_id: taskId, attach_doorbell_loop: true });
    const promptText = prep?.structuredContent?.dispatch_prompt || '';
    if (promptText) {
      await copyText(promptText, '专属会话门铃离线，已复制汇总指令（粘贴到专属会话运行即可）');
    }
  } catch (err) {
    showToast(err?.message || '派发失败', 'alert');
  }
}

async function handleSaveProjectConfig(taskId) {
  const cfg = state.configDrafts[taskId];
  if (!cfg) return;
  if (!cfg.title.trim()) {
    showToast('项目名称不能为空', 'alert');
    return;
  }
  try {
    await callAppTool('app_update_task_meta', {
      task_id: taskId,
      title: cfg.title.trim(),
      start_at: cfg.start_at,
      due_at: cfg.due_at,
      workspace_dir: state.serverMode ? "" : cfg.workspace_dir.trim(),
      linked_tables: cfg.linked_tables,
      playbook_id: cfg.playbook_id,
      auto_rename_enabled: Boolean(cfg.auto_rename_enabled),
      rename_template: cfg.rename_template.trim() || '{部门}{时间}',
      rename_field_regex: cfg.rename_field_regex.trim(),
      session_label: cfg.session_label.trim(),
      stage_columns: cfg.stage_columns,
    });
    delete state.configDrafts[taskId];
    showToast('项目配置已保存', 'check');
    render();
  } catch (err) {
    showToast(err?.message || '保存配置失败', 'alert');
  }
}

async function handleLoadSnapshots(taskId) {
  state.loadingSnapshotsTaskId = taskId;
  render();
  try {
    const res = await callAppTool('app_list_snapshots', { task_id: taskId });
    state.snapshotsByTask[taskId] = res?.structuredContent?.snapshots || [];
  } catch (err) {
    showToast(err?.message || '读取快照失败', 'alert');
  } finally {
    state.loadingSnapshotsTaskId = '';
    render();
  }
}

/* Click Action Dispatcher */
document.addEventListener('click', async (ev) => {
  const target = ev.target?.closest?.('[data-action]');
  if (
    state.todoExpandedId
    && !ev.target?.closest?.('.sb-card-editing')
    && !ev.target?.closest?.('.modal-card, .modal-backdrop, .drawer-panel')
    && (!target || !['suibi-expand'].includes(target.getAttribute('data-action') || ''))
  ) {
    await collapseSuibiEditor({ rerender: !target });
  }
  if (!target) {
    if (state.quickMenuTaskId && !ev.target?.closest?.('.menu-anchor')) {
      state.quickMenuTaskId = '';
      render();
    }
    if (state.themeMenuOpen && !ev.target?.closest?.('.theme-menu-anchor')) {
      state.themeMenuOpen = false;
      render();
    }
    if (state.l1MoreOpen && !ev.target?.closest?.('.l1-more-wrap')) {
      state.l1MoreOpen = false;
      render();
    }
    if (state.roomMoreMenuOpen && !ev.target?.closest?.('.rm2-more-wrap')) {
      state.roomMoreMenuOpen = false;
      state.roomClearMenuOpen = false;
      render();
    }
    if (state.masterColMenuOpen && !ev.target?.closest?.('.master-col-wrap')) {
      state.masterColMenuOpen = false;
      render();
    }
    if (state.masterColFilterOpen && !ev.target?.closest?.('.mv-th-filterable')) {
      state.masterColFilterOpen = null;
      render();
    }
    if (state.chat?.openThreadMenuId && !ev.target?.closest?.('.sb-thread-tail')) {
      state.chat.openThreadMenuId = '';
      render();
    }
    if (state.roomPoolFilterOpen && !ev.target?.closest?.('.rm2-filter-wrap, .rm2-pool-filter-wrap, .rm2-pool-funnel-btn')) {
      state.roomPoolFilterOpen = false;
      render();
    }
    return;
  }
  const action = target.getAttribute('data-action');
  if (action !== 'toggle-l1-more' && state.l1MoreOpen) {
    state.l1MoreOpen = false;
  }
  if (!['master-toggle-col-menu', 'master-toggle-col', 'master-reset-cols'].includes(action || '') && state.masterColMenuOpen) {
    state.masterColMenuOpen = false;
  }
  if (!String(action || '').startsWith('master-col-filter-') && action !== 'master-toggle-col-filter' && action !== 'master-close-col-filter' && state.masterColFilterOpen) {
    state.masterColFilterOpen = null;
  }
  if (
    ![
      'rm2-toggle-pool-filter',
      'rm2-toggle-dept-filter',
      'rm2-clear-dept-filter',
      'rm2-sex-filter',
      'rm2-role-filter',
      'rm2-filter-reset',
      'rm2-clear-all-filters',
    ].includes(action || '')
    && state.roomPoolFilterOpen
  ) {
    state.roomPoolFilterOpen = false;
  }
  if (action !== 'open-drawer' && ev.target?.closest?.('[data-stop-card-click]')) {
    // Allow button inside card head right without double-opening drawer
  }

  switch (action) {
    case 'toggle-l1-more': {
      state.l1MoreOpen = !state.l1MoreOpen;
      const wrap = target.closest('.l1-more-wrap');
      const pop = wrap?.querySelector('.popover-menu');
      if (pop) {
        pop.classList.toggle('is-open', state.l1MoreOpen);
        target.classList.toggle('is-active', state.l1MoreOpen);
      } else {
        render();
      }
      break;
    }

    case 'clear-sub-search': {
      const tgt = target.getAttribute('data-target') || '';
      const tid = target.getAttribute('data-id') || '';
      if (!tid) break;
      if (tgt === 'master') {
        state.masterSearch[tid] = '';
        const inp = document.querySelector(`input[data-field="master-search"][data-id="${tid}"]`);
        if (inp) inp.value = '';
        const proj = getTask(tid);
        if (proj && updateMasterGridInPlace(proj)) break;
      } else if (tgt === 'trips') {
        state.logisticsSearch[tid] = '';
        state.logisticsPage[tid] = 1;
      } else if (tgt === 'transfer') state.transferSearch[tid] = '';
      else if (tgt === 'rooms') state.roomSearchByTask[tid] = '';
      else if (tgt === 'meals') state.mealsSearch[tid] = '';
      render();
      break;
    }

    case 'master-set-mobile-mode': {
      const mode = target.getAttribute('data-mode') === 'table' ? 'table' : 'cards';
      state.masterMobileMode = mode;
      try { localStorage.setItem('zywoo_master_mobile_mode_v1', mode); } catch {}
      render();
      break;
    }

    case 'master-toggle-col-menu': {
      state.masterColMenuOpen = !state.masterColMenuOpen;
      render();
      break;
    }

    case 'master-toggle-col': {
      const col = target.getAttribute('data-col') || '';
      if (!col) break;
      const cur = new Set(Array.isArray(state.masterHiddenCols) ? state.masterHiddenCols : []);
      if (cur.has(col)) cur.delete(col);
      else cur.add(col);
      saveMasterHiddenCols(Array.from(cur));
      render();
      break;
    }

    case 'master-reset-cols': {
      saveMasterHiddenCols([]);
      render();
      break;
    }

    case 'master-toggle-col-group': {
      const grp = target.getAttribute('data-group');
      if (!grp) break;
      const cur = new Set(Array.isArray(state.masterFoldedGroups) ? state.masterFoldedGroups : []);
      if (cur.has(grp)) cur.delete(grp);
      else cur.add(grp);
      saveMasterFoldedGroups(Array.from(cur));
      render();
      break;
    }

    case 'master-unfold-all-groups': {
      saveMasterFoldedGroups([]);
      render();
      break;
    }

    case 'master-toggle-all-groups': {
      const gList = String(target.getAttribute('data-groups') || '')
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean);
      const cur = new Set(Array.isArray(state.masterFoldedGroups) ? state.masterFoldedGroups : []);
      const anyExpanded = gList.some((gid) => !cur.has(gid));
      if (anyExpanded) {
        gList.forEach((gid) => cur.add(gid));
        saveMasterFoldedGroups(Array.from(cur));
      } else {
        saveMasterFoldedGroups([]);
      }
      render();
      break;
    }

    case 'master-open-group-config': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!pid) break;
      state.masterColFilterOpen = null;
      state.masterGroupConfigOpen = { pid, newGroupName: '' };
      render();
      break;
    }

    case 'master-close-group-config': {
      const pid = state.masterGroupConfigOpen?.pid || '';
      if (pid) {
        const cfg = cloneMasterGroupConfig(pid);
        let changed = false;
        document.querySelectorAll('input[data-action-change="master-rename-group"]').forEach((inp) => {
          const gid = inp.getAttribute('data-group') || '';
          const lbl = String(inp.value || '').trim();
          const tg = cfg.groups.find((g) => g.id === gid);
          if (tg && lbl && tg.label !== lbl) {
            tg.label = lbl;
            tg.short = lbl.slice(0, 4);
            changed = true;
          }
        });
        if (changed) saveMasterColGroupConfig(pid, cfg);
      }
      state.masterGroupConfigOpen = null;
      render();
      break;
    }

    case 'master-add-group': {
      const pid = target.getAttribute('data-id') || state.masterGroupConfigOpen?.pid || '';
      if (!pid) break;
      const inp = document.querySelector('input[data-field="master-new-group-name"]');
      const name = String(inp?.value || state.masterGroupConfigOpen?.newGroupName || '').trim();
      if (!name) {
        showToast('请输入新折叠标签名称', 'error');
        break;
      }
      const cfg = cloneMasterGroupConfig(pid);
      if (cfg.groups.some((g) => g.label === name)) {
        showToast('已存在同名折叠标签', 'error');
        break;
      }
      const id = `grp_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
      cfg.groups.push({ id, label: name, short: name.slice(0, 4) });
      saveMasterColGroupConfig(pid, cfg);
      if (state.masterGroupConfigOpen) state.masterGroupConfigOpen.newGroupName = '';
      render();
      break;
    }

    case 'master-delete-group': {
      const pid = target.getAttribute('data-id') || state.masterGroupConfigOpen?.pid || '';
      const grpId = target.getAttribute('data-group') || '';
      if (!pid || !grpId) break;
      const cfg = cloneMasterGroupConfig(pid);
      cfg.groups = cfg.groups.filter((g) => g.id !== grpId);
      for (const k of Object.keys(cfg.colMap)) {
        if (cfg.colMap[k] === grpId) cfg.colMap[k] = '';
      }
      saveMasterColGroupConfig(pid, cfg);
      const curFolded = (Array.isArray(state.masterFoldedGroups) ? state.masterFoldedGroups : []).filter((x) => x !== grpId);
      saveMasterFoldedGroups(curFolded);
      render();
      break;
    }

    case 'master-reset-group-config': {
      const pid = target.getAttribute('data-id') || state.masterGroupConfigOpen?.pid || '';
      if (!pid) break;
      resetMasterColGroupConfig(pid);
      resetMasterColOrder(pid);
      saveMasterFoldedGroups([]);
      showToast('已恢复默认列组配置', 'success');
      render();
      break;
    }

    case 'master-toggle-col-filter': {
      const pid = target.getAttribute('data-id') || '';
      const colKey = target.getAttribute('data-col') || '';
      if (!pid || !colKey) break;
      if (state.masterColFilterOpen?.pid === pid && state.masterColFilterOpen?.colKey === colKey) {
        state.masterColFilterOpen = null;
      } else {
        const curArr = state.masterColFilters?.[pid]?.[colKey];
        state.masterColFilterOpen = {
          pid,
          colKey,
          search: '',
          hasDraft: true,
          draft: Array.isArray(curArr) ? [...curArr] : null,
        };
      }
      render();
      break;
    }

    case 'master-close-col-filter': {
      const st = state.masterColFilterOpen;
      if (st && st.pid && st.colKey && st.hasDraft) {
        if (!state.masterColFilters[st.pid]) state.masterColFilters[st.pid] = {};
        const allVals = (state._masterColFilterAllVals?.pid === st.pid && state._masterColFilterAllVals?.colKey === st.colKey)
          ? state._masterColFilterAllVals.allVals
          : [];
        if (st.draft === null || (allVals.length > 0 && st.draft.length === allVals.length && allVals.every((v) => st.draft.includes(v)))) {
          delete state.masterColFilters[st.pid][st.colKey];
        } else {
          state.masterColFilters[st.pid][st.colKey] = [...st.draft];
        }
      }
      state.masterColFilterOpen = null;
      render();
      break;
    }

    case 'master-col-filter-toggle-val': {
      const pid = target.getAttribute('data-id') || '';
      const colKey = target.getAttribute('data-col') || '';
      const val = target.getAttribute('data-val');
      if (!pid || !colKey || val === null) break;
      const allVals = (state._masterColFilterAllVals?.pid === pid && state._masterColFilterAllVals?.colKey === colKey)
        ? state._masterColFilterAllVals.allVals
        : [];
      if (!state.masterColFilterOpen || state.masterColFilterOpen.pid !== pid || state.masterColFilterOpen.colKey !== colKey) {
        const curArr = state.masterColFilters?.[pid]?.[colKey];
        state.masterColFilterOpen = { pid, colKey, search: '', hasDraft: true, draft: Array.isArray(curArr) ? [...curArr] : null };
      }
      const curDraft = state.masterColFilterOpen.draft;
      const nextSet = new Set(Array.isArray(curDraft) ? curDraft : allVals);
      if (nextSet.has(val)) nextSet.delete(val);
      else nextSet.add(val);
      if (allVals.length > 0 && nextSet.size === allVals.length && allVals.every((v) => nextSet.has(v))) {
        state.masterColFilterOpen.draft = null;
      } else {
        state.masterColFilterOpen.draft = Array.from(nextSet);
      }
      state.masterColFilterOpen.hasDraft = true;
      render();
      break;
    }

    case 'master-col-filter-only-val': {
      const pid = target.getAttribute('data-id') || '';
      const colKey = target.getAttribute('data-col') || '';
      const val = target.getAttribute('data-val');
      if (!pid || !colKey || val === null) break;
      if (!state.masterColFilters[pid]) state.masterColFilters[pid] = {};
      state.masterColFilters[pid][colKey] = [val];
      state.masterColFilterOpen = null;
      render();
      break;
    }

    case 'master-col-filter-select-all': {
      const pid = target.getAttribute('data-id') || '';
      const colKey = target.getAttribute('data-col') || '';
      if (state.masterColFilterOpen && state.masterColFilterOpen.pid === pid && state.masterColFilterOpen.colKey === colKey) {
        state.masterColFilterOpen.hasDraft = true;
        state.masterColFilterOpen.draft = null;
      } else if (pid && colKey && state.masterColFilters[pid]) {
        delete state.masterColFilters[pid][colKey];
      }
      render();
      break;
    }

    case 'master-col-filter-reset-col': {
      const pid = target.getAttribute('data-id') || '';
      const colKey = target.getAttribute('data-col') || '';
      if (pid && colKey && state.masterColFilters[pid]) {
        delete state.masterColFilters[pid][colKey];
      }
      state.masterColFilterOpen = null;
      render();
      break;
    }

    case 'master-col-filter-clear-all': {
      const pid = target.getAttribute('data-id') || '';
      const colKey = target.getAttribute('data-col') || '';
      if (!pid || !colKey) break;
      if (state.masterColFilterOpen && state.masterColFilterOpen.pid === pid && state.masterColFilterOpen.colKey === colKey) {
        state.masterColFilterOpen.hasDraft = true;
        state.masterColFilterOpen.draft = [];
      } else {
        if (!state.masterColFilters[pid]) state.masterColFilters[pid] = {};
        state.masterColFilters[pid][colKey] = [];
      }
      render();
      break;
    }

    case 'master-col-filter-only-empty': {
      const pid = target.getAttribute('data-id') || '';
      const colKey = target.getAttribute('data-col') || '';
      if (!pid || !colKey) break;
      if (state.masterColFilterOpen && state.masterColFilterOpen.pid === pid && state.masterColFilterOpen.colKey === colKey) {
        state.masterColFilterOpen.hasDraft = true;
        state.masterColFilterOpen.draft = ['__EMPTY__'];
      } else {
        if (!state.masterColFilters[pid]) state.masterColFilters[pid] = {};
        state.masterColFilters[pid][colKey] = ['__EMPTY__'];
      }
      render();
      break;
    }

    case 'master-col-filter-only-nonempty': {
      const pid = target.getAttribute('data-id') || '';
      const colKey = target.getAttribute('data-col') || '';
      if (!pid || !colKey) break;
      const allVals = (state._masterColFilterAllVals?.pid === pid && state._masterColFilterAllVals?.colKey === colKey)
        ? state._masterColFilterAllVals.allVals
        : [];
      const nonEmpty = allVals.filter((v) => v !== '__EMPTY__');
      if (state.masterColFilterOpen && state.masterColFilterOpen.pid === pid && state.masterColFilterOpen.colKey === colKey) {
        state.masterColFilterOpen.hasDraft = true;
        state.masterColFilterOpen.draft = nonEmpty;
      } else {
        if (!state.masterColFilters[pid]) state.masterColFilters[pid] = {};
        state.masterColFilters[pid][colKey] = nonEmpty;
      }
      render();
      break;
    }

    case 'master-toggle-header-filter': {
      saveMasterHeaderFilterOpen(state.masterHeaderFilterOpen === false);
      render();
      break;
    }

    case 'master-reset-grid-layout': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (pid) {
        resetMasterGridLayout(pid);
        showToast('已恢复默认列宽与列顺序', 'check');
        render();
      }
      break;
    }

    case 'master-clear-all-col-filters': {
      const pid = target.getAttribute('data-id') || '';
      if (pid && state.masterColFilters[pid]) {
        state.masterColFilters[pid] = {};
      }
      state.masterColFilterOpen = null;
      clearMasterGridHeaderFilters();
      break;
    }

    case 'chat-toggle-plan-preview': {
      const planId = target.getAttribute('data-plan-id') || '';
      const pid = target.getAttribute('data-id') || state.chat?.activeProjectId || state.activeProjectId || '';
      if (!planId || !pid) break;
      if (!state.chat.planPreviews) state.chat.planPreviews = {};
      const cur = state.chat.planPreviews[planId];
      if (cur?.open) {
        state.chat.planPreviews[planId] = { ...cur, open: false };
        render();
        break;
      }
      if (cur?.data) {
        state.chat.planPreviews[planId] = { ...cur, open: true };
        render();
        break;
      }
      state.chat.planPreviews[planId] = { open: true, loading: true, data: null, error: '' };
      render();
      try {
        const resp = await fetch(`/api/business/plan/preview?project_id=${encodeURIComponent(pid)}&plan_id=${encodeURIComponent(planId)}`, { credentials: 'same-origin' });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || data.error) {
          state.chat.planPreviews[planId] = { open: true, loading: false, data: null, error: data.error || '加载明细失败' };
        } else {
          state.chat.planPreviews[planId] = { open: true, loading: false, data: data.preview || null, error: '' };
        }
      } catch (err) {
        state.chat.planPreviews[planId] = { open: true, loading: false, data: null, error: err?.message || '网络异常' };
      }
      render();
      break;
    }

    case 'chat-review-plan': {
      const planId = target.getAttribute('data-plan-id') || '';
      const pid = target.getAttribute('data-id') || state.chat?.activeProjectId || state.activeProjectId || '';
      const thid = target.getAttribute('data-thread-id') || state.chat?.activeThreadId || '';
      const decision = target.getAttribute('data-decision') || 'approve';
      if (!planId || !pid) break;
      if (!state.chat.planSubmitting) state.chat.planSubmitting = {};
      if (state.chat.planSubmitting[planId] || state.chat.planDecisions?.[planId]) break;
      state.chat.planSubmitting[planId] = decision;
      render();
      try {
        const resp = await fetch('/api/business/review', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'same-origin',
          body: JSON.stringify({ project_id: pid, plan_id: planId, decision, thread_id: thid }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || data.error) {
          const errMsg = String(data.error || '');
          if (/已执行|已应用|已处理|已审批|already|applied|not pending/i.test(errMsg)) {
            if (!state.chat.planDecisions) state.chat.planDecisions = {};
            state.chat.planDecisions[planId] = 'applied';
            showToast('该变更计划已执行并落库', 'ok');
            loadLogisticsBoard(pid, true);
            loadCollabRequests(pid);
            if (thid) loadChatMessages(thid);
            break;
          }
          showToast(errMsg || '提交审核失败', 'alert');
          break;
        }
        if (!state.chat.planDecisions) state.chat.planDecisions = {};
        state.chat.planDecisions[planId] = decision === 'approve' ? 'applied' : 'rejected';
        if (data.logistics_board) state.logisticsBoards[pid] = data.logistics_board;
        showToast(decision === 'approve' ? '已确认执行并落库' : '已驳回该变更计划', 'ok');
        if (!data.logistics_board) loadLogisticsBoard(pid, true);
        loadCollabRequests(pid);
        if (thid) loadChatMessages(thid);
      } catch (err) {
        showToast(err?.message || '网络波动，请稍后确认是否已落库', 'alert');
        if (thid) loadChatMessages(thid);
      } finally {
        delete state.chat.planSubmitting[planId];
        render();
      }
      break;
    }

    case 'chat-rollback-plan': {
      const planId = target.getAttribute('data-plan-id') || '';
      const pid = target.getAttribute('data-id') || state.chat?.activeProjectId || state.activeProjectId || '';
      const thid = target.getAttribute('data-thread-id') || state.chat?.activeThreadId || '';
      if (!planId || !pid) break;
      try {
        const resp = await fetch('/api/business/rollback', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'same-origin',
          body: JSON.stringify({ project_id: pid, plan_id: planId, thread_id: thid }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || data.error) {
          showToast(data.error || '撤销失败', 'alert');
          break;
        }
        if (!state.chat.planDecisions) state.chat.planDecisions = {};
        state.chat.planDecisions[planId] = 'rolled_back';
        const rs = data.rollback_summary || {};
        const skipMsg = rs.skipped_dirty_count > 0 ? `（跳过被他人修改 ${rs.skipped_dirty_count} 人）` : '';
        if (data.logistics_board) state.logisticsBoards[pid] = data.logistics_board;
        showToast(`已撤销回滚 ${rs.restored_count || 0} 人${skipMsg}`, 'ok');
        if (!data.logistics_board) loadLogisticsBoard(pid, true);
        loadCollabRequests(pid);
        if (thid) loadChatMessages(thid);
        render();
      } catch (err) {
        showToast(err?.message || '撤销请求失败', 'alert');
      }
      break;
    }

    case 'open-master-edit': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const gid = target.getAttribute('data-gid') || '';
      if (!pid) break;
      const board = state.logisticsBoards?.[pid] || null;
      const g = gid ? (board?.guests || []).find((x) => x.guest_id === gid) : null;
      const arrTr = gid ? (board?.trips || []).find((t) => t.guest_id === gid && t.direction !== 'departure') : null;
      const depTr = gid ? (board?.trips || []).find((t) => t.guest_id === gid && t.direction === 'departure') : null;
      const extraCols = Array.isArray(board?.master_extra_columns)
        ? board.master_extra_columns.map((c) => String(c || '').trim()).filter((c) => c && c !== '备注')
        : [];
      const extraFields = g?.extra_fields && typeof g.extra_fields === 'object' ? { ...g.extra_fields } : {};
      state.masterEditModal = {
        projectId: pid,
        isNew: !g,
        guest_id: g?.guest_id || '',
        name: g?.name || '',
        dept: g?.dept || g?.department || '',
        gender: g?.gender || g?.sex || '',
        mobile: g?.mobile || g?.phone || '',
        id_card: g?.id_card || '',
        is_staff: Number(g?.is_staff || 0) === 1 ? '1' : '0',
        vip_level: g?.vip_level || '',
        inviter: g?.inviter || '',
        inviter_phone: g?.inviter_phone || '',
        diet_note: g?.diet_note || '',
        attendance_status: g?.attendance_status || 'confirmed',
        source_note: g?.source_note || '',
        arr_date: arrTr?.trip_date || '',
        arr_flight: arrTr?.transport_no || '',
        arr_time: (/^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}$/.test(String(arrTr?.trip_time || '').trim()) ? '' : String(arrTr?.trip_time || '').trim()),
        arr_route: arrTr?.route || '',
        arr_remark: arrTr?.remark || '',
        dep_date: depTr?.trip_date || '',
        dep_flight: depTr?.transport_no || '',
        dep_time: (/^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}$/.test(String(depTr?.trip_time || '').trim()) ? '' : String(depTr?.trip_time || '').trim()),
        dep_route: depTr?.route || '',
        dep_remark: depTr?.remark || '',
        extraCols,
        extra_fields: extraFields,
        saving: false,
        error: '',
      };
      render();
      break;
    }

    case 'close-master-edit': {
      state.masterEditModal = null;
      render();
      break;
    }

    case 'save-master-edit': {
      const mm = state.masterEditModal;
      if (!mm || mm.saving) break;
      document.querySelectorAll('[data-me-field]').forEach((el) => {
        const k = el.getAttribute('data-me-field');
        if (k && typeof el.value === 'string') mm[k] = el.value;
      });
      const extraPayload = mm.extra_fields && typeof mm.extra_fields === 'object' ? { ...mm.extra_fields } : {};
      document.querySelectorAll('[data-me-extra]').forEach((el) => {
        const ek = el.getAttribute('data-me-extra');
        if (ek && typeof el.value === 'string') extraPayload[ek] = el.value.trim();
      });
      mm.extra_fields = extraPayload;
      if (!String(mm.name || '').trim()) {
        mm.error = '姓名不能为空';
        render();
        break;
      }
      mm.saving = true;
      mm.error = '';
      render();
      try {
        const resp = await fetch('/api/master/guest/upsert', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'same-origin',
          body: JSON.stringify({
            project_id: mm.projectId,
            notification_mode: mm.notification_mode || 'notify',
            guest: {
              guest_id: mm.guest_id || '',
              name: String(mm.name || '').trim(),
              dept: String(mm.dept || '').trim(),
              gender: String(mm.gender || '').trim(),
              mobile: String(mm.mobile || '').trim(),
              id_card: String(mm.id_card || '').trim(),
              is_staff: mm.is_staff === '1' ? 1 : 0,
              vip_level: String(mm.vip_level || '').trim(),
              inviter: String(mm.inviter || '').trim(),
              inviter_phone: String(mm.inviter_phone || '').trim(),
              diet_note: String(mm.diet_note || '').trim(),
              attendance_status: mm.attendance_status || 'confirmed',
              source_note: String(mm.source_note || '').trim(),
              arr_date: String(mm.arr_date || '').trim(),
              arr_flight: String(mm.arr_flight || '').trim(),
              arr_time: String(mm.arr_time || '').trim(),
              arr_route: String(mm.arr_route || '').trim(),
              arr_remark: String(mm.arr_remark || '').trim(),
              dep_date: String(mm.dep_date || '').trim(),
              dep_flight: String(mm.dep_flight || '').trim(),
              dep_time: String(mm.dep_time || '').trim(),
              dep_route: String(mm.dep_route || '').trim(),
              dep_remark: String(mm.dep_remark || '').trim(),
              extra_fields: mm.extra_fields || {},
            },
          }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok) {
          mm.saving = false;
          mm.error = data.error || '保存失败';
          render();
          break;
        }
        if (data.logistics_board) {
          state.logisticsBoards[mm.projectId] = data.logistics_board;
        }
        const savedPid = mm.projectId;
        if (data.needs_review) {
          state.masterEditModal = null;
          showToast('已生成具体变更计划，请在协同流核对并执行', 'check');
          state.collabDrawer = { open: true, projectId: savedPid };
          await loadCollabRequests(savedPid);
          render();
          break;
        }
        state.masterEditModal = null;
        showToast(`已保存「${mm.name}」并同步各模块${mm.notification_mode === 'silent' ? '（静默）' : ''}`, 'check');
        loadCollabRequests(savedPid);
        render();
      } catch (err) {
        mm.saving = false;
        mm.error = err?.message || '网络异常';
        render();
      }
      break;
    }

    case 'sheet-export-standard': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const mod = target.getAttribute('data-module') || 'master';
      const preset = target.getAttribute('data-preset') || '';
      if (!pid) break;
      const presetQs = preset ? `&preset=${encodeURIComponent(preset)}` : '';
      const url = `/api/module/sheet/export?project_id=${encodeURIComponent(pid)}&module=${encodeURIComponent(mod)}${presetQs}`;
      const a = document.createElement('a');
      a.href = url;
      a.download = '';
      document.body.appendChild(a);
      a.click();
      a.remove();
      showToast('正在下载标准 Excel 表格（修改后可直接导入回写）', 'check');
      break;
    }

    case 'open-master-export': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!pid) break;
      const board = state.logisticsBoards?.[pid] || {};
      const hasImport = Array.isArray(board.master_import_columns) && board.master_import_columns.length > 0;
      const defaultPreset = hasImport ? 'import' : 'standard';
      state.masterExportModal = {
        open: true,
        projectId: pid,
        preset: defaultPreset,
        columns: buildMasterExportPreset(pid, board, defaultPreset),
      };
      render();
      break;
    }

    case 'close-master-export': {
      state.masterExportModal = null;
      render();
      break;
    }

    case 'master-export-preset': {
      const mx = state.masterExportModal;
      if (!mx) break;
      const preset = target.getAttribute('data-preset') || 'standard';
      const board = state.logisticsBoards?.[mx.projectId] || {};
      mx.preset = preset;
      mx.columns = buildMasterExportPreset(mx.projectId, board, preset);
      render();
      break;
    }

    case 'master-export-move': {
      const mx = state.masterExportModal;
      if (!mx || !Array.isArray(mx.columns)) break;
      const idx = Number(target.getAttribute('data-idx'));
      const dir = Number(target.getAttribute('data-dir'));
      const to = idx + dir;
      if (Number.isNaN(idx) || Number.isNaN(to) || idx < 0 || to < 0 || idx >= mx.columns.length || to >= mx.columns.length) break;
      const next = mx.columns.slice();
      const [moved] = next.splice(idx, 1);
      next.splice(to, 0, moved);
      mx.columns = next;
      mx.preset = 'custom';
      render();
      break;
    }

    case 'master-export-remove': {
      const mx = state.masterExportModal;
      if (!mx || !Array.isArray(mx.columns)) break;
      const idx = Number(target.getAttribute('data-idx'));
      if (Number.isNaN(idx) || idx < 0 || idx >= mx.columns.length) break;
      mx.columns = mx.columns.filter((_, i) => i !== idx);
      mx.preset = 'custom';
      render();
      break;
    }

    case 'master-export-add': {
      const mx = state.masterExportModal;
      if (!mx || !Array.isArray(mx.columns)) break;
      const key = String(target.getAttribute('data-key') || '').trim();
      const label = String(target.getAttribute('data-label') || key).trim();
      if (!key || mx.columns.some((c) => c.key === key)) break;
      mx.columns = [...mx.columns, { key, label }];
      mx.preset = 'custom';
      render();
      break;
    }

    case 'master-export-download': {
      const mx = state.masterExportModal;
      if (!mx || !mx.projectId || !Array.isArray(mx.columns) || mx.columns.length === 0) break;
      const colsJson = JSON.stringify(mx.columns.map((c) => ({ key: c.key, label: c.label })));
      const url = `/api/module/sheet/export?project_id=${encodeURIComponent(mx.projectId)}&module=master&columns=${encodeURIComponent(colsJson)}`;
      const a = document.createElement('a');
      a.href = url;
      a.download = '';
      document.body.appendChild(a);
      a.click();
      a.remove();
      const cnt = mx.columns.length;
      state.masterExportModal = null;
      render();
      showToast(`正在按已选 ${cnt} 列顺序导出汇总表 (.xlsx)`, 'check');
      break;
    }

    case 'open-sheet-import': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const mod = target.getAttribute('data-module') || 'master';
      if (!pid) break;
      state.sheetImportModal = {
        projectId: pid,
        module: mod,
        loading: false,
        committing: false,
        preview: null,
        error: '',
      };
      render();
      break;
    }

    case 'close-sheet-import': {
      state.sheetImportModal = null;
      render();
      break;
    }

    case 'sheet-import-pick-file': {
      document.getElementById('sheetImportFileInput')?.click();
      break;
    }

    case 'sheet-import-commit': {
      const im = state.sheetImportModal;
      if (!im || im.committing || !im.preview?.can_commit) break;
      im.committing = true;
      im.error = '';
      render();
      try {
        const resp = await fetch('/api/module/sheet/import_commit', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'same-origin',
          body: JSON.stringify({
            project_id: im.projectId,
            module: im.module,
            rows: im.preview.normalized_rows || [],
          }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok) {
          im.committing = false;
          im.error = data.error || '导入写入失败';
          render();
          break;
        }
        if (data.logistics_board) {
          state.logisticsBoards[im.projectId] = data.logistics_board;
        }
        const addC = Number(data.added || 0);
        const updC = Number(data.updated || 0);
        state.sheetImportModal = null;
        showToast(data.needs_review ? '导入差异已提交总表负责人，审核后生效' : `导入成功：新增 ${addC} 人，更新 ${updC} 人（已同步全模块）`, 'check');
        if (data.needs_review) { state.collabDrawer = { open: true, projectId: im.projectId }; loadCollabRequests(im.projectId); }
        if (state.sheetDrawer?.open && state.sheetDrawer.projectId === im.projectId) {
          loadModuleSheet(im.projectId, state.sheetDrawer.module);
        }
        render();
      } catch (err) {
        im.committing = false;
        im.error = err?.message || '网络异常';
        render();
      }
      break;
    }
    case 'toggle-mobile-nav':
      state.mobileNavOpen = !state.mobileNavOpen;
      render();
      break;

    case 'close-mobile-nav':
      state.mobileNavOpen = false;
      render();
      break;

    case 'toggle-sidebar': {
      if (window.innerWidth < 640) {
        state.mobileNavOpen = !state.mobileNavOpen;
        render();
        break;
      }
      toggleSidebarCollapsed();
      hideTip();
      render();
      break;
    }

    case 'jump-suibi-item': {
      const jid = target.getAttribute('data-id') || '';
      resetProjectTransientViewState();
      state.activeView = 'todo';
      state.todoTab = 'active';
      state.todoFilter = 'all';
      state.mobileNavOpen = false;
      const jt = getTask(jid);
      if (jt) {
        state.todoExpandedId = jt.id;
        state.todoEditDraft = {
          id: jt.id,
          title: jt.title || '',
          body: jt.body || '',
          item_type: jt.item_type || 'todo',
          remind_at: jt.remind_at || '',
          pinned: Boolean(jt.pinned),
        };
      }
      render();
      break;
    }

    case 'switch-view': {
      resetProjectTransientViewState();
      state.activeView = target.getAttribute('data-view') || 'chat';
      state.mobileNavOpen = false;
      state.quickMenuTaskId = '';
      render();
      break;
    }

    case 'chat-new-ephemeral': {
      state.activeView = 'chat';
      state.chat.activeThreadId = '';
      state.chat.activeScope = 'ephemeral';
      state.chat.activeProjectId = '';
      state.chat.plusMenuOpen = false;
      state.chat.error = '';
      state.mobileNavOpen = false;
      render();
      focusChatInputIfDesktop();
      break;
    }

    case 'chat-new-project-thread': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      state.activeView = 'chat';
      state.chat.activeThreadId = '';
      state.chat.activeScope = pid ? 'project' : 'ephemeral';
      state.chat.activeProjectId = pid;
      if (pid) state.sidebarProjectExpanded[pid] = true;
      state.chat.plusMenuOpen = false;
      state.chat.error = '';
      state.mobileNavOpen = false;
      render();
      focusChatInputIfDesktop();
      break;
    }

    case 'chat-set-new-scope': {
      const nextScope = target.getAttribute('data-scope') === 'project' ? 'project' : 'ephemeral';
      state.activeView = 'chat';
      state.chat.activeThreadId = '';
      state.chat.plusMenuOpen = false;
      state.chat.error = '';
      if (nextScope === 'project') {
        const projs = getProjects();
        const curPid = state.chat.activeProjectId || state.activeProjectId || '';
        const pid = (curPid && projs.some((p) => p.id === curPid)) ? curPid : (projs[0]?.id || '');
        if (!pid) {
          showToast('当前暂无可绑定的项目', 'info');
          break;
        }
        state.chat.activeScope = 'project';
        state.chat.activeProjectId = pid;
        state.sidebarProjectExpanded[pid] = true;
        loadCollabRequests(pid);
      } else {
        state.chat.activeScope = 'ephemeral';
        state.chat.activeProjectId = '';
      }
      render();
      focusChatInputIfDesktop();
      break;
    }

    case 'chat-select-thread': {
      const thid = target.getAttribute('data-thread-id') || '';
      if (!thid) break;
      const found = (state.chat.threads || []).find((t) => t.thread_id === thid);
      state.activeView = 'chat';
      state.chat.activeThreadId = thid;
      clearChatThreadUnread(thid);
      state.chat.openThreadMenuId = '';
      if (found) {
        state.chat.activeScope = found.scope || 'ephemeral';
        state.chat.activeProjectId = found.project_id || '';
        if (found.model && Array.isArray(state.chat.models) && state.chat.models.includes(found.model)) {
          state.chat.selectedModel = found.model;
        } else if (state.chat.defaultModel) {
          state.chat.selectedModel = state.chat.defaultModel;
        }
        if (found.effort) state.chat.selectedEffort = found.effort;
        if (found.project_id) state.sidebarProjectExpanded[found.project_id] = true;
      }
      state.chat.plusMenuOpen = false;
      state.chat.error = '';
      state.mobileNavOpen = false;
      chatPendingScrollBottom = true;
      render();
      loadChatMessages(thid);
      break;
    }

    case 'chat-toggle-thread-menu': {
      ev.stopPropagation();
      const thid = target.getAttribute('data-thread-id') || '';
      state.chat.openThreadMenuId = (state.chat.openThreadMenuId === thid) ? '' : thid;
      render();
      break;
    }

    case 'chat-export-thread-traces': {
      const tid = target.getAttribute('data-thread-id') || '';
      state.chat.openThreadMenuId = '';
      render();
      if (!tid) break;
      const url = `/api/ops/agent-traces?thread_id=${encodeURIComponent(tid)}&format=jsonl&days=365&limit=500`;
      const a = document.createElement('a');
      a.href = url;
      a.download = `agent_trace_${tid}.jsonl`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      showToast('已开始导出当前会话日志', 'check');
      break;
    }

    case 'chat-export-turn-trace': {
      const tid = target.getAttribute('data-thread-id') || '';
      const mid = target.getAttribute('data-msg-id') || '';
      if (!mid) break;
      const url = `/api/ops/agent-traces?thread_id=${encodeURIComponent(tid)}&msg_id=${encodeURIComponent(mid)}&format=jsonl&days=365&limit=500`;
      const a = document.createElement('a');
      a.href = url;
      a.download = `agent_turn_${mid}.jsonl`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      showToast('已开始导出本轮问答日志', 'check');
      break;
    }

    case 'chat-archive-thread': {
      ev.stopPropagation();
      const thid = target.getAttribute('data-thread-id') || '';
      state.chat.openThreadMenuId = '';
      if (thid) archiveChatThread(thid);
      break;
    }

    case 'chat-delete-thread': {
      ev.stopPropagation();
      const thid = target.getAttribute('data-thread-id') || '';
      state.chat.openThreadMenuId = '';
      if (thid) deleteChatThread(thid);
      break;
    }

    case 'chat-scroll-bottom': {
      scrollChatToBottom(true);
      break;
    }

    case 'chat-use-starter': {
      const pr = target.getAttribute('data-prompt') || '';
      if (pr) {
        state.chat.draftText = pr;
        render();
        focusChatInputIfDesktop();
      }
      break;
    }

    case 'chat-toggle-plus-menu': {
      state.chat.plusMenuOpen = !state.chat.plusMenuOpen;
      state.chat.projMenuOpen = false;
      render();
      break;
    }

    case 'chat-toggle-proj-menu': {
      state.chat.projMenuOpen = !state.chat.projMenuOpen;
      state.chat.plusMenuOpen = false;
      render();
      break;
    }

    case 'chat-select-new-project': {
      const pid = target.getAttribute('data-id') || '';
      state.chat.projMenuOpen = false;
      if (pid) {
        state.chat.activeThreadId = '';
        state.chat.activeScope = 'project';
        state.chat.activeProjectId = pid;
        state.sidebarProjectExpanded[pid] = true;
        state.chat.error = '';
        loadCollabRequests(pid);
      }
      render();
      break;
    }

    case 'chat-trigger-upload': {
      state.chat.plusMenuOpen = false;
      render();
      setTimeout(() => document.getElementById('chatAttachInput')?.click(), 10);
      break;
    }

    case 'chat-insert-skill': {
      const sname = target.getAttribute('data-name') || '';
      state.chat.plusMenuOpen = false;
      if (sname) {
        const cur = state.chat.draftText || '';
        state.chat.draftText = `${cur}${cur ? '\n' : ''}【使用技能：${sname}】`;
      }
      render();
      focusChatInputIfDesktop();
      break;
    }

    case 'chat-remove-attachment': {
      const idx = Number(target.getAttribute('data-idx'));
      if (!Number.isNaN(idx) && idx >= 0) {
        state.chat.attachments.splice(idx, 1);
        render();
      }
      break;
    }

    case 'chat-send': {
      sendChatMessage();
      break;
    }

    case 'chat-stop': {
      stopChatMessage();
      break;
    }

    case 'chat-copy-msg': {
      const idx = Number(target.getAttribute('data-msg-idx'));
      if (!Number.isNaN(idx) && idx >= 0) {
        copyChatMessage(idx, target);
      }
      break;
    }

    case 'chat-retry-msg': {
      const mid = target.getAttribute('data-msg-id') || '';
      if (mid) {
        retryLastUserMessage(mid);
      }
      break;
    }

    case 'chat-polish-draft': {
      polishChatDraft();
      break;
    }

    case 'chat-undo-polish': {
      if (state.chat.lastRawDraft) {
        state.chat.draftText = state.chat.lastRawDraft;
        state.chat.lastRawDraft = '';
        render();
      }
      break;
    }

    case 'collab-admin-approve-all': {
      const pid = target.getAttribute('data-id') || state.activeProjectId;
      const cnt = Number(target.getAttribute('data-count') || 0);
      if (!pid) break;
      if (!window.confirm(`确定以管理员身份一键通过当前 ${cnt > 0 ? cnt : '全部'} 条待跟进项（含待审批提案与各模块待确认）吗？`)) break;
      try {
        const resp = await fetch('/api/collab/admin_approve_all', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ project_id: pid }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || '一键审核失败');
        if (data.logistics_board) state.logisticsBoards[pid] = data.logistics_board;
        const doneTotal = Number(data.approved_plans || 0) + Number(data.closed_followups || 0) + Number(data.closed_requests || 0);
        const skipCnt = Array.isArray(data.skipped_plans) ? data.skipped_plans.length : 0;
        const msg = skipCnt > 0
          ? `已一键审核通过 ${doneTotal} 项，另有 ${skipCnt} 项因冲突/过期跳过`
          : `已一键审核通过全部 ${doneTotal} 项待跟进记录`;
        showToast(msg, 'check');
        state.collab.justResolved = {};
        state.collab.openMenuId = '';
        await loadCollabRequests(pid);
        loadProjectDashboard(pid);
      } catch (err) {
        showToast(err.message || '一键审核失败', 'alert');
      }
      break;
    }

    case 'collab-refresh': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      state.collab.justResolved = {};
      state.collab.openMenuId = '';
      if (pid) loadCollabRequests(pid);
      break;
    }

    case 'collab-switch-tab': {
      const tab = target.getAttribute('data-tab') === 'done' ? 'done' : 'todo';
      state.collab.activeTab = tab;
      state.collab.justResolved = {};
      state.collab.openMenuId = '';
      render();
      break;
    }

    case 'collab-toggle-menu': {
      const rid = target.getAttribute('data-id') || '';
      state.collab.openMenuId = state.collab.openMenuId === rid ? '' : rid;
      render();
      break;
    }

    case 'collab-handoff-agent': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const promptText = target.getAttribute('data-prompt') || '';
      state.collabDrawer.open = false;
      state.collab.openMenuId = '';
      if (pid) state.activeProjectId = pid;
      state.activeView = 'chat';
      state.chat.draftText = promptText;
      render();
      setTimeout(() => {
        const ta = document.querySelector('#chat-input, textarea[data-field="chat-input"], .chat-input');
        if (ta) { ta.focus(); }
      }, 60);
      break;
    }

    case 'collab-toggle-composer': {
      state.collab.composerOpen = !state.collab.composerOpen;
      render();
      break;
    }

    case 'collab-submit': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (pid) submitCollabRequest(pid);
      break;
    }

    case 'master-remove': {
      const pid = target.getAttribute('data-id') || state.activeProjectId;
      const gid = target.getAttribute('data-gid');
      if (!pid || !gid) break;
      const board = state.logisticsBoards?.[pid] || {};
      const guest = (board.guests || []).find((g) => g.guest_id === gid) || {};
      state.masterRemoveModal = {
        open: true,
        projectId: pid,
        guestId: gid,
        guestName: guest.name || '',
        dept: guest.dept || '',
        busy: false,
        error: '',
      };
      render();
      break;
    }

    case 'close-master-remove-modal': {
      if (state.masterRemoveModal?.busy) break;
      state.masterRemoveModal = null;
      render();
      break;
    }

    case 'confirm-master-remove': {
      const rm = state.masterRemoveModal;
      if (!rm || !rm.open || rm.busy) break;
      const mode = target.getAttribute('data-mode') === 'silent' ? 'silent' : 'notify';
      rm.busy = true;
      rm.error = '';
      render();
      try {
        const resp = await fetch('/api/master/guest/remove', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            project_id: rm.projectId,
            guest_id: rm.guestId,
            notification_mode: mode,
            confirmed: true,
          }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || '移出失败');
        if (data.logistics_board) state.logisticsBoards[rm.projectId] = data.logistics_board;
        const pid = rm.projectId;
        state.masterRemoveModal = null;
        if (data.needs_review) {
          showToast('已提交移出提案，等待管理员审批', 'check');
          state.collabDrawer = { open: true, projectId: pid };
        } else {
          showToast(mode === 'silent' ? '已静默移出并同步释放排期' : '已移出并推送至受影响模块', 'check');
        }
        await loadCollabRequests(pid);
        loadProjectDashboard(pid);
        render();
      } catch (err) {
        rm.busy = false;
        rm.error = err.message || '移出失败';
        render();
      }
      break;
    }

    case 'open-archived-guests': {
      const pid = target.getAttribute('data-id') || state.activeProjectId;
      if (!pid) break;
      state.archivedGuestsModal = { open: true, projectId: pid, loading: true, guests: [], busyId: '' };
      render();
      try {
        const resp = await fetch(`/api/master/guests/archived?project_id=${encodeURIComponent(pid)}`, { credentials: 'same-origin' });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || '加载已移出名单失败');
        if (state.archivedGuestsModal && state.archivedGuestsModal.projectId === pid) {
          state.archivedGuestsModal.loading = false;
          state.archivedGuestsModal.guests = Array.isArray(data.guests) ? data.guests : [];
          render();
        }
      } catch (err) {
        if (state.archivedGuestsModal) state.archivedGuestsModal.loading = false;
        showToast(err.message || '加载失败', 'alert');
        render();
      }
      break;
    }

    case 'close-archived-guests': {
      state.archivedGuestsModal = null;
      render();
      break;
    }

    case 'restore-archived-guest': {
      const am = state.archivedGuestsModal;
      const pid = target.getAttribute('data-id') || am?.projectId || state.activeProjectId;
      const gid = target.getAttribute('data-gid') || '';
      if (!pid || !gid) break;
      if (am) { am.busyId = gid; render(); }
      try {
        const resp = await fetch('/api/master/guest/restore', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ project_id: pid, guest_id: gid }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || '恢复失败');
        if (data.logistics_board) state.logisticsBoards[pid] = data.logistics_board;
        if (state.archivedGuestsModal) {
          state.archivedGuestsModal.busyId = '';
          state.archivedGuestsModal.guests = (state.archivedGuestsModal.guests || []).filter((g) => g.guest_id !== gid);
        }
        showToast(`已恢复「${data.result?.name || gid}」在册`, 'check');
        loadProjectDashboard(pid);
        render();
      } catch (err) {
        if (state.archivedGuestsModal) state.archivedGuestsModal.busyId = '';
        showToast(err.message || '恢复失败', 'alert');
        render();
      }
      break;
    }

    case 'business-rollback': {
      const pid = target.getAttribute('data-id') || state.activeProjectId;
      const plan = target.getAttribute('data-plan');
      state.collab.openMenuId = '';
      try {
        const resp = await fetch('/api/business/rollback', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ project_id: pid, plan_id: plan }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || '撤销失败');
        if (data.logistics_board) state.logisticsBoards[pid] = data.logistics_board;
        state.collab.justResolved = { ...(state.collab.justResolved || {}), [plan]: { label: '已撤销并恢复原数据', ts: Date.now() } };
        showToast('已撤销并恢复原数据', 'check');
        await loadCollabRequests(pid);
        loadProjectDashboard(pid);
      } catch (err) {
        showToast(err.message || '撤销失败', 'alert');
      }
      break;
    }

    case 'business-force-close': {
      const pid = target.getAttribute('data-id') || state.activeProjectId;
      const plan = target.getAttribute('data-plan');
      state.collab.openMenuId = '';
      try {
        const resp = await fetch('/api/business/force_close', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ project_id: pid, plan_id: plan }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || '代结归档失败');
        state.collab.justResolved = { ...(state.collab.justResolved || {}), [plan]: { label: '管理员已代结归档', ts: Date.now() } };
        showToast('已代结归档该变更', 'check');
        await loadCollabRequests(pid);
        loadProjectDashboard(pid);
      } catch (err) {
        showToast(err.message, 'alert');
      }
      break;
    }

    case 'business-review':
    case 'business-followup': {
      const pid = target.getAttribute('data-id') || state.activeProjectId;
      const plan = target.getAttribute('data-plan');
      const decision = target.getAttribute('data-decision');
      const review = action === 'business-review';
      try {
        const resp = await fetch(review ? '/api/business/review' : '/api/business/followup', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            project_id: pid,
            plan_id: plan,
            decision,
            module: target.getAttribute('data-mod'),
            state: decision,
          }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || '操作失败');
        if (data.logistics_board) state.logisticsBoards[pid] = data.logistics_board;
        const lbl = review
          ? (decision === 'rejected' ? '已驳回提案' : '已审批执行并下发受影响模块')
          : (decision === 'acknowledged' ? '已标记知悉' : '已完成跟进');
        state.collab.justResolved = { ...(state.collab.justResolved || {}), [plan]: { label: lbl, ts: Date.now() } };
        showToast(lbl, 'check');
        await loadCollabRequests(pid);
        loadProjectDashboard(pid);
      } catch (err) {
        showToast(err.message, 'alert');
      }
      break;
    }

    case 'collab-decide': {
      const reqId = target.getAttribute('data-req-id') || '';
      const mod = target.getAttribute('data-mod') || '';
      const dec = target.getAttribute('data-decision') || 'approved';
      if (reqId && mod) decideCollabRequest(reqId, mod, dec);
      break;
    }

    case 'refresh-automation-jobs': {
      loadAutomationJobs();
      break;
    }

    case 'open-sheet-drawer': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const mod = target.getAttribute('data-module') || 'master';
      if (!pid) break;
      state.collabDrawer.open = false;
      state.sheetDrawer = {
        open: true,
        projectId: pid,
        module: mod,
        loading: true,
        data: null,
        search: '',
      };
      render();
      loadModuleSheet(pid, mod);
      break;
    }

    case 'close-sheet-drawer': {
      if (ev.target !== target && target.classList.contains('slide-drawer-backdrop')) break;
      state.sheetDrawer.open = false;
      render();
      break;
    }

    case 'reload-sheet-drawer': {
      if (state.sheetDrawer.projectId) {
        loadModuleSheet(state.sheetDrawer.projectId, state.sheetDrawer.module);
      }
      break;
    }

    case 'sheet-trigger-import': {
      document.getElementById('sheetDrawerImportInput')?.click();
      break;
    }

    case 'open-collab-drawer': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || state.chat?.activeProjectId || '';
      if (!pid) break;
      state.sheetDrawer.open = false;
      state.collabDrawer = { open: true, projectId: pid };
      render();
      loadCollabRequests(pid);
      break;
    }

    case 'close-collab-drawer': {
      if (ev.target !== target && target.classList.contains('slide-drawer-backdrop')) break;
      state.collabDrawer.open = false;
      state.collab.justResolved = {};
      state.collab.openMenuId = '';
      render();
      break;
    }

    case 'dash-set-mode': {
      state.dashboard.mode = target.getAttribute('data-mode') || 'prep';
      render();
      break;
    }

    case 'dash-refresh': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (pid) loadProjectDashboard(pid);
      break;
    }

    case 'dash-toggle-fullscreen': {
      state.dashboard.fullscreen = !state.dashboard.fullscreen;
      if (state.dashboard.fullscreen && !document.fullscreenElement) {
        document.documentElement.requestFullscreen?.().catch(() => {});
      } else if (!state.dashboard.fullscreen && document.fullscreenElement) {
        document.exitFullscreen?.().catch(() => {});
      }
      render();
      break;
    }

    case 'dash-custom-open':
      state.dashboard.customizeOpen = true;
      render();
      document.querySelector('.db-customizer button')?.focus();
      break;
    case 'dash-custom-close':
      if (target.classList.contains('db-drawer-backdrop') && ev.target !== target) break;
      state.dashboard.customizeOpen = false;
      render();
      document.querySelector('[data-action="dash-custom-open"]')?.focus();
      break;
    case 'dash-direction':
      state.dashboard.direction = ['arrival','departure'].includes(target.dataset.dir) ? target.dataset.dir : 'all';
      state.dashboard.selection = null;
      render();
      break;
    case 'dash-kpi-style': {
      const order = ['cards', 'ring', 'gauge'];
      const cur = order.includes(state.dashboard.kpiStyle) ? state.dashboard.kpiStyle : 'cards';
      state.dashboard.kpiStyle = order[(order.indexOf(cur) + 1) % order.length];
      render();
      break;
    }
    case 'open-trip-cluster-drawer':
      state.tripsClusterDrawer = {
        projectId: target.dataset.id || state.activeProjectId,
        dir: target.dataset.dir || 'arrival',
        key: target.dataset.key || '',
      };
      render();
      break;
    case 'close-trip-cluster-drawer':
      if (target.classList.contains('trp-drawer-backdrop') && ev.target !== target) break;
      state.tripsClusterDrawer = null;
      render();
      break;
    case 'dash-select':
      state.dashboard.selection = target.dataset.kind ? {kind:target.dataset.kind,key:target.dataset.key} : null;
      render();
      break;
    case 'dash-room-segment':
      state.dashboard.selection = {kind:'rooms',key:target.dataset.key};
      render();
      break;
    case 'dash-layout': {
      const data = state.dashboard.dataByProject[state.activeProjectId];
      const layout = (state.dashboard.layout || data?.layout || []).map(w => ({...w}));
      const i = layout.findIndex(w => w.id === target.dataset.wid), op = target.dataset.op;
      if (op === 'reset') state.dashboard.layout = defaultDashboardLayout(data?.modules || []);
      else if (i >= 0) {
        if (op === 'toggle') layout[i].enabled = !layout[i].enabled;
        if (op === 'span') layout[i].span = layout[i].span === 12 ? 6 : 12;
        const j = op === 'up' ? i-1 : op === 'down' ? i+1 : -1;
        if (j >= 0 && j < layout.length) [layout[i],layout[j]] = [layout[j],layout[i]];
        state.dashboard.layout = layout;
      }
      saveDashboardLayout();
      render();
      document.querySelector(`[data-action="dash-layout"][data-op="${op}"][data-wid="${target.dataset.wid || ''}"]`)?.focus();
      break;
    }
    case 'dash-clear-drill':
      delete state.dashboard.drillByProject[state.activeProjectId];
      render();
      break;
    case 'dash-drill':
    case 'dash-hotel': {
      const pid = state.activeProjectId, data = state.dashboard.dataByProject[pid];
      const key = action === 'dash-hotel' ? 'rooms:hotel:'+target.dataset.hid : target.dataset.key;
      if (key === 'approvals') {
        state.collabDrawer = {open:true,projectId:pid};
        loadCollabRequests(pid); render(); break;
      }
      if (key === 'conflicts') {
        state.dashboard.selection = {kind:'conflicts',key:''};
        render(); break;
      }
      const module = key?.split(':')[0];
      if (!data?.modules?.includes(module)) break;
      let people = data.drilldowns?.[key] || [];
      if (module === 'transfers') people = (data.transfer_scatter_points || []).filter(p=>!p.assigned).flatMap(p=>p.guests);
      state.dashboard.drillByProject[pid] = {module,key,ids:[...new Set(people.map(g=>g.guest_id))],people,label:target.textContent.trim()};
      if (action === 'dash-hotel') {
        state.roomActiveHotelByTask[pid] = target.dataset.hid;
        const day = target.dataset.day || state.dashboard.selectedDayByProject[pid] || data.occupancy_day;
        if (day) state.roomSelectedDayByTask[pid] = day;
      }
      if (module === 'transfers') {state.transferScatterOpenByTask[pid]=true;state.transferSearch[pid]='';}
      if (module === 'master') {state.masterFilter[pid]='all';state.masterSearch[pid]='';}
      if (module === 'meals') {state.mealsSlotFilter[pid]='';state.mealsSearch[pid]='';}
      if (module === 'trips') {
        state.logisticsFilter[pid]='all';state.logisticsSearch[pid]='';state.logisticsPage[pid]=1;
        state.logisticsDeptFilter[pid]='';state.logisticsDateFilter[pid]='';state.logisticsFlightFilter[pid]='';
      }
      state.activeView = 'project'; state.projectSubTab[pid] = module;
      try {
        const result = await callAppTool('app_get_logistics_board',{task_id:pid,view:module});
        if (result?.structuredContent?.logistics_board) state.logisticsBoards[pid]=result.structuredContent.logistics_board;
      } catch (err) {showToast(err?.message || '读取模块失败','alert');}
      render();
      break;
    }

    case 'master-set-filter': {
      delete state.dashboard.drillByProject[state.activeProjectId];
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const f = target.getAttribute('data-filter') || 'all';
      if (pid) {
        state.masterFilter[pid] = f;
        const proj = getTask(pid);
        if (proj && updateMasterGridInPlace(proj)) break;
        render();
      }
      break;
    }

    case 'master-propose-collab': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const entity = target.getAttribute('data-entity') || '';
      if (!pid) break;
      state.sheetDrawer.open = false;
      state.collabDrawer = { open: true, projectId: pid };
      state.collab.composerOpen = true;
      state.collab.form = {
        ...(state.collab.form || {}),
        target_entity: entity,
        impact_level: 'L1',
        affected_modules: ['master', 'trips', 'transfers', 'rooms'],
      };
      render();
      loadCollabRequests(pid);
      break;
    }

    case 'trips-set-view-mode': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const mode = target.getAttribute('data-mode') || 'cards';
      if (pid) {
        state.tripsViewMode[pid] = mode;
        render();
      }
      break;
    }

    case 'meals-set-slot': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const slot = target.getAttribute('data-slot') || '';
      if (pid) {
        state.mealsSlotFilter[pid] = slot;
        render();
      }
      break;
    }

    case 'ml2-toggle-cal': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!pid) return;
      const ui = getMealUI(pid);
      ui.calCollapsed = !ui.calCollapsed;
      render();
      break;
    }

    case 'ml2-select-slot': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const key = target.getAttribute('data-key') || '';
      if (!pid || !key) return;
      const ui = getMealUI(pid);
      ui.activeKey = key;
      ui.draftCfg = null;
      ui.selectedGuestIds = [];
      ui.menuPos = null;
      ui.selectedDept = '';
      ui.selectedRole = '';
      render();
      break;
    }

    case 'ml2-add-day': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!pid) return;
      const input = window.prompt('请输入要添加的日期（格式 YYYY-MM-DD，例如 2026-12-24）：');
      const d = String(input || '').trim();
      if (!d) return;
      if (!/^\d{4}-\d{2}-\d{2}$/.test(d)) {
        showToast('日期格式应为 YYYY-MM-DD', 'alert');
        return;
      }
      const ui = getMealUI(pid);
      const board = state.logisticsBoards?.[pid];
      if (!ui.extraDays.includes(d)) ui.extraDays.push(d);
      ui.calCollapsed = false;
      ui.editDay = d;
      ui.dayDraft = JSON.parse(JSON.stringify(getDayPlan(board, d)));
      ui.presetsDraft = [...getMealPresets(board, null)];
      render();
      break;
    }

    case 'ml2-open-day': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const dt = target.getAttribute('data-date') || '';
      if (!pid || !dt) return;
      const ui = getMealUI(pid);
      const board = state.logisticsBoards?.[pid];
      ui.editDay = dt;
      ui.dayDraft = JSON.parse(JSON.stringify(getDayPlan(board, dt)));
      ui.presetsDraft = [...getMealPresets(board, null)];
      ui.selectedGuestIds = [];
      ui.menuPos = null;
      render();
      break;
    }

    case 'ml2-close-day': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!pid) return;
      const ui = getMealUI(pid);
      ui.editDay = null;
      ui.dayDraft = null;
      ui.presetsDraft = null;
      render();
      break;
    }

    case 'ml2-pick-preset': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const sl = target.getAttribute('data-slot') || '';
      const mode = target.getAttribute('data-mode') || '';
      if (!pid || !sl || !mode) return;
      const ui = getMealUI(pid);
      const board = state.logisticsBoards?.[pid];
      if (!ui.dayDraft) ui.dayDraft = JSON.parse(JSON.stringify(getDayPlan(board, ui.editDay || '')));
      const cur = ui.dayDraft[sl] || { mode, note: '', need_seating: false };
      cur.mode = mode;
      cur.need_seating = mode === '统一桌餐' ? (cur.need_seating !== false) : false;
      ui.dayDraft[sl] = cur;
      render();
      break;
    }

    case 'ml2-add-preset': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const sl = target.getAttribute('data-slot') || '';
      if (!pid) return;
      const raw = window.prompt('请输入自定义用餐形式（例如：不管饭、盒饭、冷餐会）：');
      const label = String(raw || '').trim();
      if (!label) return;
      const ui = getMealUI(pid);
      const board = state.logisticsBoards?.[pid];
      const list = [...getMealPresets(board, ui)];
      if (!list.includes(label)) {
        const idx = list.indexOf('统一桌餐');
        if (idx >= 0) list.splice(idx, 0, label);
        else list.push(label);
      }
      ui.presetsDraft = list;
      if (sl) {
        if (!ui.dayDraft) ui.dayDraft = JSON.parse(JSON.stringify(getDayPlan(board, ui.editDay || '')));
        ui.dayDraft[sl] = { ...(ui.dayDraft[sl] || {}), mode: label, need_seating: false };
      }
      render();
      break;
    }

    case 'ml2-del-preset': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const mode = target.getAttribute('data-mode') || '';
      if (!pid || !mode || mode === '统一桌餐') return;
      const ui = getMealUI(pid);
      const board = state.logisticsBoards?.[pid];
      const list = getMealPresets(board, ui).filter((x) => x !== mode);
      if (!list.length) return;
      ui.presetsDraft = list;
      if (ui.dayDraft) {
        for (const sl of MEAL_SLOTS) {
          if (ui.dayDraft[sl]?.mode === mode) {
            ui.dayDraft[sl].mode = list[0];
            ui.dayDraft[sl].need_seating = list[0] === '统一桌餐';
          }
        }
      }
      render();
      break;
    }

    case 'ml2-save-day': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const dt = target.getAttribute('data-date') || '';
      if (!pid || !dt) return;
      const ui = getMealUI(pid);
      const board = state.logisticsBoards?.[pid];
      const draft = ui.dayDraft || getDayPlan(board, dt);
      const slotsPayload = {};
      let firstSeatingKey = '';
      for (const sl of MEAL_SLOTS) {
        const cur = draft[sl] || { mode: sl === '早餐' ? '酒店自助' : '自行安排·事后报销', note: '', need_seating: false };
        const need_seating = cur.mode === '统一桌餐' ? Boolean(cur.need_seating) : false;
        slotsPayload[sl] = { mode: cur.mode, note: String(cur.note || '').trim(), need_seating };
        if (need_seating && !firstSeatingKey) firstSeatingKey = `${dt}|${sl}`;
      }
      try {
        if (Array.isArray(ui.presetsDraft) && ui.presetsDraft.length) {
          await callAppTool('app_logistics_meal_action', {
            task_id: pid,
            action: 'save_presets',
            payload: { presets: ui.presetsDraft },
          });
        }
        const res = await callAppTool('app_logistics_meal_action', {
          task_id: pid,
          action: 'save_calendar_day',
          payload: { date: dt, slots: slotsPayload },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[pid] = res.structuredContent.logistics_board;
        ui.editDay = null;
        ui.dayDraft = null;
        ui.presetsDraft = null;
        if (firstSeatingKey) ui.activeKey = firstSeatingKey;
        showToast(`已保存 ${dt} 用餐安排`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '保存失败', 'alert');
      }
      break;
    }

    case 'ml2-cfg-toggle': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const cfgKey = target.getAttribute('data-cfg') || '';
      if (!pid || !cfgKey) return;
      const ui = getMealUI(pid);
      const board = state.logisticsBoards?.[pid];
      const cur = getActiveSeatingConfig(board, ui, ui.activeKey);
      cur[cfgKey] = !cur[cfgKey];
      ui.draftCfg = cur;
      render();
      break;
    }

    case 'ml2-auto-assign': {
      if (!canEditSubTab('meals')) return;
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!pid) return;
      const ui = getMealUI(pid);
      const board = state.logisticsBoards?.[pid];
      const [meal_date, meal_slot] = (ui.activeKey || '|晚餐').split('|');
      const cfg = getActiveSeatingConfig(board, ui, ui.activeKey);
      try {
        const res = await callAppTool('app_logistics_meal_action', {
          task_id: pid,
          action: 'auto_assign',
          payload: { meal_date: meal_date || '', meal_slot: meal_slot || '晚餐', config: cfg },
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[pid] = sc.logistics_board;
        const ar = sc?.action_result || {};
        ui.draftCfg = null;
        ui.selectedGuestIds = [];
        ui.menuAnchor = null;
        showToast(`已粗排 ${ar.assigned_guests || 0} 人至 ${ar.used_tables || ar.created_tables || 0} 桌（锁定桌已保留）`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '自动粗排失败', 'alert');
      }
      break;
    }

    case 'ml2-add-table': {
      if (!canEditSubTab('meals')) return;
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!pid) return;
      const ui = getMealUI(pid);
      const board = state.logisticsBoards?.[pid];
      const [meal_date, meal_slot] = (ui.activeKey || '|晚餐').split('|');
      const cfg = getActiveSeatingConfig(board, ui, ui.activeKey);
      try {
        const res = await callAppTool('app_logistics_meal_action', {
          task_id: pid,
          action: 'add_table',
          payload: { meal_date: meal_date || '', meal_slot: meal_slot || '晚餐', capacity: Number(cfg.std_cap || 10), is_main: false },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[pid] = res.structuredContent.logistics_board;
        showToast('已新增空桌', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '新增空桌失败', 'alert');
      }
      break;
    }

    case 'ml2-clean-empty': {
      if (!canEditSubTab('meals')) return;
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!pid) return;
      const ui = getMealUI(pid);
      const [meal_date, meal_slot] = (ui.activeKey || '|晚餐').split('|');
      try {
        const res = await callAppTool('app_logistics_meal_action', {
          task_id: pid,
          action: 'clean_empty_tables',
          payload: { meal_date: meal_date || '', meal_slot: meal_slot || '晚餐' },
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[pid] = sc.logistics_board;
        const cnt = sc?.action_result?.removed_count || 0;
        showToast(cnt > 0 ? `已清理 ${cnt} 张未锁定空桌` : '当前没有可清理的未锁定空桌', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '清理空桌失败', 'alert');
      }
      break;
    }

    case 'ml2-open-ext-modal': {
      if (!canEditSubTab('meals')) return;
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!pid) return;
      const ui = getMealUI(pid);
      ui.extModalOpen = true;
      ui.selectedGuestIds = [];
      ui.menuAnchor = null;
      render();
      setTimeout(() => document.getElementById('ml2-ext-names')?.focus(), 20);
      break;
    }

    case 'ml2-close-ext-modal': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!pid) return;
      getMealUI(pid).extModalOpen = false;
      render();
      break;
    }

    case 'ml2-confirm-add-ext': {
      if (!canEditSubTab('meals')) return;
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!pid) return;
      const ui = getMealUI(pid);
      const rawText = String(document.getElementById('ml2-ext-names')?.value || '');
      const names = rawText.split(/[\r\n]+/).map((s) => s.trim()).filter(Boolean);
      if (!names.length) {
        showToast('请至少输入一个姓名（每行一人）', 'alert');
        return;
      }
      const targetMlid = String(document.getElementById('ml2-ext-target')?.value || '');
      const [meal_date, meal_slot] = (ui.activeKey || '|晚餐').split('|');
      try {
        const res = await callAppTool('app_logistics_meal_action', {
          task_id: pid,
          action: 'add_external_guests',
          payload: {
            meal_date: meal_date || '',
            meal_slot: meal_slot || '晚餐',
            names,
            target_meal_id: targetMlid,
          },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[pid] = res.structuredContent.logistics_board;
        ui.extModalOpen = false;
        showToast(`已生成 ${names.length} 张名单外占位卡`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '添加名单外人员失败', 'alert');
      }
      break;
    }

    case 'ml2-delete-ext': {
      if (!canEditSubTab('meals')) return;
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!pid) return;
      const ui = getMealUI(pid);
      const extIds = (ui.selectedGuestIds || []).filter((id) => String(id).startsWith('ext_'));
      if (!extIds.length) return;
      const [meal_date, meal_slot] = (ui.activeKey || '|晚餐').split('|');
      try {
        const res = await callAppTool('app_logistics_meal_action', {
          task_id: pid,
          action: 'delete_external_guests',
          payload: { ext_ids: extIds, meal_date: meal_date || '', meal_slot: meal_slot || '晚餐' },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[pid] = res.structuredContent.logistics_board;
        ui.selectedGuestIds = [];
        ui.menuAnchor = null;
        showToast(`已移除 ${extIds.length} 张名单外占位卡`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '移除占位失败', 'alert');
      }
      break;
    }

    case 'ml2-open-table-modal': {
      if (!canEditSubTab('meals')) return;
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const mlid = target.getAttribute('data-meal-id') || '';
      if (!pid || !mlid) return;
      const ui = getMealUI(pid);
      ui.editTableId = mlid;
      ui.selectedGuestIds = [];
      ui.menuAnchor = null;
      render();
      break;
    }

    case 'ml2-close-table-modal': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!pid) return;
      getMealUI(pid).editTableId = null;
      render();
      break;
    }

    case 'ml2-save-table': {
      if (!canEditSubTab('meals')) return;
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const mlid = target.getAttribute('data-meal-id') || '';
      if (!pid || !mlid) return;
      const tno = String(document.getElementById('ml2-edit-tno')?.value || '').trim();
      const cap = Number(document.getElementById('ml2-edit-tcap')?.value || 10);
      const isMain = Boolean(document.getElementById('ml2-edit-tmain')?.checked);
      try {
        const res = await callAppTool('app_logistics_meal_action', {
          task_id: pid,
          action: 'update_table',
          payload: { meal_id: mlid, table_no: tno, capacity: cap, is_main: isMain },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[pid] = res.structuredContent.logistics_board;
        getMealUI(pid).editTableId = null;
        showToast('已更新餐桌信息', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '更新失败', 'alert');
      }
      break;
    }

    case 'ml2-delete-table': {
      if (!canEditSubTab('meals')) return;
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const mlid = target.getAttribute('data-meal-id') || '';
      if (!pid || !mlid) return;
      try {
        const res = await callAppTool('app_logistics_meal_action', {
          task_id: pid,
          action: 'delete_table',
          payload: { meal_id: mlid },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[pid] = res.structuredContent.logistics_board;
        const ui = getMealUI(pid);
        ui.editTableId = null;
        ui.selectedGuestIds = [];
        ui.menuAnchor = null;
        showToast('已删除该餐桌（人员已退回待排池）', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '删除失败', 'alert');
      }
      break;
    }

    case 'ml2-toggle-main': {
      if (!canEditSubTab('meals')) return;
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const mlid = target.getAttribute('data-meal-id') || '';
      if (!pid || !mlid) return;
      const cur = (state.logisticsBoards?.[pid]?.meals || []).find((x) => x.meal_id === mlid);
      if (!cur) return;
      const nextMain = !(Number(cur.is_main || 0) === 1 || cur.table_kind === 'main');
      try {
        const res = await callAppTool('app_logistics_meal_action', {
          task_id: pid,
          action: 'update_table',
          payload: { meal_id: mlid, is_main: nextMain },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[pid] = res.structuredContent.logistics_board;
        render();
      } catch (err) {
        showToast(err?.message || '切换主桌失败', 'alert');
      }
      break;
    }

    case 'ml2-toggle-lock': {
      if (!canEditSubTab('meals')) return;
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const mlid = target.getAttribute('data-meal-id') || '';
      if (!pid || !mlid) return;
      const cur = (state.logisticsBoards?.[pid]?.meals || []).find((x) => x.meal_id === mlid);
      if (!cur) return;
      const nextLock = !(Number(cur.locked || 0) === 1);
      try {
        const res = await callAppTool('app_logistics_meal_action', {
          task_id: pid,
          action: 'update_table',
          payload: { meal_id: mlid, locked: nextLock },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[pid] = res.structuredContent.logistics_board;
        render();
      } catch (err) {
        showToast(err?.message || '锁定操作失败', 'alert');
      }
      break;
    }

    case 'ml2-select-guest': {
      if (!canEditSubTab('meals')) return;
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const gid = target.getAttribute('data-guest-id') || '';
      const scope = target.getAttribute('data-scope') || '';
      if (!pid || !gid) return;
      const ui = getMealUI(pid);
      const isCtrl = Boolean(ev.ctrlKey || ev.metaKey);
      const isShift = Boolean(ev.shiftKey);
      let next = [...(ui.selectedGuestIds || [])];
      if (isShift && ui.lastClickedGuestId && ui.lastClickedScope === scope) {
        const scopeEl = target.closest('[data-ml2-scope]');
        const ids = scopeEl
          ? Array.from(scopeEl.querySelectorAll('[data-guest-id]')).map((el) => el.getAttribute('data-guest-id') || '').filter(Boolean)
          : [];
        const a = ids.indexOf(ui.lastClickedGuestId);
        const b = ids.indexOf(gid);
        if (a >= 0 && b >= 0) {
          const slice = ids.slice(Math.min(a, b), Math.max(a, b) + 1);
          const merged = new Set(isCtrl ? next : []);
          slice.forEach((id) => merged.add(id));
          next = Array.from(merged);
        } else if (!next.includes(gid)) {
          next.push(gid);
        }
      } else if (isCtrl) {
        if (next.includes(gid)) next = next.filter((id) => id !== gid);
        else next.push(gid);
      } else {
        if (next.length === 1 && next[0] === gid) next = [];
        else next = [gid];
      }
      ui.selectedGuestIds = next;
      ui.lastClickedGuestId = gid;
      ui.lastClickedScope = scope;
      const cardEl = target.closest('.ml2-table-card') || target.closest('.ml2-unseated') || target;
      const cRect = cardEl.getBoundingClientRect();
      ui.menuAnchor = next.length ? { cardLeft: cRect.left, cardRight: cRect.right, cardTop: cRect.top, clickY: ev.clientY || cRect.top } : null;
      render();
      break;
    }

    case 'ml2-clear-guest': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!pid) return;
      const ui = getMealUI(pid);
      ui.selectedGuestIds = [];
      ui.menuAnchor = null;
      render();
      break;
    }

    case 'ml2-quick-move': {
      if (!canEditSubTab('meals')) return;
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!pid) return;
      const ui = getMealUI(pid);
      const gids = [...(ui.selectedGuestIds || [])];
      if (!gids.length) return;
      const targetMlid = target.getAttribute('data-target-meal-id') || '';
      const [meal_date, meal_slot] = (ui.activeKey || '|晚餐').split('|');
      try {
        const res = await callAppTool('app_logistics_meal_action', {
          task_id: pid,
          action: 'move_guest',
          payload: { guest_ids: gids, meal_date: meal_date || '', meal_slot: meal_slot || '晚餐', target_meal_id: targetMlid },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[pid] = res.structuredContent.logistics_board;
        ui.selectedGuestIds = [];
        ui.menuAnchor = null;
        showToast(targetMlid ? `已移动 ${gids.length} 人到目标桌` : `已将 ${gids.length} 人退回待排池`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '调整桌位失败', 'alert');
      }
      break;
    }

    case 'ml2-toggle-vip': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const gid = target.getAttribute('data-guest-id') || '';
      if (!pid || !gid) return;
      try {
        const res = await callAppTool('app_logistics_meal_action', {
          task_id: pid,
          action: 'toggle_guest_vip',
          payload: { guest_id: gid },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[pid] = res.structuredContent.logistics_board;
        showToast('已更新 VIP 标识', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '更新 VIP 失败', 'alert');
      }
      break;
    }

    case 'ml2-propose-vip': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const gid = target.getAttribute('data-guest-id') || '';
      if (!pid || !gid) return;
      const g = (state.logisticsBoards?.[pid]?.guests || []).find((x) => x.guest_id === gid);
      const nm = g?.name || gid;
      const isCurVip = Boolean(String(g?.vip_level || '').trim());
      const ui = getMealUI(pid);
      ui.selectedGuestIds = [];
      ui.menuAnchor = null;
      state.collabDrawer = { open: true, projectId: pid };
      state.collab.composerOpen = true;
      state.collab.form = {
        ...(state.collab.form || {}),
        target_entity: nm,
        summary: `${isCurVip ? '申请取消' : '申请设为'} ${nm} 的 VIP 嘉宾标识`,
        impact_level: 'L1',
        affected_modules: ['master', 'meals'],
      };
      render();
      loadCollabRequests(pid);
      break;
    }

    case 'ml2-filter-dept': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const dept = target.getAttribute('data-dept') || '';
      if (!pid) return;
      const ui = getMealUI(pid);
      ui.selectedRole = '';
      ui.selectedDept = ui.selectedDept === dept ? '' : dept;
      render();
      break;
    }

    case 'ml2-filter-role': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const role = target.getAttribute('data-role') || '';
      if (!pid) return;
      const ui = getMealUI(pid);
      ui.selectedDept = '';
      ui.selectedRole = ui.selectedRole === role ? '' : role;
      render();
      break;
    }

    case 'tf-dispatch-inspect': {
      const pid = target.getAttribute('data-id') || state.activeProjectId || '';
      const day = target.getAttribute('data-day') || '';
      const blkId = target.getAttribute('data-block') || '';
      if (pid) {
        state.transferViewModeByTask[pid] = 'day';
        if (day) state.transferSelectedDayByTask[pid] = day;
        if (blkId) state.transferSelectedBlockByTask[pid] = blkId;
        render();
      }
      break;
    }

    case 'admin-open-project-config': {
      const pid = target.getAttribute('data-id') || '';
      if (!pid) break;
      state.modal = null;
      state.drawerOpen = true;
      state.drawerTaskId = pid;
      state.drawerTab = 'config';
      render();
      break;
    }

    case 'select-project': {
      const pid = target.getAttribute('data-id') || '';
      if (pid) {
        if (state.activeView === 'project' && state.activeProjectId === pid) {
          state.sidebarProjectExpanded[pid] = state.sidebarProjectExpanded[pid] === false;
          render();
          break;
        }
        resetProjectTransientViewState();
        state.activeView = 'project';
        state.activeProjectId = pid;
        state.sidebarProjectExpanded[pid] = true;
        state.mobileNavOpen = false;
        if (state.drawerOpen && state.drawerTaskId !== pid) {
          state.drawerTaskId = pid;
          state.drawerTab = 'report';
        }
        render();
        const curSub = state.projectSubTab?.[pid] || 'master';
        if (curSub === 'dashboard') {
          loadProjectDashboard(pid);
        } else if (curSub !== 'collab') {
          callAppTool('app_get_logistics_board', { task_id: pid, view: curSub }).then((res) => {
            if (res?.structuredContent?.logistics_board) {
              state.logisticsBoards[pid] = res.structuredContent.logistics_board;
              render();
            }
          }).catch(() => {});
        }
      }
      break;
    }

    case 'toggle-theme-menu':
      state.themeMenuOpen = !state.themeMenuOpen;
      render();
      break;

    case 'select-theme': {
      const nextTheme = target.getAttribute('data-theme-id') || 'obsidian';
      state.manualTheme = true;
      state.themeMenuOpen = false;
      const docEl = document.documentElement;
      docEl.classList.add('theme-animating');
      clearTimeout(window.__zywooThemeAnimTimer);
      window.__zywooThemeAnimTimer = setTimeout(() => {
        docEl.classList.remove('theme-animating');
      }, 320);
      state.theme = nextTheme;
      try { localStorage.setItem('zywoo_theme_preset_v1', nextTheme); } catch {}
      applyDocumentTheme(nextTheme);
      render();
      break;
    }

    case 'toggle-theme': {
      state.manualTheme = true;
      const docEl = document.documentElement;
      docEl.classList.add('theme-animating');
      clearTimeout(window.__zywooThemeAnimTimer);
      window.__zywooThemeAnimTimer = setTimeout(() => {
        docEl.classList.remove('theme-animating');
      }, 320);

      state.theme = state.theme === 'dark' ? 'light' : 'dark';
      applyDocumentTheme(state.theme);
      const isLightNow = state.theme === 'light';
      const tBtn = document.getElementById('themeToggleBtn');
      if (tBtn) {
        tBtn.classList.toggle('is-light', isLightNow);
        tBtn.classList.toggle('is-dark', !isLightNow);
        tBtn.setAttribute(
          'data-tip',
          isLightNow ? '当前纸墨浅色 · 点击切换深色' : '当前哑光深色 · 点击切换浅色',
        );
        const icoWrap = tBtn.querySelector('.theme-ico-wrap');
        if (icoWrap) {
          icoWrap.innerHTML = isLightNow ? icon('sun') : icon('moon');
          icoWrap.classList.remove('is-spinning');
          void icoWrap.offsetWidth;
          icoWrap.classList.add('is-spinning');
        }
      } else {
        render();
      }
      break;
    }

    case 'download-master-table': {
      const tid = target.getAttribute('data-id') || '';
      const idx = target.getAttribute('data-idx') || '0';
      if (!tid) return;
      try { await downloadBrowserFile('/api/download/master?' + new URLSearchParams({ task_id: tid, index: idx })); }
      catch (err) { showToast(err.message, 'alert'); }
      break;
    }

    case 'lan-login-submit': {
      const lf = state.lanLoginForm || { username: '', password: '', error: '', submitting: false };
      if (!lf.username.trim() || !lf.password) {
        state.lanLoginForm = { ...lf, error: '请输入账号和密码' };
        render();
        return;
      }
      state.lanLoginForm = { ...lf, submitting: true, error: '' };
      render();
      try {
        const resp = await fetch('/api/auth/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ username: lf.username.trim(), password: lf.password }),
        });
        const data = await resp.json();
        if (!resp.ok || !data.ok) {
          state.lanLoginForm = { ...lf, submitting: false, error: data.error || '登录失败' };
          render();
          return;
        }
        state.lanLoginForm = { username: '', password: '', error: '', submitting: false };
        window.location.reload();
      } catch (err) {
        state.lanLoginForm = { ...lf, submitting: false, error: err?.message || '网络连接失败' };
        render();
      }
      break;
    }

    case 'lan-logout': {
      try {
        const resp = await fetch('/api/auth/logout', { method: 'POST' });
        if (!resp.ok) throw new Error('退出失败，请重试');
        window.location.replace('/');
      } catch (err) {
        showToast(err?.message || '退出失败，请检查网络后重试', 'alert');
      }
      break;
    }

    case 'lan-preview-account': {
      const aid = target.getAttribute('data-aid') || '';
      if (!aid) return;
      try {
        const resp = await fetch('/api/auth/preview', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ account_id: aid }),
        });
        const data = await resp.json();
        if (!resp.ok || !data.ok) {
          showToast(data.error || '切换预览失败', 'alert');
          return;
        }
        window.location.href = '/';
      } catch (err) {
        showToast(err?.message || '切换预览失败', 'alert');
      }
      break;
    }

    case 'refresh-server-ops':
    case 'settings-tab': {
      if (action === 'settings-tab') {
        state.settingsModalTab = target.getAttribute('data-tab') || 'general';
      }
      if (state.settingsModalTab === 'trips' && action === 'settings-tab') {
        state.logisticsWorkerDraft = null;
        const pid = state.activeProjectId || getProjects()[0]?.id || '';
        if (pid && !state.logisticsBoards?.[pid]) {
          callAppTool('app_get_logistics_board', { task_id: pid })
            .then((res) => {
              if (res?.structuredContent?.logistics_board) {
                state.logisticsBoards[pid] = res.structuredContent.logistics_board;
                render();
              }
            })
            .catch(() => {});
        }
      }
      if (state.settingsModalTab === 'accounts' && action === 'settings-tab') {
        callAppTool('app_get_state', {}).then(() => render()).catch(() => {});
        if (state.isStandaloneWeb) {
          fetch('/api/ai/usage', { credentials: 'same-origin' })
            .then((r) => r.json())
            .then((u) => {
              if (u?.ok) {
                state.serverOps = { ...(state.serverOps || {}), aiUsage: u };
                render();
              }
            })
            .catch(() => {});
        }
      }
      if (state.settingsModalTab === 'ops' || action === 'refresh-server-ops') {
        state.serverOps = { ...(state.serverOps || {}), loading: true, error: '' };
        render();
        Promise.all([
          fetch('/api/metrics', { credentials: 'same-origin' }).then((r) => r.json()),
          fetch('/api/audit?limit=40', { credentials: 'same-origin' }).then((r) => r.json()),
          fetch('/api/ai/usage', { credentials: 'same-origin' }).then((r) => r.json()).catch(() => null),
        ]).then(([met, aud, usage]) => {
          state.serverOps = {
            loading: false,
            error: met?.error || aud?.error || '',
            metrics: met?.ok ? met : null,
            events: Array.isArray(aud?.events) ? aud.events : [],
            total: Number(aud?.total || 0),
            aiUsage: usage?.ok ? usage : (state.serverOps?.aiUsage || null),
          };
          render();
        }).catch((err) => {
          state.serverOps = { ...(state.serverOps || {}), loading: false, error: err?.message || '读取服务端指标失败' };
          render();
        });
        break;
      }
      render();
      break;
    }

    case 'lan-new-account': {
      const projs = getProjects();
      state.lanAccountDraft = {
        id: '',
        role: 'member',
        username: '',
        display_name: '',
        password: '',
        enabled: true,
        allowed_projects: projs.length === 1 ? [projs[0].id] : [],
        permissions: { master: 'none', overview: 'none', trips: 'none', rooms: 'none', transfers: 'none', meals: 'none' },
        allowed_hotels: [],
        ai_access: 'read',
        daily_token_warn: 0,
        daily_token_limit: 200000,
      };
      render();
      break;
    }

    case 'lan-edit-account': {
      const aid = target.getAttribute('data-aid') || '';
      const acc = (state.lanAccess?.accounts || []).find((a) => a.id === aid);
      if (!acc) return;
      state.lanAccountDraft = {
        id: acc.id,
        role: acc.role || 'member',
        username: acc.username || '',
        display_name: acc.display_name || '',
        password: '',
        enabled: acc.enabled !== false,
        allowed_projects: [...(acc.allowed_projects || [])],
        permissions: { master: 'none', overview: 'none', trips: 'none', rooms: 'none', transfers: 'none', meals: 'none', ...(acc.permissions || {}) },
        allowed_hotels: [...(acc.allowed_hotels || [])],
        action_permissions: {...(acc.action_permissions || {})},
        system_only: Boolean(acc.system_only),
        ai_access: acc.role === 'admin' ? 'propose' : (acc.ai_access || 'read'),
        daily_token_warn: Number(acc.daily_token_warn || 0),
        daily_token_limit: Number(acc.daily_token_limit ?? 200000),
      };
      render();
      break;
    }

    case 'lan-cancel-account': {
      state.lanAccountDraft = null;
      render();
      break;
    }

    case 'lan-toggle-draft-enabled': {
      if (!state.lanAccountDraft) return;
      state.lanAccountDraft.enabled = !(state.lanAccountDraft.enabled !== false);
      render();
      break;
    }

    case 'lan-toggle-draft-project': {
      if (!state.lanAccountDraft) return;
      const pid = target.getAttribute('data-pid') || '';
      const arr = new Set(state.lanAccountDraft.allowed_projects || []);
      if (arr.has(pid)) arr.delete(pid);
      else arr.add(pid);
      state.lanAccountDraft.allowed_projects = Array.from(arr);
      render();
      break;
    }

    case 'lan-toggle-draft-hotel': {
      if (!state.lanAccountDraft) return;
      const hid = target.getAttribute('data-hid') || '';
      const arr = new Set(state.lanAccountDraft.allowed_hotels || []);
      if (arr.has(hid)) arr.delete(hid);
      else arr.add(hid);
      state.lanAccountDraft.allowed_hotels = Array.from(arr);
      render();
      break;
    }

    case 'lan-set-draft-perm': {
      if (!state.lanAccountDraft) return;
      const k = target.getAttribute('data-key') || '';
      const v = target.getAttribute('data-val') || 'none';
      state.lanAccountDraft.permissions = { ...(state.lanAccountDraft.permissions || {}), [k]: v };
      render();
      break;
    }

    case 'lan-set-action-perm': {
      const d = state.lanAccountDraft;
      if (!d) break;
      const key = target.getAttribute('data-key');
      const val = target.getAttribute('data-val');
      d.action_permissions = {...(d.action_permissions || {})};
      if (val === 'inherit') delete d.action_permissions[key];
      else d.action_permissions[key] = val === 'allow';
      render();
      break;
    }
    case 'lan-system-only': {
      if (state.lanAccountDraft) state.lanAccountDraft.system_only = !state.lanAccountDraft.system_only;
      render();
      break;
    }
    case 'lan-set-draft-role': {
      if (!state.lanAccountDraft) return;
      const v = target.getAttribute('data-val') === 'admin' ? 'admin' : 'member';
      state.lanAccountDraft.role = v;
      if (v === 'admin') {
        state.lanAccountDraft.ai_access = 'propose';
      }
      render();
      break;
    }

    case 'lan-set-draft-ai-access': {
      if (!state.lanAccountDraft) return;
      const v = target.getAttribute('data-val') || 'read';
      state.lanAccountDraft.ai_access = v;
      render();
      break;
    }

    case 'apply-llm-preset': {
      syncSettingsFormFromDom();
      const preset = target.getAttribute('data-preset') || '';
      const slot = target.getAttribute('data-slot') === 'fallback' ? 'fallback' : 'primary';
      const uKey = slot === 'fallback' ? 'fallback_base_url' : 'base_url';
      const mKey = slot === 'fallback' ? 'fallback_model' : 'model';
      const fKey = slot === 'fallback' ? 'fallback_fast_model' : 'fast_model';
      if (preset === 'siliconflow') {
        state.settingsForm[uKey] = 'https://api.siliconflow.cn/v1';
        if (!state.settingsForm[mKey] || state.settingsForm[mKey] === 'gpt-4o-mini' || state.settingsForm[mKey] === 'deepseek-chat') {
          state.settingsForm[mKey] = 'deepseek-ai/DeepSeek-V3';
        }
        if (!state.settingsForm[fKey]) {
          state.settingsForm[fKey] = 'Qwen/Qwen2.5-7B-Instruct';
        }
      } else if (preset === 'deepseek') {
        state.settingsForm[uKey] = 'https://api.deepseek.com/v1';
        state.settingsForm[mKey] = 'deepseek-chat';
        state.settingsForm[fKey] = 'deepseek-chat';
      }
      render();
      break;
    }

    case 'lan-save-account': {
      const d = state.lanAccountDraft;
      if (!d) return;
      const uname = String(d.username || '').trim();
      if (!uname) {
        showToast('用户名不能为空', 'alert');
        return;
      }
      if (!d.id && !String(d.password || '')) {
        showToast('新建账号必须设置登录密码', 'alert');
        return;
      }
      const list = (state.lanAccess?.accounts || []).map((a) => ({ ...a }));
      const idx = d.id ? list.findIndex((a) => a.id === d.id) : -1;
      const nextItem = {
        id: d.id || '',
        role: d.role || 'member',
        username: uname,
        display_name: String(d.display_name || uname).trim(),
        password: String(d.password || ''),
        enabled: d.enabled !== false,
        allowed_projects: d.allowed_projects || [],
        permissions: d.permissions || {},
        action_permissions: d.action_permissions || {},
        system_only: Boolean(d.system_only),
        allowed_hotels: d.allowed_hotels || [],
        ai_access: d.role === 'admin' ? 'propose' : (d.ai_access || 'read'),
        daily_token_warn: Math.max(0, Number(d.daily_token_warn || 0) || 0),
        daily_token_limit: Math.max(0, Math.floor(Number(d.daily_token_limit ?? 200000) || 0)),
      };
      if (idx >= 0) list[idx] = nextItem;
      else list.push(nextItem);
      try {
        await callAppTool('app_save_lan_access', { accounts_json: JSON.stringify(list) });
        state.lanAccountDraft = null;
        render();
        showToast(`账号「${nextItem.display_name}」已保存`, 'ok');
      } catch (err) {
        showToast(err?.message || '保存账号失败', 'alert');
      }
      break;
    }

    case 'lan-delete-account': {
      const aid = target.getAttribute('data-aid') || '';
      if (!aid) return;
      const list = (state.lanAccess?.accounts || []).filter((a) => a.id !== aid);
      try {
        await callAppTool('app_save_lan_access', { accounts_json: JSON.stringify(list) });
        if (state.lanAccountDraft?.id === aid) state.lanAccountDraft = null;
        render();
        showToast('已删除该账号', 'ok');
      } catch (err) {
        showToast(err?.message || '删除账号失败', 'alert');
      }
      break;
    }

    case 'open-local-web': {
      try {
        const pid = state.activeView === 'project' ? String(state.activeProjectId || '') : '';
        const sub = pid ? String(state.projectSubTab?.[pid] || '') : '';
        const res = await callAppTool('app_open_local_web', { project_id: pid, subtab: sub });
        const url = res?.structuredContent?.url || '';
        showToast(url ? `已在浏览器打开：${url}` : '已在本地浏览器打开', 'ok');
      } catch (err) {
        showToast(err?.message || '打开本地浏览器工作台失败', 'alert');
      }
      break;
    }

    case 'open-modal': {
      const m = target.getAttribute('data-modal');
      state.modal = m;
      if (m === 'automation') {
        loadAutomationJobs();
      }
      if (m === 'settings') {
        state.lanAccountDraft = null;
        state.settingsForm = {
          base_url: state.promptOptimizer.base_url || '',
          api_key: '',
          model: state.promptOptimizer.model || 'gpt-4o-mini',
          fast_model: state.promptOptimizer.fast_model || '',
          max_tool_steps: Number(state.promptOptimizer.max_tool_steps || 30),
          clear_api_key: false,
          fallback_enabled: Boolean(state.promptOptimizer.fallback_enabled),
          fallback_base_url: state.promptOptimizer.fallback_base_url || '',
          fallback_api_key: '',
          fallback_model: state.promptOptimizer.fallback_model || '',
          fallback_fast_model: state.promptOptimizer.fallback_fast_model || '',
          clear_fallback_api_key: false,
          failover_cooldown_minutes: Number(state.promptOptimizer.failover_cooldown_minutes || 20),
          system_prompt: state.promptOptimizer.system_prompt || state.promptOptimizer.default_system_prompt || '',
          web_search_mode: state.promptOptimizer.web_search_mode || 'auto',
          tavily_api_key: '',
          clear_tavily_api_key: false,
          searxng_url: state.promptOptimizer.searxng_url ?? 'http://127.0.0.1:8888',
          show_sys_prompt: false,
          testing: false,
          testingFallback: false,
          testingWebSearch: false,
          probing: false,
          testResult: null,
          fallbackTestResult: null,
          webSearchTestResult: null,
        };
        callAppTool('app_get_state', {}).then(() => {
          if (state.modal !== 'settings') return;
          syncSettingsFormFromDom();
          const sf = state.settingsForm;
          if (!sf.base_url && state.promptOptimizer.base_url) sf.base_url = state.promptOptimizer.base_url;
          if ((!sf.model || sf.model === 'gpt-4o-mini') && state.promptOptimizer.model) sf.model = state.promptOptimizer.model;
          if (!sf.fast_model && state.promptOptimizer.fast_model) sf.fast_model = state.promptOptimizer.fast_model;
          if (!sf.fallback_base_url && state.promptOptimizer.fallback_base_url) sf.fallback_base_url = state.promptOptimizer.fallback_base_url;
          if (!sf.fallback_model && state.promptOptimizer.fallback_model) sf.fallback_model = state.promptOptimizer.fallback_model;
          if (!sf.fallback_fast_model && state.promptOptimizer.fallback_fast_model) sf.fallback_fast_model = state.promptOptimizer.fallback_fast_model;
          if (!sf.api_key && !sf.fallback_api_key) render();
        }).catch(() => {});
      }
      render();
      break;
    }

    case 'close-modal':
      state.modal = null;
      render();
      break;

    case 'open-new-project': {
      state.newProjectForm = {
        title: '',
        start_at: todayIso(),
        due_at: '',
        workspace_dir: '',
        playbook_id: '',
        auto_rename_enabled: false,
        rename_template: '{部门}{时间}',
        rename_field_regex: '',
        session_label: '',
      };
      state.modal = 'new-project';
      render();
      break;
    }

    case 'create-new-project': {
      const f = state.newProjectForm;
      if (!f.title.trim()) {
        showToast('请填写项目名称', 'alert');
        return;
      }
      try {
        await callAppTool('app_create_task', {
          title: f.title.trim(),
          start_at: f.start_at,
          due_at: f.due_at,
          workspace_dir: state.serverMode ? "" : f.workspace_dir.trim(),
          playbook_id: f.playbook_id,
          auto_rename_enabled: Boolean(f.auto_rename_enabled),
          rename_template: f.rename_template.trim() || '{部门}{时间}',
          rename_field_regex: f.rename_field_regex.trim(),
          session_label: f.session_label.trim(),
          force_dedicated: true,
        });
        state.modal = null;
        showToast('长期项目已创建', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '创建失败', 'alert');
      }
      break;
    }

    /* Quick Processing Actions */
    case 'pick-files': {
      const targetTaskId = target.getAttribute('data-target') || null;
      if (!targetTaskId || state.isStandaloneWeb) {
        state.filePickerTargetTaskId = targetTaskId;
        state.filePickerActive = true; document.getElementById('hiddenFilePicker')?.click();
        break;
      }
      if (state.pickingNativeFiles) break;
      state.pickingNativeFiles = true;
      try {
        const res = await callAppTool('app_pick_project_files', { task_id: targetTaskId });
        const sc = res?.structuredContent || {};
        if (sc.fallback_browser) {
          state.filePickerTargetTaskId = targetTaskId;
          state.filePickerActive = true; document.getElementById('hiddenFilePicker')?.click();
        } else {
          const added = Array.isArray(sc.staged_files) ? sc.staged_files : [];
          if (added.length > 0) {
            if (!state.drafts.projectStagedFiles[targetTaskId]) {
              state.drafts.projectStagedFiles[targetTaskId] = [];
            }
            state.drafts.projectStagedFiles[targetTaskId].push(...added);
            render();
          }
          if (Array.isArray(sc.errors) && sc.errors.length > 0) {
            showToast(sc.errors.join('；'), 'alert');
          }
        }
      } catch {
        state.filePickerTargetTaskId = targetTaskId;
        state.filePickerActive = true; document.getElementById('hiddenFilePicker')?.click();
      } finally {
        state.pickingNativeFiles = false;
      }
      break;
    }

    case 'quick-unstage': {
      const idx = Number(target.getAttribute('data-idx'));
      const removed = state.drafts.quickStagedFiles.splice(idx, 1)[0];
      if (removed?.stage_path) {
        callAppTool('app_unstage_file', { stage_path: removed.stage_path }).catch(() => {});
      }
      render();
      break;
    }

    case 'toggle-file-route': {
      const idx = Number(target.getAttribute('data-idx'));
      const sf = state.drafts.quickStagedFiles[idx];
      if (sf) {
        sf.file_route = sf.file_route === 'inplace' ? 'copy' : 'inplace';
        sf.route_reason = sf.file_route === 'inplace' ? '已手动切换为原地处理' : '已手动切换为副本隔离';
        render();
      }
      break;
    }

    case 'optimize-project-prompt': {
      const pid = target.getAttribute('data-id') || '';
      const raw = (state.drafts.projectNoteDrafts[pid] || '').trim();
      if (!raw) {
        showToast('请先输入一段说明再润色', 'alert');
        break;
      }
      state.drafts.optimizingProjectId = pid;
      render();
      try {
        const res = await callAppTool('app_optimize_prompt', { text: raw, context_hint: getTask(pid)?.title || '' });
        const sc = res?.structuredContent;
        if (sc?.optimized) {
          state.drafts.projectOriginalPrompts[pid] = sc.original || raw;
          state.drafts.projectNoteDrafts[pid] = sc.optimized;
          showToast(`指令已润色（${sc.latency_ms} ms）`, 'sparkles');
        }
      } catch (err) {
        showToast(err?.message || '提示词优化失败', 'alert');
      } finally {
        state.drafts.optimizingProjectId = '';
        render();
      }
      break;
    }

    case 'restore-project-prompt': {
      const pid = target.getAttribute('data-id') || '';
      if (state.drafts.projectOriginalPrompts?.[pid]) {
        state.drafts.projectNoteDrafts[pid] = state.drafts.projectOriginalPrompts[pid];
        delete state.drafts.projectOriginalPrompts[pid];
        render();
      }
      break;
    }

    case 'toggle-quick-route':
      state.drafts.quickRoute = state.drafts.quickRoute === 'copy' ? 'inplace' : 'copy';
      render();
      break;

    case 'apply-quick-template': {
      const tid = target.getAttribute('data-id');
      const tpl = (state.templates || []).find((x) => x.id === tid);
      if (tpl) {
        const cur = state.drafts.quickText.trim();
        state.drafts.quickText = cur ? `${tpl.content}\n${cur}` : tpl.content;
        render();
        document.querySelector('[data-focus-key="quick-composer"]')?.focus();
      }
      break;
    }

    case 'optimize-quick-prompt': {
      const raw = state.drafts.quickText.trim();
      if (!raw) {
        showToast('请先输入一段口语需求再优化', 'alert');
        return;
      }
      state.drafts.isOptimizing = true;
      render();
      try {
        const fileHints = state.drafts.quickStagedFiles
          .map((sf) => `${sf.orig_name}${sf.headers?.length ? `(列:${sf.headers.join(',')})` : ''}`)
          .join('; ');
        const res = await callAppTool('app_optimize_prompt', { text: raw, context_hint: fileHints });
        const sc = res?.structuredContent;
        if (sc?.optimized) {
          if (!state.drafts.quickOriginalPrompt) {
            state.drafts.quickOriginalPrompt = sc.original || raw;
          }
          state.drafts.quickText = sc.optimized;
          state.drafts.quickOriginalCollapsed = true;
          showToast(`指令已润色（${sc.latency_ms} ms）`, 'sparkles');
        }
      } catch (err) {
        const msg = err?.message || '';
        if (msg.includes('UNCONFIGURED_OPTIMIZER')) {
          showToast('尚未配置优化接口，请先到左下角「设置」填写 API URL 与密钥', 'alert');
          state.modal = 'settings';
          state.settingsForm = {
            base_url: state.promptOptimizer.base_url || '',
            api_key: '',
            model: state.promptOptimizer.model || 'gpt-4o-mini',
            clear_api_key: false,
            system_prompt: state.promptOptimizer.system_prompt || state.promptOptimizer.default_system_prompt || '',
            show_sys_prompt: false,
            testing: false,
            testResult: null,
          };
        } else {
          showToast(msg || '提示词优化失败', 'alert');
        }
      } finally {
        state.drafts.isOptimizing = false;
        render();
      }
      break;
    }

    case 'toggle-orig-prompt':
      state.drafts.quickOriginalCollapsed = !state.drafts.quickOriginalCollapsed;
      render();
      break;

    case 'restore-orig-prompt':
      if (state.drafts.quickOriginalPrompt) {
        state.drafts.quickText = state.drafts.quickOriginalPrompt;
        state.drafts.quickOriginalPrompt = '';
        render();
      }
      break;

    case 'clear-quick-todo-link':
      state.drafts.quickLinkedTodoId = '';
      state.drafts.quickLinkedTodoTitle = '';
      render();
      break;

    case 'copy-connect-quick': {
      try {
        const res = await callAppTool('app_prepare_connect_quick_runner', {});
        const txt = res?.structuredContent?.connect_prompt || '';
        if (txt) await copyText(txt, '已复制接入指令，粘贴到日常快办通用会话运行即可');
      } catch (err) {
        showToast(err?.message || '生成接入指令失败', 'alert');
      }
      break;
    }

    case 'submit-quick-task':
      await handleSubmitQuickComposer();
      break;

    case 'dispatch-quick-task': {
      const id = target.getAttribute('data-id');
      if (id) await dispatchToQuickOrCopy(id);
      break;
    }

    case 'send-quick-tweak': {
      const id = target.getAttribute('data-id');
      if (id) await handleQuickTweak(id);
      break;
    }

    case 'accept-quick-task': {
      const id = target.getAttribute('data-id');
      if (!id) return;
      try {
        await callAppTool('app_set_task_status', { task_id: id, status: 'done' });
        if (state.drawerOpen && state.drawerTaskId === id) {
          state.drawerOpen = false;
          state.drawerTaskId = '';
        }
        render();
        showToast('已验收并移入归档库', 'check', {
          undoLabel: '撤销',
          onUndo: async () => {
            await callAppTool('app_set_task_status', { task_id: id, status: 'review' });
            render();
          },
        });
      } catch (err) {
        showToast(err?.message || '验收失败', 'alert');
      }
      break;
    }

    case 'toggle-quick-menu': {
      const id = target.getAttribute('data-id');
      state.quickMenuTaskId = state.quickMenuTaskId === id ? '' : id;
      render();
      break;
    }

    case 'promote-to-project': {
      const id = target.getAttribute('data-id');
      state.quickMenuTaskId = '';
      try {
        await callAppTool('app_update_task_meta', { task_id: id, force_dedicated: true });
        state.activeView = 'project';
        state.activeProjectId = id;
        showToast('已转为长期项目', 'briefcase');
        render();
      } catch (err) {
        showToast(err?.message || '转换失败', 'alert');
      }
      break;
    }

    case 'copy-dispatch-prompt': {
      const id = target.getAttribute('data-id');
      state.quickMenuTaskId = '';
      try {
        const res = await callAppTool('app_prepare_dispatch', { task_id: id, attach_doorbell_loop: true });
        await copyText(res?.structuredContent?.dispatch_prompt || '', '已复制派发指令');
      } catch (err) {
        showToast(err?.message || '复制失败', 'alert');
      }
      render();
      break;
    }

    /* Project View Actions */
    case 'proj-unstage': {
      const pid = target.getAttribute('data-id');
      const idx = Number(target.getAttribute('data-idx'));
      const list = state.drafts.projectStagedFiles[pid] || [];
      const removed = list.splice(idx, 1)[0];
      if (removed?.stage_path) {
        callAppTool('app_unstage_file', { stage_path: removed.stage_path }).catch(() => {});
      }
      render();
      break;
    }

    case 'save-project-append': {
      const pid = target.getAttribute('data-id');
      if (pid) await handleSaveProjectAppend(pid);
      break;
    }

    case 'dispatch-project': {
      const pid = target.getAttribute('data-id');
      if (pid) await handleDispatchProject(pid);
      break;
    }

    case 'copy-connect-doorbell': {
      const pid = target.getAttribute('data-id');
      try {
        const res = await callAppTool('app_prepare_connect', { task_id: pid, also_run: false });
        await copyText(res?.structuredContent?.connect_prompt || '', '已复制静默守护接入指令，粘贴到专属会话运行即可');
      } catch (err) {
        showToast(err?.message || '生成指令失败', 'alert');
      }
      break;
    }

    case 'remove-node': {
      const tid = target.getAttribute('data-task-id');
      const nid = target.getAttribute('data-node-id');
      try {
        await callAppTool('app_remove_node', { task_id: tid, node_id: nid });
        showToast('已撤回记录', 'trash');
        render();
      } catch (err) {
        showToast(err?.message || '撤回失败', 'alert');
      }
      break;
    }

    case 'start-edit-dept':
      state.editingDeptNodeId = target.getAttribute('data-node-id') || '';
      render();
      break;

    case 'save-node-dept': {
      const tid = target.getAttribute('data-task-id');
      const nid = target.getAttribute('data-node-id');
      const dept = (state.deptDrafts[nid] || '').trim();
      if (!dept) {
        showToast('请先输入部门名称', 'alert');
        return;
      }
      try {
        await callAppTool('app_rename_node_dept', { task_id: tid, node_id: nid, dept });
        state.editingDeptNodeId = '';
        delete state.deptDrafts[nid];
        showToast('已按规则重命名分表', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '改名失败', 'alert');
      }
      break;
    }

    case 'pick-conflict': {
      const cfId = target.getAttribute('data-cf-id');
      const choice = target.getAttribute('data-choice');
      if (cfId && choice) {
        state.conflictChoices[cfId] = choice;
        render();
      }
      break;
    }

    case 'toggle-stage-menu': {
      const tid = target.getAttribute('data-id') || '';
      state.stageMenuOpenId = state.stageMenuOpenId === tid ? '' : tid;
      render();
      break;
    }

    case 'switch-project-stage': {
      const tid = target.getAttribute('data-id');
      const stage = target.getAttribute('data-stage') || 'L1';
      const spawnNew = target.getAttribute('data-spawn') === '1';
      state.stageMenuOpenId = '';
      if (!tid) return;
      try {
        const res = await callAppTool('app_switch_project_stage', {
          task_id: tid,
          stage,
          spawn_new_session: spawnNew,
        });
        const sw = res?.structuredContent?.stage_switch;
        if (spawnNew) {
          if (sw?.spawned) {
            showToast(`已切至 ${sw.stage_label || stage} 并自动拉起全新专属会话`, 'check');
          } else if (sw?.fallback_prompt) {
            await copyText(sw.fallback_prompt, `已切至 ${sw.stage_label || stage}，交接指令已复制`);
          } else {
            showToast(sw?.error || `已切至 ${stage}`, 'alert');
          }
        } else {
          showToast(`项目已切换至 ${sw?.stage_label || stage}`, 'check');
        }
        render();
      } catch (err) {
        showToast(err?.message || '切换阶段失败', 'alert');
      }
      break;
    }

    case 'toggle-passive-gaps': {
      const tid = target.getAttribute('data-id');
      if (tid) {
        state.passiveGapsExpanded = state.passiveGapsExpanded || {};
        state.passiveGapsExpanded[tid] = !state.passiveGapsExpanded[tid];
        render();
      }
      break;
    }

    case 'submit-conflicts': {
      const tid = target.getAttribute('data-id');
      const t = getTask(tid);
      if (!t) return;
      const resolutions = (t.conflicts || []).map((c) => {
        const chosen = state.conflictChoices[c.id] || c.option_a || '保留手改';
        const note = (state.conflictNotes?.[c.id] || '').trim();
        let action = 'accept';
        if (chosen.startsWith('忽略')) action = 'ignore';
        else if (note) action = 'respond';
        return { id: c.id, choice: chosen, action, note };
      });
      try {
        const res = await callAppTool('app_resolve_conflicts', {
          task_id: tid,
          resolutions,
          ring_if_online: true,
        });
        const sc = res?.structuredContent;
        for (const c of (t.conflicts || [])) {
          delete state.conflictChoices[c.id];
          if (state.conflictNotes) delete state.conflictNotes[c.id];
        }
        if (sc?.rung_online) {
          showToast('已确认决议并唤醒专属会话处理', 'bell');
        } else if (sc?.dispatch_prompt) {
          await copyText(sc.dispatch_prompt, '已复制决议指令，请发给专属会话落地');
        }
        render();
      } catch (err) {
        showToast(err?.message || '提交冲突决议失败', 'alert');
      }
      break;
    }

    /* Drawer Actions */
    case 'open-drawer': {
      if (target.classList.contains('q-card-head') && ev.target?.closest?.('[data-stop-card-click]')) return;
      const id = target.getAttribute('data-id');
      if (!id) return;
      state.drawerOpen = true;
      state.drawerTaskId = id;
      render();
      break;
    }

    case 'open-project-drawer': {
      const id = target.getAttribute('data-id');
      const tab = target.getAttribute('data-tab') || 'report';
      if (!id) return;
      state.drawerOpen = true;
      state.drawerTaskId = id;
      state.drawerTab = tab;
      if (tab === 'config') ensureProjectConfigDraft(getTask(id));
      render();
      if (tab === 'history') handleLoadSnapshots(id);
      break;
    }

    case 'set-drawer-tab': {
      const tab = target.getAttribute('data-tab') || 'report';
      state.drawerTab = tab;
      if (tab === 'config') ensureProjectConfigDraft(getTask(state.drawerTaskId));
      render();
      if (tab === 'history') handleLoadSnapshots(state.drawerTaskId);
      break;
    }

    case 'drawer-step': {
      const dir = Number(target.getAttribute('data-dir') || 0);
      const qList = getQuickTasks();
      const curIdx = qList.findIndex((t) => t.id === state.drawerTaskId);
      const nextIdx = curIdx + dir;
      if (nextIdx >= 0 && nextIdx < qList.length) {
        state.drawerTaskId = qList[nextIdx].id;
        render();
      }
      break;
    }

    case 'close-drawer':
      state.drawerOpen = false;
      render();
      break;

    case 'toggle-drawer-pin':
      state.drawerPinned = !state.drawerPinned;
      render();
      break;

    case 'toggle-log-accordion':
      state.logAccordionOpen = !state.logAccordionOpen;
      render();
      break;

    case 'toggle-proj-tl-expand': {
      const pid = target.getAttribute('data-id') || '';
      if (pid) {
        state.projTimelineExpanded[pid] = !state.projTimelineExpanded[pid];
        render();
      }
      break;
    }

    case 'toggle-audit-row': {
      const tid = target.getAttribute('data-task-id') || '';
      const rKey = target.getAttribute('data-row-key') || '';
      const defRaw = target.getAttribute('data-default-keys') || '';
      if (!tid || !rKey) break;
      if (!Array.isArray(state.auditExpandedByTask[tid])) {
        state.auditExpandedByTask[tid] = defRaw ? defRaw.split(',').filter(Boolean) : [];
      }
      const list = state.auditExpandedByTask[tid];
      const idx = list.indexOf(rKey);
      if (idx >= 0) {
        list.splice(idx, 1);
      } else {
        list.push(rKey);
      }
      render();
      break;
    }

    case 'toggle-audit-all': {
      const tid = target.getAttribute('data-task-id') || '';
      const mode = target.getAttribute('data-mode') || 'collapse';
      const allRaw = target.getAttribute('data-all-keys') || '';
      if (!tid) break;
      state.auditExpandedByTask[tid] = mode === 'expand'
        ? allRaw.split(',').filter(Boolean)
        : [];
      render();
      break;
    }

    case 'toggle-audit-raw': {
      const rawKey = target.getAttribute('data-raw-key') || '';
      if (!rawKey) break;
      state.auditRawExpanded[rawKey] = !state.auditRawExpanded[rawKey];
      render();
      break;
    }

    case 'toggle-proj-summary': {
      const pid = target.getAttribute('data-id') || '';
      if (!pid) break;
      const sel = window.getSelection?.()?.toString().trim();
      if (sel) break;
      const hasOverride = Object.prototype.hasOwnProperty.call(
        state.projSummaryExpandedOverride || {},
        pid,
      );
      const curExpanded = hasOverride
        ? Boolean(state.projSummaryExpandedOverride[pid])
        : Boolean(state.projSummaryDefaultExpanded);
      const nextExpanded = !curExpanded;
      state.projSummaryExpandedOverride[pid] = nextExpanded;
      const card = target.classList?.contains('proj-summary-card')
        ? target
        : target.closest('.proj-summary-card');
      if (card) {
        card.classList.toggle('is-expanded', nextExpanded);
        card.classList.toggle('is-collapsed', !nextExpanded);
      } else {
        render();
      }
      break;
    }

    case 'toggle-proj-summary-default': {
      const pid = target.getAttribute('data-id') || '';
      const nextDefault = toggleProjSummaryDefaultExpanded();
      if (pid && state.projSummaryExpandedOverride) {
        delete state.projSummaryExpandedOverride[pid];
      }
      const card = target.closest('.proj-summary-card');
      if (card) {
        card.classList.toggle('is-expanded', nextDefault);
        card.classList.toggle('is-collapsed', !nextDefault);
        target.classList.toggle('is-active', nextDefault);
        target.setAttribute(
          'data-tip',
          nextDefault ? '当前常驻展开 · 点击切回默认折叠' : '当前默认折叠 · 点击切换为常驻展开',
        );
        if (currentTipTarget === target) {
          positionTip(target);
        }
      } else {
        render();
      }
      break;
    }

    case 'select-timeline-node': {
      const pid = target.getAttribute('data-id') || '';
      const nodeId = target.getAttribute('data-node-id') || '';
      if (!pid || !nodeId) break;
      state.projSelectedNodeByTask[pid] = nodeId;
      render();
      break;
    }

    case 'reset-proj-summary-latest': {
      const pid = target.getAttribute('data-id') || '';
      if (!pid) break;
      delete state.projSelectedNodeByTask[pid];
      render();
      break;
    }

    case 'refresh-snapshots': {
      const id = target.getAttribute('data-id');
      if (id) await handleLoadSnapshots(id);
      break;
    }

    case 'ask-rollback-snapshot':
      state.confirmRollbackKey = target.getAttribute('data-key') || '';
      render();
      break;

    case 'cancel-rollback-snapshot':
      state.confirmRollbackKey = '';
      render();
      break;

    case 'confirm-rollback-snapshot': {
      const tid = target.getAttribute('data-task-id');
      const snapPath = target.getAttribute('data-snap');
      const targetPath = target.getAttribute('data-target');
      try {
        const res = await callAppTool('app_rollback_snapshot', {
          task_id: tid,
          snapshot_path: snapPath,
          target_path: targetPath,
        });
        state.confirmRollbackKey = '';
        if (state.projSelectedBatchKey) delete state.projSelectedBatchKey[tid];
        const rbRes = res?.structuredContent?.rollback_result || {};
        const rv = rbRes.restored_version;
        let msg = rbRes.safety_backup ? '已回滚并自动备份当前版本' : '已回滚主表';
        if (typeof rv === 'number') {
          msg = rv > 0
            ? `已时光回滚至 v${rv}（相关输入已恢复待汇总）`
            : '已回滚至初始状态（相关输入已恢复待汇总）';
        }
        showToast(msg, 'rotateCcw');
        render();
      } catch (err) {
        showToast(err?.message || '回滚失败', 'alert');
      }
      break;
    }

    /* Project Config Draft Actions */
    case 'scan-cfg-tables': {
      const id = target.getAttribute('data-id');
      const cfg = state.configDrafts[id];
      if (!cfg?.workspace_dir?.trim()) {
        showToast('请先填写项目文件夹路径', 'alert');
        return;
      }
      try {
        const res = await callAppTool('app_scan_workspace_tables', { workspace_dir: cfg.workspace_dir.trim() });
        cfg.scanned_tables = res?.structuredContent?.tables || [];
        if (cfg.scanned_tables.length === 0) showToast('目录顶层未发现 Excel 表格', 'alert');
        render();
      } catch (err) {
        showToast(err?.message || '扫描失败', 'alert');
      }
      break;
    }

    case 'add-scanned-table':
    case 'add-scanned-ref': {
      const id = target.getAttribute('data-id');
      const idx = Number(target.getAttribute('data-idx'));
      const role = action === 'add-scanned-ref' ? 'reference' : 'master';
      const cfg = state.configDrafts[id];
      const item = cfg?.scanned_tables?.[idx];
      if (item && !cfg.linked_tables.some((t) => t.path.toLowerCase() === item.path.toLowerCase())) {
        cfg.linked_tables.push({
          id: `tbl_${Date.now()}_${idx}`,
          path: item.path,
          name: item.name,
          role,
          usage: '',
          stats_delta: '',
        });
        const newIdx = cfg.linked_tables.length - 1;
        render();
        if (role === 'reference') {
          requestAnimationFrame(() => {
            const el = document.querySelector(`[data-cfg-task="${id}"][data-cfg-table-idx="${newIdx}"]`);
            if (el) el.focus();
          });
        }
      }
      break;
    }

    case 'add-cfg-table': {
      const id = target.getAttribute('data-id');
      const cfg = state.configDrafts[id];
      const raw = (cfg?.new_table_path || '').trim().replace(/^["']|["']$/g, '');
      if (!raw) return;
      const role = cfg.new_table_role || 'master';
      if (!cfg.linked_tables.some((t) => t.path.toLowerCase() === raw.toLowerCase())) {
        const parts = raw.replace(/\\/g, '/').split('/');
        cfg.linked_tables.push({
          id: `tbl_${Date.now()}`,
          path: raw,
          name: parts[parts.length - 1] || raw,
          role,
          usage: role === 'reference' ? (cfg.new_table_usage || '').trim() : '',
          stats_delta: '',
        });
      }
      cfg.new_table_path = '';
      cfg.new_table_usage = '';
      render();
      break;
    }

    case 'toggle-table-role': {
      const id = target.getAttribute('data-id');
      const idx = Number(target.getAttribute('data-idx'));
      const tbl = state.configDrafts[id]?.linked_tables?.[idx];
      if (tbl) {
        tbl.role = tbl.role === 'master' ? 'reference' : 'master';
        render();
      }
      break;
    }

    case 'remove-cfg-table': {
      const id = target.getAttribute('data-id');
      const idx = Number(target.getAttribute('data-idx'));
      state.configDrafts[id]?.linked_tables?.splice(idx, 1);
      render();
      break;
    }

    case 'insert-rename-token': {
      const id = target.getAttribute('data-id');
      const tok = target.getAttribute('data-token') || '';
      const cfg = state.configDrafts[id];
      if (cfg && tok) {
        cfg.rename_template = `${cfg.rename_template || ''}${tok}`;
        render();
      }
      break;
    }

    case 'set-project-subtab': {
      const tid = target.getAttribute('data-id');
      const subtab = target.getAttribute('data-subtab') || 'overview';
      if (!tid || getSubTabPerm(subtab) === 'none') return;
      state.activeView = 'project';
      state.activeProjectId = tid;
      state.sidebarProjectExpanded[tid] = true;
      state.mobileNavOpen = false;
      state.projectSubTab = state.projectSubTab || {};
      state.projectSubTab[tid] = subtab;
      delete state.dashboard.drillByProject[tid];
      state.dashboard.selection = null;
      state.logisticsColorOpen = false;
      render();
      loadCollabRequests(tid);
      if (subtab === 'dashboard') {
        loadProjectDashboard(tid);
      } else if (subtab !== 'collab' && subtab !== 'overview') {
        try {
          const res = await callAppTool('app_get_logistics_board', { task_id: tid, view: subtab });
          if (res?.structuredContent?.logistics_board) {
            state.logisticsBoards[tid] = res.structuredContent.logistics_board;
            const curSub = state.projectSubTab?.[tid] || 'overview';
            const proj = getTask(tid);
            if (curSub === 'master' && proj && updateMasterGridInPlace(proj)) {
              break;
            }
            if (curSub === 'trips' && (state.tripsViewMode?.[tid] || 'cards') === 'table' && proj && updateTripsGridInPlace(proj)) {
              break;
            }
            render();
          }
        } catch (err) {
          showToast(err?.message || '读取保障台账失败', 'alert');
        }
      }
      break;
    }

    case 'reload-logistics-board': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      try {
        const res = await callAppTool('app_get_logistics_board', { task_id: tid });
        if (res?.structuredContent?.logistics_board) {
          state.logisticsBoards[tid] = res.structuredContent.logistics_board;
          render();
        }
      } catch (err) {
        showToast(err?.message || '刷新保障台账失败', 'alert');
      }
      break;
    }

    case 'sync-logistics-guests': {
      state.logisticsDataMenuOpen = false;
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      try {
        const res = await callAppTool('app_sync_logistics_guests', { task_id: tid });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        const sr = sc?.sync_result || {};
        showToast(`已同步名单（新增 ${sr.added || 0}、更新 ${sr.updated || 0}、共 ${sr.total_guests || 0} 人）`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '同步名单失败', 'alert');
      }
      break;
    }

    case 'approve-logistics-blue': {
      const tid = target.getAttribute('data-id');
      const kindsAttr = target.getAttribute('data-kinds') || '';
      const kinds = kindsAttr ? kindsAttr.split(',').map((x) => x.trim()).filter(Boolean) : undefined;
      if (!tid) return;
      try {
        const res = await callAppTool('app_approve_logistics_blue', { task_id: tid, ...(kinds ? { kinds } : {}) });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        showToast(`已确认 ${sc?.approve_result?.approved || 0} 项更新`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '确认更新失败', 'alert');
      }
      break;
    }

    case 'toggle-logistics-export-menu': {
      state.logisticsExportMenuOpen = !state.logisticsExportMenuOpen;
      render();
      break;
    }

    case 'reset-trips-filters': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      state.logisticsDeptFilter[tid] = '';
      state.logisticsDateFilter[tid] = '';
      state.logisticsAttFilter[tid] = '';
      state.logisticsFlightFilter[tid] = '';
      state.logisticsTransferFilter[tid] = '';
      state.logisticsPage[tid] = 1;
      clearTripsGridHeaderFilters();
      render();
      break;
    }

    case 'toggle-colmap-popover': {
      state.logisticsDataMenuOpen = false;
      state.logisticsColMapOpen = !state.logisticsColMapOpen;
      render();
      break;
    }

    case 'toggle-lg-session-expand': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      state.lgSessionExpandedByTask[tid] = !state.lgSessionExpandedByTask[tid];
      render();
      break;
    }

    case 'sync-trips-from-master': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      const draftMap = state.logisticsColMapDraft?.[tid] || state.logisticsBoards?.[tid]?.trip_column_map || {};
      try {
        const res = await callAppTool('app_sync_trips_from_master', { task_id: tid, column_map: draftMap });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        const r = sc?.sync_trips_result || {};
        state.logisticsColMapOpen = false;
        const parts = [
          `规则识别 ${r.cleaned || 0}`,
          r.pending_ticket ? `待出票 ${r.pending_ticket}` : '',
          `待 AI 清洗 ${r.dirty || 0}`,
          r.unchanged ? `无变化跳过 ${r.unchanged}` : '',
        ].filter(Boolean);
        showToast(`原表预清洗完成：${parts.join(' · ')}`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '读取原表行程失败', 'alert');
      }
      break;
    }

    case 'toggle-logistics-data-menu': {
      state.logisticsColMapOpen = false;
      state.logisticsWorkerConfigOpen = false;
      state.logisticsDataMenuOpen = !state.logisticsDataMenuOpen;
      render();
      break;
    }

    case 'set-worker-popover-tab': {
      state.logisticsWorkerTab = target.getAttribute('data-tab') || 'review';
      render();
      break;
    }

    case 'toggle-worker-config': {
      state.logisticsColMapOpen = false;
      state.logisticsDataMenuOpen = false;
      state.logisticsSettingsOpen = false;
      state.logisticsWorkerConfigOpen = !state.logisticsWorkerConfigOpen;
      render();
      break;
    }

    case 'toggle-logistics-settings': {
      const tid = target.getAttribute('data-id');
      state.logisticsWorkerConfigOpen = false;
      state.logisticsDataMenuOpen = false;
      state.logisticsColMapOpen = false;
      state.logisticsSettingsOpen = !state.logisticsSettingsOpen;
      if (state.logisticsSettingsOpen) {
        const cfg = state.logisticsBoards?.[tid]?.worker_config || {};
        state.logisticsWorkerDraft = {
          worker_url: cfg.worker_url || '',
          worker_token: '',
          train_worker_url: cfg.train_worker_url || '',
          train_worker_token: '',
          proxy_url: cfg.proxy_url ?? 'http://127.0.0.1:10808',
          enable_12306: cfg.enable_12306 !== false,
          insecure_ssl: Boolean(cfg.insecure_ssl),
        };
      }
      render();
      break;
    }

    case 'set-logistics-settings-tab': {
      state.logisticsSettingsTab = target.getAttribute('data-tab') || 'colmap';
      render();
      break;
    }

    case 'trigger-upload-master': {
      const tid = target.getAttribute('data-id');
      const inp = tid ? document.querySelector(`input[data-upload-master-input="${tid}"]`) : null;
      if (inp) {
        inp.value = '';
        inp.click();
      }
      break;
    }

    case 'sync-trips-all': {
      const tid = target.getAttribute('data-id');
      if (!tid || state.logisticsSyncingAll) return;
      state.logisticsSettingsOpen = false;
      state.logisticsWorkerConfigOpen = false;
      state.logisticsDataMenuOpen = false;
      state.logisticsColMapOpen = false;
      state.logisticsSyncingAll = true;
      render();
      showToast('正在同步主表名单、预清洗行程并补齐航班时刻…', 'bell');
      try {
        // Step 1: Sync guests from master
        const resG = await callAppTool('app_sync_logistics_guests', { task_id: tid });
        const scG = resG?.structuredContent;
        if (scG?.logistics_board) state.logisticsBoards[tid] = scG.logistics_board;
        const sr = scG?.sync_result || {};

        // Step 2: Read master with saved column map & pre-clean
        const draftMap = state.logisticsColMapDraft?.[tid] || state.logisticsBoards?.[tid]?.trip_column_map || {};
        const resT = await callAppTool('app_sync_trips_from_master', { task_id: tid, column_map: draftMap });
        const scT = resT?.structuredContent;
        if (scT?.logistics_board) state.logisticsBoards[tid] = scT.logistics_board;
        const tr = scT?.sync_trips_result || {};

        // Step 3: Fill missing flight/train times (table -> cache -> Worker -> 12306)
        const resF = await callAppTool('app_apply_flight_templates', { task_id: tid, fetch_remote: true });
        const scF = resF?.structuredContent;
        if (scF?.logistics_board) state.logisticsBoards[tid] = scF.logistics_board;
        const fr = scF?.template_result || {};

        const effGuestCnt = sr.confirmed_guests ?? sr.master_count ?? sr.total_guests ?? 0;
        const summaryParts = [
          `有效名单 ${effGuestCnt} 人${sr.added ? `(+${sr.added})` : ''}`,
          `识别 ${tr.cleaned || 0} 条`,
          fr.updated_count ? `补齐时刻 ${fr.updated_count} 条` : '',
          tr.dirty ? `待清洗 ${tr.dirty}` : '',
        ].filter(Boolean);
        if (fr.worker_error) {
          showToast(`同步完成（${summaryParts.join(' · ')}），Worker 异常：${fr.worker_error}`, 'alert');
        } else {
          showToast(`同步完成：${summaryParts.join(' · ')}`, 'check');
        }
      } catch (err) {
        showToast(err?.message || '一键同步失败', 'alert');
      } finally {
        state.logisticsSyncingAll = false;
        render();
      }
      break;
    }

    case 'save-worker-config': {
      syncWorkerDraftFromDom();
      const tid = target.getAttribute('data-id') || state.activeProjectId || (getProjects()[0]?.id || '');
      const d = state.logisticsWorkerDraft || {};
      const tokArg = String(d.worker_token || '').trim() ? String(d.worker_token).trim() : '__KEEP__';
      const trainTokArg = String(d.train_worker_token || '').trim() ? String(d.train_worker_token).trim() : '__KEEP__';
      try {
        const res = await callAppTool('app_save_flight_worker_config', {
          task_id: tid,
          worker_url: String(d.worker_url || '').trim(),
          worker_token: tokArg,
          train_worker_url: String(d.train_worker_url || '').trim(),
          train_worker_token: trainTokArg,
          proxy_url: String(d.proxy_url || '').trim(),
          enable_12306: false,
          insecure_ssl: Boolean(d.insecure_ssl),
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board && tid) state.logisticsBoards[tid] = sc.logistics_board;
        state.logisticsSettingsOpen = false;
        state.logisticsWorkerDraft = null;
        showToast(state.serverMode ? '航班 / 12306 接口配置已保存至服务器' : '航班 / 12306 接口配置已保存到本机', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '保存接口配置失败', 'alert');
      }
      break;
    }

    case 'test-worker-config': {
      syncWorkerDraftFromDom();
      const kind = target.getAttribute('data-kind') || 'flight';
      const d = state.logisticsWorkerDraft || {};
      const isTrain = kind === 'train';
      const urlVal = String(isTrain ? (d.train_worker_url || '') : (d.worker_url || '')).trim();
      const rawTok = String(isTrain ? (d.train_worker_token || '') : (d.worker_token || '')).trim();
      const tokArg = rawTok ? rawTok : '__KEEP__';
      showToast(isTrain ? '正在测试 12306 Worker 连通性…' : '正在测试航班 Worker 连通性与密钥…', 'bell');
      try {
        const res = await callAppTool('app_test_flight_worker', {
          worker_url: urlVal,
          worker_token: tokArg,
          proxy_url: String(d.proxy_url || '').trim(),
          insecure_ssl: Boolean(d.insecure_ssl),
          kind,
        });
        const h = res?.structuredContent?.health || {};
        const tags = isTrain
          ? [
              h.vps_ok === false ? 'VPS 不可达' : 'VPS 正常',
              h.auth_enabled ? (h.auth_verified ? '密钥校验通过' : '密钥未验') : '无密钥模式',
            ]
          : [
              h.kv_bound ? 'KV 已绑定' : '未绑 KV',
              h.auth_enabled ? (h.auth_verified ? '密钥校验通过' : '密钥未验') : '无密钥模式',
            ];
        showToast(`${isTrain ? '12306 Worker' : '航班 Worker'} 连接正常（${tags.join(' · ')}）`, 'check');
      } catch (err) {
        showToast(err?.message || `${isTrain ? '12306 Worker' : '航班 Worker'} 测试失败`, 'alert');
      }
      break;
    }

    case 'select-flight-segment': {
      const tid = target.getAttribute('data-id') || '';
      const code = target.getAttribute('data-code') || '';
      if (!code) break;
      try {
        const res = await callAppTool('app_select_flight_segment', {
          task_id: tid,
          transport_no: code,
          dep_station: target.getAttribute('data-dep-st') || '',
          arr_station: target.getAttribute('data-arr-st') || '',
          dep_time: target.getAttribute('data-dep-tm') || '',
          arr_time: target.getAttribute('data-arr-tm') || '',
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board && tid) state.logisticsBoards[tid] = sc.logistics_board;
        const sr = sc?.segment_result || {};
        const cnt = Number(sr.updated_trips || 0);
        showToast(`${code} 已统一为 ${sr.route || ''}（${sr.trip_time || ''}）${cnt > 0 ? `，同步更新 ${cnt} 条行程` : ''}`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '设置航班默认航段失败', 'alert');
      }
      break;
    }

    case 'refresh-cached-flight': {
      const tid = target.getAttribute('data-id') || '';
      const code = target.getAttribute('data-code') || '';
      const dt = target.getAttribute('data-date') || '';
      if (!code || state.logisticsRefreshingFlight) break;
      state.logisticsRefreshingFlight = code;
      render();
      try {
        const res = await callAppTool('app_refresh_cached_flight', {
          task_id: tid,
          transport_no: code,
          trip_date: dt,
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board && tid) state.logisticsBoards[tid] = sc.logistics_board;
        const rr = sc?.refresh_result || {};
        const cands = Number(rr.candidates_count || 0);
        const cnt = Number(rr.updated_trips || 0);
        showToast(`${code} 已重抓：识别到 ${cands} 个航段${cnt > 0 ? `，同步更新 ${cnt} 条行程` : ''}`, 'check');
      } catch (err) {
        showToast(err?.message || `重抓 ${code} 失败`, 'alert');
      } finally {
        state.logisticsRefreshingFlight = '';
        render();
      }
      break;
    }

    case 'apply-flight-templates': {
      const tid = target.getAttribute('data-id');
      if (!tid || state.logisticsApplyingTemplates) return;
      state.logisticsApplyingTemplates = true;
      render();
      showToast('正在补齐航班与车次时刻（本地库 + Worker + 12306）…', 'bell');
      try {
        const res = await callAppTool('app_apply_flight_templates', { task_id: tid, fetch_remote: true });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        const r = sc?.template_result || {};
        const detail = [
          r.table_updated ? `表内 ${r.table_updated}` : '',
          r.cache_hits ? `本地库 ${r.cache_hits}` : '',
          r.worker_fetched ? `Worker ${r.worker_fetched}` : '',
          r.train_fetched ? `12306 ${r.train_fetched}` : '',
        ].filter(Boolean).join(' · ');
        const missCnt = Array.isArray(r.unmatched_codes) ? r.unmatched_codes.length : 0;
        if (r.worker_error) {
          showToast(`已补齐 ${r.updated_count || 0} 条，但 Worker 请求异常：${r.worker_error}`, 'alert');
        } else if (r.updated_count > 0) {
          showToast(`已自动补齐 ${r.updated_count} 条行程${detail ? `（${detail}）` : ''}${missCnt > 0 ? ` · 未命中 ${missCnt} 个` : ''}`, 'check');
        } else if (!r.worker_configured && missCnt > 0) {
          showToast(`还有 ${missCnt} 个航班缺时刻，点旁边云朵图标配置你的 Worker 即可自动拉齐`, 'bell');
        } else if (missCnt > 0) {
          showToast(`未命中 ${missCnt} 个班次：${r.unmatched_codes.slice(0, 3).join('、')}`, 'bell');
        } else {
          showToast('当前所有已识别班次均已齐全，无需补齐', 'check');
        }
      } catch (err) {
        showToast(err?.message || '自动补齐失败', 'alert');
      } finally {
        state.logisticsApplyingTemplates = false;
        render();
      }
      break;
    }

    case 'clean-dirty-trips-agy': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      try {
        const res = await callAppTool('app_clean_dirty_trips_with_agy', { task_id: tid });
        const sc = res?.structuredContent;
        if (sc?.dirty_count === 0) {
          showToast('当前没有需要 AI 清洗的未识别项', 'check');
          return;
        }
        if (sc?.rung_online) {
          showToast(`已将 ${sc.dirty_count} 条未识别行程发给 AI 清洗入库`, 'bell');
        } else if (sc?.dispatch_prompt) {
          await copyText(sc.dispatch_prompt, `专属会话离线，已复制 ${sc.dirty_count} 条清洗指令`);
        }
        render();
      } catch (err) {
        showToast(err?.message || '派发 AI 清洗失败', 'alert');
      }
      break;
    }

    case 'release-cancelled-guest': {
      const tid = target.getAttribute('data-id');
      const gid = target.getAttribute('data-gid');
      if (!tid || !gid) return;
      try {
        const res = await callAppTool('app_update_guest_attendance', {
          task_id: tid,
          guest_id: gid,
          attendance_status: 'cancelled',
          release_assignments: true,
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        const ar = sc?.attendance_result || {};
        showToast(sc?.needs_review ? '已提交取消参会计划，核对后执行' : '已同步释放有效资源安排', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '释放失败', 'alert');
      }
      break;
    }

    case 'rm2-select-hotel': {
      const tid = target.getAttribute('data-id');
      const hid = target.getAttribute('data-hid');
      if (!tid || !hid || state.roomActiveHotelByTask[tid] === hid) return;
      state.roomActiveHotelByTask[tid] = hid;
      state.roomSelectedByTask[tid] = '';
      state.roomSelectedIdsByTask[tid] = [];
      const board = state.logisticsBoards?.[tid];
      if (board) {
        const h = getEffectiveHotels(board).find((x) => x.id === hid);
        const tlDays = Array.isArray(board.timeline_days) ? board.timeline_days : [];
        const closedSet = new Set(Array.isArray(board.closed_days) ? board.closed_days : []);
        const curDay = state.roomSelectedDayByTask?.[tid] || '';
        const af = String(h?.active_from || '').trim();
        const at = String(h?.active_to || '').trim();
        const isActiveDay = (d) => (!af || d >= af) && (!at || d <= at);
        if (h && (af || at) && curDay && !isActiveDay(curDay)) {
          const hRids = new Set((board.rooms || []).filter((r) => (r.hotel_id ? r.hotel_id === hid : (r.hotel_name || '主酒店') === h.name)).map((r) => r.room_id));
          const hasStay = (board.room_stays || []).some((st) => hRids.has(st.room_id) && st.check_in <= curDay && curDay < st.check_out);
          if (!hasStay) {
            const actDays = tlDays.filter(isActiveDay);
            const nextDay = actDays.find((d) => !closedSet.has(d)) || actDays[0];
            if (nextDay) state.roomSelectedDayByTask[tid] = nextDay;
          }
        }
      }
      state.roomHotelSwitching = true;
      render();
      clearTimeout(state._hotelSwitchTimer);
      state._hotelSwitchTimer = setTimeout(() => {
        state.roomHotelSwitching = false;
        const el = document.querySelector('[data-rm2-canvas]');
        if (el) el.classList.remove('is-hotel-switching');
      }, 220);
      break;
    }

    case 'rm2-toggle-pool': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      state.roomPoolCollapsedByTask[tid] = !state.roomPoolCollapsedByTask[tid];
      render();
      break;
    }

    case 'rm2-filter-reset': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      state.roomSexFilterByTask[tid] = '';
      state.roomRoleFilterByTask[tid] = '';
      state.roomDeptFilterByTask[tid] = [];
      render();
      break;
    }

    case 'rm2-toggle-pool-filter': {
      state.roomPoolFilterOpen = !state.roomPoolFilterOpen;
      if (state.roomPoolFilterOpen) {
        state.roomMoreMenuOpen = false;
        state.roomClearMenuOpen = false;
      }
      render();
      break;
    }

    case 'rm2-clear-all-filters': {
      const tid = target.getAttribute('data-id') || state.activeProjectId || '';
      if (!tid) break;
      state.roomDeptFilterByTask[tid] = [];
      state.roomSexFilterByTask[tid] = '';
      state.roomRoleFilterByTask[tid] = '';
      state.roomPoolFilterOpen = false;
      render();
      break;
    }

    case 'rm2-clear-dept-filter': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      const prevEl = document.querySelector('.rm2-dept-checklist');
      const prevTop = prevEl ? prevEl.scrollTop : 0;
      state.roomDeptFilterByTask[tid] = [];
      render();
      const nextEl = document.querySelector('.rm2-dept-checklist');
      if (nextEl) nextEl.scrollTop = prevTop;
      break;
    }

    case 'rm2-toggle-dept-filter': {
      const tid = target.getAttribute('data-id');
      const dept = target.getAttribute('data-dept') || '';
      if (!tid || !dept) return;
      const prevEl = document.querySelector('.rm2-dept-checklist');
      const prevTop = prevEl ? prevEl.scrollTop : 0;
      const prevRaw = state.roomDeptFilterByTask[tid];
      const prev = Array.isArray(prevRaw) ? prevRaw.slice() : (prevRaw ? [prevRaw] : []);
      const idx = prev.indexOf(dept);
      if (idx >= 0) prev.splice(idx, 1);
      else prev.push(dept);
      state.roomDeptFilterByTask[tid] = prev;
      render();
      const nextEl = document.querySelector('.rm2-dept-checklist');
      if (nextEl) nextEl.scrollTop = prevTop;
      break;
    }

    case 'tf-set-view': {
      const tid = target.getAttribute('data-id');
      const view = target.getAttribute('data-view') || 'overview';
      if (!tid) return;
      state.transferViewModeByTask[tid] = view;
      render();
      break;
    }

    case 'tf-zoom': {
      const delta = Number(target.getAttribute('data-delta') || 0);
      if (!delta) return;
      const cur = Number(state.transferChartZoom || 1);
      state.transferChartZoom = Math.round(Math.max(0.6, Math.min(2.2, cur + delta)) * 100) / 100;
      render();
      break;
    }

    case 'tf-zoom-reset': {
      state.transferChartZoom = 1;
      render();
      break;
    }

    case 'tf-select-day': {
      const tid = target.getAttribute('data-id');
      const day = target.getAttribute('data-day') || '';
      if (!tid || !day) return;
      state.transferSelectedDayByTask[tid] = day;
      state.transferViewModeByTask[tid] = 'day';
      render();
      break;
    }

    case 'tf-drill-block': {
      const tid = target.getAttribute('data-id');
      const day = target.getAttribute('data-day') || '';
      const bid = target.getAttribute('data-block') || '';
      if (!tid || !day) return;
      state.transferSelectedDayByTask[tid] = day;
      if (bid) state.transferSelectedBlockByTask[tid] = bid;
      state.transferViewModeByTask[tid] = 'day';
      render();
      break;
    }

    case 'tf-select-block': {
      const tid = target.getAttribute('data-id');
      const bid = target.getAttribute('data-block') || '';
      if (!tid || !bid) return;
      state.transferSelectedBlockByTask[tid] = bid;
      render();
      break;
    }

    case 'tf-toggle-palette-menu': {
      state.transferPaletteMenuOpen = !state.transferPaletteMenuOpen;
      render();
      break;
    }

    case 'tf-set-palette': {
      const pal = target.getAttribute('data-palette') || 'violet';
      state.transferPalette = pal;
      state.transferPaletteMenuOpen = false;
      try { localStorage.setItem('zywoo_transfer_palette_v1', pal); } catch {}
      render();
      break;
    }

    case 'tf-step-day': {
      const tid = target.getAttribute('data-id');
      const dir = Number(target.getAttribute('data-dir') || 0);
      if (!tid || !dir) return;
      const board = state.logisticsBoards?.[tid];
      if (!board) return;
      const model = buildTransferModel(board);
      if (!model.days.length) return;
      const curDay = state.transferSelectedDayByTask?.[tid] || model.days[0].day;
      const curIdx = Math.max(0, model.days.findIndex((d) => d.day === curDay));
      const nextIdx = Math.max(0, Math.min(model.days.length - 1, curIdx + dir));
      state.transferSelectedDayByTask[tid] = model.days[nextIdx].day;
      state.transferSelectedBlockByTask[tid] = '';
      state.transferViewModeByTask[tid] = 'day';
      render();
      break;
    }

    case 'tf-toggle-fleet-modal': {
      state.transferFleetModalOpen = !state.transferFleetModalOpen;
      if (!state.transferFleetModalOpen) {
        state.transferFleetEditId = null;
        state.transferFleetDeleteConfirmId = null;
      }
      render();
      break;
    }

    case 'tf-toggle-missing-modal': {
      state.transferMissingModalOpen = !state.transferMissingModalOpen;
      render();
      break;
    }

    case 'tf-goto-trips': {
      const tid = target.getAttribute('data-id');
      state.transferMissingModalOpen = false;
      if (tid) state.projectSubTab[tid] = 'trips';
      render();
      break;
    }

    case 'tf-copy-dispatch': {
      const tid = target.getAttribute('data-id');
      const bid = target.getAttribute('data-block');
      if (!tid || !bid) return;
      const board = state.logisticsBoards?.[tid];
      if (!board) return;
      const model = buildTransferModel(board);
      const blk = model.blockById[bid];
      if (!blk) return;
      const text = buildDispatchWechatText(blk, getBlockDraft(blk), model);
      let copied = false;
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
          copied = true;
        }
      } catch {}
      if (!copied) {
        try {
          const ta = document.createElement('textarea');
          ta.value = text;
          ta.setAttribute('readonly', '');
          ta.style.position = 'fixed';
          ta.style.opacity = '0';
          ta.style.left = '-9999px';
          document.body.appendChild(ta);
          ta.select();
          ta.setSelectionRange(0, text.length);
          copied = document.execCommand('copy');
          document.body.removeChild(ta);
        } catch {}
      }
      showToast(copied ? '已复制派车通知，可直接粘贴到微信群' : '复制受限，请检查浏览器剪贴板权限');
      break;
    }

    case 'tf-reset-draft': {
      const bid = target.getAttribute('data-block');
      if (!bid) return;
      delete state.transferDraftByBlock[bid];
      render();
      break;
    }

    case 'tf-toggle-scatter': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      state.transferScatterOpenByTask[tid] = !state.transferScatterOpenByTask[tid];
      render();
      break;
    }

    case 'tf-set-mode': {
      const tid = target.getAttribute('data-id');
      const bid = target.getAttribute('data-block');
      const mode = target.getAttribute('data-mode') || 'bus';
      if (!tid || !bid) return;
      const board = state.logisticsBoards?.[tid];
      const existing = state.transferDraftByBlock[bid] || board?.transfer_plans?.[bid] || {};
      state.transferDraftByBlock[bid] = {
        mode,
        bus_ids: Array.isArray(existing.bus_ids) ? existing.bus_ids.slice() : [],
        custom_vehicle: existing.custom_vehicle || '',
        depart_time: existing.depart_time || '',
        leader: existing.leader || '',
        note: existing.note || '',
      };
      render();
      break;
    }

    case 'tf-toggle-bus': {
      const tid = target.getAttribute('data-id');
      const bid = target.getAttribute('data-block');
      const busId = target.getAttribute('data-bus');
      if (!tid || !bid || !busId) return;
      const board = state.logisticsBoards?.[tid];
      const existing = state.transferDraftByBlock[bid] || board?.transfer_plans?.[bid] || {};
      const nextIds = Array.isArray(existing.bus_ids) ? existing.bus_ids.slice() : [];
      const idx = nextIds.indexOf(busId);
      if (idx >= 0) nextIds.splice(idx, 1);
      else nextIds.push(busId);
      state.transferDraftByBlock[bid] = {
        mode: existing.mode || 'bus',
        bus_ids: nextIds,
        custom_vehicle: existing.custom_vehicle || '',
        depart_time: existing.depart_time || '',
        leader: existing.leader || '',
        note: existing.note || '',
      };
      render();
      break;
    }

    case 'tf-save-plan': {
      const tid = target.getAttribute('data-id');
      const bid = target.getAttribute('data-block');
      if (!tid || !bid) return;
      const board = state.logisticsBoards?.[tid];
      const draft = state.transferDraftByBlock[bid] || board?.transfer_plans?.[bid] || { mode: 'bus', bus_ids: [] };
      try {
        const res = await callAppTool('app_logistics_transfer_action', {
          task_id: tid,
          action: 'save_block_plan',
          payload: {
            block_id: bid,
            mode: draft.mode || 'bus',
            bus_ids: draft.bus_ids || [],
            custom_vehicle: draft.custom_vehicle || '',
            depart_time: draft.depart_time || '',
            leader: draft.leader || '',
            note: draft.note || '',
          },
        });
        const nb = res?.structuredContent?.logistics_board || res?.logistics_board;
        if (nb) state.logisticsBoards[tid] = nb;
        delete state.transferDraftByBlock[bid];
        showToast('批次接送安排已保存');
        render();
      } catch (err) {
        showToast(`保存失败：${err.message || err}`);
      }
      break;
    }

    case 'tf-clear-plan': {
      const tid = target.getAttribute('data-id');
      const bid = target.getAttribute('data-block');
      if (!tid || !bid) return;
      try {
        const res = await callAppTool('app_logistics_transfer_action', {
          task_id: tid,
          action: 'save_block_plan',
          payload: { block_id: bid, clear: true },
        });
        const nb = res?.structuredContent?.logistics_board || res?.logistics_board;
        if (nb) state.logisticsBoards[tid] = nb;
        delete state.transferDraftByBlock[bid];
        showToast('已清除该批次安排');
        render();
      } catch (err) {
        showToast(`清除失败：${err.message || err}`);
      }
      break;
    }

    case 'tf-add-vehicle': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      const fd = state.transferFleetDraft || {};
      const name = String(fd.name || '').trim();
      if (!name) {
        showToast('请先输入车号名称（如 1号大巴）');
        return;
      }
      try {
        const res = await callAppTool('app_logistics_transfer_action', {
          task_id: tid,
          action: 'add_vehicle',
          payload: {
            name,
            seats: Number(fd.seats || 45),
            plate: String(fd.plate || '').trim(),
            driver: String(fd.driver || '').trim(),
            phone: String(fd.phone || '').trim(),
          },
        });
        const nb = res?.structuredContent?.logistics_board || res?.logistics_board;
        if (nb) state.logisticsBoards[tid] = nb;
        state.transferFleetDraft = { name: '', seats: '45', plate: '', driver: '', phone: '' };
        showToast(`已添加车辆：${name}`);
        render();
      } catch (err) {
        showToast(`添加失败：${err.message || err}`);
      }
      break;
    }

    case 'tf-edit-vehicle': {
      const tid = target.getAttribute('data-id');
      const busId = target.getAttribute('data-bus');
      if (!tid || !busId) return;
      const fleet = state.logisticsBoards?.[tid]?.transfer_fleet || [];
      const v = fleet.find((x) => x.id === busId);
      if (!v) return;
      state.transferFleetEditId = busId;
      state.transferFleetDeleteConfirmId = null;
      state.transferFleetDraft = {
        name: v.name || '',
        seats: String(v.seats || 45),
        plate: v.plate || '',
        driver: v.driver || '',
        phone: v.phone || '',
      };
      render();
      break;
    }

    case 'tf-cancel-edit-vehicle': {
      state.transferFleetEditId = null;
      state.transferFleetDraft = { name: '', seats: '45', plate: '', driver: '', phone: '' };
      render();
      break;
    }

    case 'tf-save-edit-vehicle': {
      const tid = target.getAttribute('data-id');
      const editId = state.transferFleetEditId;
      if (!tid || !editId) return;
      const fd = state.transferFleetDraft || {};
      const name = String(fd.name || '').trim();
      if (!name) {
        showToast('请先输入车号名称（如 1号大巴）');
        return;
      }
      try {
        const res = await callAppTool('app_logistics_transfer_action', {
          task_id: tid,
          action: 'update_vehicle',
          payload: {
            id: editId,
            name,
            seats: Number(fd.seats || 45),
            plate: String(fd.plate || '').trim(),
            driver: String(fd.driver || '').trim(),
            phone: String(fd.phone || '').trim(),
          },
        });
        const nb = res?.structuredContent?.logistics_board || res?.logistics_board;
        if (nb) state.logisticsBoards[tid] = nb;
        state.transferFleetEditId = null;
        state.transferFleetDraft = { name: '', seats: '45', plate: '', driver: '', phone: '' };
        showToast(`已更新车辆：${name}`);
        render();
      } catch (err) {
        showToast(`更新失败：${err.message || err}`);
      }
      break;
    }

    case 'tf-delete-vehicle': {
      const busId = target.getAttribute('data-bus');
      if (!busId) return;
      state.transferFleetDeleteConfirmId = busId;
      state.transferFleetEditId = null;
      render();
      break;
    }

    case 'tf-cancel-delete-vehicle': {
      state.transferFleetDeleteConfirmId = null;
      render();
      break;
    }

    case 'tf-confirm-delete-vehicle': {
      const tid = target.getAttribute('data-id');
      const busId = target.getAttribute('data-bus');
      if (!tid || !busId) return;
      try {
        const res = await callAppTool('app_logistics_transfer_action', {
          task_id: tid,
          action: 'delete_vehicle',
          payload: { id: busId },
        });
        const nb = res?.structuredContent?.logistics_board || res?.logistics_board;
        if (nb) state.logisticsBoards[tid] = nb;
        const aff = res?.structuredContent?.result?.affected_blocks || [];
        state.transferFleetDeleteConfirmId = null;
        showToast(aff.length > 0 ? `已删除车辆（已从 ${aff.length} 个批次中移除）` : '已删除车辆');
        render();
      } catch (err) {
        showToast(`删除失败：${err.message || err}`);
      }
      break;
    }

    case 'tf-staff-self-block': {
      const tid = target.getAttribute('data-id');
      const bid = target.getAttribute('data-block');
      if (!tid || !bid) return;
      const board = state.logisticsBoards?.[tid];
      if (!board) return;
      const model = buildTransferModel(board);
      const blk = model.blockById[bid];
      if (!blk) return;
      const items = blk.guests
        .filter((g) => Number(g.is_staff || 0) === 1 && model.overrides[`${bid}::${g.guest_id}`]?.mode !== 'self')
        .map((g) => ({ block_id: bid, guest_id: g.guest_id, mode: 'self', note: '员工自行安排' }));
      if (!items.length) return;
      try {
        const res = await callAppTool('app_logistics_transfer_action', {
          task_id: tid,
          action: 'batch_guest_override',
          payload: { items },
        });
        const nb = res?.structuredContent?.logistics_board || res?.logistics_board;
        if (nb) state.logisticsBoards[tid] = nb;
        showToast(`已将 ${items.length} 位员工设为自行安排`);
        render();
      } catch (err) {
        showToast(`批量设置失败：${err.message || err}`);
      }
      break;
    }

    case 'tf-staff-follow-block': {
      if (!canEditSubTab('transfers')) return;
      const tid = target.getAttribute('data-id');
      const bid = target.getAttribute('data-block');
      if (!tid || !bid) return;
      const board = state.logisticsBoards?.[tid];
      if (!board) return;
      const model = buildTransferModel(board);
      const blk = model.blockById[bid];
      if (!blk) return;
      const items = blk.guests
        .filter((g) => Number(g.is_staff || 0) === 1 && model.overrides[`${bid}::${g.guest_id}`]?.mode === 'self')
        .map((g) => ({ block_id: bid, guest_id: g.guest_id, mode: 'follow', note: '' }));
      if (!items.length) return;
      try {
        const res = await callAppTool('app_logistics_transfer_action', {
          task_id: tid,
          action: 'batch_guest_override',
          payload: { items },
        });
        const nb = res?.structuredContent?.logistics_board || res?.logistics_board;
        if (nb) state.logisticsBoards[tid] = nb;
        showToast(`已将 ${items.length} 位员工恢复为随本批次`);
        render();
      } catch (err) {
        showToast(`批量恢复失败：${err.message || err}`);
      }
      break;
    }

    case 'tf-staff-self-scatter': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      const board = state.logisticsBoards?.[tid];
      if (!board) return;
      const model = buildTransferModel(board);
      const items = model.scatterItems
        .filter((it) => Number(it.guest.is_staff || 0) === 1 && it.mode !== 'self')
        .map((it) => ({ block_id: it.blockId, guest_id: it.guestId, mode: 'self', note: '员工自行安排' }));
      if (!items.length) return;
      try {
        const res = await callAppTool('app_logistics_transfer_action', {
          task_id: tid,
          action: 'batch_guest_override',
          payload: { items },
        });
        const nb = res?.structuredContent?.logistics_board || res?.logistics_board;
        if (nb) state.logisticsBoards[tid] = nb;
        showToast(`已将 ${items.length} 位零散员工设为自行安排`);
        render();
      } catch (err) {
        showToast(`批量设置失败：${err.message || err}`);
      }
      break;
    }

    case 'rm2-sex-filter': {
      const tid = target.getAttribute('data-id');
      const sex = target.getAttribute('data-sex') || '';
      if (!tid) return;
      state.roomSexFilterByTask[tid] = !sex ? '' : (state.roomSexFilterByTask[tid] === sex ? '' : sex);
      render();
      break;
    }

    case 'rm2-role-filter': {
      const tid = target.getAttribute('data-id');
      const role = target.getAttribute('data-role') || '';
      if (!tid) return;
      state.roomRoleFilterByTask[tid] = !role ? '' : (state.roomRoleFilterByTask[tid] === role ? '' : role);
      render();
      break;
    }

    case 'rm2-locate-guest': {
      const tid = target.getAttribute('data-id');
      const hid = target.getAttribute('data-hid');
      const rid = target.getAttribute('data-rid');
      const day = target.getAttribute('data-day');
      if (!tid || !rid) return;
      if (hid && state.roomActiveHotelByTask[tid] !== hid) {
        state.roomActiveHotelByTask[tid] = hid;
      }
      if (day) state.roomSelectedDayByTask[tid] = day;
      state.roomSelectedByTask[tid] = rid;
      state.roomSelectedIdsByTask[tid] = [rid];
      render();
      requestAnimationFrame(() => {
        const cardEl = document.querySelector(`[data-rm2-room-card="${rid}"]`);
        if (cardEl) cardEl.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'nearest' });
      });
      break;
    }

    case 'rm2-select-day': {
      const tid = target.getAttribute('data-id');
      const day = target.getAttribute('data-day');
      if (!tid || !day) return;
      state.roomSelectedDayByTask[tid] = day;
      state.roomSelectedByTask[tid] = '';
      state.roomSelectedIdsByTask[tid] = [];
      render();
      break;
    }

    case 'rm2-inactive-day-hint': {
      const day = target.getAttribute('data-day') || '';
      const hname = target.getAttribute('data-hname') || '本酒店';
      const period = target.getAttribute('data-period') || '已设周期';
      const expected = Number(target.getAttribute('data-expected') || 0);
      const dayShort = day.length >= 10 ? day.slice(5).replace('-', '/') : day;
      const msg = expected > 0
        ? `「${hname}」入住周期为 ${period}，${dayShort} 不在周期内（该日有 ${expected} 人需住宿，可在「··· → 酒店与房型设置」放宽日期，或将其退回未分店/调至其他酒店）`
        : `「${hname}」入住周期设为 ${period}，${dayShort} 不在开放周期内（可在「··· → 酒店与房型设置」调整日期）`;
      showToast(msg, 'info');
      break;
    }

    case 'rm2-set-view': {
      const tid = target.getAttribute('data-id');
      const mode = target.getAttribute('data-mode') || 'cards';
      if (!tid) return;
      state.roomViewModeByTask[tid] = mode;
      if (mode !== 'gantt') state.roomGanttFullscreen = false;
      render();
      break;
    }

    case 'rm2-toggle-gantt-fs': {
      state.roomGanttFullscreen = !state.roomGanttFullscreen;
      render();
      break;
    }

    case 'rm2-toggle-tl-group': {
      const gKey = target.getAttribute('data-gkey');
      if (!gKey) return;
      state.roomExpandedTimelineGroups ||= {};
      state.roomExpandedTimelineGroups[gKey] = !state.roomExpandedTimelineGroups[gKey];
      render();
      break;
    }

    case 'rm2-repack-type': {
      const tid = target.getAttribute('data-id');
      const hid = target.getAttribute('data-hid') || '';
      const rtid = target.getAttribute('data-rtid') || '';
      const rtname = target.getAttribute('data-rtname') || '';
      if (!tid) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'repack_room_type',
          payload: { hotel_id: hid, room_type_id: rtid, room_type: rtname },
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        const ar = sc?.action_result || {};
        const moved = Number(ar.repacked_stays || 0);
        const freed = Number(ar.freed_rooms || 0);
        if (moved > 0) {
          showToast(
            freed > 0
              ? `「${rtname}」重排拼房完成：调整 ${moved} 段入住，腾出 ${freed} 间整房`
              : `「${rtname}」重排拼房完成：已优化 ${moved} 段入住搭配`,
            'check',
          );
        } else {
          showToast(`「${rtname}」当前排房已足够紧凑（或受性别/锁定房限制），无需重排`, 'check');
        }
        render();
      } catch (err) {
        showToast(err?.message || '房型内重排失败', 'alert');
      }
      break;
    }

    case 'rm2-pool-scope': {
      const tid = target.getAttribute('data-id');
      const scope = target.getAttribute('data-scope') || 'day';
      if (!tid) return;
      state.roomPoolScopeByTask[tid] = scope;
      render();
      break;
    }

    case 'rm2-focus-filter': {
      const tid = target.getAttribute('data-id');
      const focus = target.getAttribute('data-focus') || '';
      if (!tid) return;
      state.roomFocusFilterByTask[tid] = state.roomFocusFilterByTask[tid] === focus ? '' : focus;
      render();
      break;
    }

    case 'rm2-toggle-type-fold': {
      const tid = target.getAttribute('data-id');
      const rtkey = target.getAttribute('data-rtkey');
      if (!tid || !rtkey) return;
      state.roomCollapsedTypesByTask[tid] ||= {};
      state.roomCollapsedTypesByTask[tid][rtkey] = !state.roomCollapsedTypesByTask[tid][rtkey];
      render();
      break;
    }

    case 'rm2-gantt-zoom': {
      const tid = target.getAttribute('data-id');
      const zoom = target.getAttribute('data-zoom') || 'all';
      if (!tid) return;
      state.roomGanttZoomByTask[tid] = zoom;
      render();
      break;
    }

    case 'rm2-toggle-stay-ci': {
      const tid = target.getAttribute('data-id');
      const sid = target.getAttribute('data-sid');
      const day = target.getAttribute('data-day');
      if (!tid || !sid || !day) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'toggle_stay_day_checkin',
          payload: { stay_id: sid, day },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        const checked = res?.structuredContent?.action_result?.checked_in;
        showToast(checked ? '已确认当日实际入住' : '已取消当日入住确认', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '操作失败', 'alert');
      }
      break;
    }

    case 'rm2-open-stay-modal': {
      const tid = target.getAttribute('data-id');
      const sid = target.getAttribute('data-sid');
      if (!tid || !sid) return;
      state.roomStayModal = { taskId: tid, stayId: sid };
      render();
      break;
    }

    case 'rm2-close-stay-modal': {
      state.roomStayModal = null;
      render();
      break;
    }

    case 'rm2-save-stay-dates': {
      const tid = target.getAttribute('data-id');
      const sid = target.getAttribute('data-sid');
      const ci = document.getElementById('rm2StayEditIn')?.value;
      const co = document.getElementById('rm2StayEditOut')?.value;
      if (!tid || !sid || !ci || !co) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'update_stay_dates',
          payload: { stay_id: sid, check_in: ci, check_out: co },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        state.roomStayModal = null;
        showToast('已更新入住起止日期', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '更新日期失败', 'alert');
      }
      break;
    }

    case 'rm2-exec-split-stay': {
      const tid = target.getAttribute('data-id');
      const sid = target.getAttribute('data-sid');
      const splitDate = document.getElementById('rm2StaySplitDay')?.value;
      const targetRid = document.getElementById('rm2StaySplitRoom')?.value;
      if (!tid || !sid || !splitDate || !targetRid) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'split_stay',
          payload: { stay_id: sid, split_date: splitDate, target_room_id: targetRid },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        state.roomStayModal = null;
        showToast('已完成拆段换房/换酒店', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '拆段失败', 'alert');
      }
      break;
    }

    case 'rm2-remove-stay': {
      const tid = target.getAttribute('data-id');
      const sid = target.getAttribute('data-sid');
      if (!tid || !sid) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'remove_stay',
          payload: { stay_id: sid },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        state.roomStayModal = null;
        const kept = Number(res?.structuredContent?.action_result?.preserved_closed_nights || 0);
        showToast(kept > 0 ? `已释放未封账日期（保留 ${kept} 晚已封账历史）` : '已移出当前房间', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '移出失败', 'alert');
      }
      break;
    }

    case 'rm2-align-stay-trip': {
      const tid = target.getAttribute('data-id');
      const sid = target.getAttribute('data-sid');
      const ci = target.getAttribute('data-ci') || '';
      const co = target.getAttribute('data-co') || '';
      if (!tid || !sid || !ci || !co) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'align_stay_to_trip',
          payload: { stay_id: sid, check_in: ci, check_out: co },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        state.roomConflictModal = null;
        showToast('已按行程窗口对齐入住日期', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '对齐失败', 'alert');
      }
      break;
    }

    case 'rm2-open-conflict': {
      const tid = target.getAttribute('data-id');
      const cid = target.getAttribute('data-cid');
      if (!tid || !cid) return;
      const board = state.logisticsBoards?.[tid];
      const cf = (board?.stay_conflicts || []).find((c) => c.conflict_id === cid);
      if (cf) {
        if (cf.hotel_id) state.roomActiveHotelByTask[tid] = cf.hotel_id;
        if (cf.day) state.roomSelectedDayByTask[tid] = cf.day;
      }
      state.roomConflictModal = { taskId: tid, conflictId: cid };
      render();
      break;
    }

    case 'rm2-close-conflict-modal': {
      state.roomConflictModal = null;
      render();
      break;
    }

    case 'rm2-resolve-conflict': {
      const tid = target.getAttribute('data-id');
      const mode = target.getAttribute('data-mode');
      const sid = target.getAttribute('data-sid');
      const trid = target.getAttribute('data-trid');
      const rid = target.getAttribute('data-rid');
      const cday = target.getAttribute('data-cday');
      const rawGids = target.getAttribute('data-gids') || '';
      const guestIds = rawGids ? rawGids.split(',').map((x) => x.trim()).filter(Boolean) : [];
      const noteEl = mode === 'approve_mixed_gender' ? document.getElementById('rm2-mixed-approve-note') : null;
      const note = noteEl ? String(noteEl.value || '').trim() : '';
      if (!tid || !mode) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'resolve_stay_conflict',
          payload: { mode, stay_id: sid, target_room_id: trid, room_id: rid, conflict_day: cday, guest_ids: guestIds, note },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        state.roomConflictModal = null;
        showToast(mode === 'approve_mixed_gender' ? '已确认合规同住并留存记录' : '冲突已解决，视图已同步更新', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '解决冲突失败', 'alert');
      }
      break;
    }

    case 'rm2-close-day': {
      const tid = target.getAttribute('data-id');
      const day = target.getAttribute('data-day');
      const hid = target.getAttribute('data-hid') || state.roomActiveHotelByTask?.[tid] || '';
      if (!tid || !day) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'close_day',
          payload: { day, hotel_id: hid, force: false },
        });
        const ar = res?.structuredContent?.action_result || {};
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        if (ar.status === 'needs_audit' && Array.isArray(ar.unconfirmed) && ar.unconfirmed.length > 0) {
          const initRes = {};
          for (const u of ar.unconfirmed) initRes[u.stay_id] = 'checkin';
          state.roomDayCloseModal = { taskId: tid, day, hotelId: hid, unconfirmed: ar.unconfirmed, resolutions: initRes };
          render();
        } else {
          showToast(`${day.slice(5)} 已完成日结封账锁定`, 'check');
          render();
        }
      } catch (err) {
        showToast(err?.message || '封账失败', 'alert');
      }
      break;
    }

    case 'rm2-audit-pick': {
      const sid = target.getAttribute('data-sid');
      const val = target.getAttribute('data-val');
      if (state.roomDayCloseModal && sid && val) {
        state.roomDayCloseModal.resolutions[sid] = val;
        render();
      }
      break;
    }

    case 'rm2-confirm-close-day': {
      const tid = target.getAttribute('data-id');
      const dm = state.roomDayCloseModal;
      if (!tid || !dm) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'close_day',
          payload: { day: dm.day, hotel_id: dm.hotelId || '', resolutions: dm.resolutions, force: true },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        state.roomDayCloseModal = null;
        showToast(`${dm.day.slice(5)} 已核对并完成封账锁定`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '封账失败', 'alert');
      }
      break;
    }

    case 'rm2-close-dayclose-modal': {
      state.roomDayCloseModal = null;
      render();
      break;
    }

    case 'rm2-reopen-day': {
      const tid = target.getAttribute('data-id');
      const day = target.getAttribute('data-day');
      const hid = target.getAttribute('data-hid') || state.roomActiveHotelByTask?.[tid] || '';
      if (!tid || !day) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'reopen_day',
          payload: { day, hotel_id: hid },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        showToast(`已解锁 ${day.slice(5)} 封账状态，可重新调整`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '解锁失败', 'alert');
      }
      break;
    }

    case 'open-trip-edit-modal': {
      const tid = target.getAttribute('data-id');
      const gid = target.getAttribute('data-gid');
      const dir = target.getAttribute('data-dir') === 'departure' ? 'departure' : 'arrival';
      if (!tid || !gid) return;
      const board = state.logisticsBoards?.[tid];
      const g = (board?.guests || []).find((x) => x.guest_id === gid);
      const tr = (board?.trips || []).find((x) => x.guest_id === gid && x.direction === dir);
      state.tripEditModal = {
        taskId: tid,
        guestId: gid,
        guestName: g?.name || gid,
        direction: dir,
        tripId: tr?.trip_id || '',
        trip_date: tr?.trip_date || '',
        transport_no: tr?.transport_no || '',
        trip_time: tr?.trip_time || '',
        route: tr?.route || '',
        remark: tr?.remark || '',
      };
      render();
      break;
    }

    case 'close-trip-edit-modal': {
      state.tripEditModal = null;
      render();
      break;
    }

    case 'set-trip-self-travel': {
      const lbl = target.getAttribute('data-label') || '自行前往';
      if (state.tripEditModal) {
        state.tripEditModal.transport_no = lbl;
        if (!String(state.tripEditModal.route || '').trim()) {
          state.tripEditModal.route = '自行安排';
        }
        render();
      }
      break;
    }

    case 'save-trip-edit-modal': {
      const tid = target.getAttribute('data-id');
      const tm = state.tripEditModal;
      if (!tid || !tm || tm.taskId !== tid) return;
      try {
        const res = await callAppTool('app_human_update_logistics', {
          task_id: tid,
          kind: 'trips',
          items: [{
            trip_id: tm.tripId || undefined,
            guest_id: tm.guestId,
            direction: tm.direction,
            trip_date: String(tm.trip_date || '').trim(),
            transport_no: String(tm.transport_no || '').trim(),
            trip_time: String(tm.trip_time || '').trim(),
            route: String(tm.route || '').trim(),
            remark: String(tm.remark || '').trim(),
          }],
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        state.tripEditModal = null;
        showToast(res?.structuredContent?.needs_review ? '行程变更已提交总表负责人，确认后生效' : '行程已更新并同步关联安排', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '保存行程失败', 'alert');
      }
      break;
    }

    case 'toggle-sync-alerts-open': {
      state.syncAlertsOpen = !state.syncAlertsOpen;
      render();
      break;
    }

    case 'toggle-backfill-open': {
      state.backfillQueueOpen = !state.backfillQueueOpen;
      render();
      break;
    }

    case 'filter-trips-conflict': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      state.logisticsFilter[tid] = 'conflict';
      state.logisticsPage[tid] = 1;
      state.reconcileModal = null;
      render();
      break;
    }

    case 'resolve-sync-alert': {
      const tid = target.getAttribute('data-id');
      const aid = target.getAttribute('data-alert-id');
      if (!tid || !aid) return;
      try {
        const res = await callAppTool('app_resolve_sync_alert', { task_id: tid, alert_id: aid });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        showToast('已核实并消除该条总表变更异常标', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '消标失败', 'alert');
      }
      break;
    }

    case 'resolve-all-sync-alerts': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      try {
        const res = await callAppTool('app_resolve_sync_alert', { task_id: tid, alert_id: '__ALL__' });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        showToast('已全部确认消除变动提醒', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '全部确认失败', 'alert');
      }
      break;
    }

    case 'resolve-backfill-item': {
      const tid = target.getAttribute('data-id');
      const bfid = target.getAttribute('data-bf-id');
      if (!tid || !bfid) return;
      try {
        const res = await callAppTool('app_resolve_backfill', { task_id: tid, item_id: bfid });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        showToast('已确认回写总表并消项', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '确认消项失败', 'alert');
      }
      break;
    }

    case 'open-reconcile-modal': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      state.reconcileModal = { taskId: tid };
      render();
      break;
    }

    case 'close-reconcile-modal': {
      state.reconcileModal = null;
      render();
      break;
    }

    case 'archive-orphan-guest': {
      const tid = target.getAttribute('data-id');
      const gid = target.getAttribute('data-gid');
      if (!tid || !gid) return;
      try {
        const res = await callAppTool('app_archive_logistics_guests', { task_id: tid, guest_ids: [gid] });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        showToast('已归档移除该残留人员并同步释放未封账占用', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '归档移除失败', 'alert');
      }
      break;
    }

    case 'archive-all-orphan-guests': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      const orphans = state.logisticsBoards?.[tid]?.master_reconcile?.orphan_guests || [];
      const ids = orphans.filter((x) => !x.has_sealed_room).map((x) => x.guest_id);
      if (!ids.length) {
        showToast('没有可直接归档的残留人员', 'info');
        return;
      }
      try {
        const res = await callAppTool('app_archive_logistics_guests', { task_id: tid, guest_ids: ids });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        state.reconcileModal = null;
        showToast(`已一键归档 ${ids.length} 名总表外残留人员`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '批量归档失败', 'alert');
      }
      break;
    }

    case 'open-field-report': {
      const tid = target.getAttribute('data-id');
      const tab = target.getAttribute('data-tab') || 'transfers';
      if (!tid) return;
      state.fieldReportModal = { taskId: tid, sourceTab: tab, guestId: '', category: 'cancelled', note: '' };
      render();
      if (!state.logisticsBoards?.[tid]) {
        callAppTool('app_get_logistics_board', { task_id: tid }).then((res) => {
          if (res?.structuredContent?.logistics_board) {
            state.logisticsBoards[tid] = res.structuredContent.logistics_board;
            render();
          }
        }).catch(() => {});
      }
      break;
    }

    case 'sync-master-live': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      try {
        showToast('正在读取本地总表并同步…', 'bell');
        const res = await callAppTool('app_sync_master_live', { task_id: tid, force: true });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        if (sc?.task && Array.isArray(state.tasks)) {
          const idx = state.tasks.findIndex((x) => x.id === tid);
          if (idx >= 0) state.tasks[idx] = sc.task;
        }
        if (sc?.sync_info?.blocked) {
          state.reconcileModal = { taskId: tid };
          showToast('总表人数差异超过 20 人，请确认后再同步', 'alert');
        } else if (sc?.sync_info?.warning) {
          showToast(sc.sync_info.warning, 'alert');
        } else {
          const mCnt = sc?.sync_info?.master_count ?? sc?.logistics_board?.master_reconcile?.master_count;
          showToast(mCnt != null ? `总表已实时同步（共 ${mCnt} 人）` : '总表已实时同步', 'check');
        }
        render();
      } catch (err) {
        showToast(err?.message || '同步总表失败', 'alert');
      }
      break;
    }

    case 'confirm-mass-sync': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      try {
        showToast('正在备份台账并执行同步…', 'bell');
        const res = await callAppTool('app_sync_master_live', { task_id: tid, force: true, allow_mass_change: true });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        if (sc?.task && Array.isArray(state.tasks)) {
          const idx = state.tasks.findIndex((x) => x.id === tid);
          if (idx >= 0) state.tasks[idx] = sc.task;
        }
        if (sc?.sync_info?.warning) {
          showToast(sc.sync_info.warning, 'alert');
        } else {
          const mCnt = sc?.sync_info?.master_count ?? sc?.logistics_board?.master_reconcile?.master_count;
          showToast(mCnt != null ? `已备份并完成同步（共 ${mCnt} 人）` : '已备份并完成同步', 'check');
        }
        render();
      } catch (err) {
        showToast(err?.message || '确认同步失败', 'alert');
      }
      break;
    }

    case 'close-field-report': {
      state.fieldReportModal = null;
      render();
      break;
    }

    case 'submit-field-report': {
      const tid = target.getAttribute('data-id');
      const fm = state.fieldReportModal;
      if (!tid || !fm) return;
      if (!fm.guestId && !String(fm.note || '').trim()) {
        showToast('请先选择涉及人员或填写异动说明');
        return;
      }
      try {
        const res = await callAppTool('app_logistics_report_action', {
          task_id: tid,
          action: 'submit',
          payload: {
            guest_id: fm.guestId || '',
            source_tab: fm.sourceTab || 'transfers',
            category: fm.category || 'other',
            note: String(fm.note || '').trim(),
          },
        });
        const nb = res?.structuredContent?.logistics_board || res?.logistics_board;
        if (nb) state.logisticsBoards[tid] = nb;
        state.fieldReportModal = { ...fm, guestId: '', note: '' };
        showToast('异动已上报，所有协作者与总负责人已可见', 'check');
        render();
      } catch (err) {
        showToast(`上报失败：${err.message || err}`);
      }
      break;
    }

    case 'resolve-field-report':
    case 'dismiss-field-report': {
      const tid = target.getAttribute('data-id');
      const rid = target.getAttribute('data-rid');
      const applyCancel = target.getAttribute('data-cancel') === '1';
      if (!tid || !rid) return;
      try {
        const res = await callAppTool('app_logistics_report_action', {
          task_id: tid,
          action: action === 'dismiss-field-report' ? 'dismiss' : 'resolve',
          payload: { id: rid, apply_cancel: applyCancel },
        });
        const nb = res?.structuredContent?.logistics_board || res?.logistics_board;
        if (nb) state.logisticsBoards[tid] = nb;
        showToast(applyCancel ? '已标为未成行并同步至各板块预警' : (action === 'dismiss-field-report' ? '已忽略该异动' : '已标记为已处理'), 'check');
        render();
      } catch (err) {
        showToast(`处理失败：${err.message || err}`);
      }
      break;
    }

    case 'rm2-clear-sel': {
      const tid = target.getAttribute('data-id');
      if (tid) {
        state.roomSelectedByTask[tid] = '';
        state.roomSelectedIdsByTask[tid] = [];
        render();
      }
      break;
    }

    case 'rm2-toggle-more-menu': {
      state.roomMoreMenuOpen = !state.roomMoreMenuOpen;
      if (!state.roomMoreMenuOpen) {
        state.roomClearMenuOpen = false;
        state.roomClearConfirmAll = false;
      } else {
        state.roomPoolFilterOpen = false;
      }
      render();
      break;
    }

    case 'rm2-toggle-clear-menu': {
      state.roomClearMenuOpen = !state.roomClearMenuOpen;
      if (!state.roomClearMenuOpen) state.roomClearConfirmAll = false;
      render();
      break;
    }

    case 'rm2-clear-exec': {
      const tid = target.getAttribute('data-id');
      const scope = target.getAttribute('data-scope') || 'day_hotel';
      const hid = target.getAttribute('data-hid') || '';
      const day = target.getAttribute('data-day') || '';
      if (!tid) return;
      if (scope === 'all_all' && !state.roomClearConfirmAll) {
        state.roomClearConfirmAll = true;
        render();
        return;
      }
      state.roomMoreMenuOpen = false;
      state.roomClearMenuOpen = false;
      state.roomClearConfirmAll = false;
      const payload = {};
      if (scope === 'day_hotel') { payload.hotel_id = hid; payload.day = day; }
      else if (scope === 'day_all') { payload.day = day; }
      else if (scope === 'all_hotel') { payload.hotel_id = hid; }
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'clear_unlocked',
          payload,
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        const cnt = sc?.action_result?.cleared || 0;
        const lblMap = {
          day_hotel: `已清空当前酒店 ${day ? day.slice(5) : ''} 当日 ${cnt} 间未锁房`,
          day_all: `已清空全部酒店 ${day ? day.slice(5) : ''} 当日 ${cnt} 间未锁房`,
          all_hotel: `已清空当前酒店全期未封账 ${cnt} 间未锁房`,
          all_all: `已清空全部酒店全期未封账 ${cnt} 间未锁房`,
        };
        showToast(`${lblMap[scope] || `已清空 ${cnt} 间未锁房`}（锁定房与已封账日已保留）`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '清空失败', 'alert');
        render();
      }
      break;
    }

    case 'rm2-hotel-lock-all': {
      state.roomMoreMenuOpen = false;
      const tid = target.getAttribute('data-id');
      const hid = target.getAttribute('data-hid') || '';
      const lockNext = target.getAttribute('data-val') === '1';
      const board = state.logisticsBoards?.[tid];
      if (!tid || !hid || !board) return;
      const hotels = getEffectiveHotels(board);
      const hObj = hotels.find((h) => h.id === hid);
      const rids = (board.rooms || [])
        .filter((r) => (r.hotel_id ? r.hotel_id === hid : (hObj && (r.hotel_name || '主酒店') === hObj.name)))
        .map((r) => r.room_id);
      if (!rids.length) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'batch_set_lock',
          payload: { room_ids: rids, locked: lockNext },
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        const hName = hObj?.name || '当前酒店';
        showToast(lockNext ? `已一键锁定「${hName}」全部 ${rids.length} 间房` : `已一键解锁「${hName}」全部 ${rids.length} 间房`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '酒店批量加锁失败', 'alert');
      }
      break;
    }

    case 'rm2-batch-op': {
      const tid = target.getAttribute('data-id');
      const op = target.getAttribute('data-op');
      const val = target.getAttribute('data-val');
      const rids = Array.isArray(state.roomSelectedIdsByTask?.[tid]) ? state.roomSelectedIdsByTask[tid] : [];
      if (!tid || !op || !rids.length) return;
      const payload = { room_ids: rids };
      if (op === 'batch_set_lock') payload.locked = val === '1';
      if (op === 'batch_checkin') {
        payload.checked_in = val === '1';
        const dAttr = target.getAttribute('data-day') || state.roomSelectedDayByTask?.[tid] || '';
        if (dAttr) payload.day = dAttr;
      }
      try {
        const res = await callAppTool('app_logistics_room_action', { task_id: tid, action: op, payload });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        if (op === 'batch_delete') {
          state.roomSelectedByTask[tid] = '';
          state.roomSelectedIdsByTask[tid] = [];
        }
        const tipMap = {
          batch_set_lock: payload.locked ? `已批量锁定 ${rids.length} 间房` : `已批量解锁 ${rids.length} 间房`,
          batch_checkin: `已批量确认入住 ${rids.length} 间房`,
          batch_delete: `已批量删除 ${rids.length} 间房`,
        };
        showToast(tipMap[op] || '批量操作完成', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '批量操作失败', 'alert');
      }
      break;
    }

    case 'rm2-batch-lock-type': {
      const tid = target.getAttribute('data-id');
      const rids = (target.getAttribute('data-rids') || '').split(',').map((s) => s.trim()).filter(Boolean);
      const lockNext = target.getAttribute('data-val') === '1';
      const rtName = target.getAttribute('data-rtname') || '该房型';
      if (!tid || !rids.length) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'batch_set_lock',
          payload: { room_ids: rids, locked: lockNext },
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        showToast(lockNext ? `已一键锁定全部${rtName}（${rids.length} 间）` : `已一键解锁全部${rtName}（${rids.length} 间）`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '房型批量加锁失败', 'alert');
      }
      break;
    }

    case 'rm2-open-picker': {
      const tid = target.getAttribute('data-id');
      const rid = target.getAttribute('data-rid');
      if (!tid || !rid) return;
      state.roomPickerModal = { taskId: tid, roomId: rid, query: '' };
      render();
      setTimeout(() => {
        const inp = document.getElementById('rm2PickerInput');
        if (inp) inp.focus();
      }, 20);
      break;
    }

    case 'rm2-close-picker': {
      state.roomPickerModal = null;
      render();
      break;
    }

    case 'rm2-pick-guest': {
      const tid = target.getAttribute('data-id');
      const rid = target.getAttribute('data-rid');
      const gid = target.getAttribute('data-gid');
      if (!tid || !rid || !gid) return;
      state.roomPickerModal = null;
      const pBoard = state.logisticsBoards?.[tid];
      const pTl = Array.isArray(pBoard?.timeline_days) ? pBoard.timeline_days : [];
      const pClosed = new Set(Array.isArray(pBoard?.closed_days) ? pBoard.closed_days : []);
      const pSelDay = state.roomSelectedDayByTask?.[tid] || pTl.find((d) => !pClosed.has(d)) || pTl[0] || '';
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'place_guest_stay',
          payload: { room_id: rid, guest_id: gid, from_day: pSelDay, check_cap: true },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        const actRes = res?.structuredContent?.action_result || {};
        if (actRes.soft_pref_warning) {
          showToast(`已入房（房型偏好提醒：${actRes.soft_pref_warning}）`, 'alert');
        } else if (Array.isArray(actRes.moved_guest_ids) && actRes.moved_guest_ids.length > 1) {
          showToast(`同住组 ${actRes.moved_guest_ids.length} 人已整体入房`, 'check');
        } else {
          showToast(pSelDay ? `已自 ${pSelDay.slice(5)} 起调入本房（此前历史不动）` : '已调入房间', 'check');
        }
        render();
      } catch (err) {
        showToast(err?.message || '调入失败', 'alert');
        render();
      }
      break;
    }

    case 'rm2-rm-slot': {
      const tid = target.getAttribute('data-id');
      const rid = target.getAttribute('data-rid');
      const pidxAttr = target.getAttribute('data-pidx');
      const idx = Number(target.getAttribute('data-idx'));
      if (!tid || !rid) return;
      const slotRow = target.closest('.rm2-slot-guest, .rm2-slot-ph');
      if (slotRow) slotRow.classList.add('is-removing');
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'remove_slot',
          payload: pidxAttr !== null ? { room_id: rid, placeholder_index: Number(pidxAttr) } : { room_id: rid, slot_index: idx },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        render();
      } catch (err) {
        showToast(err?.message || '移出失败', 'alert');
      }
      break;
    }

    case 'rm2-room-op': {
      const tid = target.getAttribute('data-id');
      const op = target.getAttribute('data-op');
      const rid = target.getAttribute('data-rid');
      if (!tid || !op || !rid) return;
      const opPayload = { room_id: rid };
      if (op === 'toggle_checkin') {
        const dAttr = target.getAttribute('data-day') || state.roomSelectedDayByTask?.[tid] || '';
        if (dAttr) opPayload.day = dAttr;
      }
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: op,
          payload: opPayload,
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        if (op === 'delete_room') {
          state.roomSelectedByTask[tid] = '';
          state.roomSelectedIdsByTask[tid] = [];
        }
        if (op === 'reduce_bed' && sc?.action_result?.status === 'ok') {
          const ar = sc.action_result;
          showToast(`已减少 ${ar.room_no || ''} 房 1 张加床（当前 ${ar.max_cap} 床），房内入住人未受影响`, 'check');
        }
        render();
      } catch (err) {
        showToast(err?.message || '房间操作失败', 'alert');
      }
      break;
    }

    case 'rm2-add-one-room': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'add_one_room',
          payload: {
            hotel_id: target.getAttribute('data-hid') || '',
            hotel_name: target.getAttribute('data-hname') || '',
            room_type_id: target.getAttribute('data-rtid') || '',
            room_type: target.getAttribute('data-rtname') || '标间',
            capacity: Number(target.getAttribute('data-cap') || 2),
            unit_price: Number(target.getAttribute('data-price') || 0),
          },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        showToast('已新增 1 间房', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '新增房间失败', 'alert');
      }
      break;
    }

    case 'rm2-undo': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      try {
        const res = await callAppTool('app_logistics_room_action', { task_id: tid, action: 'undo', payload: {} });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        if (sc?.action_result?.status === 'undone') {
          showToast('已撤回上一步排房操作', 'check');
        } else {
          showToast('暂无可撤回的操作', 'alert');
        }
        render();
      } catch (err) {
        showToast(err?.message || '撤回失败', 'alert');
      }
      break;
    }

    case 'rm2-clear-unlocked': {
      const tid = target.getAttribute('data-id');
      const hid = target.getAttribute('data-hid') || '';
      const day = target.getAttribute('data-day') || state.roomSelectedDayByTask?.[tid] || '';
      if (!tid) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'clear_unlocked',
          payload: { hotel_id: hid, day },
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        const cnt = sc?.action_result?.cleared || 0;
        const dayLbl = day ? `${day.slice(5)} 当日` : '';
        showToast(`已清空${dayLbl} ${cnt} 间未锁房间（其他日期与锁定房未受影响）`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '清空失败', 'alert');
      }
      break;
    }

    case 'rm2-assign-hotel-batch': {
      const tid = target.getAttribute('data-id');
      const hid = target.getAttribute('data-hid') || '';
      if (!tid || !hid) return;
      const visibleIds = Array.from(document.querySelectorAll('.rm2-pool-list [data-rm2-drag-guest]'))
        .map((el) => el.getAttribute('data-rm2-drag-guest'))
        .filter(Boolean);
      if (visibleIds.length === 0) {
        showToast('未分店池中暂无可归入人员', 'alert');
        return;
      }
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'assign_guests_hotel',
          payload: { hotel_id: hid, guest_ids: visibleIds },
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        state.roomPoolScopeByTask[tid] = 'unassigned';
        const hCf = (sc?.logistics_board?.hotel_cap_conflicts || []).find((c) => c.hotel_id === hid);
        if (hCf) {
          showToast(`已归入 ${visibleIds.length} 人（提示：${hCf.hotel_name}当前超床缺 ${hCf.shortage} 床，请加订房间）`, 'alert');
        } else {
          showToast(`已将 ${visibleIds.length} 人归入当前酒店，可继续分配剩余未分店人员`, 'check');
        }
        render();
      } catch (err) {
        showToast(err?.message || '归入酒店失败', 'alert');
      }
      break;
    }

    case 'rm2-open-pref-modal': {
      const tid = target.getAttribute('data-id');
      const gid = target.getAttribute('data-gid');
      if (!tid || !gid) return;
      const board = state.logisticsBoards?.[tid];
      const guests = Array.isArray(board?.guests) ? board.guests : [];
      const g = guests.find((x) => x.guest_id === gid);
      if (!g) return;
      const grpId = String(g.room_group_id || '').trim();
      const partnerIds = grpId
        ? guests.filter((x) => x.guest_id !== gid && String(x.room_group_id || '').trim() === grpId).map((x) => x.guest_id)
        : [];
      const mode = g.room_pref_mode === 'solo'
        ? 'solo'
        : (g.room_pref_mode === 'paired' || partnerIds.length > 0 ? 'paired' : 'default');
      state.roomStayModal = null;
      state.roomPrefModal = {
        taskId: tid,
        guestId: gid,
        mode,
        roomTypePref: String(g.room_type_pref || '').trim(),
        partnerIds,
        search: '',
      };
      render();
      break;
    }

    case 'rm2-close-pref-modal': {
      state.roomPrefModal = null;
      render();
      break;
    }

    case 'rm2-pref-set-mode': {
      if (!state.roomPrefModal) return;
      const m = target.getAttribute('data-mode') || 'default';
      state.roomPrefModal.mode = m;
      render();
      break;
    }

    case 'rm2-pref-set-type': {
      if (!state.roomPrefModal) return;
      state.roomPrefModal.roomTypePref = target.getAttribute('data-rt') || '';
      render();
      break;
    }

    case 'rm2-pref-toggle-partner': {
      if (!state.roomPrefModal) return;
      const pid = target.getAttribute('data-gid') || '';
      if (!pid) return;
      const cur = Array.isArray(state.roomPrefModal.partnerIds) ? [...state.roomPrefModal.partnerIds] : [];
      const idx = cur.indexOf(pid);
      if (idx >= 0) cur.splice(idx, 1);
      else cur.push(pid);
      state.roomPrefModal.partnerIds = cur;
      state.roomPrefModal.mode = 'paired';
      render();
      break;
    }

    case 'rm2-save-pref-modal': {
      const tid = target.getAttribute('data-id');
      const gid = target.getAttribute('data-gid');
      const pm = state.roomPrefModal;
      if (!tid || !gid || !pm) return;
      const mode = pm.mode || 'default';
      const partnerIds = Array.isArray(pm.partnerIds) ? pm.partnerIds : [];
      if (mode === 'paired' && partnerIds.length === 0) {
        showToast('请至少选择 1 位同住人员', 'alert');
        return;
      }
      const payload = {
        guest_id: gid,
        mode,
        room_type_pref: pm.roomTypePref || '',
      };
      if (mode === 'paired') {
        payload.guest_ids = [gid, ...partnerIds];
      } else if (mode === 'default') {
        payload.unbind = true;
      }
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'set_room_pref',
          payload,
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        state.roomPrefModal = null;
        const lbl = mode === 'solo' ? '已设为必须单住' : (mode === 'paired' ? `已绑定 ${partnerIds.length + 1} 人同住` : '已更新住宿偏好');
        showToast(pm.roomTypePref ? `${lbl}（偏好${pm.roomTypePref}）` : lbl, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '保存住宿偏好失败', 'alert');
      }
      break;
    }

    case 'rm2-reset-pref-modal': {
      const tid = target.getAttribute('data-id');
      const gid = target.getAttribute('data-gid');
      if (!tid || !gid) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'set_room_pref',
          payload: { guest_id: gid, mode: 'default', room_type_pref: '', unbind: true },
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        state.roomPrefModal = null;
        showToast('已恢复默认（可拼房）', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '重置偏好失败', 'alert');
      }
      break;
    }

    case 'rm2-unassign-hotel-guest': {
      const tid = target.getAttribute('data-id');
      const gid = target.getAttribute('data-gid') || '';
      const gname = target.getAttribute('data-gname') || '';
      if (!tid || !gid) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'assign_guests_hotel',
          payload: { hotel_id: '', guest_ids: [gid] },
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        showToast(`已将${gname ? `「${gname}」` : '该人员'}退回「未分店」池`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '退回未分店失败', 'alert');
      }
      break;
    }

    case 'rm2-unassign-hotel-batch': {
      const tid = target.getAttribute('data-id');
      if (!tid) return;
      const visibleIds = Array.from(document.querySelectorAll('.rm2-pool-list [data-rm2-drag-guest]'))
        .map((el) => el.getAttribute('data-rm2-drag-guest'))
        .filter(Boolean);
      if (visibleIds.length === 0) {
        showToast('当前待分池暂无可退回人员', 'alert');
        return;
      }
      if (!window.confirm(`确定将当前可见的 ${visibleIds.length} 人退回「未分店」池吗？`)) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'assign_guests_hotel',
          payload: { hotel_id: '', guest_ids: visibleIds },
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        showToast(`已将 ${visibleIds.length} 人退回「未分店」池`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '批量退回未分店失败', 'alert');
      }
      break;
    }

    case 'rm2-unassign-hotel-all': {
      const tid = target.getAttribute('data-id');
      const hid = target.getAttribute('data-hid') || '';
      const hname = target.getAttribute('data-hname') || '本酒店';
      const board = state.logisticsBoards?.[tid];
      if (!tid || !hid || !board) return;
      const gids = (board.guests || [])
        .filter((g) => !g.archived && String(g.assigned_hotel_id || '').trim() === hid)
        .map((g) => g.guest_id)
        .filter(Boolean);
      state.roomMoreMenuOpen = false;
      if (gids.length === 0) {
        showToast('本酒店当前没有归属人员', 'alert');
        render();
        return;
      }
      if (!window.confirm(`确定将「${hname}」名下全部 ${gids.length} 人退回「未分店」池吗？（未封账日的排房将同步释放，已封账日保留）`)) {
        render();
        return;
      }
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'assign_guests_hotel',
          payload: { hotel_id: '', guest_ids: gids },
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        showToast(`已将「${hname}」${gids.length} 人退回「未分店」池`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '退回未分店失败', 'alert');
      }
      break;
    }

    case 'rm2-transfer-guest-hotel': {
      const tid = target.getAttribute('data-id');
      const gid = target.getAttribute('data-gid') || '';
      const hid = target.getAttribute('data-hid') || '';
      const day = target.getAttribute('data-day') || '';
      if (!tid || !gid || !hid) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'transfer_guest_hotel',
          payload: { guest_id: gid, hotel_id: hid, from_day: day },
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        const ar = sc?.action_result || {};
        const hName = ar.hotel_name || '当前酒店';
        showToast(
          ar.mode === 'transfer' && day
            ? `已自 ${day.slice(5)} 起转入「${hName}」（此前住宿已保留）`
            : `已归入「${hName}」池`,
          'check',
        );
        render();
      } catch (err) {
        showToast(err?.message || '跨店调入失败', 'alert');
      }
      break;
    }

    case 'rm2-rough-assign': {
      const tid = target.getAttribute('data-id');
      const hid = target.getAttribute('data-hid') || '';
      const board = state.logisticsBoards?.[tid];
      if (!tid || !board) return;
      const tlDays = Array.isArray(board.timeline_days) && board.timeline_days.length ? board.timeline_days : [];
      const closedSet = new Set(Array.isArray(board.closed_days) ? board.closed_days : []);
      const defaultDay = tlDays.find((d) => !closedSet.has(d)) || tlDays[0] || '';
      const selDay = state.roomSelectedDayByTask?.[tid] && tlDays.includes(state.roomSelectedDayByTask[tid])
        ? state.roomSelectedDayByTask[tid]
        : defaultDay;
      if (selDay && closedSet.has(selDay)) {
        showToast(`${selDay.slice(5)} 已封账锁定，不可粗排`, 'alert');
        return;
      }
      const guestIdSet = new Set();
      document.querySelectorAll('.rm2-pool-list [data-rm2-drag-guest]').forEach((el) => {
        const grpRaw = el.getAttribute('data-rm2-group-guests') || '';
        if (grpRaw) {
          grpRaw.split(',').map((s) => s.trim()).filter(Boolean).forEach((id) => guestIdSet.add(id));
        } else {
          const gid = (el.getAttribute('data-rm2-drag-guest') || '').trim();
          if (gid) guestIdSet.add(gid);
        }
      });
      const guestIds = Array.from(guestIdSet);
      if (guestIds.length === 0) {
        showToast('本店当前待分池中暂无可排人员', 'alert');
        return;
      }
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'rough_assign',
          payload: { hotel_id: hid, guest_ids: guestIds, ...(selDay ? { day: selDay } : {}) },
        });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        const ar = sc?.action_result || {};
        const placedCnt = Number(ar.placed || 0);
        const contCnt = Number(ar.continued || 0);
        const newCnt = Math.max(0, placedCnt - contCnt);
        const remCnt = Number(ar.remaining || 0);
        const genderBlocked = Number(ar.gender_blocked || 0);
        const lockedSkipped = Number(ar.locked_skipped || 0);
        const placedDesc = contCnt > 0
          ? (newCnt > 0 ? `原房续住 ${contCnt} 人 · 新排 ${newCnt} 人` : `原房续住 ${contCnt} 人`)
          : `粗排 ${placedCnt} 人`;
        if (placedCnt > 0 && remCnt === 0) {
          showToast(`已完成：${placedDesc}`, 'check');
        } else if (placedCnt > 0 && remCnt > 0) {
          const reason = genderBlocked > 0
            ? `其中 ${genderBlocked} 人因当前仅剩异性空床未排入（严禁异性混住）`
            : (lockedSkipped > 0 ? `已跳过 ${lockedSkipped} 间锁定房` : '空床已满');
          showToast(`${placedDesc}，剩余 ${remCnt} 人未排入（${reason}）`, 'check');
        } else if (genderBlocked > 0) {
          showToast(`当前酒店仅剩异性空床，${genderBlocked} 人未排入（严禁异性混住）`, 'alert');
        } else {
          showToast(lockedSkipped > 0 ? `当前酒店已无可用空床（已跳过 ${lockedSkipped} 间锁定房）` : '当前酒店已无可用空床', 'alert');
        }
        render();
      } catch (err) {
        showToast(err?.message || '自动粗排失败', 'alert');
      }
      break;
    }

    case 'rm2-open-hotel-modal': {
      state.roomMoreMenuOpen = false;
      const tid = target.getAttribute('data-id');
      const mode = target.getAttribute('data-mode') || 'add';
      const hid = target.getAttribute('data-hid') || '';
      const board = state.logisticsBoards?.[tid];
      if (!tid || !board) return;
      if (mode === 'add') {
        state.hotelConfigModal = {
          taskId: tid,
          mode: 'add',
          hotelId: '',
          confirmDelete: false,
          name: '',
          active_from: '',
          active_to: '',
          types: [
            { id: '', name: '套房', cap: 1, count: 1, unit_price: 880 },
            { id: '', name: '大床房', cap: 1, count: 10, unit_price: 420 },
            { id: '', name: '标间', cap: 2, count: 10, unit_price: 380 },
          ],
        };
      } else {
        const cfg = getEffectiveHotels(board);
        const h = cfg.find((x) => x.id === hid);
        const hRooms = (board.rooms || []).filter((r) => (r.hotel_id ? r.hotel_id === hid : (r.hotel_name || '主酒店') === h?.name));
        state.hotelConfigModal = {
          taskId: tid,
          mode: 'edit',
          hotelId: hid,
          confirmDelete: false,
          name: h?.name || '主酒店',
          active_from: h?.active_from || '',
          active_to: h?.active_to || '',
          types: (h?.roomTypes || []).map((t) => ({
            id: t.id,
            name: t.name,
            cap: t.cap,
            count: hRooms.filter((r) => (r.room_type_id ? r.room_type_id === t.id : r.room_type === t.name)).length || t.count || 1,
            unit_price: t.unit_price || 0,
          })),
        };
      }
      render();
      break;
    }

    case 'rm2-close-hotel-modal': {
      state.hotelConfigModal = null;
      render();
      break;
    }

    case 'rm2-hm-add-type': {
      if (state.hotelConfigModal) {
        state.hotelConfigModal.types.push({ id: '', name: '三人间', cap: 3, count: 2, unit_price: 500 });
        render();
      }
      break;
    }

    case 'rm2-hm-del-type': {
      const idx = Number(target.getAttribute('data-idx'));
      if (state.hotelConfigModal && state.hotelConfigModal.types.length > 1) {
        state.hotelConfigModal.types.splice(idx, 1);
        render();
      }
      break;
    }

    case 'rm2-hm-arm-del': {
      if (state.hotelConfigModal) {
        state.hotelConfigModal.confirmDelete = true;
        render();
      }
      break;
    }

    case 'rm2-hm-confirm-del': {
      const tid = target.getAttribute('data-id');
      const hm = state.hotelConfigModal;
      const board = state.logisticsBoards?.[tid];
      if (!tid || !hm || !board) return;
      const nextCfg = getEffectiveHotels(board).filter((h) => h.id !== hm.hotelId);
      try {
        const res = await callAppTool('app_save_hotels_config', { task_id: tid, hotels_config: nextCfg, sync_rooms: true });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        state.hotelConfigModal = null;
        state.roomSelectedByTask[tid] = '';
        showToast('已删除该酒店，原入住人员已退回待分房', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '删除酒店失败', 'alert');
      }
      break;
    }

    case 'rm2-hm-save': {
      const tid = target.getAttribute('data-id');
      const hm = state.hotelConfigModal;
      const board = state.logisticsBoards?.[tid];
      if (!tid || !hm || !board) return;
      const hName = (hm.name || '').trim();
      if (!hName) { showToast('请输入酒店名称', 'alert'); return; }
      const existingCfg = JSON.parse(JSON.stringify(getEffectiveHotels(board)));
      let afVal = String(hm.active_from || '').trim();
      let atVal = String(hm.active_to || '').trim();
      if (afVal && atVal && afVal > atVal) [afVal, atVal] = [atVal, afVal];
      let nextHotelId = hm.hotelId;
      if (hm.mode === 'add') {
        nextHotelId = `h_${Date.now()}`;
        existingCfg.push({
          id: nextHotelId,
          name: hName,
          billing_mode: 'room_nights',
          nights: 1,
          discount: 1.0,
          active_from: afVal,
          active_to: atVal,
          roomTypes: hm.types.map((t, i) => ({
            id: `${nextHotelId}_rt_${i + 1}`,
            name: (t.name || '标间').trim(),
            cap: Math.max(1, Number(t.cap) || 1),
            count: Math.max(1, Number(t.count) || 1),
            unit_price: Math.max(0, Number(t.unit_price) || 0),
            order: i + 1,
          })),
        });
      } else {
        const tgt = existingCfg.find((h) => h.id === hm.hotelId);
        if (tgt) {
          tgt.name = hName;
          tgt.active_from = afVal;
          tgt.active_to = atVal;
          tgt.roomTypes = hm.types.map((t, i) => ({
            id: t.id || `${tgt.id}_rt_${Date.now()}_${i}`,
            name: (t.name || '标间').trim(),
            cap: Math.max(1, Number(t.cap) || 1),
            count: Math.max(1, Number(t.count) || 1),
            unit_price: Math.max(0, Number(t.unit_price) || 0),
            order: i + 1,
          }));
        }
      }
      try {
        const res = await callAppTool('app_save_hotels_config', { task_id: tid, hotels_config: existingCfg, sync_rooms: true });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        state.roomActiveHotelByTask[tid] = nextHotelId;
        state.hotelConfigModal = null;
        showToast(`已保存「${hName}」酒店配置`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '保存酒店配置失败', 'alert');
      }
      break;
    }

    case 'rm2-open-fee-modal': {
      state.roomMoreMenuOpen = false;
      const tid = target.getAttribute('data-id');
      const hid = target.getAttribute('data-hid');
      const board = state.logisticsBoards?.[tid];
      const h = getEffectiveHotels(board).find((x) => x.id === hid);
      if (!tid || !hid) return;
      state.roomFeeModal = {
        taskId: tid,
        hotelId: hid,
        billing_mode: (!h?.billing_mode || h.billing_mode === 'checked_in') ? 'room_nights' : h.billing_mode,
        discount: h?.discount || 1.0,
      };
      render();
      break;
    }

    case 'rm2-close-fee-modal': {
      state.roomFeeModal = null;
      render();
      break;
    }

    case 'rm2-save-fee-settings': {
      const tid = target.getAttribute('data-id');
      const fm = state.roomFeeModal;
      const board = state.logisticsBoards?.[tid];
      if (!tid || !fm || !board) return;
      const cfg = JSON.parse(JSON.stringify(getEffectiveHotels(board)));
      const h = cfg.find((x) => x.id === fm.hotelId);
      if (h) {
        h.billing_mode = fm.billing_mode || 'room_nights';
        h.discount = Math.max(0.1, Math.min(1, Number(fm.discount || 1)));
      }
      try {
        const res = await callAppTool('app_save_hotels_config', { task_id: tid, hotels_config: cfg, sync_rooms: false });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        state.roomFeeModal = null;
        showToast('已保存房费核算口径', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '保存失败', 'alert');
      }
      break;
    }

    case 'auto-assign-logistics': {
      const tid = target.getAttribute('data-id');
      const kind = target.getAttribute('data-kind') || 'rooms';
      if (!tid) return;
      try {
        const res = await callAppTool('app_auto_assign_logistics', { task_id: tid, kind });
        const sc = res?.structuredContent;
        if (sc?.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
        const ar = sc?.assign_result || {};
        showToast(kind === 'rooms'
          ? `规则已粗排 ${ar.assigned_guests || 0} 人至 ${ar.created_rooms || 0} 间（已保护人工锁定项）`
          : `规则已粗排 ${ar.assigned_guests || 0} 人至 ${ar.created_tables || 0} 桌（已保护人工锁定项）`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '规则粗排失败', 'alert');
      }
      break;
    }

    case 'export-logistics-excel': {
      state.logisticsDataMenuOpen = false;
      const tid = target.getAttribute('data-id');
      const kind = target.getAttribute('data-kind') || 'all';
      if (!tid) return;
      if (state.isStandaloneWeb) {
        try { await downloadBrowserFile('/api/download/export?' + new URLSearchParams({ task_id: tid, kind })); }
        catch (err) { showToast(err.message, 'alert'); }
        state.logisticsExportMenuOpen = false; render();
        break;
      }
      try {
        const res = await callAppTool('app_export_logistics_excel', { task_id: tid, kind });
        const paths = res?.structuredContent?.exported_paths || [];
        state.logisticsExportMenuOpen = false; render(); showToast(`已导出 ${paths.length} 份保障表格至「保障导出」目录`, 'check');
      } catch (err) {
        showToast(err?.message || '导出表格失败', 'alert');
      }
      break;
    }

    case 'set-logistics-dir': {
      const tid = target.getAttribute('data-id');
      const dir = target.getAttribute('data-dir') || 'arrival';
      if (!tid) return;
      state.logisticsTripsDir[tid] = dir;
      state.logisticsDateFilter[tid] = '';
      state.logisticsPage[tid] = 1;
      render();
      break;
    }

    case 'set-logistics-page': {
      const tid = target.getAttribute('data-id');
      const pg = Math.max(1, Number(target.getAttribute('data-page') || 1));
      if (!tid) return;
      state.logisticsPage[tid] = pg;
      render();
      break;
    }

    case 'dispatch-logistics-note': {
      const tid = target.getAttribute('data-id');
      const tab = target.getAttribute('data-tab') || 'trips';
      if (!tid) return;
      const key = `${tid}:${tab}`;
      const text = (state.logisticsNoteDrafts?.[key] || '').trim();
      const staged = state.drafts.projectStagedFiles?.[tid] || [];
      if (!text && staged.length === 0) {
        showToast('请先输入说明或添加截图/表格', 'alert');
        return;
      }
      try {
        const res = await callAppTool('app_dispatch_logistics_note', {
          task_id: tid,
          focus_tab: tab,
          text,
          staged_files: staged,
        });
        state.logisticsNoteDrafts[key] = '';
        state.drafts.projectStagedFiles[tid] = [];
        const sc = res?.structuredContent;
        if (sc?.rung_online) {
          showToast('已发往专属会话整理入库', 'bell');
        } else if (sc?.dispatch_prompt) {
          await copyText(sc.dispatch_prompt, '专属会话离线，已复制整理指令');
        }
        render();
      } catch (err) {
        showToast(err?.message || '发送失败', 'alert');
      }
      break;
    }

    case 'set-logistics-filter': {
      const tid = target.getAttribute('data-id');
      const flt = target.getAttribute('data-filter') || 'all';
      if (!tid) return;
      state.logisticsFilter = state.logisticsFilter || {};
      state.logisticsFilter[tid] = flt;
      state.logisticsPage[tid] = 1;
      render();
      break;
    }

    case 'toggle-logistics-colors': {
      state.logisticsColorOpen = !state.logisticsColorOpen;
      render();
      break;
    }

    case 'copy-transfer-notice': {
      const text = target.getAttribute('data-text') || '';
      if (text) await copyText(text, '已复制接送通知文案，可直接发微信群');
      break;
    }

    case 'unlock-field': {
      const tid = target.getAttribute('data-task-id');
      const entity = target.getAttribute('data-entity');
      const field = target.getAttribute('data-field');
      if (!tid || !entity || !field) return;
      try {
        await callAppTool('app_unlock_field', { task_id: tid, entity_key: entity, field });
        showToast(`已解锁「${entity} · ${field}」`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '解锁失败', 'alert');
      }
      break;
    }

    case 'detect-stage-columns': {
      const id = target.getAttribute('data-id');
      if (!id) return;
      try {
        const res = await callAppTool('app_detect_stage_columns', { task_id: id });
        const det = res?.structuredContent?.detected_stage_columns;
        if (det?.stage_columns && state.configDrafts[id]) {
          state.configDrafts[id].stage_columns = {
            L1: [...(det.stage_columns.L1 || [])],
            L2: [...(det.stage_columns.L2 || [])],
            L3: [...(det.stage_columns.L3 || [])],
            check: [...(det.stage_columns.check || [])],
            ignore: [...(det.stage_columns.ignore || [])],
          };
        }
        showToast(`已自动识别 ${(det?.headers || []).length} 列并按阶段归属`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '识别主表表头失败', 'alert');
      }
      break;
    }

    case 'save-project-config': {
      const id = target.getAttribute('data-id');
      if (id) await handleSaveProjectConfig(id);
      break;
    }

    case 'ask-delete-task':
      state.confirmDeleteTaskId = target.getAttribute('data-id') || '';
      render();
      break;

    case 'cancel-delete-task':
      state.confirmDeleteTaskId = '';
      render();
      break;

    case 'confirm-delete-task':
    case 'delete-task': {
      const id = target.getAttribute('data-id');
      state.quickMenuTaskId = '';
      state.confirmDeleteTaskId = '';
      try {
        await callAppTool('app_delete_task', { task_id: id });
        if (state.drawerTaskId === id) {
          state.drawerOpen = false;
          state.drawerTaskId = '';
        }
        showToast('已删除', 'trash');
        render();
      } catch (err) {
        showToast(err?.message || '删除失败', 'alert');
      }
      break;
    }

    /* Running Cancel */
    case 'cancel-running': {
      const id = target.getAttribute('data-id');
      try {
        await callAppTool('app_cancel_running', { task_id: id });
        showToast('已中止运行', 'stop');
        render();
      } catch (err) {
        showToast(err?.message || '中止失败', 'alert');
      }
      break;
    }

    /* Local Path Open */
    case 'open-local-path': {
      const p = target.getAttribute('data-path') || '';
      const reveal = target.getAttribute('data-reveal') === '1';
      if (!p) return;
      try {
        if (state.isStandaloneWeb) {
          const project = state.tasks.find(t => t.workspace_dir === p);
          const url = project ? '/api/download/project?task_id=' + encodeURIComponent(project.id) : '/api/download/file?path=' + encodeURIComponent(p);
          await downloadBrowserFile(url); break;
        }
        await callAppTool('app_open_local_path', { path: p, reveal });
      } catch (err) {
        showToast(err?.message || '无法打开本地路径', 'alert');
      }
      break;
    }

    /* Todo / 载物随笔 Actions */
    case 'set-todo-tab':
      state.todoTab = target.getAttribute('data-tab') || 'active';
      state.todoExpandedId = '';
      state.todoEditDraft = null;
      render();
      break;

    case 'set-suibi-filter':
      state.todoFilter = target.getAttribute('data-filter') || 'all';
      render();
      break;

    case 'set-suibi-new-type':
      state.todoNewType = target.getAttribute('data-type') || 'todo';
      render();
      break;

    case 'toggle-suibi-remind-pop':
      state.todoRemindPopoverOpen = !state.todoRemindPopoverOpen;
      render();
      break;

    case 'pick-remind-preset': {
      const preset = target.getAttribute('data-preset') || '';
      const val = computeRemindPresetIso(preset);
      if (val) {
        state.todoNewRemindAt = val;
        state.todoRemindPopoverOpen = false;
        render();
      }
      break;
    }

    case 'clear-suibi-new-remind':
      state.todoNewRemindAt = '';
      render();
      break;

    case 'create-todo':
      await handleCreateSuibi();
      break;

    case 'suibi-expand': {
      if (ev.target?.closest?.('button, input, textarea, select, a')) return;
      const id = target.getAttribute('data-id') || '';
      const t = getTask(id);
      if (!t || t.status === 'done') return;
      if (state.todoExpandedId && state.todoExpandedId !== id) {
        await flushSuibiAutoSave({ rerender: false });
      }
      suibiDirty = false;
      state.todoExpandedId = id;
      state.todoEditDraft = {
        id: t.id,
        title: t.title || '',
        body: t.body || '',
        item_type: t.item_type || ((Array.isArray(t.links) && t.links.length > 0) ? 'link' : 'todo'),
        remind_at: t.remind_at || '',
        pinned: Boolean(t.pinned),
      };
      render();
      break;
    }

    case 'suibi-collapse-check':
      if (ev.target?.closest?.('button, input, textarea, select, a, label')) return;
      await collapseSuibiEditor({ rerender: true });
      break;

    case 'suibi-collapse':
      await collapseSuibiEditor({ rerender: true });
      break;

    case 'suibi-edit-type': {
      const tp = target.getAttribute('data-type') || 'todo';
      if (state.todoEditDraft) {
        state.todoEditDraft.item_type = tp;
        suibiDirty = true;
        await flushSuibiAutoSave({ rerender: true });
      }
      break;
    }

    case 'suibi-edit-pin': {
      if (state.todoEditDraft) {
        state.todoEditDraft.pinned = !state.todoEditDraft.pinned;
        suibiDirty = true;
        await flushSuibiAutoSave({ rerender: true });
      }
      break;
    }

    case 'suibi-edit-clear-remind': {
      if (state.todoEditDraft) {
        state.todoEditDraft.remind_at = '';
        suibiDirty = true;
        await flushSuibiAutoSave({ rerender: true });
      }
      break;
    }

    case 'suibi-toggle-pin': {
      const id = target.getAttribute('data-id') || '';
      const t = getTask(id);
      if (!t) return;
      try {
        await callAppTool('app_update_task_meta', { task_id: id, pinned: !t.pinned });
        showToast(t.pinned ? '已取消置顶' : '已置顶到顶部', 'pin');
        render();
      } catch (err) {
        showToast(err?.message || '操作失败', 'alert');
      }
      break;
    }

    case 'suibi-copy': {
      const id = target.getAttribute('data-id') || '';
      const t = getTask(id);
      if (!t) return;
      await copyText(buildDiscussionPreview(t), '已复制全文与链接');
      break;
    }

    case 'open-external-url': {
      const url = target.getAttribute('data-url') || '';
      if (!url || !/^https?:\/\//i.test(url)) return;
      if (state.isStandaloneWeb) {
        window.open(url, '_blank', 'noopener,noreferrer');
        break;
      }
      try {
        await callAppTool('app_open_external_url', { url });
        showToast('已在默认浏览器中打开链接', 'external');
      } catch (err) {
        await copyText(url, '未能直接唤起浏览器，已复制链接');
      }
      break;
    }

    case 'snooze-reminder': {
      const id = target.getAttribute('data-id') || '';
      const mins = Number(target.getAttribute('data-mins') || 15);
      try {
        await callAppTool('app_snooze_reminder', { task_id: id, minutes: mins });
        showToast(`已推迟 ${mins} 分钟后再次弹窗提醒`, 'clock');
        render();
      } catch (err) {
        showToast(err?.message || '推迟失败', 'alert');
      }
      break;
    }

    case 'dismiss-reminder': {
      const id = target.getAttribute('data-id') || '';
      try {
        await callAppTool('app_dismiss_reminder', { task_id: id });
        render();
      } catch (err) {
        showToast(err?.message || '操作失败', 'alert');
      }
      break;
    }

    case 'test-reminder-toast': {
      if (state.isStandaloneWeb) {
        if (!('Notification' in window)) { showToast('当前浏览器不支持通知，页面内提醒仍可用', 'alert'); break; }
        const permission = await Notification.requestPermission();
        if (permission === 'granted') new Notification('载物随笔 · 提醒测试', { body: '页面打开时可接收浏览器提醒' });
        else showToast('请在浏览器站点设置中允许通知', 'alert');
        break;
      }
      try {
        const res = await callAppTool('app_test_reminder_toast', {});
        const sc = res?.structuredContent || {};
        if (sc.ok) {
          showToast('已发送 Windows 右下角系统通知，请留意屏幕右下角', 'bell');
        } else {
          showToast(sc.error || '发送系统通知失败，请检查 Windows 专注助手/通知权限', 'alert');
        }
      } catch (err) {
        showToast(err?.message || '测试提醒失败', 'alert');
      }
      break;
    }

    case 'toggle-todo-done': {
      const id = target.getAttribute('data-id');
      try {
        await callAppTool('app_toggle_done', { task_id: id });
        render();
      } catch (err) {
        showToast(err?.message || '更新失败', 'alert');
      }
      break;
    }

    case 'edit-todo-due':
      state.todoDueEditingId = target.getAttribute('data-id') || '';
      render();
      break;

    case 'open-handoff': {
      const tid = target.getAttribute('data-id') || '';
      const todo = getTask(tid);
      state.handoffTodoId = tid;
      const itype = String(todo?.item_type || '').toLowerCase();
      state.handoffTargetId = (itype === 'idea' || itype === 'link' || itype === 'note') ? '__chat__' : '__quick__';
      state.modal = 'handoff';
      render();
      break;
    }

    case 'pick-handoff-target':
      state.handoffTargetId = target.value || '__chat__';
      break;

    case 'confirm-handoff': {
      const todo = getTask(state.handoffTodoId);
      if (!todo) return;
      const targetId = state.handoffTargetId;
      const fullText = buildDiscussionPreview(todo);
      state.modal = null;
      if (targetId === '__chat__') {
        render();
        showToast('正在创建新的 AI 讨论会话…', 'messageCircle');
        try {
          const res = await callAppTool('app_spawn_ai_discussion', {
            task_id: todo.id,
            model: 'gemini-4-hydrogen-high',
          });
          const sr = res?.structuredContent?.spawn_result || {};
          if (sr.ok) {
            showToast(`已新开 AI 讨论会话「${sr.title || '载物随笔讨论'}」`, 'check');
          } else {
            await copyText(sr.fallback_prompt || fullText, `${sr.error || '已复制讨论开场白'}（新建对话后粘贴即可）`);
          }
          render();
        } catch (err) {
          await copyText(fullText, '已复制讨论内容，可在新对话粘贴探讨');
        }
      } else if (targetId === '__quick__') {
        state.drafts.quickText = todo.body || todo.links?.length ? fullText : todo.title;
        state.drafts.quickLinkedTodoId = todo.id;
        state.drafts.quickLinkedTodoTitle = todo.title;
        state.activeView = 'quick';
        showToast('已填入快捷处理输入框，补好要求或文件后派发即可', 'arrowRight');
        render();
      } else {
        const cur = state.drafts.projectNoteDrafts[targetId] || '';
        const appendTxt = todo.body || todo.links?.length ? fullText : todo.title;
        state.drafts.projectNoteDrafts[targetId] = cur ? `${cur}\n${appendTxt}` : appendTxt;
        state.activeView = 'project';
        state.activeProjectId = targetId;
        showToast('已填入长期项目说明框', 'arrowRight');
        render();
      }
      break;
    }

    /* Settings & Optimizer */
    case 'toggle-opt-sys-prompt':
      state.settingsForm.show_sys_prompt = !state.settingsForm.show_sys_prompt;
      render();
      break;

    case 'reset-opt-sys-prompt':
      state.settingsForm.system_prompt = state.promptOptimizer.default_system_prompt || '';
      showToast('已恢复默认意图优化规则（点保存后生效）', 'rotateCcw');
      render();
      break;

    case 'test-optimizer-conn': {
      syncSettingsFormFromDom();
      const sf = state.settingsForm;
      const slot = target.getAttribute('data-slot') === 'fallback' ? 'fallback' : 'primary';
      if (slot === 'fallback') {
        sf.testingFallback = true;
        sf.fallbackTestResult = null;
      } else {
        sf.testing = true;
        sf.testResult = null;
      }
      render();
      try {
        const res = await callAppTool('app_test_optimizer_connection', {
          base_url: (slot === 'fallback' ? String(sf.fallback_base_url || '') : String(sf.base_url || '')).trim(),
          api_key: (slot === 'fallback' ? String(sf.fallback_api_key || '') : String(sf.api_key || '')).trim(),
          model: (slot === 'fallback' ? String(sf.fallback_model || sf.model || '') : String(sf.model || '')).trim(),
          slot,
        });
        const sc = res?.structuredContent || { ok: false, error: '未收到响应' };
        if (sc.circuit_status) state.promptOptimizer.circuit_status = sc.circuit_status;
        if (slot === 'fallback') sf.fallbackTestResult = sc;
        else sf.testResult = sc;
      } catch (err) {
        const errObj = { ok: false, error: err?.message || '连接异常' };
        if (slot === 'fallback') sf.fallbackTestResult = errObj;
        else sf.testResult = errObj;
      } finally {
        if (slot === 'fallback') sf.testingFallback = false;
        else sf.testing = false;
        render();
      }
      break;
    }

    case 'refresh-agent-eval': {
      const sf = state.settingsForm;
      sf.agentEvalOpen = true;
      sf.agentEvalLoading = true;
      sf.agentEvalError = '';
      render();
      try {
        const resp = await fetch('/api/ops/agent-eval?days=7&limit=200', { credentials: 'same-origin' });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || data.error) {
          sf.agentEvalError = data.error || '加载体检数据失败';
        } else {
          sf.agentEval = data.scorecard || null;
        }
      } catch (err) {
        sf.agentEvalError = err?.message || '网络请求失败';
      } finally {
        sf.agentEvalLoading = false;
        render();
      }
      break;
    }

    case 'export-agent-traces': {
      const a = document.createElement('a');
      a.href = '/api/ops/agent-traces?days=7&limit=500&format=jsonl';
      a.download = 'agent_traces.jsonl';
      document.body.appendChild(a);
      a.click();
      a.remove();
      showToast('正在下载近 7 天 Agent 诊断日志（已脱敏）', 'check');
      break;
    }

    case 'probe-llm-failover': {
      const sf = state.settingsForm;
      const slot = target.getAttribute('data-slot') === 'fallback' ? 'fallback' : 'primary';
      sf.probing = true;
      render();
      try {
        const res = await callAppTool('app_probe_llm_failover', { slot });
        const sc = res?.structuredContent || {};
        if (sc.prompt_optimizer) state.promptOptimizer = sc.prompt_optimizer;
        const pr = sc.probe || {};
        if (pr.ok) {
          showToast(`${slot === 'primary' ? '主线路' : '备用线路'}探测通过，已恢复正常`, 'check');
        } else {
          showToast(`探测仍未通过：${pr.error || '上游异常'}，继续沿用备用线路`, 'alert');
        }
      } catch (err) {
        showToast(err?.message || '探测失败', 'alert');
      } finally {
        sf.probing = false;
        render();
      }
      break;
    }

    case 'test-web-search-conn': {
      syncSettingsFormFromDom();
      const sf = state.settingsForm;
      sf.testingWebSearch = true;
      sf.webSearchTestResult = null;
      render();
      try {
        const res = await callAppTool('app_test_web_search', {
          mode: String(sf.web_search_mode || 'auto').trim(),
          tavily_api_key: String(sf.tavily_api_key || '').trim(),
          searxng_url: String(sf.searxng_url ?? '').trim(),
        });
        sf.webSearchTestResult = res?.structuredContent || { ok: false, error: '未收到响应' };
      } catch (err) {
        sf.webSearchTestResult = { ok: false, error: err?.message || '连接异常' };
      } finally {
        sf.testingWebSearch = false;
        render();
      }
      break;
    }

    case 'save-optimizer-settings': {
      syncSettingsFormFromDom();
      const sf = state.settingsForm;
      const defaultSys = (state.promptOptimizer.default_system_prompt || '').trim();
      const draftSys = (sf.system_prompt || '').trim();
      const sysToSave = (!draftSys || draftSys === defaultSys) ? '' : draftSys;
      try {
        await callAppTool('app_save_optimizer_settings', {
          base_url: sf.base_url.trim(),
          api_key: sf.api_key.trim(),
          model: sf.model.trim() || 'gpt-4o-mini',
          fast_model: String(sf.fast_model || '').trim(),
          max_tool_steps: Math.max(1, Math.min(100, Number(sf.max_tool_steps || 30) || 30)),
          clear_api_key: Boolean(sf.clear_api_key),
          fallback_enabled: Boolean(sf.fallback_enabled),
          fallback_base_url: String(sf.fallback_base_url || '').trim(),
          fallback_api_key: String(sf.fallback_api_key || '').trim(),
          fallback_model: String(sf.fallback_model || '').trim(),
          fallback_fast_model: String(sf.fallback_fast_model || '').trim(),
          clear_fallback_api_key: Boolean(sf.clear_fallback_api_key),
          failover_cooldown_minutes: Math.max(1, Math.min(1440, Number(sf.failover_cooldown_minutes || 20) || 20)),
          system_prompt: sysToSave,
          web_search_mode: String(sf.web_search_mode || 'auto').trim(),
          tavily_api_key: String(sf.tavily_api_key || '').trim(),
          clear_tavily_api_key: Boolean(sf.clear_tavily_api_key),
          searxng_url: String(sf.searxng_url ?? '').trim(),
        });
        syncChatConfigFromOptimizer();
        if (state.isStandaloneWeb) await loadChatThreads();
        sf.api_key = '';
        sf.clear_api_key = false;
        sf.fallback_api_key = '';
        sf.clear_fallback_api_key = false;
        sf.tavily_api_key = '';
        sf.clear_tavily_api_key = false;
        sf.base_url = state.promptOptimizer.base_url || sf.base_url;
        sf.model = state.promptOptimizer.model || sf.model;
        sf.fast_model = state.promptOptimizer.fast_model || '';
        sf.max_tool_steps = Number(state.promptOptimizer.max_tool_steps || 30);
        sf.fallback_enabled = Boolean(state.promptOptimizer.fallback_enabled);
        sf.fallback_base_url = state.promptOptimizer.fallback_base_url || '';
        sf.fallback_model = state.promptOptimizer.fallback_model || '';
        sf.fallback_fast_model = state.promptOptimizer.fallback_fast_model || '';
        sf.failover_cooldown_minutes = Number(state.promptOptimizer.failover_cooldown_minutes || 20);
        sf.system_prompt = state.promptOptimizer.system_prompt || state.promptOptimizer.default_system_prompt || '';
        sf.web_search_mode = state.promptOptimizer.web_search_mode || 'auto';
        sf.searxng_url = state.promptOptimizer.searxng_url ?? 'http://127.0.0.1:8888';
        if (state.promptOptimizer.base_url && !state.promptOptimizer.has_api_key) {
          showToast('接口地址已保存，但尚未保存 API Key，请粘贴密钥后再保存', 'alert');
        } else {
          showToast('模型与主备故障转移配置已保存并生效', 'check');
        }
        render();
        loadChatThreads();
      } catch (err) {
        showToast(err?.message || '保存失败', 'alert');
      }
      break;
    }

    /* Templates */
    case 'edit-template': {
      const tpl = (state.templates || []).find((x) => x.id === target.getAttribute('data-id'));
      if (tpl) {
        state.tplForm = { id: tpl.id, name: tpl.name, content: tpl.content };
        render();
      }
      break;
    }

    case 'toggle-tpl-form':
      state.tplFormOpen = !state.tplFormOpen;
      if (!state.tplFormOpen) state.tplForm = { id: '', name: '', content: '' };
      render();
      break;

    case 'reset-template-form':
      state.tplFormOpen = false;
      state.tplForm = { id: '', name: '', content: '' };
      render();
      break;

    case 'save-template': {
      const tf = state.tplForm;
      try {
        await callAppTool('app_save_template', {
          name: tf.name.trim(),
          content: tf.content.trim(),
          template_id: tf.id || '',
        });
        state.tplFormOpen = false;
        state.tplForm = { id: '', name: '', content: '' };
        showToast('模板已保存', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '保存失败', 'alert');
      }
      break;
    }

    case 'delete-template': {
      try {
        await callAppTool('app_delete_template', { template_id: target.getAttribute('data-id') });
        showToast('模板已删除', 'trash');
        render();
      } catch (err) {
        showToast(err?.message || '删除失败', 'alert');
      }
      break;
    }

    /* Playbooks & Archive */
    case 'copy-distill':
      await copyText(state.distillInstruction, '已复制蒸馏沉淀指令，粘贴到对应成熟会话运行即可');
      break;

    case 'edit-playbook': {
      const pb = (state.playbooks || []).find((p) => p.id === target.getAttribute('data-id'));
      if (pb) {
        state.editingPlaybookId = pb.id;
        state.pbForm = {
          name: pb.name || '',
          template_path: pb.template_path || '',
          keywords: (pb.keywords || []).join(', '),
          guardrail: pb.guardrail || '',
          steps: (pb.steps || []).join('\n'),
        };
        render();
      }
      break;
    }

    case 'toggle-pb-form':
      state.pbFormOpen = !state.pbFormOpen;
      if (!state.pbFormOpen) { state.editingPlaybookId = ''; state.pbForm = { name: '', template_path: '', keywords: '', guardrail: '', steps: '' }; }
      render();
      break;

    case 'reset-playbook-form':
      state.pbFormOpen = false;
      state.editingPlaybookId = '';
      state.pbForm = { name: '', template_path: '', keywords: '', guardrail: '', steps: '' };
      render();
      break;

    case 'save-playbook': {
      const pf = state.pbForm;
      try {
        await callAppTool('app_save_playbook', {
          playbook_id: state.editingPlaybookId || null,
          name: pf.name.trim(),
          template_path: pf.template_path.trim(),
          keywords: pf.keywords.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
          guardrail: pf.guardrail.trim(),
          steps: pf.steps.split('\n').map((s) => s.trim()).filter(Boolean),
        });
        state.pbFormOpen = false;
        state.editingPlaybookId = '';
        state.pbForm = { name: '', template_path: '', keywords: '', guardrail: '', steps: '' };
        showToast('经验规范已保存', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '保存失败', 'alert');
      }
      break;
    }

    case 'ask-delete-playbook':
      state.confirmDeletePbId = target.getAttribute('data-id') || '';
      render();
      break;

    case 'confirm-delete-playbook': {
      try {
        await callAppTool('app_delete_playbook', { playbook_id: target.getAttribute('data-id') });
        state.confirmDeletePbId = '';
        showToast('经验已删除', 'trash');
        render();
      } catch (err) {
        showToast(err?.message || '删除失败', 'alert');
      }
      break;
    }

    case 'set-archive-tab':
      state.archiveTab = target.getAttribute('data-tab') || 'quick';
      render();
      break;

    case 'restore-archived': {
      const id = target.getAttribute('data-id');
      try {
        await callAppTool('app_set_task_status', { task_id: id, status: 'todo' });
        showToast('已恢复为进行中', 'rotateCcw');
        render();
      } catch (err) {
        showToast(err?.message || '恢复失败', 'alert');
      }
      break;
    }

    case 'archive-project': {
      const id = target.getAttribute('data-id');
      if (!id) break;
      try {
        await callAppTool('app_set_task_status', { task_id: id, status: 'done' });
        if (state.drawerOpen && state.drawerTaskId === id) {
          state.drawerOpen = false;
          state.drawerTaskId = '';
        }
        if (state.activeView === 'project' && state.activeProjectId === id) {
          const rest = getProjects();
          if (rest.length > 0) {
            state.activeProjectId = rest[0].id;
          } else {
            state.activeProjectId = '';
            state.activeView = 'quick';
          }
        }
        showToast('已归档（可在左下角归档库恢复）', 'archive');
        render();
      } catch (err) {
        showToast(err?.message || '归档失败', 'alert');
      }
      break;
    }
  }
});

/* IME Composition Guard */
document.addEventListener('compositionstart', () => {
  imeGuard.composing = true;
});

document.addEventListener('compositionend', (ev) => {
  imeGuard.composing = false;
  const el = ev.target;
  if (el && el.matches && el.matches('input[data-lg-search-id], input[data-rm2-search-id], #rm2PickerInput, #rm2PrefPartnerSearch, input[data-field="master-search"], input[data-field="master-col-filter-search"], input[data-field="meals-search"], input[data-field="transfer-search"], input[data-field="sheet-drawer-search"], input[data-field="todo-search"], input[data-flight-cache-search]')) {
    imeGuard.pendingRender = false;
    el.dispatchEvent(new Event('input', { bubbles: true }));
    return;
  }
  if (imeGuard.pendingRender) {
    imeGuard.pendingRender = false;
    if (!document.activeElement?.closest?.('.sb-card-editing, .suibi-composer')) {
      render();
    }
  }
  if (suibiDirty && state.todoEditDraft) {
    scheduleSuibiAutoSave();
  }
});

/* Non-disruptive Input Handlers (NEVER destroy focused inputs during typing) */
document.addEventListener('input', (ev) => {
  const el = ev.target;
  const field = el.getAttribute?.('data-field');

  if (field === 'quick-composer-text') {
    state.drafts.quickText = el.value;
    const btn = document.getElementById('quickSubmitBtn');
    if (btn) {
      const canSend = Boolean(el.value.trim()) || state.drafts.quickStagedFiles.length > 0;
      btn.classList.toggle('is-dim', !canSend);
    }
    return;
  }

  if (field === 'quick-tweak') {
    const id = el.getAttribute('data-id') || '';
    state.drafts.tweakDrafts[id] = el.value;
    const btn = document.querySelector(`[data-tweak-btn="${CSS.escape(id)}"]`);
    if (btn) btn.classList.toggle('active', Boolean(el.value.trim()));
    return;
  }

  if (field === 'project-append-text') {
    const id = el.getAttribute('data-id') || '';
    state.drafts.projectNoteDrafts[id] = el.value;
    const saveBtn = document.getElementById(`projSaveNoteBtn-${id}`);
    if (saveBtn) {
      const hasAny = Boolean(el.value.trim()) || (state.drafts.projectStagedFiles[id] || []).length > 0;
      saveBtn.classList.toggle('is-hidden', !hasAny);
    }
    return;
  }

  if (field === 'todo-new-text') {
    state.todoNewText = el.value;
    if (!state.todoNewType || state.todoNewType === 'todo' || state.todoNewType === 'link') {
      if (/https?:\/\/\S+/i.test(el.value)) {
        state.todoNewType = 'link';
      }
    }
    return;
  }

  if (field === 'suibi-edit-title' && state.todoEditDraft) {
    state.todoEditDraft.title = el.value;
    scheduleSuibiAutoSave();
    return;
  }

  if (field === 'suibi-edit-body' && state.todoEditDraft) {
    state.todoEditDraft.body = el.value;
    scheduleSuibiAutoSave();
    return;
  }

  if (field === 'todo-search') {
    state.todoSearch = el.value;
    if (!ev.isComposing && !imeGuard.composing) updateTodoListDom();
    return;
  }

  if (field === 'node-dept') {
    state.deptDrafts[el.getAttribute('data-node-id') || ''] = el.value;
    return;
  }

  const cfgTask = el.getAttribute?.('data-cfg-task');
  const cfgTblIdx = el.getAttribute?.('data-cfg-table-idx');
  const cfgTblField = el.getAttribute?.('data-cfg-table-field');
  if (cfgTask && cfgTblIdx !== null && cfgTblIdx !== '' && cfgTblField) {
    const cfg = ensureProjectConfigDraft(getTask(cfgTask));
    const idxNum = Number(cfgTblIdx);
    if (cfg && cfg.linked_tables?.[idxNum]) {
      cfg.linked_tables[idxNum][cfgTblField] = el.value;
    }
    return;
  }

  const cfgField = el.getAttribute?.('data-cfg-field');
  if (cfgTask && cfgField && el.type !== 'checkbox' && el.tagName !== 'SELECT') {
    const cfg = ensureProjectConfigDraft(getTask(cfgTask));
    if (cfg) {
      cfg[cfgField] = el.value;
      if (cfgField === 'rename_template' || cfgField === 'title') {
        const previewEl = document.querySelector('.rename-preview-line code');
        if (previewEl) previewEl.textContent = renderRenamePreviewLocal(cfg.rename_template, cfg.title);
      }
    }
    return;
  }

  const npField = el.getAttribute?.('data-np-field');
  if (npField && el.type !== 'checkbox' && el.tagName !== 'SELECT') {
    state.newProjectForm[npField] = el.value;
    if (npField === 'rename_template' || npField === 'title') {
      const previewEl = document.querySelector('.modal-card .rename-preview-line code');
      if (previewEl) {
        previewEl.textContent = renderRenamePreviewLocal(state.newProjectForm.rename_template, state.newProjectForm.title);
      }
    }
    return;
  }

  const setField = el.getAttribute?.('data-set-field');
  if (setField && el.type !== 'checkbox') {
    state.settingsForm[setField] = el.value;
    return;
  }

  const tplField = el.getAttribute?.('data-tpl-field');
  if (tplField) {
    state.tplForm[tplField] = el.value;
    return;
  }

  const pbField = el.getAttribute?.('data-pb-field');
  if (pbField) {
    state.pbForm[pbField] = el.value;
  }
});

async function uploadChatFiles(fileList) {
  const files = Array.from(fileList || []).filter(Boolean);
  if (!files.length) return;
  if (!Array.isArray(state.chat.attachments)) state.chat.attachments = [];
  const tid = state.chat.activeScope === 'project' ? (state.chat.activeProjectId || '') : '';
  const placeholders = files.map((file) => {
    const item = {
      _tempId: `att_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
      name: file.name || '未命名文件',
      size: file.size || 0,
      status: 'uploading',
      error: '',
    };
    state.chat.attachments.push(item);
    return { file, item };
  });
  // Immediately show files with spinning loader before network upload completes
  render();
  await Promise.all(placeholders.map(async ({ file, item }) => {
    try {
      const res = await uploadBrowserFile(file, 'stage', { task_id: tid });
      const staged = res.staged_file || {};
      const target = state.chat.attachments.find((a) => a && a._tempId === item._tempId);
      if (target) {
        target.stage_id = staged.stage_id || res.stage_id || '';
        target.path = staged.stage_path || res.path || '';
        target.ext = staged.ext || '';
        target.status = 'ready';
        target.error = '';
      }
    } catch (err) {
      const target = state.chat.attachments.find((a) => a && a._tempId === item._tempId);
      if (target) {
        target.status = 'error';
        target.error = err?.message || '上传失败';
      }
      showToast(`附件「${file.name}」上传失败：${err?.message || '网络异常'}`, 'alert');
    }
    render();
  }));
}

if (typeof document !== 'undefined' && !window.__zywooChatDropBound) {
  window.__zywooChatDropBound = true;
  let chatDragDepth = 0;
  const setChatDragUI = (active) => {
    const card = document.getElementById('chatComposerCard');
    if (card) card.classList.toggle('is-dragover', Boolean(active));
  };
  document.addEventListener('dragenter', (ev) => {
    if (state.activeView !== 'chat') return;
    if (!ev.dataTransfer || !Array.from(ev.dataTransfer.types || []).includes('Files')) return;
    ev.preventDefault();
    chatDragDepth += 1;
    setChatDragUI(true);
  });
  document.addEventListener('dragover', (ev) => {
    if (state.activeView !== 'chat') return;
    if (!ev.dataTransfer || !Array.from(ev.dataTransfer.types || []).includes('Files')) return;
    ev.preventDefault();
    ev.dataTransfer.dropEffect = 'copy';
  });
  document.addEventListener('dragleave', (ev) => {
    if (state.activeView !== 'chat') return;
    chatDragDepth = Math.max(0, chatDragDepth - 1);
    if (chatDragDepth === 0) setChatDragUI(false);
  });
  document.addEventListener('drop', (ev) => {
    if (state.activeView !== 'chat') return;
    const files = ev.dataTransfer?.files;
    if (!files || !files.length) return;
    ev.preventDefault();
    chatDragDepth = 0;
    setChatDragUI(false);
    uploadChatFiles(files);
  });
}

document.addEventListener('change', async (ev) => {
  const el = ev.target;
  if (el.id === 'hiddenFilePicker' && el.files?.length) {
    const targetId = state.filePickerTargetTaskId;
    state.filePickerTargetTaskId = null;
    if (targetId) {
      await stageFilesToProject(targetId, el.files);
    } else {
      await stageFilesToQuick(el.files);
    }
    el.value = '';
    return;
  }

  const field = el.getAttribute?.('data-field');
  if (field === 'todo-new-due') {
    state.todoNewDue = el.value;
    return;
  }
  if (field === 'todo-new-remind') {
    state.todoNewRemindAt = el.value;
    return;
  }
  if (field === 'suibi-edit-remind' && state.todoEditDraft) {
    state.todoEditDraft.remind_at = el.value;
    suibiDirty = true;
    await flushSuibiAutoSave({ rerender: false });
    return;
  }
  if (field === 'todo-inline-due') {
    const id = el.getAttribute('data-id') || '';
    state.todoDueEditingId = '';
    try {
      await callAppTool('app_update_task_meta', { task_id: id, due_at: el.value });
      render();
    } catch (err) {
      showToast(err?.message || '修改日期失败', 'alert');
    }
    return;
  }

  const cfgTask = el.getAttribute?.('data-cfg-task');
  const cfgTblIdx = el.getAttribute?.('data-cfg-table-idx');
  const cfgTblField = el.getAttribute?.('data-cfg-table-field');
  if (cfgTask && cfgTblIdx !== null && cfgTblIdx !== '' && cfgTblField) {
    const cfg = ensureProjectConfigDraft(getTask(cfgTask));
    const idxNum = Number(cfgTblIdx);
    if (cfg && cfg.linked_tables?.[idxNum]) {
      cfg.linked_tables[idxNum][cfgTblField] = el.value;
    }
    return;
  }

  const cfgField = el.getAttribute?.('data-cfg-field');
  if (cfgTask && cfgField && (el.type === 'checkbox' || el.tagName === 'SELECT' || el.type === 'date')) {
    const cfg = ensureProjectConfigDraft(getTask(cfgTask));
    if (cfg) {
      cfg[cfgField] = el.type === 'checkbox' ? el.checked : el.value;
      render();
    }
    return;
  }

  const npField = el.getAttribute?.('data-np-field');
  if (npField && (el.type === 'checkbox' || el.tagName === 'SELECT' || el.type === 'date')) {
    state.newProjectForm[npField] = el.type === 'checkbox' ? el.checked : el.value;
    render();
    return;
  }

  const setField = el.getAttribute?.('data-set-field');
  if (setField && el.type === 'checkbox') {
    state.settingsForm[setField] = el.checked;
  } else if (setField && el.tagName === 'SELECT') {
    state.settingsForm[setField] = el.value;
    render();
  }
});

/* Keyboard Shortcuts (Strict IME Filtering) */
document.addEventListener('keydown', async (ev) => {
  if (ev.isComposing || imeGuard.composing || ev.keyCode === 229) return;
  const el = ev.target;
  const field = el?.getAttribute?.('data-field');

  if (ev.key === 'Escape') {
    hideTip();
    if (state.masterEditModal) {
      state.masterEditModal = null;
      render();
    } else if (state.sheetImportModal) {
      state.sheetImportModal = null;
      render();
    } else if (state.masterColMenuOpen) {
      state.masterColMenuOpen = false;
      render();
    } else if (state.masterGroupConfigOpen) {
      state.masterGroupConfigOpen = null;
      render();
    } else if (state.masterColFilterOpen) {
      state.masterColFilterOpen = null;
      render();
    } else if (state.l1MoreOpen) {
      state.l1MoreOpen = false;
      render();
    } else if (state.themeMenuOpen) {
      state.themeMenuOpen = false;
      render();
    } else if (state.quickMenuTaskId) {
      state.quickMenuTaskId = '';
      render();
    } else if (state.modal) {
      state.modal = null;
      render();
    } else if (state.drawerOpen) {
      state.drawerOpen = false;
      render();
    } else if (state.todoExpandedId) {
      await collapseSuibiEditor({ rerender: true });
    } else if (state.todoDueEditingId) {
      state.todoDueEditingId = '';
      render();
    }
    return;
  }

  if ((ev.ctrlKey || ev.metaKey) && ev.key === 'Enter') {
    if (field === 'quick-composer-text') {
      ev.preventDefault();
      await handleSubmitQuickComposer();
      return;
    }
    if (field === 'project-append-text') {
      ev.preventDefault();
      await handleDispatchProject(el.getAttribute('data-id') || '');
      return;
    }
    if (field === 'todo-new-text') {
      ev.preventDefault();
      await handleCreateSuibi();
      return;
    }
  }

  if (ev.key === 'Enter' && !ev.shiftKey) {
    if (field === 'quick-tweak') {
      ev.preventDefault();
      await handleQuickTweak(el.getAttribute('data-id') || '');
      return;
    }
    if (field === 'todo-new-text' && !state.todoNewText.includes('\n')) {
      ev.preventDefault();
      await handleCreateSuibi();
      return;
    }
    if (field === 'node-dept') {
      ev.preventDefault();
      const tid = el.getAttribute('data-task-id') || '';
      const nid = el.getAttribute('data-node-id') || '';
      const dept = (state.deptDrafts[nid] || '').trim();
      if (dept) {
        try {
          await callAppTool('app_rename_node_dept', { task_id: tid, node_id: nid, dept });
          state.editingDeptNodeId = '';
          delete state.deptDrafts[nid];
          render();
        } catch (err) {
          showToast(err?.message || '改名失败', 'alert');
        }
      }
      return;
    }
  }

  // Up/Down or J/K inside Quick Drawer when not typing in an input
  const isTyping = ['INPUT', 'TEXTAREA', 'SELECT'].includes(el?.tagName || '');
  if (!isTyping && state.drawerOpen && !state.modal) {
    const dt = getTask(state.drawerTaskId);
    if (dt && getTaskMode(dt) === 'quick') {
      let dir = 0;
      if (ev.key === 'ArrowUp' || ev.key === 'k') dir = -1;
      if (ev.key === 'ArrowDown' || ev.key === 'j') dir = 1;
      if (dir !== 0) {
        const qList = getQuickTasks();
        const curIdx = qList.findIndex((x) => x.id === dt.id);
        const nextIdx = curIdx + dir;
        if (nextIdx >= 0 && nextIdx < qList.length) {
          ev.preventDefault();
          state.drawerTaskId = qList[nextIdx].id;
          render();
        }
      }
    }
  }
});

/* Global Window Drag & Drop Overlay */
let dragDepth = 0;

function showGlobalDropOverlay(show) {
  document.getElementById('globalDropOverlay')?.classList.toggle('show', show);
}

window.addEventListener('dragenter', (ev) => {
  if (!ev.dataTransfer?.types?.includes('Files')) return;
  ev.preventDefault();
  dragDepth += 1;
  showGlobalDropOverlay(true);
});

window.addEventListener('dragover', (ev) => {
  if (!ev.dataTransfer?.types?.includes('Files')) return;
  ev.preventDefault();
});

window.addEventListener('dragleave', (ev) => {
  if (!ev.dataTransfer?.types?.includes('Files')) return;
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0 || !ev.relatedTarget) {
    dragDepth = 0;
    showGlobalDropOverlay(false);
  }
});

window.addEventListener('drop', async (ev) => {
  if (!ev.dataTransfer?.files?.length) return;
  ev.preventDefault();
  dragDepth = 0;
  showGlobalDropOverlay(false);

  if (state.activeView === 'project' && state.activeProjectId) {
    await stageFilesToProject(state.activeProjectId, ev.dataTransfer.files);
  } else {
    if (state.activeView === 'todo') state.activeView = 'quick';
    await stageFilesToQuick(ev.dataTransfer.files);
  }
});

/* v1.1.33: Global Ctrl+V clipboard image/file paste into AI composer */
window.addEventListener('paste', async (ev) => {
  const cd = ev.clipboardData;
  if (!cd) return;
  const rawFiles = [];
  if (cd.items && cd.items.length) {
    for (const item of Array.from(cd.items)) {
      if (item.kind === 'file') {
        const f = item.getAsFile();
        if (f) rawFiles.push(f);
      }
    }
  } else if (cd.files && cd.files.length) {
    rawFiles.push(...Array.from(cd.files));
  }
  if (!rawFiles.length) return;
  ev.preventDefault();
  const stamp = new Date().toISOString().replace(/[-:T.Z]/g, '').slice(0, 14);
  const namedFiles = rawFiles.map((f, idx) => {
    const ext = (f.type && f.type.includes('/')) ? f.type.split('/')[1].replace('jpeg', 'jpg') : 'png';
    const isGeneric = !f.name || /^image\.(png|jpe?g|webp|gif)$/i.test(f.name);
    if (!isGeneric) return f;
    try {
      return new File([f], `paste_${stamp}_${idx + 1}.${ext}`, { type: f.type || 'image/png' });
    } catch {
      return f;
    }
  });
  const zone = ev.target?.closest?.('[data-drop-zone="project"][data-task-id]');
  const zoneTid = zone?.getAttribute('data-task-id') || '';
  if (zoneTid) {
    await stageFilesToProject(zoneTid, namedFiles);
  } else if (state.activeView === 'project' && state.activeProjectId) {
    await stageFilesToProject(state.activeProjectId, namedFiles);
  } else {
    if (state.activeView === 'todo') state.activeView = 'quick';
    await stageFilesToQuick(namedFiles);
  }
});

window.addEventListener('focus', () => {
  refreshState(true);
});

/* 1s live stopwatch & adaptive polling */
setInterval(() => {
  document.querySelectorAll('[data-run-timer]').forEach((el) => {
    const started = el.getAttribute('data-run-timer');
    if (started) el.textContent = formatElapsed(started);
  });
}, 1000);

let pollTick = 0;
setInterval(() => {
  if (typeof document !== 'undefined' && document.hidden) return;
  if (state.isStandaloneWeb && state.auth?.loaded && !state.auth.authenticated) return;
  pollTick += 1;
  const hasRunning = state.tasks.some((t) => t.status === 'running');
  // In server mode, relax idle background polling to 20s (every 8 ticks) to cut cross-region latency noise;
  // active running tasks still refresh every 5s.
  const idleStride = state.serverMode ? 8 : 2;
  const runningStride = state.serverMode ? 2 : 1;
  if ((hasRunning && pollTick % runningStride === 0) || pollTick % idleStride === 0) {
    refreshState(true);
  }
}, 2500);

/* MCP App Handshake */
function applyContextStyles(ctx) {
  if (!ctx) return;
  if (ctx.theme && !state.manualTheme) {
    state.theme = ctx.theme;
    applyDocumentTheme(ctx.theme);
  }
  if (ctx.styles?.variables) {
    applyHostStyleVariables(ctx.styles.variables);
  }
}

app.ontoolresult = (result) => {
  if (result?.structuredContent) {
    applySnapshot(result.structuredContent);
    if (!imeGuard.composing) {
      render();
    } else {
      imeGuard.pendingRender = true;
    }
  }
};

app.onhostcontextchanged = (ctx) => {
  applyContextStyles(ctx);
  if (!imeGuard.composing) render();
};

async function bootstrap() {
  applyDocumentTheme(state.theme);
  render();
  if (state.isStandaloneWeb) {
    try {
      const meResp = await fetch('/api/auth/me', { credentials: 'same-origin' });
      const me = await meResp.json();
      if (typeof me.server_mode === 'boolean') {
        state.serverMode = me.server_mode;
      }
      state.auth = {
        loaded: true,
        authenticated: Boolean(me.authenticated),
        isLocal: Boolean(me.is_local),
        isAdmin: Boolean(me.is_admin),
        lanEnabled: Boolean(me.lan_enabled),
        lanUrls: Array.isArray(me.lan_urls) ? me.lan_urls : [],
        port: Number(me.port || 28765),
        account: me.account || null,
        capabilities: me.capabilities || null,
      };
      if (!state.auth.authenticated) {
        document.title = 'zywoo工作节点 · 账号登录';
        render();
        return;
      }
      document.title = state.auth.isAdmin
        ? `zywoo工作节点 · ${state.serverMode ? '工作台' : '本地全屏工作台'}`
        : `zywoo工作节点 · ${state.auth.account?.display_name || '协作者'}`;
      state.canMessage = false;
      await refreshState(true);
      Object.assign(state, restoreNavigation(readLocal(accountStorageKey(state.auth, 'navigation')), window.location.search,
        getProjects(), tab => getSubTabPerm(tab) !== 'none', state.auth.isAdmin));
      navigationReady = true;
      const pid = state.activeProjectId;
      const tab = state.projectSubTab[pid];
      if (pid) state.sidebarProjectExpanded[pid] = true;
      render();
      loadChatThreads();
      if (state.activeView === 'project' && pid) {
        if (tab === 'dashboard') await loadProjectDashboard(pid);
        else if (tab !== 'overview') {
          try {
            const result = await callAppTool('app_get_logistics_board', {task_id:pid,view:tab});
            if (result?.structuredContent?.logistics_board) state.logisticsBoards[pid] = result.structuredContent.logistics_board;
          } catch { /* retain inline module error state */ }
          render();
        }
      }
    } catch (err) {
      state.auth = {
        ...state.auth,
        loaded: true,
        authenticated: false,
        account: null,
      };
      state.lanLoginForm.error = err?.message || '连接服务失败，请刷新重试';
      render();
      showToast(err?.message || (state.serverMode ? '服务器连接异常，请稍后重试' : '本地工作台连接异常，请确认服务已启动'), 'alert');
    }
    return;
  }
  try {
    await app.connect();
    const ctx = app.getHostContext();
    applyContextStyles(ctx);
    const caps = app.getHostCapabilities();
    state.canMessage = Boolean(caps?.message);
    await refreshState(true);
  } catch (err) {
    showToast(err?.message || '宿主连接异常', 'alert');
  }
}

window.addEventListener('pointerup', () => {
  document.querySelectorAll('textarea[data-resize-key]').forEach((ta) => {
    const k = ta.getAttribute('data-resize-key');
    if (k && ta.style.height) {
      saveTextareaHeight(k, ta.offsetHeight);
    }
  });
});

bootstrap();
function isComposerContentEmpty(key) {
  if (key === 'quick') {
    return !state.drafts.quickText.trim() && state.drafts.quickStagedFiles.length === 0 && !state.drafts.quickLinkedTodoId && !state.drafts.quickOriginalPrompt;
  }
  if (key === 'suibi') {
    return !state.todoNewText.trim() && !state.todoNewRemindAt && !state.todoRemindPopoverOpen;
  }
  if (key && key.startsWith('proj_')) {
    const pid = key.slice(5);
    return !(state.drafts.projectNoteDrafts[pid] || '').trim() && (state.drafts.projectStagedFiles[pid] || []).length === 0 && !state.drafts.projectOriginalPrompts?.[pid];
  }
  return true;
}

document.addEventListener('focusin', (ev) => {
  const ta = ev.target?.closest?.('.uc-textarea');
  if (!ta) return;
  const comp = ta.closest('.unified-composer');
  const key = comp?.getAttribute('data-composer-key');
  if (comp && key) {
    state.composerExpanded[key] = true;
    comp.classList.add('is-expanded');
  }
});

document.addEventListener('mousedown', (ev) => {
  if (state.filePickerActive) return;
  document.querySelectorAll('.unified-composer.is-expanded').forEach((comp) => {
    if (comp.contains(ev.target)) return;
    const key = comp.getAttribute('data-composer-key');
    if (key && isComposerContentEmpty(key)) {
      state.composerExpanded[key] = false;
      comp.classList.remove('is-expanded');
      const ta = comp.querySelector('.uc-textarea');
      if (ta) ta.style.height = '';
    }
  });
});

window.addEventListener('focus', () => {
  if (state.filePickerActive) {
    setTimeout(() => { state.filePickerActive = false; }, 250);
  }
});

  document.addEventListener('input', (ev) => {
    const el = ev.target;
    if (el && el.matches && el.matches('.cf-note-input[data-cf-note-id]')) {
      const cfId = el.getAttribute('data-cf-note-id');
      if (cfId) {
        state.conflictNotes = state.conflictNotes || {};
        state.conflictNotes[cfId] = el.value;
      }
    }
  });

  document.addEventListener('change', (ev) => {
    const el = ev.target;
    if (el && el.matches && el.matches('.stage-col-select[data-stage-col-task]')) {
      const tid = el.getAttribute('data-stage-col-task');
      const colName = el.getAttribute('data-stage-col-name');
      const targetBucket = el.value;
      const cfg = state.configDrafts?.[tid];
      if (!cfg || !colName || !targetBucket) return;
      const sc = cfg.stage_columns || { L1: [], L2: [], L3: [], check: [], ignore: [] };
      for (const k of ['L1', 'L2', 'L3', 'check', 'ignore']) {
        sc[k] = (sc[k] || []).filter((c) => c !== colName);
      }
      sc[targetBucket] = [...(sc[targetBucket] || []), colName];
      cfg.stage_columns = sc;
      cfg.dirty = true;
    }
  });

  document.addEventListener('click', (ev) => {
    if (state.stageMenuOpenId && !ev.target?.closest?.('.proj-stage-wrap')) {
      state.stageMenuOpenId = '';
      render();
    }
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && state.stageMenuOpenId) {
      state.stageMenuOpenId = '';
      render();
    }
  });

  document.addEventListener('change', async (ev) => {
    const el = ev.target;
    if (el && el.matches && el.matches('input[data-lg-color]')) {
      const tid = el.getAttribute('data-id');
      const key = el.getAttribute('data-lg-color');
      const val = el.value;
      if (!tid || !key || !val) return;
      try {
        const res = await callAppTool('app_set_logistics_colors', { task_id: tid, colors: { [key]: val } });
        if (state.logisticsBoards[tid] && res?.structuredContent?.colors) {
          state.logisticsBoards[tid].colors = res.structuredContent.colors;
          render();
        }
      } catch (err) {
        showToast(err?.message || '保存配色失败', 'alert');
      }
    }
  });
  document.addEventListener('input', (ev) => {
    const el = ev.target;
    if (el && el.matches && el.matches('input[data-lg-search-id]')) {
      if (ev.isComposing || imeGuard.composing) return;
      const tid = el.getAttribute('data-lg-search-id');
      if (tid) {
        state.logisticsSearch = state.logisticsSearch || {};
        state.logisticsSearch[tid] = el.value;
        state.logisticsPage = state.logisticsPage || {};
        state.logisticsPage[tid] = 1;
        const proj = getTask(tid);
        if (proj && (state.tripsViewMode?.[tid] || 'cards') === 'table' && updateTripsGridInPlace(proj)) {
          return;
        }
        render();
        const refocused = document.querySelector(`input[data-lg-search-id="${tid}"]`);
        if (refocused) {
          refocused.focus();
          const len = refocused.value.length;
          refocused.setSelectionRange(len, len);
        }
      }
    }
  });

  document.addEventListener('change', (ev) => {
    const el = ev.target;
    if (!el || !el.matches) return;
    if (el.matches('select[data-lg-dept-id]')) {
      const tid = el.getAttribute('data-lg-dept-id');
      state.logisticsDeptFilter[tid] = el.value;
      state.logisticsPage[tid] = 1;
      render();
    } else if (el.matches('select[data-lg-date-id]')) {
      const tid = el.getAttribute('data-lg-date-id');
      state.logisticsDateFilter[tid] = el.value;
      state.logisticsPage[tid] = 1;
      render();
    } else if (el.matches('select[data-lg-pagesize-id]')) {
      const tid = el.getAttribute('data-lg-pagesize-id');
      state.logisticsPageSize[tid] = Number(el.value);
      state.logisticsPage[tid] = 1;
      render();
    }
  });
  document.addEventListener('input', (ev) => {
    const el = ev.target;
    if (el && el.matches && el.matches('[data-tf-field]')) {
      const field = el.getAttribute('data-tf-field');
      const bid = el.getAttribute('data-block');
      if (field && bid) {
        const tid = state.activeProjectId;
        const board = state.logisticsBoards?.[tid];
        const existing = state.transferDraftByBlock[bid] || board?.transfer_plans?.[bid] || { mode: 'bus', bus_ids: [] };
        state.transferDraftByBlock[bid] = {
          mode: existing.mode || 'bus',
          bus_ids: Array.isArray(existing.bus_ids) ? existing.bus_ids.slice() : [],
          custom_vehicle: existing.custom_vehicle || '',
          depart_time: existing.depart_time || '',
          leader: existing.leader || '',
          note: existing.note || '',
          [field]: el.value,
        };
      }
      return;
    }
    if (el && el.matches && el.matches('[data-fr-field]')) {
      const field = el.getAttribute('data-fr-field');
      if (field && state.fieldReportModal) {
        state.fieldReportModal = { ...state.fieldReportModal, [field]: el.value };
      }
      return;
    }
    if (el && el.matches && el.matches('[data-te-field]')) {
      const field = el.getAttribute('data-te-field');
      if (field && state.tripEditModal) {
        state.tripEditModal = { ...state.tripEditModal, [field]: el.value };
      }
      return;
    }
        if (el && el.matches && el.matches('[data-tf-fleet-field]')) {
      const field = el.getAttribute('data-tf-fleet-field');
      if (field) {
        state.transferFleetDraft = { ...(state.transferFleetDraft || {}), [field]: el.value };
      }
      return;
    }
    if (el && el.matches && el.matches('.lg-composer-input[data-lg-note-key]')) {
      const k = el.getAttribute('data-lg-note-key');
      if (k) state.logisticsNoteDrafts[k] = el.value;
    }
  });
  document.addEventListener('keydown', (ev) => {
    const el = ev.target;
    if (ev.key === 'Enter' && el && el.matches && el.matches('input[data-tf-guest-note]')) {
      ev.preventDefault();
      el.blur();
    }
  });

// v1.1.3 Logistics & Rooms v2 interactive delegated listeners
(() => {
  let rm2DragGuest = null;
  let rm2DragEl = null;
  let lastHoverCard = null;
  let lastSwapSlot = null;
  let lastPoolOver = null;
  let rm2DragHotel = null;
  let rm2DragHotelEl = null;
  let lastHotelOver = null;
  let lastHotelSide = '';

  function clearRm2HotelDragVisuals() {
    if (rm2DragHotelEl) { rm2DragHotelEl.classList.remove('is-dragging'); rm2DragHotelEl = null; }
    if (lastHotelOver) { lastHotelOver.classList.remove('is-drop-before', 'is-drop-after'); lastHotelOver = null; }
    lastHotelSide = '';
  }

  function clearRm2DragVisuals() {
    if (rm2DragEl) { rm2DragEl.classList.remove('is-dragging'); rm2DragEl = null; }
    if (lastHoverCard) { lastHoverCard.classList.remove('is-snap-hover'); lastHoverCard = null; }
    if (lastSwapSlot) { lastSwapSlot.classList.remove('is-swap-target'); lastSwapSlot = null; }
    if (lastPoolOver) { lastPoolOver.classList.remove('is-drop-over'); lastPoolOver = null; }
    document.querySelectorAll('.rm2-card.is-drag-ready').forEach((c) => c.classList.remove('is-drag-ready'));
    clearRm2HotelDragVisuals();
  }

  function clearRm2Selection(tid) {
    const cur = state.roomSelectedIdsByTask[tid];
    if ((Array.isArray(cur) && cur.length > 0) || state.roomSelectedByTask[tid]) {
      state.roomSelectedIdsByTask[tid] = [];
      state.roomSelectedByTask[tid] = '';
      state.roomLastClickedByTask[tid] = '';
      render();
      return true;
    }
    return false;
  }

  // Prevent browser native Shift/Ctrl range text-selection from bleeding across the sidebar!
  document.addEventListener('mousedown', (e) => {
    const t = e.target;
    if (!t || !t.closest) return;
    if ((e.shiftKey || e.ctrlKey || e.metaKey) && t.closest('[data-rm2-canvas]') && !t.closest('input,textarea,select')) {
      e.preventDefault();
    }
  });

  // Esc clears room selection cleanly when no modal is open
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (state.hotelConfigModal || state.roomPickerModal || state.roomFeeModal || state.roomPrefModal || state.modal) return;
    const tid = state.activeProjectId;
    if (tid && state.activeView === 'project' && state.projectSubTab?.[tid] === 'rooms') {
      clearRm2Selection(tid);
    }
  });

  // Double-click empty bed -> open quick picker; double-click pool guest when 1 room selected -> quick place
  document.addEventListener('dblclick', async (e) => {
    const t = e.target;
    if (!t || !t.closest) return;
    const emptySlot = t.closest('[data-rm2-empty-slot]');
    if (emptySlot) {
      const tid = emptySlot.getAttribute('data-task-id');
      const rid = emptySlot.getAttribute('data-rm2-empty-slot');
      if (tid && rid) {
        const b = state.logisticsBoards?.[tid];
        const tl = Array.isArray(b?.timeline_days) ? b.timeline_days : [];
        const cSet = new Set(Array.isArray(b?.closed_days) ? b.closed_days : []);
        const dSel = state.roomSelectedDayByTask?.[tid] || tl.find((d) => !cSet.has(d)) || tl[0] || '';
        if (dSel && cSet.has(dSel)) {
          showToast(`${dSel.slice(5)} 已封账锁定，不可调入人员`, 'alert');
          return;
        }
        state.roomPickerModal = { taskId: tid, roomId: rid, query: '' };
        render();
        const inp = document.getElementById('rm2PickerInput');
        if (inp) inp.focus();
      }
      return;
    }
    const poolChip = t.closest('.rm2-guest-chip[data-rm2-drag-guest]');
    if (poolChip) {
      const tid = poolChip.getAttribute('data-task-id');
      const gid = poolChip.getAttribute('data-rm2-drag-guest');
      const selIds = Array.isArray(state.roomSelectedIdsByTask[tid]) ? state.roomSelectedIdsByTask[tid] : [];
      const targetRid = selIds.length === 1 ? selIds[0] : (state.roomSelectedByTask[tid] || '');
      if (tid && gid && targetRid) {
        const b = state.logisticsBoards?.[tid];
        const tl = Array.isArray(b?.timeline_days) ? b.timeline_days : [];
        const cSet = new Set(Array.isArray(b?.closed_days) ? b.closed_days : []);
        const dSel = state.roomSelectedDayByTask?.[tid] || tl.find((d) => !cSet.has(d)) || tl[0] || '';
        if (dSel && cSet.has(dSel)) {
          showToast(`${dSel.slice(5)} 已封账锁定，不可排入`, 'alert');
          return;
        }
        poolChip.classList.add('is-dragging');
        try {
          const res = await callAppTool('app_logistics_room_action', {
            task_id: tid,
            action: 'place_guest_stay',
            payload: { room_id: targetRid, guest_id: gid, from_day: dSel, check_cap: true },
          });
          if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
          const dActRes = res?.structuredContent?.action_result || {};
          if (dActRes.soft_pref_warning) {
            showToast(`已入房（房型偏好提醒：${dActRes.soft_pref_warning}）`, 'alert');
          } else if (Array.isArray(dActRes.moved_guest_ids) && dActRes.moved_guest_ids.length > 1) {
            showToast(`同住组 ${dActRes.moved_guest_ids.length} 人已整体入房`, 'check');
          }
          render();
        } catch (err) {
          poolChip.classList.remove('is-dragging');
          showToast(err?.message || '快速入房失败', 'alert');
        }
      }
    }
  });

  document.addEventListener('click', (e) => {
    const t = e.target;
    if (!t || !t.closest) return;
  const tfBd = e.target.closest?.('[data-tf-backdrop-close]');
  if (tfBd && e.target === tfBd) {
    const bdKind = tfBd.getAttribute('data-tf-backdrop-close');
    if (bdKind === 'fleet') {
      state.transferFleetModalOpen = false;
      state.transferFleetEditId = null;
      state.transferFleetDeleteConfirmId = null;
      render();
      return;
    }
    if (bdKind === 'missing') {
      state.transferMissingModalOpen = false;
      render();
      return;
    }
  }
  const lgBd = e.target.closest?.('[data-lg-backdrop-close]');
  if (lgBd && e.target === lgBd) {
    const k = lgBd.getAttribute('data-lg-backdrop-close');
    if (k === 'field-report') {
      state.fieldReportModal = null;
      render();
      return;
    }
    if (k === 'trip-edit') {
      state.tripEditModal = null;
      render();
      return;
    }
    if (k === 'reconcile') {
      state.reconcileModal = null;
      render();
      return;
    }
  }
    if (state.transferPaletteMenuOpen && !e.target.closest?.('.tf-pal-wrap')) {
    state.transferPaletteMenuOpen = false;
    render();
  }
    if (t.hasAttribute && t.hasAttribute('data-rm2-backdrop-close')) {
      const kind = t.getAttribute('data-rm2-backdrop-close');
      if (kind === 'hotel') state.hotelConfigModal = null;
      else if (kind === 'picker') state.roomPickerModal = null;
      else if (kind === 'fee') state.roomFeeModal = null;
      else if (kind === 'stay') state.roomStayModal = null;
      else if (kind === 'conflict') state.roomConflictModal = null;
      else if (kind === 'dayclose') state.roomDayCloseModal = null;
      else if (kind === 'pref') state.roomPrefModal = null;
      render();
      return;
    }
    if (t.closest('[data-action]') || t.closest('[data-stop-prop]') || t.closest('input,select,.rm2-ctx-bar,.rm2-cell-top')) return;
    const card = t.closest('[data-rm2-room-card]');
    if (card) {
      const tid = card.getAttribute('data-task-id');
      const rid = card.getAttribute('data-rm2-room-card');
      if (tid && rid) {
        if (e.shiftKey || e.ctrlKey || e.metaKey) {
          try { window.getSelection()?.removeAllRanges(); } catch (_) {}
        }
        const cur = Array.isArray(state.roomSelectedIdsByTask[tid]) ? [...state.roomSelectedIdsByTask[tid]] : (state.roomSelectedByTask[tid] ? [state.roomSelectedByTask[tid]] : []);
        if (e.shiftKey && state.roomLastClickedByTask[tid]) {
          const allCards = Array.from(document.querySelectorAll(`[data-rm2-room-card][data-task-id="${tid}"]`)).map((el) => el.getAttribute('data-rm2-room-card'));
          const i1 = allCards.indexOf(state.roomLastClickedByTask[tid]);
          const i2 = allCards.indexOf(rid);
          if (i1 >= 0 && i2 >= 0) {
            const lo = Math.min(i1, i2);
            const hi = Math.max(i1, i2);
            const range = allCards.slice(lo, hi + 1);
            const merged = e.ctrlKey || e.metaKey ? Array.from(new Set([...cur, ...range])) : range;
            state.roomSelectedIdsByTask[tid] = merged;
            state.roomSelectedByTask[tid] = merged.length === 1 ? merged[0] : '';
          }
        } else if (e.ctrlKey || e.metaKey) {
          const idx = cur.indexOf(rid);
          if (idx >= 0) cur.splice(idx, 1);
          else cur.push(rid);
          state.roomSelectedIdsByTask[tid] = cur;
          state.roomSelectedByTask[tid] = cur.length === 1 ? cur[0] : '';
          state.roomLastClickedByTask[tid] = rid;
        } else {
          const sameSole = cur.length === 1 && cur[0] === rid;
          state.roomSelectedIdsByTask[tid] = sameSole ? [] : [rid];
          state.roomSelectedByTask[tid] = sameSole ? '' : rid;
          state.roomLastClickedByTask[tid] = sameSole ? '' : rid;
        }
        render();
      }
      return;
    }
    // Clicking blank space in the rooms canvas clears selection!
    const canvas = t.closest('[data-rm2-canvas]');
    if (canvas) {
      const tid = canvas.getAttribute('data-rm2-canvas');
      if (tid) clearRm2Selection(tid);
    }
  });

  document.addEventListener('input', (e) => {
    const el = e.target;
    if (!el || !el.matches) return;
    if (el.matches('[data-worker-field]')) {
      const field = el.getAttribute('data-worker-field');
      if (!state.logisticsWorkerDraft) state.logisticsWorkerDraft = {};
      state.logisticsWorkerDraft[field] = el.type === 'checkbox' ? el.checked : el.value;
      return;
    }
    if (el.matches('input[data-flight-cache-search]')) {
      if (e.isComposing || imeGuard.composing) return;
      const rawQ = String(el.value || '');
      state.logisticsFlightCacheQuery = rawQ;
      const q = rawQ.trim().toLowerCase();
      const pop = el.closest('.lg-worker-popover');
      if (pop) {
        const items = pop.querySelectorAll('[data-cache-item]');
        let visible = 0;
        items.forEach((node) => {
          const hay = node.getAttribute('data-cache-hay') || '';
          const match = !q || hay.includes(q);
          node.style.display = match ? '' : 'none';
          if (match) visible += 1;
        });
        const lbl = pop.querySelector('[data-cache-count-label]');
        if (lbl) lbl.textContent = q ? `匹配 ${visible} / ${items.length} 条` : `已缓存 ${items.length} 条`;
      }
      return;
    }
    if (el.matches('input[data-colmap-key]')) {
      const tid = el.getAttribute('data-id');
      const k = el.getAttribute('data-colmap-key');
      if (tid && k) {
        state.logisticsColMapDraft[tid] = { ...(state.logisticsBoards?.[tid]?.trip_column_map || {}), ...(state.logisticsColMapDraft[tid] || {}), [k]: el.value.toUpperCase() };
      }
      return;
    }
    if (el.matches('input[data-rm2-search-id]')) {
      if (e.isComposing || imeGuard.composing) return;
      const tid = el.getAttribute('data-rm2-search-id');
      if (tid) {
        const rawVal = el.value;
        state.roomSearchByTask[tid] = rawVal;
        const q = rawVal.trim().toLowerCase();
        let autoLocateRid = '';
        if (q) {
          const board = state.logisticsBoards?.[tid];
          if (board) {
            const guests = Array.isArray(board.guests) ? board.guests : [];
            const rooms = Array.isArray(board.rooms) ? board.rooms : [];
            const hotels = getEffectiveHotels(board);
            const stays = Array.isArray(board.room_stays) ? board.room_stays : [];
            const tlDays = Array.isArray(board.timeline_days) ? board.timeline_days : [];
            const curDay = state.roomSelectedDayByTask?.[tid] || tlDays[0] || '';
            const roomById = {};
            for (const rm of rooms) roomById[rm.room_id] = rm;
            const locMap = {};
            for (const st of stays) {
              const rm = roomById[st.room_id];
              if (!rm) continue;
              const rmHid = rm.hotel_id || (hotels.find((h) => h.name === (rm.hotel_name || '主酒店'))?.id || '');
              const coversCur = Boolean(curDay && st.check_in <= curDay && curDay < st.check_out);
              if (!locMap[st.guest_id] || coversCur) {
                locMap[st.guest_id] = {
                  roomId: rm.room_id,
                  hotelId: rmHid,
                  rtKey: rm.room_type_id || rm.room_type || '',
                  checkIn: st.check_in || '',
                  coversCur,
                };
              }
            }
            const activeG = guests.filter((g) => g.attendance_status !== 'cancelled');
            const matchesGuest = (g) => {
              const tail = String(g?.id_card || '').trim().slice(-4);
              return `${g.name || ''}${tail} ${g.dept || ''}`.toLowerCase().includes(q);
            };
            const poolHit = activeG.some((g) => !locMap[g.guest_id] && matchesGuest(g));
            if (!poolHit) {
              const seatedHit = activeG.find((g) => locMap[g.guest_id] && matchesGuest(g));
              if (seatedHit) {
                const loc = locMap[seatedHit.guest_id];
                if (loc.hotelId && state.roomActiveHotelByTask[tid] !== loc.hotelId) {
                  state.roomActiveHotelByTask[tid] = loc.hotelId;
                }
                if (!loc.coversCur && loc.checkIn) {
                  state.roomSelectedDayByTask[tid] = loc.checkIn;
                }
                if (loc.rtKey && state.roomCollapsedTypesByTask?.[tid]?.[loc.rtKey]) {
                  state.roomCollapsedTypesByTask[tid][loc.rtKey] = false;
                }
                autoLocateRid = loc.roomId;
              }
            }
          }
        }
        render();
        const ref = document.querySelector(`input[data-rm2-search-id="${tid}"]`);
        if (ref) { ref.focus(); ref.setSelectionRange(ref.value.length, ref.value.length); }
        if (autoLocateRid) {
          requestAnimationFrame(() => {
            const cardEl = document.querySelector(`[data-rm2-room-card="${autoLocateRid}"]`);
            if (cardEl) cardEl.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'nearest' });
          });
        }
      }
      return;
    }
    if (el.id === 'rm2PickerInput' && state.roomPickerModal) {
      if (e.isComposing || imeGuard.composing) return;
      state.roomPickerModal.query = el.value;
      render();
      const ref = document.getElementById('rm2PickerInput');
      if (ref) { ref.focus(); ref.setSelectionRange(ref.value.length, ref.value.length); }
      return;
    }
    if (el.id === 'rm2PrefPartnerSearch' && state.roomPrefModal) {
      if (e.isComposing || imeGuard.composing) return;
      state.roomPrefModal.search = el.value;
      render();
      const ref = document.getElementById('rm2PrefPartnerSearch');
      if (ref) { ref.focus(); ref.setSelectionRange(ref.value.length, ref.value.length); }
      return;
    }
    if (el.matches('input[data-hm-field="name"]') && state.hotelConfigModal) {
      state.hotelConfigModal.name = el.value;
      return;
    }
    if (el.matches('input[data-hm-field="nights"]') && state.hotelConfigModal) {
      state.hotelConfigModal.nights = Math.max(1, Number(el.value || 1));
      return;
    }
    if (el.matches('input[data-hm-idx]') && state.hotelConfigModal) {
      const idx = Number(el.getAttribute('data-hm-idx'));
      const tf = el.getAttribute('data-hm-tf');
      if (state.hotelConfigModal.types[idx]) {
        state.hotelConfigModal.types[idx][tf] = tf === 'name' ? el.value : Number(el.value || 0);
        if (tf === 'cap' || tf === 'count') {
          const capEl = document.getElementById('rm2HmCapTotal');
          if (capEl) {
            const total = (state.hotelConfigModal.types || []).reduce((acc, t) => acc + (Number(t.cap) || 0) * (Number(t.count) || 0), 0);
            capEl.textContent = String(total);
          }
        }
      }
      return;
    }
    if (el.matches('[data-fee-field]') && state.roomFeeModal) {
      const fld = el.getAttribute('data-fee-field');
      state.roomFeeModal[fld] = fld === 'billing_mode' ? el.value : Number(el.value || 1);
      render();
    }
  });

  document.addEventListener('change', async (e) => {
    const el = e.target;
    if (!el || !el.matches) return;
    if (el.matches('[data-worker-field]')) {
      const field = el.getAttribute('data-worker-field');
      if (!state.logisticsWorkerDraft) state.logisticsWorkerDraft = {};
      state.logisticsWorkerDraft[field] = el.type === 'checkbox' ? el.checked : el.value;
      return;
    }
    if (el.matches('select[data-lg-att-id]')) {
      const tid = el.getAttribute('data-lg-att-id');
      if (tid) { state.logisticsAttFilter[tid] = el.value || ''; state.logisticsPage[tid] = 1; render(); }
      return;
    }
    if (el.matches('select[data-fr-field]')) {
      const field = el.getAttribute('data-fr-field');
      if (field && state.fieldReportModal) {
        state.fieldReportModal = { ...state.fieldReportModal, [field]: el.value };
      }
      return;
    }
        if (el.matches('select[data-tf-guest-ov]')) {
      const tid = el.getAttribute('data-id');
      const bid = el.getAttribute('data-block');
      const gid = el.getAttribute('data-gid');
      const mode = el.value;
      if (tid && bid && gid) {
        if (mode === 'clear_block') {
          callAppTool('app_logistics_transfer_action', {
            task_id: tid,
            action: 'save_block_plan',
            payload: { block_id: bid, clear: true },
          }).then((res) => {
            const nb = res?.structuredContent?.logistics_board || res?.logistics_board;
            if (nb) state.logisticsBoards[tid] = nb;
            delete state.transferDraftByBlock[bid];
            showToast('已恢复为待安排');
            render();
          }).catch((err) => showToast(`更新失败：${err.message || err}`));
          return;
        }
        const existingNote = state.logisticsBoards?.[tid]?.transfer_guest_overrides?.[`${bid}::${gid}`]?.note || '';
        callAppTool('app_logistics_transfer_action', {
          task_id: tid,
          action: 'set_guest_override',
          payload: { block_id: bid, guest_id: gid, mode, note: mode === 'follow' ? '' : existingNote },
        }).then((res) => {
          const nb = res?.structuredContent?.logistics_board || res?.logistics_board;
          if (nb) state.logisticsBoards[tid] = nb;
          render();
        }).catch((err) => showToast(`更新失败：${err.message || err}`));
      }
      return;
    }
    if (el.matches('input[data-tf-guest-note]')) {
      const tid = el.getAttribute('data-id');
      const bid = el.getAttribute('data-block');
      const gid = el.getAttribute('data-gid');
      const mode = el.getAttribute('data-mode') || 'car';
      const note = String(el.value || '').trim();
      if (tid && bid && gid) {
        callAppTool('app_logistics_transfer_action', {
          task_id: tid,
          action: 'set_guest_override',
          payload: { block_id: bid, guest_id: gid, mode, note },
        }).then((res) => {
          const nb = res?.structuredContent?.logistics_board || res?.logistics_board;
          if (nb) state.logisticsBoards[tid] = nb;
          showToast('已保存单人备注');
          render();
        }).catch((err) => showToast(`保存备注失败：${err.message || err}`));
      }
      return;
    }
    if (el.matches('select[data-lg-flight-id]')) {
      const tid = el.getAttribute('data-lg-flight-id');
      if (tid) { state.logisticsFlightFilter[tid] = el.value || ''; state.logisticsPage[tid] = 1; render(); }
      return;
    }
    if (el.matches('select[data-lg-tf-id]')) {
      const tid = el.getAttribute('data-lg-tf-id');
      if (tid) { state.logisticsTransferFilter[tid] = el.value || ''; state.logisticsPage[tid] = 1; render(); }
      return;
    }
    if (el.matches('select[data-rm2-dept-id]')) {
      const tid = el.getAttribute('data-rm2-dept-id');
      if (tid) {
        state.roomDeptFilterByTask[tid] = el.value || '';
        render();
      }
      return;
    }
    if (el.matches('select[data-att-guest]')) {
      const tid = el.getAttribute('data-id');
      const gid = el.getAttribute('data-att-guest');
      const st = el.value;
      if (!tid || !gid) return;
      try {
        const res = await callAppTool('app_update_guest_attendance', {
          task_id: tid,
          guest_id: gid,
          attendance_status: st,
          release_assignments: false,
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        showToast(res?.structuredContent?.needs_review ? '参会状态变更待人工确认，尚未修改数据' : '已更新参会状态并同步关联安排', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '更新参会状态失败', 'alert');
      }
      return;
    }
    if (el.matches('input[data-rm2-room-no]')) {
      const tid = el.getAttribute('data-task-id');
      const rid = el.getAttribute('data-rm2-room-no');
      const rno = el.value.trim();
      if (!tid || !rid || !rno) return;
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: tid,
          action: 'rename_room',
          payload: { room_id: rid, room_no: rno },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[tid] = res.structuredContent.logistics_board;
        showToast(`房号已更新为 ${rno}`, 'check');
        render();
      } catch (err) {
        showToast(err?.message || '修改房号失败', 'alert');
      }
      return;
    }
    if (el.matches('select[data-hm-field]') && state.hotelConfigModal) {
      const fld = el.getAttribute('data-hm-field');
      if (fld === 'active_from' || fld === 'active_to') {
        state.hotelConfigModal[fld] = el.value || '';
      }
      return;
    }
    if (el.matches('select[data-fee-field]') && state.roomFeeModal) {
      state.roomFeeModal.billing_mode = el.value;
      render();
    }
  });

  document.addEventListener('dragstart', (e) => {
    const hotelBtn = e.target?.closest?.('[data-rm2-drag-hotel]');
    if (hotelBtn) {
      rm2DragHotel = {
        taskId: hotelBtn.getAttribute('data-task-id'),
        hotelId: hotelBtn.getAttribute('data-rm2-drag-hotel'),
      };
      rm2DragHotelEl = hotelBtn;
      if (e.dataTransfer) {
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', rm2DragHotel.hotelId || '');
      }
      requestAnimationFrame(() => {
        if (rm2DragHotelEl) rm2DragHotelEl.classList.add('is-dragging');
      });
      return;
    }
    const chip = e.target?.closest?.('[data-rm2-drag-guest]');
    if (!chip) return;
    rm2DragGuest = {
      taskId: chip.getAttribute('data-task-id'),
      guestId: chip.getAttribute('data-rm2-drag-guest'),
    };
    rm2DragEl = chip;
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', rm2DragGuest.guestId || '');
    }
    requestAnimationFrame(() => {
      if (rm2DragEl) rm2DragEl.classList.add('is-dragging');
      document.querySelectorAll('.rm2-card').forEach((c) => c.classList.add('is-drag-ready'));
    });
  });

  document.addEventListener('dragend', () => {
    rm2DragGuest = null;
    rm2DragHotel = null;
    clearRm2DragVisuals();
  });

  document.addEventListener('dragover', (e) => {
    if (rm2DragHotel) {
      const targetHotel = e.target?.closest?.('[data-rm2-drag-hotel]');
      if (targetHotel && targetHotel.getAttribute('data-rm2-drag-hotel') !== rm2DragHotel.hotelId) {
        e.preventDefault();
        if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
        const rect = targetHotel.getBoundingClientRect();
        const side = e.clientX < rect.left + rect.width / 2 ? 'before' : 'after';
        if (lastHotelOver && lastHotelOver !== targetHotel) {
          lastHotelOver.classList.remove('is-drop-before', 'is-drop-after');
        }
        targetHotel.classList.toggle('is-drop-before', side === 'before');
        targetHotel.classList.toggle('is-drop-after', side === 'after');
        lastHotelOver = targetHotel;
        lastHotelSide = side;
      } else if (lastHotelOver) {
        lastHotelOver.classList.remove('is-drop-before', 'is-drop-after');
        lastHotelOver = null;
        lastHotelSide = '';
      }
      return;
    }
    if (!rm2DragGuest) return;
    const dropHotelTab = e.target?.closest?.('[data-rm2-drag-hotel]');
    if (dropHotelTab) {
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
      document.querySelectorAll('.rm2-hotel-tab.is-guest-drop').forEach((el) => {
        if (el !== dropHotelTab) el.classList.remove('is-guest-drop');
      });
      dropHotelTab.classList.add('is-guest-drop');
      if (lastHoverCard) { lastHoverCard.classList.remove('is-snap-hover'); lastHoverCard = null; }
      if (lastPoolOver) { lastPoolOver.classList.remove('is-drop-over'); lastPoolOver = null; }
      return;
    }
    document.querySelectorAll('.rm2-hotel-tab.is-guest-drop').forEach((el) => el.classList.remove('is-guest-drop'));
    const targetSlot = e.target?.closest?.('[data-rm2-drop-guest]');
    const validSwap = targetSlot && targetSlot.getAttribute('data-rm2-drop-guest') !== rm2DragGuest.guestId ? targetSlot : null;
    if (lastSwapSlot && lastSwapSlot !== validSwap) {
      lastSwapSlot.classList.remove('is-swap-target');
      lastSwapSlot = null;
    }
    if (validSwap) {
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
      if (lastSwapSlot !== validSwap) {
        validSwap.classList.add('is-swap-target');
        lastSwapSlot = validSwap;
      }
      const card = validSwap.closest('[data-rm2-room-card]');
      if (lastHoverCard && lastHoverCard !== card) {
        lastHoverCard.classList.remove('is-snap-hover');
        lastHoverCard = null;
      }
      if (card && lastHoverCard !== card) {
        card.classList.add('is-snap-hover');
        lastHoverCard = card;
      }
      if (lastPoolOver) { lastPoolOver.classList.remove('is-drop-over'); lastPoolOver = null; }
      return;
    }
    const card = e.target?.closest?.('[data-rm2-room-card]');
    if (card) {
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
      if (lastHoverCard && lastHoverCard !== card) lastHoverCard.classList.remove('is-snap-hover');
      if (lastHoverCard !== card) {
        card.classList.add('is-snap-hover');
        lastHoverCard = card;
      }
      if (lastPoolOver) { lastPoolOver.classList.remove('is-drop-over'); lastPoolOver = null; }
      return;
    }
    if (lastHoverCard) { lastHoverCard.classList.remove('is-snap-hover'); lastHoverCard = null; }
    const pool = e.target?.closest?.('[data-rm2-pool-drop]');
    if (pool) {
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
      if (lastPoolOver !== pool) {
        if (lastPoolOver) lastPoolOver.classList.remove('is-drop-over');
        pool.classList.add('is-drop-over');
        lastPoolOver = pool;
      }
    } else if (lastPoolOver) {
      lastPoolOver.classList.remove('is-drop-over');
      lastPoolOver = null;
    }
  });

  document.addEventListener('drop', async (e) => {
    if (rm2DragHotel) {
      const { taskId, hotelId } = rm2DragHotel;
      const targetHotel = e.target?.closest?.('[data-rm2-drag-hotel]');
      const side = lastHotelSide || 'before';
      rm2DragHotel = null;
      clearRm2HotelDragVisuals();
      if (targetHotel && taskId && hotelId) {
        const tgtHid = targetHotel.getAttribute('data-rm2-drag-hotel');
        if (tgtHid && tgtHid !== hotelId) {
          e.preventDefault();
          const board = state.logisticsBoards?.[taskId];
          if (!board) return;
          const cfg = JSON.parse(JSON.stringify(getEffectiveHotels(board)));
          const fromIdx = cfg.findIndex((h) => h.id === hotelId);
          const toIdxRaw = cfg.findIndex((h) => h.id === tgtHid);
          if (fromIdx >= 0 && toIdxRaw >= 0 && fromIdx !== toIdxRaw) {
            const [moved] = cfg.splice(fromIdx, 1);
            let insertIdx = cfg.findIndex((h) => h.id === tgtHid);
            if (side === 'after') insertIdx += 1;
            cfg.splice(insertIdx, 0, moved);
            board.hotels_config = cfg;
            render();
            try {
              const res = await callAppTool('app_save_hotels_config', { task_id: taskId, hotels_config: cfg, sync_rooms: false });
              if (res?.structuredContent?.logistics_board) state.logisticsBoards[taskId] = res.structuredContent.logistics_board;
              showToast('已调整酒店排序', 'check');
              render();
            } catch (err) {
              showToast(err?.message || '酒店排序保存失败', 'alert');
            }
          }
        }
      }
      return;
    }
    if (!rm2DragGuest) return;
    const { taskId, guestId } = rm2DragGuest;
    const dropHotelTab = e.target?.closest?.('[data-rm2-drag-hotel]');
    const targetSlot = e.target?.closest?.('[data-rm2-drop-guest]');
    const card = e.target?.closest?.('[data-rm2-room-card]');
    const pool = e.target?.closest?.('[data-rm2-pool-drop]');
    rm2DragGuest = null;
    clearRm2DragVisuals();
    document.querySelectorAll('.rm2-hotel-tab.is-guest-drop').forEach((el) => el.classList.remove('is-guest-drop'));

    const dropBoard = state.logisticsBoards?.[taskId];
    const dropTl = Array.isArray(dropBoard?.timeline_days) ? dropBoard.timeline_days : [];
    const dropClosed = new Set(Array.isArray(dropBoard?.closed_days) ? dropBoard.closed_days : []);
    const dropSelDay = state.roomSelectedDayByTask?.[taskId] || dropTl.find((d) => !dropClosed.has(d)) || dropTl[0] || '';

    if (dropHotelTab && taskId && guestId) {
      const tgtHid = dropHotelTab.getAttribute('data-rm2-drag-hotel');
      if (tgtHid) {
        e.preventDefault();
        try {
          const res = await callAppTool('app_logistics_room_action', {
            task_id: taskId,
            action: 'transfer_guest_hotel',
            payload: { guest_id: guestId, hotel_id: tgtHid, from_day: dropSelDay },
          });
          const sc = res?.structuredContent;
          if (sc?.logistics_board) state.logisticsBoards[taskId] = sc.logistics_board;
          const ar = sc?.action_result || {};
          const hName = ar.hotel_name || '目标酒店';
          showToast(
            ar.mode === 'transfer' && dropSelDay
              ? `已自 ${dropSelDay.slice(5)} 起转入「${hName}」（此前住宿保留原房）`
              : `已归入「${hName}」待分池`,
            'check',
          );
          render();
        } catch (err) {
          showToast(err?.message || '换店操作失败', 'alert');
        }
        return;
      }
    }

    if (targetSlot && taskId && guestId) {
      const tgtGid = targetSlot.getAttribute('data-rm2-drop-guest');
      const tgtRid = targetSlot.getAttribute('data-rm2-drop-room');
      if (tgtGid && tgtGid !== guestId) {
        e.preventDefault();
        try {
          const res = await callAppTool('app_logistics_room_action', {
            task_id: taskId,
            action: 'swap_guests',
            payload: { source_guest_id: guestId, target_guest_id: tgtGid, target_room_id: tgtRid, day: dropSelDay },
          });
          const sc = res?.structuredContent;
          if (sc?.logistics_board) state.logisticsBoards[taskId] = sc.logistics_board;
          const dLbl = dropSelDay ? `自 ${dropSelDay.slice(5)} 起` : '';
          showToast(sc?.action_result?.mode === 'room_to_room' ? `已${dLbl}互换两人房间（此前历史不动）` : `已${dLbl}替换入房（原住人员自当日起退回待分）`, 'check');
          render();
        } catch (err) {
          showToast(err?.message || '互换房间失败', 'alert');
        }
        return;
      }
    }

    if (card && taskId && guestId) {
      e.preventDefault();
      const rid = card.getAttribute('data-rm2-room-card');
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: taskId,
          action: 'place_guest_stay',
          payload: { room_id: rid, guest_id: guestId, from_day: dropSelDay },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[taskId] = res.structuredContent.logistics_board;
        const dropRes = res?.structuredContent?.action_result || {};
        if (dropRes.soft_pref_warning) {
          showToast(`已入房（房型偏好提醒：${dropRes.soft_pref_warning}）`, 'alert');
        } else if (Array.isArray(dropRes.moved_guest_ids) && dropRes.moved_guest_ids.length > 1) {
          showToast(`同住组 ${dropRes.moved_guest_ids.length} 人已整体入房`, 'check');
        } else if (dropRes.moved_from_other && dropSelDay) {
          showToast(`已自 ${dropSelDay.slice(5)} 起换房（此前历史不动）`, 'check');
        }
        render();
      } catch (err) {
        showToast(err?.message || '分房失败', 'alert');
      }
    } else if (pool && taskId && guestId) {
      e.preventDefault();
      try {
        const res = await callAppTool('app_logistics_room_action', {
          task_id: taskId,
          action: 'remove_guest_from_all',
          payload: { guest_id: guestId },
        });
        if (res?.structuredContent?.logistics_board) state.logisticsBoards[taskId] = res.structuredContent.logistics_board;
        showToast('已退回待分房列表', 'check');
        render();
      } catch (err) {
        showToast(err?.message || '退回失败', 'alert');
      }
    }
  });
})();


/* Sidebar Drag Resize (v1.1.4) */
(() => {
  let dragging = false;
  let startX = 0;
  let startW = 232;
  let sbEl = null;

  document.addEventListener('pointerdown', (e) => {
    const handle = e.target?.closest?.('[data-sb-resize="1"]');
    if (!handle || state.sidebarCollapsed || window.innerWidth < 640) return;
    sbEl = document.querySelector('.sidebar');
    if (!sbEl) return;
    dragging = true;
    startX = e.clientX;
    startW = sbEl.getBoundingClientRect().width || state.sidebarWidth || 232;
    sbEl.classList.add('is-resizing');
    e.preventDefault();
  });

  window.addEventListener('pointermove', (e) => {
    if (!dragging || !sbEl) return;
    const nextW = Math.max(176, Math.min(340, Math.round(startW + (e.clientX - startX))));
    sbEl.style.width = `${nextW}px`;
    state.sidebarWidth = nextW;
  });

  window.addEventListener('pointerup', () => {
    if (!dragging) return;
    dragging = false;
    if (sbEl) {
      sbEl.classList.remove('is-resizing');
      saveSidebarWidth(sbEl.getBoundingClientRect().width || state.sidebarWidth);
      sbEl = null;
    }
  });

  document.addEventListener('dblclick', (e) => {
    const handle = e.target?.closest?.('[data-sb-resize="1"]');
    if (!handle || state.sidebarCollapsed) return;
    const w = saveSidebarWidth(232);
    const el = document.querySelector('.sidebar');
    if (el) el.style.width = `${w}px`;
  });
})();


/* Rooms Pool Drag Resize */
(() => {
  let dragging = false;
  let startX = 0;
  let startW = 216;
  let poolEl = null;

  document.addEventListener('pointerdown', (e) => {
    const handle = e.target?.closest?.('[data-rm2-pool-resize="1"]');
    if (!handle) return;
    poolEl = handle.closest('.rm2-pool');
    if (!poolEl) return;
    dragging = true;
    startX = e.clientX;
    startW = poolEl.getBoundingClientRect().width || state.roomPoolWidth || 216;
    poolEl.classList.add('is-resizing');
    e.preventDefault();
  });

  window.addEventListener('pointermove', (e) => {
    if (!dragging || !poolEl) return;
    const nextW = Math.max(164, Math.min(360, Math.round(startW + (e.clientX - startX))));
    poolEl.style.width = `${nextW}px`;
    state.roomPoolWidth = nextW;
  });

  window.addEventListener('pointerup', () => {
    if (!dragging) return;
    dragging = false;
    if (poolEl) {
      poolEl.classList.remove('is-resizing');
      saveRoomPoolWidth(poolEl.getBoundingClientRect().width || state.roomPoolWidth);
      poolEl = null;
    }
  });

  document.addEventListener('dblclick', (e) => {
    const handle = e.target?.closest?.('[data-rm2-pool-resize="1"]');
    if (!handle) return;
    const w = saveRoomPoolWidth(216);
    const el = handle.closest('.rm2-pool');
    if (el) el.style.width = `${w}px`;
  });
})();


/* Rooms Hotel Tabs horizontal wheel scroll (v1.1.25) & Transfers chart wheel zoom (v1.1.49) */
document.addEventListener('wheel', (e) => {
  const tabs = e.target?.closest?.('.rm2-hotel-tabs');
  if (tabs && tabs.scrollWidth > tabs.clientWidth && Math.abs(e.deltaY) > Math.abs(e.deltaX)) {
    tabs.scrollLeft += e.deltaY;
    e.preventDefault();
    return;
  }
  const tfCanvas = e.target?.closest?.('[data-tf-zoom-canvas="1"]');
  if (tfCanvas && !e.shiftKey && Math.abs(e.deltaY) >= Math.abs(e.deltaX)) {
    e.preventDefault();
    const cur = Number(state.transferChartZoom || 1);
    const step = e.deltaY < 0 ? 0.1 : -0.1;
    const next = Math.round(Math.max(0.6, Math.min(2.2, cur + step)) * 100) / 100;
    if (next !== cur) {
      const plot = tfCanvas.querySelector('.tf-plot-area');
      const prevRatio = plot && plot.scrollWidth > plot.clientWidth
        ? plot.scrollLeft / (plot.scrollWidth - plot.clientWidth)
        : 0;
      state.transferChartZoom = next;
      render();
      const newPlot = document.querySelector('[data-tf-zoom-canvas="1"] .tf-plot-area');
      if (newPlot && newPlot.scrollWidth > newPlot.clientWidth) {
        newPlot.scrollLeft = prevRatio * (newPlot.scrollWidth - newPlot.clientWidth);
      }
    }
  }
}, { passive: false });

/* Rooms Shortcuts: Esc exits Gantt Fullscreen + Ctrl+Z Undo (v1.1.25) */
document.addEventListener('keydown', async (e) => {
  if (e.key === 'Escape' && state.roomGanttFullscreen) {
    state.roomGanttFullscreen = false;
    render();
    return;
  }
  if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.key.toLowerCase() !== 'z') return;
  const tag = (e.target?.tagName || '').toLowerCase();
  if (tag === 'input' || tag === 'textarea' || tag === 'select' || e.target?.isContentEditable) return;
  if (state.activeView !== 'project' || !state.activeProjectId) return;
  if (state.projectSubTab?.[state.activeProjectId] !== 'rooms') return;
  const board = state.logisticsBoards?.[state.activeProjectId];
  if (!board || !board.room_undo_depth) return;
  e.preventDefault();
  try {
    const res = await callAppTool('app_logistics_room_action', { task_id: state.activeProjectId, action: 'undo', payload: {} });
    if (res?.structuredContent?.logistics_board) state.logisticsBoards[state.activeProjectId] = res.structuredContent.logistics_board;
    showToast('已撤回上一步排房操作', 'check');
    render();
  } catch (err) {
    showToast(err?.message || '撤回失败', 'alert');
  }
});

document.addEventListener('input', (ev) => {
  const el = ev.target;
  if (!el || !el.getAttribute) return;
  const lk = el.getAttribute('data-lan-login');
  if (lk) {
    state.lanLoginForm = { ...(state.lanLoginForm || {}), [lk]: el.value, error: '' };
    return;
  }
  const dk = el.getAttribute('data-lan-draft');
  if (dk && state.lanAccountDraft) {
    state.lanAccountDraft[dk] = el.value;
  }
});

document.addEventListener('keydown', (ev) => {
  if (ev.key === 'Enter' && ev.target?.getAttribute?.('data-lan-login')) {
    const btn = document.querySelector('[data-action="lan-login-submit"]');
    if (btn) btn.click();
  }
});

// v1.1.42 Quiet background board refresh for LAN multi-user collaboration
(() => {
  let _quietRefreshing = false;
  async function quietRefreshBoard() {
    if (_quietRefreshing || document.hidden || imeGuard.composing) return;
    const isWeb = state.isStandaloneWeb;
    if (isWeb && !state.auth?.authenticated) return;
    if (!isWeb && !state.lanMode) return;
    const tid = state.activeProjectId;
    const sub = state.projectSubTab?.[tid] || 'overview';
    if (!tid || sub === 'overview') return;
    const ae = document.activeElement;
    if (ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA' || ae.tagName === 'SELECT')) return;
    if (state.fieldReportModal || state.hotelConfigModal || state.roomStayModal || state.roomPrefModal || state.roomDayCloseModal || state.transferFleetModalOpen) return;
    _quietRefreshing = true;
    try {
      const res = await callAppTool('app_get_logistics_board', { task_id: tid, view: sub });
      const nb = res?.structuredContent?.logistics_board || res?.logistics_board;
      if (nb) {
        const prevBoardSig = computeLogisticsBoardSig(state.logisticsBoards[tid]);
        const nextBoardSig = computeLogisticsBoardSig(nb);
        if (nextBoardSig === prevBoardSig) return;
        state.logisticsBoards[tid] = nb;
        const proj = getTask(tid);
        if (sub === 'master' && proj && updateMasterGridInPlace(proj)) return;
        if (sub === 'trips' && proj && updateTripsGridInPlace(proj)) return;
        render();
      }
    } catch {}
    finally { _quietRefreshing = false; }
  }
  setInterval(quietRefreshBoard, 45000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) quietRefreshBoard(); });
})();


// v1.1.47 Live Master Excel watcher (local desktop mode only; skipped in server mode where files change via web upload)
let _masterWatchBusy = false;
async function pollActiveMasterFileLive() {
  if (state.serverMode) return;
  if (_masterWatchBusy || imeGuard.composing) return;
  if (state.isStandaloneWeb && !state.auth?.authenticated) return;
  if (document.visibilityState !== 'visible') return;
  if (state.activeView !== 'project' || !state.activeProjectId) return;
  const tid = state.activeProjectId;
  const proj = (state.tasks || []).find((x) => x.id === tid);
  if (!proj || proj.status === 'running') return;
  _masterWatchBusy = true;
  try {
    const res = await callAppTool('app_sync_master_live', { task_id: tid, force: false });
    const sc = res?.structuredContent;
    if (sc?.sync_info?.changed) {
      if (sc.logistics_board) state.logisticsBoards[tid] = sc.logistics_board;
      if (sc.task && Array.isArray(state.tasks)) {
        const idx = state.tasks.findIndex((x) => x.id === tid);
        if (idx >= 0) state.tasks[idx] = sc.task;
      }
      const mCnt = sc.sync_info.master_count;
      showToast(`检测到总表已更新，已自动同步（${mCnt} 人）`, 'check');
      render();
    } else if (!state.logisticsBoards?.[tid]) {
      const bRes = await callAppTool('app_get_logistics_board', { task_id: tid });
      if (bRes?.structuredContent?.logistics_board) {
        state.logisticsBoards[tid] = bRes.structuredContent.logistics_board;
        render();
      }
    }
  } catch (_) {
    // ignore transient poll errors (e.g. Excel momentarily locking file)
  } finally {
    _masterWatchBusy = false;
  }
}
window.addEventListener('focus', () => { pollActiveMasterFileLive(); });
setInterval(() => { pollActiveMasterFileLive(); }, 15000);


document.addEventListener('change', async (ev) => {
  const input = ev.target;
  if (!input?.matches?.('input[data-cloud-upload], input[data-upload-master-input]')) return;
  const files = Array.from(input.files || []);
  const purpose = input.dataset.cloudUpload || 'master';
  const tid = input.dataset.taskId || input.getAttribute('data-upload-master-input') || '';
  const role = input.dataset.role || state.configDrafts[tid]?.new_table_role || 'master';
  if (!files.length) return;
  input.disabled = true;
  try {
    for (const file of files) {
      showToast('正在上传「' + file.name + '」…', 'paperclip');
      const result = await uploadBrowserFile(file, purpose, {
        task_id: tid, role, replace_id: input.dataset.replaceId || '',
      });
      if (purpose === 'template') state.pbForm.template_path = result.path;
      if (result.table && state.configDrafts[tid]) {
        const cfg = state.configDrafts[tid];
        const idx = cfg.linked_tables.findIndex(t => t.id === result.table.id);
        if (idx >= 0) cfg.linked_tables[idx] = result.table;
        else cfg.linked_tables.push(result.table);
      }
    }
    if (purpose !== 'template') await refreshState(true);
    render();
    if (purpose === 'master') {
      const sync = await callAppTool('app_sync_master_live', { task_id: tid, force: true });
      const data = sync.structuredContent || {};
      if (data.logistics_board) state.logisticsBoards[tid] = data.logistics_board;
      if (data.sync_info?.blocked) showToast('总表已上传，人数变化较大，请确认同步后生效', 'alert');
      else if (data.sync_info?.warning) showToast('总表已上传：' + data.sync_info.warning, 'alert');
      else showToast('总表已上传并同步', 'check');
      render();
    } else showToast('上传完成，文件已保存在服务器', 'check');
  } catch (err) { showToast(err.message || '上传失败', 'alert'); }
  finally { input.value = ''; input.disabled = false; }
});


/* ==================== v1.4.0 Dual-Space Chat & Collab APIs ==================== */
async function loadChatThreads() {
  if (!state.isStandaloneWeb || (state.auth?.loaded && !state.auth.authenticated)) return;
  try {
    const resp = await fetch('/api/chat/threads', { credentials: 'same-origin' });
    if (!resp.ok) return;
    const data = await resp.json();
    state.chat.loaded = true;
    state.chat.threads = Array.isArray(data.threads) ? data.threads : [];
    if (Array.isArray(data.models) && data.models.length > 0) {
      state.chat.models = data.models;
    }
    if (Array.isArray(data.model_options) && data.model_options.length > 0) {
      state.chat.modelOptions = data.model_options;
    } else if (Array.isArray(data.models)) {
      state.chat.modelOptions = data.models.map((m) => ({ value: m, label: m }));
    }
    if (data.default_model) {
      state.chat.defaultModel = data.default_model;
      if (!state.chat.selectedModel || (Array.isArray(data.models) && data.models.length > 0 && !data.models.includes(state.chat.selectedModel))) {
        state.chat.selectedModel = data.default_model;
      }
    }
    state.chat.apiConfigured = Boolean(data.api_configured);
    state.chat.apiConfigLoaded = true;
    render();
  } catch (_) {}
}

function isChatNearBottom(threshold = 130) {
  const box = document.getElementById('chatStream');
  if (!box) return true;
  return (box.scrollHeight - box.scrollTop - box.clientHeight) <= threshold;
}

function syncChatScrollBottomBtn() {
  const box = document.getElementById('chatStream');
  const btn = document.getElementById('chatScrollBottomBtn');
  if (!box || !btn) return;
  const dist = box.scrollHeight - box.scrollTop - box.clientHeight;
  btn.classList.toggle('is-visible', dist > 100);
}

function scrollChatToBottom(smooth = false) {
  const box = document.getElementById('chatStream');
  if (!box) return;
  if (smooth && typeof box.scrollTo === 'function') {
    box.scrollTo({ top: box.scrollHeight, behavior: 'smooth' });
  } else {
    box.scrollTop = box.scrollHeight;
  }
  syncChatScrollBottomBtn();
}

async function loadChatMessages(threadId) {
  if (!threadId || !state.isStandaloneWeb) return;
  try {
    const resp = await fetch(`/api/chat/messages?thread_id=${encodeURIComponent(threadId)}`, { credentials: 'same-origin' });
    if (!resp.ok) return;
    const data = await resp.json();
    state.chat.messagesByThread[threadId] = Array.isArray(data.messages) ? data.messages : [];
    const isActiveChat = state.chat.activeThreadId === threadId && state.activeView === 'chat';
    if (isActiveChat) {
      clearChatThreadUnread(threadId);
      chatPendingScrollBottom = true;
    }
    render();
    if (isActiveChat) {
      setTimeout(() => {
        if (state.chat.activeThreadId === threadId && state.activeView === 'chat') {
          scrollChatToBottom(false);
        }
      }, 80);
    }
  } catch (_) {}
}

async function archiveChatThread(threadId) {
  try {
    const resp = await fetch('/api/chat/thread/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ thread_id: threadId, archived: true }),
    });
    if (!resp.ok) {
      const e = await resp.json().catch(() => ({}));
      showToast(e.error || '归档会话失败', 'alert');
      return;
    }
    state.chat.threads = (state.chat.threads || []).filter((t) => t.thread_id !== threadId);
    clearChatThreadUnread(threadId);
    if (state.chat.activeThreadId === threadId) {
      state.chat.activeThreadId = '';
    }
    render();
    showToast('会话已归档', 'check');
  } catch (err) {
    showToast(err?.message || '归档会话失败', 'alert');
  }
}

async function deleteChatThread(threadId) {
  try {
    const resp = await fetch('/api/chat/thread/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ thread_id: threadId }),
    });
    if (!resp.ok) {
      const e = await resp.json().catch(() => ({}));
      showToast(e.error || '删除会话失败', 'alert');
      return;
    }
    state.chat.threads = (state.chat.threads || []).filter((t) => t.thread_id !== threadId);
    delete state.chat.messagesByThread[threadId];
    clearChatThreadUnread(threadId);
    if (state.chat.activeThreadId === threadId) {
      state.chat.activeThreadId = '';
    }
    render();
    showToast('会话已删除', 'check');
  } catch (err) {
    showToast(err?.message || '删除会话失败', 'alert');
  }
}

function autoResizeChatInput(el) {
  const ta = el || document.getElementById('chatDraftInput');
  if (!ta) return;
  const isMobile = typeof window !== 'undefined' && window.matchMedia && window.matchMedia('(max-width: 768px)').matches;
  const maxH = isMobile ? 168 : 240;
  const minH = isMobile ? 42 : 46;
  ta.style.height = 'auto';
  const nextH = Math.max(minH, Math.min(ta.scrollHeight, maxH));
  ta.style.height = `${nextH}px`;
  ta.style.overflowY = ta.scrollHeight > maxH ? 'auto' : 'hidden';
}

function focusChatInputIfDesktop() {
  try {
    if (window.matchMedia && window.matchMedia('(max-width: 768px)').matches) return;
  } catch (_) {}
  setTimeout(() => document.getElementById('chatDraftInput')?.focus(), 20);
}

async function polishChatDraft() {
  const raw = String(state.chat.draftText || '').trim();
  if (!raw || state.chat.polishing) return;
  state.chat.polishing = true;
  state.chat.error = '';
  render();
  try {
    const scope = state.chat.activeScope || 'ephemeral';
    const pid = scope === 'project' ? (state.chat.activeProjectId || '') : '';
    const proj = pid ? getTask(pid) : null;
    const contextHint = proj ? `当前处于项目「${proj.title}」协同工作台对话` : '当前处于通用临时对话';
    const resp = await fetch('/api/chat/optimize_prompt', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ text: raw, context_hint: contextHint }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok || !data.optimized) {
      showToast(data.error || '提示词润色失败', 'alert');
      return;
    }
    state.chat.lastRawDraft = raw;
    state.chat.draftText = String(data.optimized).trim();
    showToast('已润色提示词，可随时点「撤回润色」还原', 'sparkles');
  } catch (err) {
    showToast(err?.message || '润色请求异常', 'alert');
  } finally {
    state.chat.polishing = false;
    render();
  }
}

function stopChatMessage() {
  const tid = state.chat.activeThreadId || '';
  const key = tid || state.chat.pendingRunKey || '';
  const runObj = (tid && state.chat.runningThreads?.[tid]) || (key && state.chat.runningThreads?.[key]) || null;
  if (!runObj) return;
  runObj.userStopped = true;
  try {
    runObj.abortController?.abort();
  } catch (_) {}
}

async function copyChatMessage(msgIdx, btnEl) {
  const tid = state.chat.activeThreadId || '';
  const list = tid ? (state.chat.messagesByThread?.[tid] || []) : [];
  const msg = list[msgIdx];
  const raw = String(msg?.content || '');
  if (!raw) return;
  let ok = false;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(raw);
      ok = true;
    }
  } catch (_) {}
  if (!ok) {
    try {
      const ta = document.createElement('textarea');
      ta.value = raw;
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.select();
      ok = document.execCommand('copy');
      ta.remove();
    } catch (_) {}
  }
  if (ok) {
    if (btnEl) {
      const origHtml = btnEl.innerHTML;
      btnEl.classList.add('is-copied');
      btnEl.innerHTML = `${icon('check')}<span>已复制</span>`;
      setTimeout(() => {
        if (btnEl.isConnected) {
          btnEl.classList.remove('is-copied');
          btnEl.innerHTML = origHtml;
        }
      }, 1800);
    } else {
      showToast('已复制到剪贴板', 'check');
    }
  } else {
    showToast('复制失败，请手动长按选择', 'alert');
  }
}

async function retryLastUserMessage(msgId) {
  const tid = state.chat.activeThreadId || '';
  if (!tid || !msgId) return;
  if (state.chat.runningThreads?.[tid]) return;
  try {
    const resp = await fetch('/api/chat/messages/retry_rewind', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ thread_id: tid, message_id: msgId }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      showToast(data.error || '重试准备失败', 'alert');
      return;
    }
    const list = state.chat.messagesByThread[tid] || [];
    const cutIdx = list.findIndex((m) => m && m.msg_id === msgId);
    if (cutIdx >= 0) {
      state.chat.messagesByThread[tid] = list.slice(0, cutIdx);
    }
    state.chat.error = '';
    render();
    await sendChatMessage({
      overrideContent: String(data.content || ''),
      overrideAttachments: Array.isArray(data.attachments) ? data.attachments : [],
    });
  } catch (err) {
    showToast(err?.message || '重试失败，请稍后再试', 'alert');
  }
}

async function sendChatMessage(opts = {}) {
  if (!state.chat.runningThreads) state.chat.runningThreads = {};
  const initThreadId = state.chat.activeThreadId || '';
  if (initThreadId && state.chat.runningThreads[initThreadId]) return;
  if (!initThreadId && state.chat.pendingRunKey && state.chat.runningThreads[state.chat.pendingRunKey]) return;

  const isOverride = opts && (Object.prototype.hasOwnProperty.call(opts, 'overrideContent') || Object.prototype.hasOwnProperty.call(opts, 'overrideAttachments'));
  const content = String(isOverride ? (opts.overrideContent ?? '') : (state.chat.draftText || '')).trim();
  const rawAtts = isOverride
    ? (Array.isArray(opts.overrideAttachments) ? opts.overrideAttachments : [])
    : (Array.isArray(state.chat.attachments) ? state.chat.attachments : []);
  if (!isOverride && rawAtts.some((a) => a && a.status === 'uploading')) {
    showToast('附件正在上传中，请稍候…', 'paperclip');
    return;
  }
  if (!isOverride && rawAtts.some((a) => a && a.status === 'error')) {
    showToast('请先移除上传失败的附件', 'alert');
    return;
  }
  const attachments = rawAtts
    .filter((a) => a && a.status !== 'uploading' && a.status !== 'error')
    .map((a) => ({
      name: a.name || '附件',
      stage_id: a.stage_id || '',
      path: a.path || '',
      ext: a.ext || '',
      size: a.size || 0,
    }));
  if (!content && attachments.length === 0) return;

  const toolLabels = {
    get_project_overview: '项目态势总览',
    search_guests: '汇总表名单检索',
    search_reference_tables: '项目参考表检索',
    read_chat_attachment: '读取对话附件',
    reconcile_table_with_master: '外部表与总表比对',
    get_module_summary: '查询模块态势',
    get_business_capabilities: '核对操作权限',
    get_accommodation_context: '核对住宿与房态',
    set_guest_room_preferences: '设置住宿偏好',
    prepare_business_plan: '预演业务方案',
    execute_business_plan: '执行业务方案',
    upsert_master_guest_tool: '汇总表权威写入',
    batch_upsert_master_guests_tool: '批量更新汇总表',
    remove_master_guest_tool: '汇总表权威移出',
    list_logistics_exceptions: '异常与冲突排查',
    search_project_rules: '项目规则检索',
    propose_change_request: '发布变更协同',
    get_project_change_log: '项目变更审计日志',
    lookup_transport_schedule: '航班/车次时刻查询',
    generate_chat_file: '生成导出文件',
  };

  const startedAt = Date.now();
  let streamTid = initThreadId;
  let runKey = initThreadId || `_pending_${startedAt}`;
  const abortController = new AbortController();
  const runObj = { startedAt, streamText: '', streamTools: [], abortController, userStopped: false };
  state.chat.runningThreads[runKey] = runObj;
  if (!initThreadId) state.chat.pendingRunKey = runKey;

  state.chat.sending = true;
  state.chat.sendingStartedAt = startedAt;
  state.chat.error = '';
  state.chat.streamText = '';
  state.chat.streamTools = [];
  state.chat.plusMenuOpen = false;
  render();
  requestAnimationFrame(() => scrollChatToBottom(false));

  const isViewingThisStream = () => (
    state.activeView === 'chat'
    && (streamTid ? state.chat.activeThreadId === streamTid : !state.chat.activeThreadId)
  );

  const elapsedTimer = setInterval(() => {
    if (!isViewingThisStream()) return;
    const el = document.getElementById('chatLiveElapsed');
    if (el) {
      el.textContent = `${Math.max(0, (Date.now() - startedAt) / 1000).toFixed(1)}s`;
    }
  }, 200);

  let rafId = 0;
  const paintStreamDelta = () => {
    rafId = 0;
    if (!isViewingThisStream()) return;
    const bodyEl = document.getElementById('chatLiveStreamBody');
    const wasNearBottom = isChatNearBottom(140);
    if (!bodyEl) {
      render();
      if (wasNearBottom) requestAnimationFrame(() => scrollChatToBottom(false));
      return;
    }
    bodyEl.style.display = '';
    bodyEl.innerHTML = renderMarkdownLite(runObj.streamText);
    const bubbleEl = document.getElementById('chatLiveBubble');
    if (bubbleEl) {
      bubbleEl.classList.remove('chat-thinking');
      bubbleEl.classList.add('is-streaming-bubble');
    }
    const shimmerEl = document.getElementById('chatLiveShimmer');
    if (shimmerEl) shimmerEl.remove();
    const stageEl = document.getElementById('chatLiveStageLabel');
    if (stageEl) stageEl.textContent = '正在生成回复…';
    if (wasNearBottom) {
      scrollChatToBottom(false);
    } else {
      syncChatScrollBottomBtn();
    }
  };
  const scheduleStreamPaint = () => {
    if (!rafId) rafId = requestAnimationFrame(paintStreamDelta);
  };

  let metaApplied = false;
  let finalApplied = false;

  const applyThreadAndUser = (thr, userMsg) => {
    if (!thr || !thr.thread_id) return;
    const newTid = thr.thread_id;
    if (runKey !== newTid) {
      delete state.chat.runningThreads[runKey];
      if (state.chat.pendingRunKey === runKey) state.chat.pendingRunKey = '';
      runKey = newTid;
      state.chat.runningThreads[runKey] = runObj;
    }
    const shouldFollow = (!streamTid && !state.chat.activeThreadId) || (state.chat.activeThreadId === streamTid);
    streamTid = newTid;
    if (shouldFollow && state.activeView === 'chat') {
      state.chat.activeThreadId = newTid;
    }
    const idx = state.chat.threads.findIndex((t) => t.thread_id === newTid);
    if (idx >= 0) state.chat.threads.splice(idx, 1);
    state.chat.threads.unshift(thr);
    const list = state.chat.messagesByThread[newTid] || [];
    if (userMsg && !list.some((m) => m.msg_id === userMsg.msg_id)) {
      list.push(userMsg);
    }
    state.chat.messagesByThread[newTid] = list;
    state.chat.draftText = '';
    state.chat.lastRawDraft = '';
    state.chat.attachments = [];
  };

  try {
    const resp = await fetch('/api/chat/send_stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      credentials: 'same-origin',
      signal: abortController.signal,
      body: JSON.stringify({
        thread_id: initThreadId,
        scope: state.chat.activeScope || 'ephemeral',
        project_id: state.chat.activeScope === 'project' ? (state.chat.activeProjectId || '') : '',
        content,
        attachments,
        model: (Array.isArray(state.chat.models) && state.chat.models.includes(state.chat.selectedModel)) ? state.chat.selectedModel : (state.chat.defaultModel || 'gpt-4o-mini'),
        effort: state.chat.selectedEffort || 'balanced',
      }),
    });

    const ctype = String(resp.headers.get('content-type') || '').toLowerCase();
    if (!resp.ok || !ctype.includes('text/event-stream') || !resp.body) {
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        state.chat.error = data.error || `发送失败（HTTP ${resp.status}）`;
        return;
      }
      applyThreadAndUser(data.thread, data.user_message);
      if (data.thread?.thread_id && data.assistant_message) {
        state.chat.messagesByThread[data.thread.thread_id].push(data.assistant_message);
        if (state.activeView !== 'chat' || state.chat.activeThreadId !== data.thread.thread_id) {
          markChatThreadUnread(data.thread.thread_id);
        }
      }
      finalApplied = true;
      return;
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buf = '';

    const handleSseEvent = (evName, rawData) => {
      let payload = {};
      try {
        payload = JSON.parse(rawData);
      } catch {
        return;
      }
      if (evName === 'meta') {
        applyThreadAndUser(payload.thread, payload.user_message);
        metaApplied = true;
        render();
        if (isViewingThisStream()) requestAnimationFrame(() => scrollChatToBottom(false));
      } else if (evName === 'tool_start') {
        const t = String(payload.tool || '');
        runObj.streamTools.push({ tool: t, label: toolLabels[t] || t, done: false });
        if (isViewingThisStream()) {
          const near = isChatNearBottom(140);
          render();
          if (near) requestAnimationFrame(() => scrollChatToBottom(false));
        }
      } else if (evName === 'tool_done') {
        const t = String(payload.tool || '');
        const found = [...runObj.streamTools].reverse().find((x) => x.tool === t && !x.done);
        if (found) found.done = true;
        if (isViewingThisStream()) {
          const near = isChatNearBottom(140);
          render();
          if (near) requestAnimationFrame(() => scrollChatToBottom(false));
        }
      } else if (evName === 'delta') {
        runObj.streamText += String(payload.text || '');
        if (isViewingThisStream()) {
          state.chat.streamText = runObj.streamText;
          scheduleStreamPaint();
        }
      } else if (evName === 'done') {
        if (!metaApplied) applyThreadAndUser(payload.thread, payload.user_message);
        else if (payload.thread?.thread_id) {
          const idx = state.chat.threads.findIndex((t) => t.thread_id === payload.thread.thread_id);
          if (idx >= 0) state.chat.threads[idx] = payload.thread;
        }
        const tid = payload.thread?.thread_id || streamTid;
        if (tid && payload.assistant_message) {
          const list = state.chat.messagesByThread[tid] || [];
          if (!list.some((m) => m.msg_id === payload.assistant_message.msg_id)) {
            list.push(payload.assistant_message);
          }
          state.chat.messagesByThread[tid] = list;
          if (state.activeView !== 'chat' || state.chat.activeThreadId !== tid) {
            markChatThreadUnread(tid);
          }
          const tcs = Array.isArray(payload.assistant_message.tool_calls) ? payload.assistant_message.tool_calls : [];
          const projId = payload.thread?.project_id || state.chat.activeProjectId || '';
          if (projId && tcs.some((x) => x && (x.kind === 'master_upsert' || x.kind === 'master_remove' || x.kind === 'change_request' || x.kind === 'business_plan'))) {
            loadCollabRequests(projId);
            if (tcs.some((x) => x && (x.kind === 'master_upsert' || x.kind === 'master_remove' || x.kind === 'business_plan'))) {
              callAppTool('app_get_logistics_board', { task_id: projId }).catch(() => {});
            }
          }
        }
        finalApplied = true;
      }
    };

    const dispatchBlocks = (blocks) => {
      for (const blk of blocks) {
        if (!blk || !blk.trim()) continue;
        let evName = 'message';
        const dataLines = [];
        for (const line of blk.split(/\r?\n/)) {
          if (line.startsWith('event:')) evName = line.slice(6).trim();
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim());
        }
        if (dataLines.length > 0) {
          handleSseEvent(evName, dataLines.join('\n'));
        }
      }
    };

    while (true) {
      const { value, done } = await reader.read();
      if (done) {
        buf += decoder.decode();
        if (buf.trim()) {
          dispatchBlocks(buf.split(/\r?\n\r?\n/));
          buf = '';
        }
        break;
      }
      buf += decoder.decode(value, { stream: true });
      const blocks = buf.split(/\r?\n\r?\n/);
      buf = blocks.pop() || '';
      dispatchBlocks(blocks);
    }
    if (!finalApplied && streamTid) {
      const recovered = await recoverChatReply(streamTid);
      if (recovered && (state.activeView !== 'chat' || state.chat.activeThreadId !== streamTid)) {
        markChatThreadUnread(streamTid);
      }
    }
  } catch (err) {
    const tid = streamTid || '';
    if (runObj.userStopped || err?.name === 'AbortError') {
      state.chat.error = '';
      showToast('已停止生成', 'stop');
      if (tid) {
        setTimeout(() => { loadChatMessages(tid).then(() => render()).catch(() => {}); }, 350);
      }
    } else if (tid && !finalApplied) {
      const recovered = await recoverChatReply(tid);
      if (recovered) {
        if (state.activeView !== 'chat' || state.chat.activeThreadId !== tid) {
          markChatThreadUnread(tid);
        }
      } else {
        state.chat.error = '网络波动导致连接中断，后端可能仍在处理，请稍后下拉或点刷新查看回复';
      }
    } else {
      state.chat.error = err?.message || '网络异常，请稍后重试';
    }
  } finally {
    if (rafId) cancelAnimationFrame(rafId);
    clearInterval(elapsedTimer);
    const shouldScrollAfter = isViewingThisStream() && isChatNearBottom(160);
    delete state.chat.runningThreads[runKey];
    if (streamTid) delete state.chat.runningThreads[streamTid];
    if (state.chat.pendingRunKey === runKey) state.chat.pendingRunKey = '';
    state.chat.sending = Object.keys(state.chat.runningThreads).length > 0;
    state.chat.recovering = false;
    state.chat.sendingStartedAt = 0;
    state.chat.streamText = '';
    state.chat.streamTools = [];
    render();
    if (shouldScrollAfter) {
      requestAnimationFrame(() => scrollChatToBottom(false));
    }
  }
}

async function recoverChatReply(threadId) {
  if (!threadId) return false;
  const beforeList = state.chat.messagesByThread[threadId] || [];
  const lastAssistantBefore = [...beforeList].reverse().find((m) => m && m.role === 'assistant');
  const prevAssistId = lastAssistantBefore?.msg_id || '';
  state.chat.recovering = true;
  state.chat.error = '';
  render();
  for (let attempt = 0; attempt < 24; attempt++) {
    await new Promise((r) => setTimeout(r, attempt === 0 ? 1200 : 2500));
    try {
      await loadChatMessages(threadId);
      const list = state.chat.messagesByThread[threadId] || [];
      const latestAssist = [...list].reverse().find((m) => m && m.role === 'assistant');
      if (latestAssist && latestAssist.msg_id && latestAssist.msg_id !== prevAssistId) {
        state.chat.recovering = false;
        state.chat.error = '';
        const projId = state.chat.activeProjectId || '';
        if (projId) {
          loadCollabRequests(projId);
          loadLogisticsBoard(projId, true);
        }
        render();
        return true;
      }
    } catch (_) {}
  }
  state.chat.recovering = false;
  return false;
}

if (typeof document !== 'undefined' && !window.__zywooChatVisBound) {
  window.__zywooChatVisBound = true;
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && state.activeView === 'chat' && state.chat?.activeThreadId) {
      if (state.chat.sending || state.chat.recovering || state.chat.error) {
        loadChatMessages(state.chat.activeThreadId).then(() => {
          if (state.chat.error) state.chat.error = '';
          render();
        }).catch(() => {});
      }
    }
  });
}

async function loadLogisticsBoard(projectId, force = false) {
  const pid = String(projectId || '').trim();
  if (!pid) return null;
  if (!force && state.logisticsBoards?.[pid]) return state.logisticsBoards[pid];
  try {
    const view = state.projectSubTab?.[pid] || 'master';
    const res = await callAppTool('app_get_logistics_board', { task_id: pid, view });
    if (res?.structuredContent?.logistics_board) {
      state.logisticsBoards[pid] = res.structuredContent.logistics_board;
      const curSub = state.activeView === 'project' && state.activeProjectId === pid
        ? (state.projectSubTab?.[pid] || 'overview')
        : '';
      const proj = getTask(pid);
      if (curSub === 'master' && proj && updateMasterGridInPlace(proj)) {
        return state.logisticsBoards[pid];
      }
      if (curSub === 'trips' && (state.tripsViewMode?.[pid] || 'cards') === 'table' && proj && updateTripsGridInPlace(proj)) {
        return state.logisticsBoards[pid];
      }
      render();
      return state.logisticsBoards[pid];
    }
  } catch (_) {}
  return null;
}

async function loadCollabRequests(projectId) {
  if (!projectId || !state.isStandaloneWeb) return;
  state.collab.loading = true;
  try {
    const resp = await fetch(`/api/collab/requests?project_id=${encodeURIComponent(projectId)}`, { credentials: 'same-origin' });
    if (!resp.ok) return;
    const data = await resp.json();
    state.collab.requestsByProject[projectId] = Array.isArray(data.requests) ? data.requests : [];
  } catch (_) {
  } finally {
    state.collab.loading = false;
    const curSub = state.activeView === 'project' && state.activeProjectId === projectId
      ? (state.projectSubTab?.[projectId] || 'overview')
      : '';
    const needRender = Boolean(state.collabDrawer?.open) || curSub === 'collab' || curSub === 'dashboard';
    if (needRender) {
      render();
    }
  }
}

async function submitCollabRequest(projectId) {
  const f = state.collab.form || {};
  const target = String(f.target_entity || '').trim();
  const summary = String(f.summary || '').trim();
  if (!target || !summary) {
    showToast('请填写变更对象和变更说明', 'alert');
    return;
  }
  try {
    const resp = await fetch('/api/collab/requests', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({
        project_id: projectId,
        target_entity: target,
        summary,
        impact_level: f.impact_level || (isLanGuest() ? 'L1' : 'NOTIFY'),
        affected_modules: Array.isArray(f.affected_modules) ? f.affected_modules : ['trips', 'transfers', 'rooms', 'meals'],
      }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      showToast(data.error || '发布变更协同失败', 'alert');
      return;
    }
    state.collab.composerOpen = false;
    state.collab.form = { target_entity: '', summary: '', impact_level: isLanGuest() ? 'L1' : 'NOTIFY', affected_modules: ['trips', 'transfers', 'rooms', 'meals'] };
    showToast('已发布至变更协同流', 'check');
    await loadCollabRequests(projectId);
  } catch (err) {
    showToast(err?.message || '发布变更协同失败', 'alert');
  }
}

async function decideCollabRequest(reqId, module, decision) {
  try {
    const resp = await fetch('/api/collab/requests/decide', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ req_id: reqId, module, decision }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      showToast(data.error || '更新跟进状态失败', 'alert');
      return;
    }
    const updated = data.request;
    if (updated && updated.project_id) {
      const arr = state.collab.requestsByProject[updated.project_id] || [];
      const idx = arr.findIndex((r) => r.req_id === updated.req_id);
      if (idx >= 0) arr[idx] = updated;
      else arr.unshift(updated);
      state.collab.requestsByProject[updated.project_id] = arr;
    }
    showToast(decision === 'acknowledged' ? '已知悉，业务数据未改动' : (decision === 'approved' ? '已记录完成跟进' : '已忽略该条协同建议'), 'check');
    render();
  } catch (err) {
    showToast(err?.message || '更新跟进状态失败', 'alert');
  }
}

async function loadAutomationJobs() {
  if (!state.isStandaloneWeb) return;
  state.automationModal.loading = true;
  render();
  try {
    const resp = await fetch('/api/agent/jobs?limit=30', { credentials: 'same-origin' });
    if (resp.ok) {
      const data = await resp.json();
      state.automationModal.jobs = Array.isArray(data.jobs) ? data.jobs : [];
    }
  } catch (_) {
  } finally {
    state.automationModal.loading = false;
    render();
  }
}

document.addEventListener('input', (ev) => {
  const el = ev.target;
  const field = el?.getAttribute?.('data-field');
  if (!field) return;
  if (field === 'chat-draft') {
    state.chat.draftText = el.value;
    autoResizeChatInput(el);
    const btn = document.querySelector('[data-action="chat-send"]');
    if (btn) {
      const ready = (Boolean(el.value.trim()) || (state.chat.attachments || []).length > 0) && !state.chat.sending;
      btn.disabled = !ready;
      btn.classList.toggle('is-ready', ready);
    }
    const pbtn = document.querySelector('[data-action="chat-polish-draft"]');
    if (pbtn && !state.chat.polishing) {
      pbtn.disabled = !Boolean(el.value.trim());
    }
  } else if (field === 'collab-target') {
    state.collab.form.target_entity = el.value;
  } else if (field === 'collab-summary') {
    state.collab.form.summary = el.value;
  }
});

document.addEventListener('change', async (ev) => {
  const el = ev.target;
  if (el?.id === 'chatAttachInput') {
    const files = Array.from(el.files || []);
    el.value = '';
    if (!files.length) return;
    uploadChatFiles(files);
    return;
  }
  const field = el?.getAttribute?.('data-field');
  if (!field) return;
  if (field === 'chat-new-project') {
    const pid = el.value || '';
    if (pid) {
      state.chat.activeThreadId = '';
      state.chat.activeScope = 'project';
      state.chat.activeProjectId = pid;
      state.sidebarProjectExpanded[pid] = true;
      state.chat.error = '';
      loadCollabRequests(pid);
      render();
      focusChatInputIfDesktop();
    }
    return;
  }
  if (field === 'chat-model') {
    state.chat.selectedModel = el.value;
    if (state.chat.activeThreadId) {
      fetch('/api/chat/thread/update', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ thread_id: state.chat.activeThreadId, model: el.value }),
      }).catch(() => {});
    }
  } else if (field === 'chat-effort') {
    state.chat.selectedEffort = el.value;
    if (state.chat.activeThreadId) {
      fetch('/api/chat/thread/update', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ thread_id: state.chat.activeThreadId, effort: el.value }),
      }).catch(() => {});
    }
  } else if (field === 'collab-impact') {
    state.collab.form.impact_level = el.value;
    render();
  } else if (field === 'collab-mod') {
    const mod = el.getAttribute('data-mod');
    const cur = new Set(state.collab.form.affected_modules || []);
    if (el.checked) cur.add(mod);
    else cur.delete(mod);
    state.collab.form.affected_modules = Array.from(cur);
    render();
  }
});

document.addEventListener('keydown', (ev) => {
  const el = ev.target;
  if (el?.id === 'chatDraftInput' && ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) {
    ev.preventDefault();
    sendChatMessage();
  }
});

setTimeout(() => { loadChatThreads(); }, 400);


async function loadModuleSheet(projectId, moduleKey) {
  if (!projectId || !state.isStandaloneWeb) return;
  state.sheetDrawer.loading = true;
  render();
  try {
    const resp = await fetch(
      `/api/module/sheet?project_id=${encodeURIComponent(projectId)}&module=${encodeURIComponent(moduleKey || 'master')}`,
      { credentials: 'same-origin' }
    );
    if (resp.ok) {
      state.sheetDrawer.data = await resp.json();
    } else {
      const err = await resp.json().catch(() => ({}));
      showToast(err.error || '加载模块表单失败', 'alert');
    }
  } catch (err) {
    showToast(err?.message || '加载模块表单失败', 'alert');
  } finally {
    state.sheetDrawer.loading = false;
    render();
  }
}

document.addEventListener('input', (ev) => {
  const el = ev.target;
  const field = el?.getAttribute?.('data-field');
  if (!field) return;
  if (ev.isComposing || imeGuard.composing) return;
  const restoreFocus = (sel) => {
    const ref = document.querySelector(sel);
    if (ref) {
      ref.focus();
      const len = ref.value.length;
      try { ref.setSelectionRange(len, len); } catch {}
    }
  };
  if (field === 'sheet-drawer-search') {
    state.sheetDrawer.search = el.value;
    if (!updateSheetDrawerGridInPlace()) {
      render();
      restoreFocus('input[data-field="sheet-drawer-search"]');
    }
  } else if (field === 'master-search') {
    const pid = el.getAttribute('data-id') || '';
    if (pid) {
      state.masterSearch[pid] = el.value;
      const proj = getTask(pid);
      if (!proj || !updateMasterGridInPlace(proj)) {
        render();
        restoreFocus(`input[data-field="master-search"][data-id="${pid}"]`);
      }
    }
  } else if (field === 'master-col-filter-search') {
    if (state.masterColFilterOpen) {
      state.masterColFilterOpen.search = el.value;
      render();
      restoreFocus('input[data-field="master-col-filter-search"]');
    }
  } else if (field === 'master-new-group-name') {
    if (state.masterGroupConfigOpen) {
      state.masterGroupConfigOpen.newGroupName = el.value;
    }
  } else if (field === 'meals-search') {
    const pid = el.getAttribute('data-id') || '';
    if (pid) {
      state.mealsSearch[pid] = el.value;
      render();
      restoreFocus(`input[data-field="meals-search"][data-id="${pid}"]`);
    }
  } else if (field === 'transfer-search') {
    const pid = el.getAttribute('data-id') || '';
    if (pid) {
      state.transferSearch[pid] = el.value;
      render();
      restoreFocus(`input[data-field="transfer-search"][data-id="${pid}"]`);
    }
  }
});

document.addEventListener('input', (ev) => {
  const el = ev.target;
  const mf = el?.getAttribute?.('data-me-field');
  if (mf && state.masterEditModal) {
    state.masterEditModal[mf] = el.value;
  }
});

document.addEventListener('change', async (ev) => {
  const el = ev.target;
  const mf = el?.getAttribute?.('data-me-field');
  if (mf && state.masterEditModal) {
    state.masterEditModal[mf] = el.value;
    return;
  }
  const chgAct = el?.getAttribute?.('data-action-change');
  if (chgAct === 'master-assign-col-group') {
    const pid = el.getAttribute('data-id') || '';
    const colKey = el.getAttribute('data-col') || '';
    if (pid && colKey) {
      const cfg = cloneMasterGroupConfig(pid);
      cfg.colMap[colKey] = String(el.value || '');
      saveMasterColGroupConfig(pid, cfg);
      // If user explicitly assigns a hidden column to a group, ensure it is visible so the group count & table align immediately
      const hidden = new Set(Array.isArray(state.masterHiddenCols) ? state.masterHiddenCols : []);
      if (hidden.has(colKey)) {
        hidden.delete(colKey);
        saveMasterHiddenCols(Array.from(hidden));
      }
      render();
    }
    return;
  }
  if (chgAct === 'master-rename-group') {
    const pid = el.getAttribute('data-id') || '';
    const grpId = el.getAttribute('data-group') || '';
    const nextLabel = String(el.value || '').trim();
    if (pid && grpId && nextLabel) {
      const cfg = cloneMasterGroupConfig(pid);
      const targetGrp = cfg.groups.find((g) => g.id === grpId);
      if (targetGrp) {
        targetGrp.label = nextLabel;
        targetGrp.short = nextLabel.slice(0, 4);
        saveMasterColGroupConfig(pid, cfg);
        render();
      }
    }
    return;
  }
  if (el?.id === 'sheetImportFileInput' && el.files?.length && state.sheetImportModal) {
    const file = el.files[0];
    const im = state.sheetImportModal;
    im.loading = true;
    im.error = '';
    im.preview = null;
    render();
    try {
      const dataB64 = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => {
          const s = String(reader.result || '');
          const idx = s.indexOf(',');
          resolve(idx >= 0 ? s.slice(idx + 1) : s);
        };
        reader.onerror = () => reject(new Error('读取本地文件失败'));
        reader.readAsDataURL(file);
      });
      const resp = await fetch('/api/module/sheet/import_preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({
          project_id: im.projectId,
          module: im.module,
          filename: file.name,
          data_b64: dataB64,
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data.ok) {
        im.error = data.error || '解析或校验表格失败';
      } else {
        im.preview = data;
      }
    } catch (err) {
      im.error = err?.message || '上传解析失败';
    } finally {
      im.loading = false;
      el.value = '';
      render();
    }
  }
});


async function loadProjectDashboard(projectId) {
  if (!projectId) return;
  const owner = accountStorageKey(state.auth, 'dashboard');
  const selectedDay = state.dashboard.selectedDayByProject[projectId] || '';
  state.dashboard.loading = true;
  state.dashboard.errorByProject = state.dashboard.errorByProject || {};
  state.dashboard.errorByProject[projectId] = '';
  render();
  try {
    const resp = await fetch(`/api/project/dashboard?project_id=${encodeURIComponent(projectId)}${selectedDay ? `&day=${encodeURIComponent(selectedDay)}` : ''}`, { credentials: 'same-origin' });
    const data = await resp.json().catch(() => null);
    if (owner !== accountStorageKey(state.auth, 'dashboard') || selectedDay !== (state.dashboard.selectedDayByProject[projectId] || '')) return;
    if (resp.ok && data && data.ok) {
      state.dashboard.dataByProject[projectId] = data;
      const localLayout = readLocal(accountStorageKey(state.auth, 'dashboard'));
      const allowed = new Set((data.layout || []).map(w => w.id));
      if (!state.dashboard.layout) state.dashboard.layout = data.preferences_saved ? data.layout : Array.isArray(localLayout) ? localLayout.filter(w => allowed.has(w.id)) : data.layout;
      state.dashboard.layout = (state.dashboard.layout || []).filter(w => allowed.has(w.id));
      if (data.warning) state.dashboard.errorByProject[projectId] = data.warning;
    } else {
      if ([401,403].includes(resp.status)) {delete state.dashboard.dataByProject[projectId];state.dashboard.layout=null;}
      state.dashboard.errorByProject[projectId] = (data && data.error) || `态势接口返回 HTTP ${resp.status}`;
    }
  } catch (err) {
    state.dashboard.errorByProject[projectId] = err?.message || '无法连接项目态势接口';
  } finally {
    state.dashboard.loading = false;
    render();
  }
}


function saveDashboardLayout() {
  const revision = ++dashboardSaveRevision;
  const layout = (state.dashboard.layout || []).map(w => ({...w}));
  const owner = accountStorageKey(state.auth, 'dashboard');
  writeLocal(owner, layout);
  state.dashboard.saveStatus = '保存中…';
  dashboardSaveChain = dashboardSaveChain.catch(() => {}).then(async () => {
    if (revision !== dashboardSaveRevision || owner !== accountStorageKey(state.auth, 'dashboard') || !state.auth.authenticated) return;
    try {
      const response = await fetch('/api/dashboard/preferences', {method:'POST',credentials:'same-origin',keepalive:true,headers:{'Content-Type':'application/json'},body:JSON.stringify({layout})});
      if (!response.ok) throw new Error('save failed');
      if (revision === dashboardSaveRevision && owner === accountStorageKey(state.auth, 'dashboard')) state.dashboard.saveStatus = '已保存到当前账号';
    } catch {
      if (revision === dashboardSaveRevision && owner === accountStorageKey(state.auth, 'dashboard')) state.dashboard.saveStatus = '已保存在此设备，服务器暂未保存';
    }
    if (revision === dashboardSaveRevision) render();
  });
}

document.addEventListener('change', ev => {
  const wid = ev.target?.dataset?.dashboardChart;
  if (wid) {
    const data = state.dashboard.dataByProject[state.activeProjectId];
    state.dashboard.layout = (state.dashboard.layout || data?.layout || []).map(w=>w.id===wid?{...w,chart:chartType(wid,ev.target.value)}:{...w});
    state.dashboard.selection = null;
    saveDashboardLayout();render();
    document.querySelector(`[data-dashboard-chart="${wid}"]`)?.focus();
    return;
  }
  const kind = ev.target?.dataset?.dashboardDate;
  if (!kind) return;
  state.dashboard.selection = null;
  if (kind === 'rooms') {
    state.dashboard.selectedDayByProject[state.activeProjectId] = ev.target.value;
    loadProjectDashboard(state.activeProjectId);
  } else {
    const pid = state.activeProjectId;
    state.dashboard.chartDaysByProject[pid] = {...state.dashboard.chartDaysByProject[pid], [kind]:ev.target.value};
    render();
  }
});
document.addEventListener('fullscreenchange', () => {
  if (!document.fullscreenElement && state.dashboard.fullscreen) {state.dashboard.fullscreen=false;render();}
});
document.addEventListener('keydown', ev => {
  const node = ev.target?.closest?.('.db-chart-interactive [role="button"]');
  if (node && ['Enter',' '].includes(ev.key)) {ev.preventDefault();node.dispatchEvent(new MouseEvent('click',{bubbles:true}));}
  if (!state.dashboard.customizeOpen) return;
  if (ev.key === 'Escape') {state.dashboard.customizeOpen=false;render();document.querySelector('[data-action="dash-custom-open"]')?.focus();}
  if (ev.key === 'Tab') {
    const controls = [...document.querySelectorAll('.db-customizer button:not([disabled]), .db-customizer select')];
    const at = controls.indexOf(document.activeElement);
    if (ev.shiftKey && at <= 0) {ev.preventDefault();controls.at(-1)?.focus();}
    else if (!ev.shiftKey && at === controls.length-1) {ev.preventDefault();controls[0]?.focus();}
  }
});

// Meals v3 strategy select, modal draft sync, backdrop/outside-click close, drag-and-drop & zero-jump legend hover
document.addEventListener('change', (ev) => {
  const sel = ev.target?.closest?.('select[data-action="ml2-cfg-change"]');
  if (sel) {
    const pid = sel.getAttribute('data-id') || state.activeProjectId || '';
    const cfgKey = sel.getAttribute('data-cfg') || '';
    if (!pid || !cfgKey) return;
    const ui = getMealUI(pid);
    const board = state.logisticsBoards?.[pid];
    const cur = getActiveSeatingConfig(board, ui, ui.activeKey);
    cur[cfgKey] = cfgKey === 'std_cap' ? Number(sel.value) : sel.value;
    ui.draftCfg = cur;
    render();
    return;
  }
  const sw = ev.target?.closest?.('input[data-ml2-field="need_seating"]');
  if (sw) {
    const pid = sw.getAttribute('data-id') || state.activeProjectId || '';
    const sl = sw.getAttribute('data-slot') || '';
    if (!pid || !sl) return;
    const ui = getMealUI(pid);
    const board = state.logisticsBoards?.[pid];
    if (!ui.dayDraft) ui.dayDraft = JSON.parse(JSON.stringify(getDayPlan(board, ui.editDay || '')));
    if (!ui.dayDraft[sl]) ui.dayDraft[sl] = { mode: '统一桌餐', note: '', need_seating: false };
    ui.dayDraft[sl].need_seating = Boolean(sw.checked);
  }
});

document.addEventListener('input', (ev) => {
  const inp = ev.target?.closest?.('input[data-ml2-field="note"]');
  if (!inp) return;
  const pid = inp.getAttribute('data-id') || state.activeProjectId || '';
  const sl = inp.getAttribute('data-slot') || '';
  if (!pid || !sl) return;
  const ui = getMealUI(pid);
  const board = state.logisticsBoards?.[pid];
  if (!ui.dayDraft) ui.dayDraft = JSON.parse(JSON.stringify(getDayPlan(board, ui.editDay || '')));
  if (!ui.dayDraft[sl]) ui.dayDraft[sl] = { mode: '自行安排·事后报销', note: '', need_seating: false };
  ui.dayDraft[sl].note = inp.value;
});

document.addEventListener('click', (ev) => {
  if (ev.target && ev.target.hasAttribute && ev.target.hasAttribute('data-ml2-backdrop')) {
    const kind = ev.target.getAttribute('data-ml2-backdrop');
    const pid = ev.target.getAttribute('data-id') || state.activeProjectId || '';
    if (pid) {
      const ui = getMealUI(pid);
      if (kind === 'day') { ui.editDay = null; ui.dayDraft = null; ui.presetsDraft = null; }
      else if (kind === 'table') { ui.editTableId = null; }
      else if (kind === 'ext') { ui.extModalOpen = false; }
      render();
    }
    return;
  }
  const pid = state.activeProjectId || '';
  if (pid && state.mealsUI?.[pid]?.selectedGuestIds?.length) {
    if (!ev.target?.closest?.('[data-ml2-popover]') && !ev.target?.closest?.('[data-action="ml2-select-guest"]')) {
      state.mealsUI[pid].selectedGuestIds = [];
      state.mealsUI[pid].menuAnchor = null;
      render();
    }
  }
});

document.addEventListener('keydown', (ev) => {
  if (ev.key !== 'Escape') return;
  const pid = state.activeProjectId || '';
  const ui = pid ? state.mealsUI?.[pid] : null;
  if (!ui) return;
  if (ui.editDay || ui.editTableId || ui.extModalOpen || (ui.selectedGuestIds && ui.selectedGuestIds.length)) {
    ui.editDay = null;
    ui.dayDraft = null;
    ui.presetsDraft = null;
    ui.editTableId = null;
    ui.extModalOpen = false;
    ui.selectedGuestIds = [];
    ui.menuAnchor = null;
    render();
  }
});

// Drag & Drop for Meals v3 (guest chip -> table/pool, table header -> table swap)
let _ml2DragState = null;

document.addEventListener('dragstart', (ev) => {
  const gEl = ev.target?.closest?.('[data-ml2-drag-guest]');
  if (gEl) {
    if (!canEditSubTab('meals')) { ev.preventDefault(); return; }
    const pid = gEl.getAttribute('data-id') || state.activeProjectId || '';
    const gid = gEl.getAttribute('data-ml2-drag-guest') || '';
    if (!pid || !gid) return;
    const ui = getMealUI(pid);
    const ids = (ui.selectedGuestIds || []).includes(gid) ? [...ui.selectedGuestIds] : [gid];
    _ml2DragState = { kind: 'guest', pid, ids };
    ev.dataTransfer?.setData('text/plain', ids.join(','));
    if (ev.dataTransfer) ev.dataTransfer.effectAllowed = 'move';
    gEl.classList.add('is-dragging-chip');
    return;
  }
  const tEl = ev.target?.closest?.('[data-ml2-drag-table]');
  if (tEl) {
    if (ev.target?.closest?.('button')) { ev.preventDefault(); return; }
    if (!canEditSubTab('meals')) { ev.preventDefault(); return; }
    const pid = tEl.getAttribute('data-id') || state.activeProjectId || '';
    const mid = tEl.getAttribute('data-ml2-drag-table') || '';
    if (!pid || !mid) return;
    _ml2DragState = { kind: 'table', pid, mealId: mid };
    ev.dataTransfer?.setData('text/plain', mid);
    if (ev.dataTransfer) ev.dataTransfer.effectAllowed = 'move';
    const card = tEl.closest('.ml2-table-card');
    if (card) card.classList.add('is-dragging-src');
  }
});

document.addEventListener('dragover', (ev) => {
  if (!_ml2DragState) return;
  if (_ml2DragState.kind === 'guest') {
    const dropTbl = ev.target?.closest?.('[data-ml2-drop-table]');
    const dropPool = ev.target?.closest?.('[data-ml2-drop-pool]');
    const zone = dropTbl || dropPool;
    if (!zone) return;
    ev.preventDefault();
    if (ev.dataTransfer) ev.dataTransfer.dropEffect = 'move';
    document.querySelectorAll('.ml2-table-card.is-drag-over, .ml2-unseated.is-drag-over').forEach((el) => {
      if (el !== zone) el.classList.remove('is-drag-over');
    });
    zone.classList.add('is-drag-over');
  } else if (_ml2DragState.kind === 'table') {
    const dropTbl = ev.target?.closest?.('[data-ml2-drop-table]');
    if (!dropTbl) return;
    const dstId = dropTbl.getAttribute('data-ml2-drop-table') || '';
    if (!dstId || dstId === _ml2DragState.mealId) return;
    ev.preventDefault();
    if (ev.dataTransfer) ev.dataTransfer.dropEffect = 'move';
    document.querySelectorAll('.ml2-table-card.is-drag-over').forEach((el) => {
      if (el !== dropTbl) el.classList.remove('is-drag-over');
    });
    dropTbl.classList.add('is-drag-over');
  }
});

document.addEventListener('dragleave', (ev) => {
  if (!_ml2DragState) return;
  const zone = ev.target?.closest?.('[data-ml2-drop-table], [data-ml2-drop-pool]');
  if (zone && !zone.contains(ev.relatedTarget)) {
    zone.classList.remove('is-drag-over');
  }
});

document.addEventListener('drop', async (ev) => {
  if (!_ml2DragState) return;
  const st = _ml2DragState;
  _ml2DragState = null;
  document.querySelectorAll('.is-drag-over, .is-dragging-src, .is-dragging-chip').forEach((el) => {
    el.classList.remove('is-drag-over', 'is-dragging-src', 'is-dragging-chip');
  });
  if (!canEditSubTab('meals')) return;

  if (st.kind === 'guest') {
    const dropTbl = ev.target?.closest?.('[data-ml2-drop-table]');
    const dropPool = ev.target?.closest?.('[data-ml2-drop-pool]');
    if (!dropTbl && !dropPool) return;
    ev.preventDefault();
    const targetMlid = dropTbl ? (dropTbl.getAttribute('data-ml2-drop-table') || '') : '';
    const ui = getMealUI(st.pid);
    const [meal_date, meal_slot] = (ui.activeKey || '|晚餐').split('|');
    try {
      const res = await callAppTool('app_logistics_meal_action', {
        task_id: st.pid,
        action: 'move_guest',
        payload: { guest_ids: st.ids, meal_date: meal_date || '', meal_slot: meal_slot || '晚餐', target_meal_id: targetMlid },
      });
      if (res?.structuredContent?.logistics_board) state.logisticsBoards[st.pid] = res.structuredContent.logistics_board;
      ui.selectedGuestIds = [];
      ui.menuAnchor = null;
      showToast(targetMlid ? `已拖入 ${st.ids.length} 人` : `已将 ${st.ids.length} 人退回待排池`, 'check');
      render();
    } catch (err) {
      showToast(err?.message || '拖拽调整失败', 'alert');
    }
  } else if (st.kind === 'table') {
    const dropTbl = ev.target?.closest?.('[data-ml2-drop-table]');
    if (!dropTbl) return;
    const dstId = dropTbl.getAttribute('data-ml2-drop-table') || '';
    if (!dstId || dstId === st.mealId) return;
    ev.preventDefault();
    const ui = getMealUI(st.pid);
    try {
      const res = await callAppTool('app_logistics_meal_action', {
        task_id: st.pid,
        action: 'swap_tables',
        payload: { meal_id_a: st.mealId, meal_id_b: dstId },
      });
      if (res?.structuredContent?.logistics_board) state.logisticsBoards[st.pid] = res.structuredContent.logistics_board;
      ui.swappedIds = [st.mealId, dstId];
      showToast('已互换两张餐桌位置', 'check');
      render();
      setTimeout(() => {
        if (state.mealsUI?.[st.pid]) {
          state.mealsUI[st.pid].swappedIds = [];
          document.querySelectorAll('.ml2-table-card.is-just-swapped').forEach((el) => el.classList.remove('is-just-swapped'));
        }
      }, 900);
    } catch (err) {
      showToast(err?.message || '互换桌位失败', 'alert');
    }
  }
});

document.addEventListener('dragend', () => {
  _ml2DragState = null;
  document.querySelectorAll('.is-drag-over, .is-dragging-src, .is-dragging-chip').forEach((el) => {
    el.classList.remove('is-drag-over', 'is-dragging-src', 'is-dragging-chip');
  });
});

document.addEventListener('mouseover', (ev) => {
  const card = ev.target?.closest?.('.ml2-table-card[data-ml2-table-depts]');
  if (!card) return;
  const root = card.closest('.ml2-root');
  if (!root) return;
  const pid = root.getAttribute('data-ml2-root') || state.activeProjectId || '';
  if (pid) getMealUI(pid).hoveredMealId = card.getAttribute('data-ml2-table-id') || '';
  const legend = root.querySelector('.ml2-legend');
  if (!legend) return;
  const tName = card.getAttribute('data-ml2-table-name') || '';
  const raw = card.getAttribute('data-ml2-table-depts') || '';
  const map = {};
  for (const seg of raw.split('|')) {
    if (!seg) continue;
    const idx = seg.lastIndexOf(':');
    if (idx > 0) map[seg.slice(0, idx)] = Number(seg.slice(idx + 1) || 0);
  }
  const statusEl = legend.querySelector('[data-ml2-hover-status]');
  if (statusEl) statusEl.textContent = `${tName} · 含 ${Object.keys(map).length} 个部门`;
  legend.querySelectorAll('[data-ml2-leg-dept]').forEach((row) => {
    const dn = row.getAttribute('data-ml2-leg-dept') || '';
    const hit = Object.prototype.hasOwnProperty.call(map, dn);
    row.classList.toggle('is-hover-hit', hit);
    row.classList.toggle('is-hover-dim', !hit && Object.keys(map).length > 0);
  });
});

document.addEventListener('mouseout', (ev) => {
  const card = ev.target?.closest?.('.ml2-table-card[data-ml2-table-depts]');
  if (!card) return;
  if (card.contains(ev.relatedTarget)) return;
  const root = card.closest('.ml2-root');
  if (!root) return;
  const pid = root.getAttribute('data-ml2-root') || state.activeProjectId || '';
  if (pid) getMealUI(pid).hoveredMealId = '';
  const legend = root.querySelector('.ml2-legend');
  if (!legend) return;
  const statusEl = legend.querySelector('[data-ml2-hover-status]');
  if (statusEl) statusEl.textContent = '部门色带图例';
  legend.querySelectorAll('[data-ml2-leg-dept]').forEach((row) => {
    row.classList.remove('is-hover-hit', 'is-hover-dim');
  });
});

// Master Export Modal: drag-and-drop column reordering
(() => {
  let mexpDragIdx = -1;
  document.addEventListener('dragstart', (ev) => {
    const item = ev.target?.closest?.('.mexp-item[data-mexp-idx]');
    if (!item) return;
    mexpDragIdx = Number(item.getAttribute('data-mexp-idx'));
    item.classList.add('is-dragging');
    if (ev.dataTransfer) {
      ev.dataTransfer.effectAllowed = 'move';
      ev.dataTransfer.setData('text/plain', String(mexpDragIdx));
    }
  });
  document.addEventListener('dragover', (ev) => {
    if (mexpDragIdx < 0) return;
    const item = ev.target?.closest?.('.mexp-item[data-mexp-idx]');
    if (!item) return;
    ev.preventDefault();
    if (ev.dataTransfer) ev.dataTransfer.dropEffect = 'move';
    document.querySelectorAll('.mexp-item.is-over').forEach((el) => {
      if (el !== item) el.classList.remove('is-over');
    });
    item.classList.add('is-over');
  });
  document.addEventListener('drop', (ev) => {
    if (mexpDragIdx < 0) return;
    const item = ev.target?.closest?.('.mexp-item[data-mexp-idx]');
    if (!item) return;
    ev.preventDefault();
    const toIdx = Number(item.getAttribute('data-mexp-idx'));
    const fromIdx = mexpDragIdx;
    mexpDragIdx = -1;
    document.querySelectorAll('.mexp-item.is-over, .mexp-item.is-dragging').forEach((el) => {
      el.classList.remove('is-over', 'is-dragging');
    });
    const mx = state.masterExportModal;
    if (!mx || !Array.isArray(mx.columns) || Number.isNaN(toIdx) || fromIdx === toIdx) return;
    if (fromIdx < 0 || toIdx < 0 || fromIdx >= mx.columns.length || toIdx >= mx.columns.length) return;
    const next = mx.columns.slice();
    const [moved] = next.splice(fromIdx, 1);
    next.splice(toIdx, 0, moved);
    mx.columns = next;
    mx.preset = 'custom';
    render();
  });
  document.addEventListener('dragend', () => {
    mexpDragIdx = -1;
    document.querySelectorAll('.mexp-item.is-over, .mexp-item.is-dragging').forEach((el) => {
      el.classList.remove('is-over', 'is-dragging');
    });
  });
})();

// Master Table: Excel outline column & group drag-and-drop reordering
(() => {
  let mvDrag = null; // { type: 'col' | 'group', id: string, pid: string }

  function getMasterAllColKeys(pid) {
    const board = state.logisticsBoards?.[pid] || {};
    const extraColNames = Array.isArray(board.master_extra_columns)
      ? board.master_extra_columns.map((c) => String(c || '').trim()).filter(Boolean)
      : [];
    const coreLabels = new Set(MASTER_COLUMNS.map((c) => c.label));
    const baseKeys = [
      ...MASTER_COLUMNS.map((c) => c.key),
      ...extraColNames.filter((lbl) => !coreLabels.has(lbl)).map((lbl) => `extra:${lbl}`),
    ];
    const saved = getMasterColOrder(pid);
    if (!saved.length) return baseKeys;
    const baseSet = new Set(baseKeys);
    const out = [];
    const seen = new Set();
    for (const k of saved) {
      if (baseSet.has(k) && !seen.has(k)) { seen.add(k); out.push(k); }
    }
    for (const k of baseKeys) {
      if (!seen.has(k)) out.push(k);
    }
    return out;
  }

  function clearMvDropUI() {
    document.querySelectorAll('.mv-drop-before, .mv-drop-after, .mv-is-dragging').forEach((el) => {
      el.classList.remove('mv-drop-before', 'mv-drop-after', 'mv-is-dragging');
    });
  }

  document.addEventListener('dragstart', (ev) => {
    if (ev.target?.closest?.('.mv-th-filter-btn, .mv-cf-popover, .mv-outline-toggle, .mv-bracket-label-btn, .mv-seam-plus-btn, .mv-level-btn')) {
      ev.preventDefault();
      return;
    }
    const el = ev.target?.closest?.('[data-mv-drag-type][data-mv-drag-id]');
    if (!el) return;
    mvDrag = {
      type: el.getAttribute('data-mv-drag-type'),
      id: el.getAttribute('data-mv-drag-id'),
      pid: el.getAttribute('data-id') || state.activeProjectId || '',
    };
    el.classList.add('mv-is-dragging');
    if (ev.dataTransfer) {
      ev.dataTransfer.effectAllowed = 'move';
      ev.dataTransfer.setData('text/plain', `${mvDrag.type}:${mvDrag.id}`);
    }
  });

  document.addEventListener('dragover', (ev) => {
    if (!mvDrag) return;
    const target = ev.target?.closest?.('[data-mv-drag-type][data-mv-drag-id]');
    if (!target) return;
    const tType = target.getAttribute('data-mv-drag-type');
    const tId = target.getAttribute('data-mv-drag-id');
    if (mvDrag.type === 'col' && tType !== 'col') return;
    if (mvDrag.type === tType && mvDrag.id === tId) return;
    ev.preventDefault();
    if (ev.dataTransfer) ev.dataTransfer.dropEffect = 'move';
    document.querySelectorAll('.mv-drop-before, .mv-drop-after').forEach((el) => {
      if (el !== target) el.classList.remove('mv-drop-before', 'mv-drop-after');
    });
    const rect = target.getBoundingClientRect();
    const after = ev.clientX > rect.left + rect.width / 2;
    target.classList.toggle('mv-drop-after', after);
    target.classList.toggle('mv-drop-before', !after);
  });

  document.addEventListener('drop', (ev) => {
    if (!mvDrag) return;
    const target = ev.target?.closest?.('[data-mv-drag-type][data-mv-drag-id]');
    if (!target) { clearMvDropUI(); mvDrag = null; return; }
    const tType = target.getAttribute('data-mv-drag-type');
    const tId = target.getAttribute('data-mv-drag-id');
    if (mvDrag.type === 'col' && tType !== 'col') { clearMvDropUI(); mvDrag = null; return; }
    ev.preventDefault();
    const rect = target.getBoundingClientRect();
    const after = ev.clientX > rect.left + rect.width / 2;
    const cur = mvDrag;
    clearMvDropUI();
    mvDrag = null;

    const pid = cur.pid;
    if (!pid) return;
    const order = getMasterAllColKeys(pid);
    const cfg = cloneMasterGroupConfig(pid);
    const colMap = cfg.colMap || {};

    if (cur.type === 'col' && tType === 'col') {
      if (cur.id === tId) return;
      const fromGrp = colMap[cur.id] || '';
      const toGrp = colMap[tId] || '';
      const next = order.filter((k) => k !== cur.id);
      let idx = next.indexOf(tId);
      if (idx < 0) return;
      if (after) idx += 1;
      next.splice(idx, 0, cur.id);
      saveMasterColOrder(pid, next);

      if (fromGrp !== toGrp) {
        if (toGrp) {
          colMap[cur.id] = toGrp;
          cfg.colMap = colMap;
          saveMasterColGroupConfig(pid, cfg);
          const grpObj = (cfg.groups || []).find((g) => g.id === toGrp);
          showToast(`已归入「${grpObj?.label || toGrp}」分组`, 'check');
        } else if (fromGrp) {
          colMap[cur.id] = '';
          cfg.colMap = colMap;
          saveMasterColGroupConfig(pid, cfg);
          showToast('该列已拖出原分组成为独立列', 'check');
        }
      }
      render();
    } else if (cur.type === 'col' && tType === 'group') {
      const targetGrpId = tId;
      if (!targetGrpId) return;
      const next = order.filter((k) => k !== cur.id);
      const grpCols = next.filter((k) => colMap[k] === targetGrpId);
      if (grpCols.length) {
        const anchor = after ? grpCols[grpCols.length - 1] : grpCols[0];
        const ti = next.indexOf(anchor);
        if (ti >= 0) {
          next.splice(after ? ti + 1 : ti, 0, cur.id);
          saveMasterColOrder(pid, next);
        }
      }
      colMap[cur.id] = targetGrpId;
      cfg.colMap = colMap;
      saveMasterColGroupConfig(pid, cfg);
      const grpObj = (cfg.groups || []).find((g) => g.id === targetGrpId);
      showToast(`已归入「${grpObj?.label || targetGrpId}」分组`, 'check');
      render();
    } else if (cur.type === 'group') {
      if (tType === 'group' && tId === cur.id) return;
      const movingCols = order.filter((k) => colMap[k] === cur.id);
      if (!movingCols.length) return;
      const remaining = order.filter((k) => colMap[k] !== cur.id);
      let insertIdx = remaining.length;
      if (tType === 'col') {
        const ti = remaining.indexOf(tId);
        if (ti >= 0) insertIdx = after ? ti + 1 : ti;
      } else if (tType === 'group') {
        const tCols = remaining.filter((k) => colMap[k] === tId);
        if (tCols.length) {
          const anchor = after ? tCols[tCols.length - 1] : tCols[0];
          const ti = remaining.indexOf(anchor);
          if (ti >= 0) insertIdx = after ? ti + 1 : ti;
        }
      }
      remaining.splice(insertIdx, 0, ...movingCols);
      saveMasterColOrder(pid, remaining);
      render();
    }
  });

  document.addEventListener('dragend', () => {
    clearMvDropUI();
    mvDrag = null;
  });
})();

if (typeof document !== 'undefined' && !window.__zywooChatProjMenuCloseBound) {
  window.__zywooChatProjMenuCloseBound = true;
  document.addEventListener('click', (ev) => {
    if (!state.chat?.projMenuOpen) return;
    if (ev.target && ev.target.closest && ev.target.closest('.chat-proj-dropdown')) return;
    state.chat.projMenuOpen = false;
    render();
  });
}
