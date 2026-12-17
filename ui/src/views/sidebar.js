import { icon } from '../icons.js';
import {
  calcCycleProgress,
  esc,
  getProjects,
  getSubTabPerm,
  getTodoTasks,
  isLanGuest,
  state,
  APP_VERSION,
} from '../state.js';

const SUB_ICONS = {
  dashboard: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="5" rx="1"/><rect x="14" y="12" width="7" height="9" rx="1"/><rect x="3" y="16" width="7" height="5" rx="1"/></svg>`,
  master: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><line x1="3" y1="9" x2="21" y2="9"/><line x1="9" y1="21" x2="9" y2="9"/></svg>`,
  trips: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M17.8 19.2 16 11l3.5-3.5C21 6 21.5 4 21 3c-1-.5-3 0-4.5 1.5L13 8 4.8 6.2c-.5-.1-.9.1-1.1.5l-.3.5c-.2.5-.1 1 .3 1.3L9 12l-2 3H4l-1 1 3 2 2 3 1-1v-3l3-2 3.5 5.3c.3.4.8.5 1.3.3l.5-.2c.4-.3.6-.7.5-1.2z"/></svg>`,
  transfers: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M8 6v6"/><path d="M15 6v6"/><path d="M2 12h19.6"/><path d="M18 18h3s.5-1.7.8-2.8c.1-.4.2-.8.2-1.2 0-.4-.1-.8-.2-1.2l-1.4-5C20.1 6.8 19.1 6 18 6H4a2 2 0 0 0-2 2v10h3"/><circle cx="7" cy="18" r="2"/><path d="M9 18h5"/><circle cx="16" cy="18" r="2"/></svg>`,
  rooms: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M2 4v16"/><path d="M2 8h18a2 2 0 0 1 2 2v10"/><path d="M2 17h20"/><path d="M6 8v9"/></svg>`,
  meals: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M3 2v7c0 1.1.9 2 2 2h4a2 2 0 0 0 2-2V2"/><path d="M7 2v20"/><path d="M21 15V2v0a5 5 0 0 0-5 5v6c0 1.1.9 2 2 2h3Zm0 0v7"/></svg>`,
};

export const THEME_PRESETS = [
  { id: 'obsidian', scheme: 'dark', name: '黑曜石 · 战术琥珀', sub: 'Matte Obsidian', bg: '#0e0f11', accent: '#f59e0b' },
  { id: 'cobalt', scheme: 'dark', name: '冷石深灰 · 电钴蓝', sub: 'Deep Slate', bg: '#0b0d11', accent: '#3b82f6' },
  { id: 'sage', scheme: 'dark', name: '北欧玄武 · 鼠尾草绿', sub: 'Nordic Basalt', bg: '#0e1111', accent: '#10b981' },
  { id: 'caramel', scheme: 'dark', name: '钛度纸墨 · 焦糖铜橙', sub: 'Titanium Paper', bg: '#11100f', accent: '#f97316' },
  { id: 'paper-amber', scheme: 'light', name: '暖纸墨 · 战术黄褐', sub: 'Warm Paper', bg: '#f6f6f4', accent: '#b45309' },
  { id: 'slate-blue', scheme: 'light', name: '冷晶石 · 极客电蓝', sub: 'Cool Slate', bg: '#f8fafc', accent: '#2563eb' },
  { id: 'birch-emerald', scheme: 'light', name: '北欧白桦 · 浅苔翡翠', sub: 'Nordic Birch', bg: '#f7f8f7', accent: '#059669' },
  { id: 'parchment-ochre', scheme: 'light', name: '羊皮稿纸 · 焦糖赭石', sub: 'Parchment Ochre', bg: '#f8f6f0', accent: '#c2410c' },
];

export function renderCycleRingSvg(prog, { isRunning = false, hasConflicts = false } = {}) {
  const r = 5.5;
  const c = 2 * Math.PI * r;
  const pct = prog ? Math.max(8, Math.min(100, 100 - prog.pct)) : 0;
  const dashOffset = prog ? (c * (1 - pct / 100)).toFixed(2) : c.toFixed(2);
  const strokeCls = prog?.overdue
    ? 'is-overdue'
    : hasConflicts
      ? 'is-alert'
      : isRunning
        ? 'is-running'
        : prog && prog.pct >= 80
          ? 'is-soon'
          : 'is-normal';

  return `
    <span class="proj-ring-ico ${strokeCls}">
      <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <circle cx="8" cy="8" r="${r}" class="ring-track" stroke-width="1.6" />
        ${prog ? `
          <circle
            cx="8"
            cy="8"
            r="${r}"
            class="ring-arc"
            stroke-width="1.6"
            stroke-linecap="round"
            stroke-dasharray="${c.toFixed(2)}"
            stroke-dashoffset="${dashOffset}"
            transform="rotate(-90 8 8)"
          />
        ` : ''}
        ${isRunning ? '<circle cx="8" cy="8" r="2" class="ring-core-pulse" />' : ''}
        ${!isRunning && hasConflicts ? '<circle cx="8" cy="8" r="2" class="ring-core-alert" />' : ''}
      </svg>
    </span>
  `;
}

export function renderSidebar() {
  const projects = getProjects();
  const todoCount = getTodoTasks(false).length;
  const dueRemindCount = (state.dueReminders || []).length;
  const tplCount = (state.templates || []).length;
  const pbCount = (state.playbooks || []).length;
  const collapsed = Boolean(state.sidebarCollapsed);
  const lanGuest = isLanGuest();
  const curTheme = THEME_PRESETS.find((x) => x.id === state.theme) || THEME_PRESETS[0];

  const allThreads = Array.isArray(state.chat?.threads) ? state.chat.threads : [];
  const ephemeralThreads = allThreads.filter((t) => t.scope === 'ephemeral');
  const activeChatId = state.activeView === 'chat' ? state.chat?.activeThreadId : '';
  const activeChatProjId = state.activeView === 'chat' && state.chat?.activeScope === 'project' ? state.chat?.activeProjectId : '';

  const runningMap = state.chat?.runningThreads || {};
  const unreadMap = state.chat?.unreadThreads || {};
  const openMenuTid = state.chat?.openThreadMenuId || '';
  const KEBAB_SVG = `<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="12" cy="5.5" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="12" cy="18.5" r="1.8"/></svg>`;

  const renderThreadTail = (tid) => {
    const isRunning = Boolean(runningMap[tid]);
    const isUnread = !isRunning && Boolean(unreadMap[tid]) && activeChatId !== tid;
    const isMenuOpen = openMenuTid === tid;
    return `
      <span class="sb-thread-tail ${isRunning ? 'is-running' : ''} ${isUnread ? 'is-unread' : ''} ${isMenuOpen ? 'is-menu-open' : ''}">
        ${isRunning ? '<span class="sb-thread-spinner" title="Agent 正在回答" aria-label="Agent 正在回答"></span>' : ''}
        ${isUnread ? '<span class="sb-thread-unread-dot" title="有未查看的回复" aria-label="未读回复"></span>' : ''}
        <button
          type="button"
          class="sb-thread-more-btn ${isMenuOpen ? 'is-open' : ''}"
          data-action="chat-toggle-thread-menu"
          data-thread-id="${esc(tid)}"
          aria-label="会话操作"
          aria-expanded="${isMenuOpen ? 'true' : 'false'}"
        >${KEBAB_SVG}</button>
        ${isMenuOpen ? `
          <div class="sb-thread-menu" role="menu">
            ${!lanGuest ? `
              <button type="button" class="sb-thread-menu-item" role="menuitem" data-action="chat-export-thread-traces" data-thread-id="${esc(tid)}">
                ${icon('exportUp')}<span>导出日志</span>
              </button>
            ` : ''}
            <button type="button" class="sb-thread-menu-item" role="menuitem" data-action="chat-archive-thread" data-thread-id="${esc(tid)}">
              ${icon('archive')}<span>归档会话</span>
            </button>
            <button type="button" class="sb-thread-menu-item is-danger" role="menuitem" data-action="chat-delete-thread" data-thread-id="${esc(tid)}">
              ${icon('trash')}<span>删除会话</span>
            </button>
          </div>
        ` : ''}
      </span>
    `;
  };

  const ephemeralRows = ephemeralThreads.slice(0, 12).map((t) => {
    const isSel = activeChatId === t.thread_id;
    const isMenuOpen = openMenuTid === t.thread_id;
    return `
      <div class="sb-thread-wrap ${isSel ? 'active' : ''} ${isMenuOpen ? 'menu-open' : ''}">
        <button
          type="button"
          class="nav-item sb-thread-row ${isSel ? 'active' : ''}"
          data-action="chat-select-thread"
          data-thread-id="${esc(t.thread_id)}"
          data-tip="${esc(t.title || '临时对话')}"
        >
          <span class="nav-ico">${icon('messageCircle')}</span>
          <span class="nav-label">${esc(t.title || '新临时对话')}</span>
        </button>
        ${renderThreadTail(t.thread_id)}
      </div>
    `;
  }).join('');

  const projectRows = projects
    .map((p) => {
      const isProjectView = state.activeView === 'project' && state.activeProjectId === p.id;
      const isProjectChat = activeChatProjId === p.id;
      const isActive = isProjectView || isProjectChat;
      const isExpanded = isActive ? (state.sidebarProjectExpanded?.[p.id] !== false) : Boolean(state.sidebarProjectExpanded?.[p.id]);
      const prog = calcCycleProgress(p.start_at, p.due_at);
      const projThreads = allThreads.filter((t) => t.scope === 'project' && t.project_id === p.id);

      return `
        <div class="nav-proj-wrap ${isActive ? 'active' : ''}">
          <button
            type="button"
            class="nav-item nav-proj-row ${isActive ? 'active' : ''}"
            data-action="select-project"
            data-id="${esc(p.id)}"
            data-tip="${esc(p.title)}"
          >
            <span class="nav-ico">${renderCycleRingSvg(prog, { isRunning: p.status === 'running', hasConflicts: (p.conflicts || []).length > 0 })}</span>
            <span class="nav-label">${esc(p.title)}</span>
          </button>
        </div>
        ${isExpanded ? (() => {
          const curSub = isProjectView ? (state.projectSubTab?.[p.id] || 'master') : '';
          const lgc = state.logisticsBoards?.[p.id]?.counts;
          const items = [
            { key: 'dashboard', label: '项目态势', badge: '', hasDot: false, warn: false },
            { key: 'master', label: '汇总表维护', badge: lgc && lgc.total > 0 ? `${lgc.total}人` : '', hasDot: false, warn: false },
            { key: 'trips', label: '航班信息', badge: lgc && lgc.missing_trip > 0 ? `缺 ${lgc.missing_trip}` : '', hasDot: false, warn: Boolean(lgc && lgc.missing_trip > 0) },
            { key: 'transfers', label: '接送机安排', badge: '', hasDot: false, warn: false },
            { key: 'rooms', label: '住宿安排', badge: lgc && lgc.unassigned_room > 0 ? `待分 ${lgc.unassigned_room}` : '', hasDot: false, warn: Boolean(lgc && lgc.unassigned_room > 0) },
            { key: 'meals', label: '餐食安排', badge: '', hasDot: false, warn: false },
          ].filter((it) => {
            if (!lanGuest) return true;
            if (it.key === 'dashboard') return getSubTabPerm('dashboard') !== 'none';
            return getSubTabPerm(it.key) !== 'none';
          }).map((it) => {
            if (lanGuest && getSubTabPerm(it.key) === 'read' && !it.badge) {
              return { ...it, badge: '只读', warn: false };
            }
            return it;
          });
          return `
            <div class="sb-proj-subnav">
              ${items.map((it) => `
                <button
                  type="button"
                  class="sb-proj-subitem ${curSub === it.key ? 'is-active' : ''}"
                  data-action="set-project-subtab"
                  data-id="${esc(p.id)}"
                  data-subtab="${it.key}"
                  data-tip="${collapsed ? esc(it.badge ? `${it.label}（${it.badge}）` : it.label) : ''}"
                >
                  <span class="sb-sub-ico">${SUB_ICONS[it.key]}</span>
                  <span class="sb-sub-label">${it.label}</span>
                  ${it.badge ? `<span class="sb-sub-badge ${it.warn ? 'is-warn' : ''} tabular">${it.badge}</span>` : ''}
                </button>
              `).join('')}
              ${projThreads.slice(0, 4).map((pt) => {
                const isMenuOpen = openMenuTid === pt.thread_id;
                return `
                <div class="sb-proj-thread-wrap ${activeChatId === pt.thread_id ? 'is-active' : ''} ${isMenuOpen ? 'menu-open' : ''}">
                  <button
                    type="button"
                    class="sb-proj-subitem sb-proj-thread-btn ${activeChatId === pt.thread_id ? 'is-active' : ''}"
                    data-action="chat-select-thread"
                    data-thread-id="${esc(pt.thread_id)}"
                    data-tip="${esc(pt.title || '项目对话')}"
                  >
                    <span class="sb-sub-ico">${icon('messageCircle')}</span>
                    <span class="sb-sub-label">${esc(pt.title || '项目对话')}</span>
                  </button>
                  ${renderThreadTail(pt.thread_id)}
                </div>
              `;
              }).join('')}
            </div>
          `;
        })() : ''}
      `;
    })
    .join('');

  const suibiCollapsedTip = `载物随笔（${todoCount} 条）`;
  const queuedJobs = (state.automationModal?.jobs || []).filter((j) => j.status === 'queued').length;

  return `
    ${state.mobileNavOpen ? `<div class="sb-mobile-backdrop" data-action="close-mobile-nav"></div>` : ''}
    <aside class="sidebar ${collapsed ? 'is-collapsed' : ''} ${state.mobileNavOpen ? 'mobile-open' : ''}"${!collapsed && state.sidebarWidth ? ` style="width:${state.sidebarWidth}px"` : ''}>
      <div class="sb-header">
        <div class="sb-brand" data-tip="zywoo工作节点 ${APP_VERSION}">
          <span class="brand-dot">${icon('nodeLogo')}</span>
          <span class="brand-text">zywoo工作节点</span>
          <span class="brand-ver">${APP_VERSION}</span>
        </div>
        <button
          type="button"
          class="icon-btn sb-collapse-btn"
          id="sbCollapseBtn"
          data-action="toggle-sidebar"
          data-tip="${collapsed ? '展开左侧导航' : '收起左侧导航'}"
        >
          ${collapsed ? icon('panelLeftOpen') : icon('panelLeftClose')}
        </button>
        <button
          type="button"
          class="icon-btn sb-mobile-close-btn"
          data-action="close-mobile-nav"
          aria-label="关闭导航"
          title="关闭导航"
        >
          ${icon('close')}
        </button>
      </div>

      <div class="sb-primary-actions">
        <button
          type="button"
          class="sb-new-chat-btn ${state.activeView === 'chat' && !activeChatId && state.chat?.activeScope === 'ephemeral' ? 'is-active' : ''}"
          data-action="chat-new-ephemeral"
          data-tip="发起新对话（无项目上下文）"
        >
          <span class="nav-ico">${icon('plus')}</span>
          <span class="nav-label">新对话</span>
        </button>
      </div>

      <div class="sb-scroll">
        <div class="sb-section-head sb-proj-head first">
          <span>项目空间</span>
        </div>

        <div class="sb-proj-list">
          ${projectRows || '<div class="sb-empty-hint">暂无活跃项目（管理员设置中新建）</div>'}
        </div>

        ${ephemeralThreads.length > 0 ? `
          <div class="sb-section-head sb-proj-head">
            <span>临时会话</span>
            <button type="button" class="icon-btn-sm sb-add-proj" data-action="chat-new-ephemeral" data-tip="新建临时会话">
              ${icon('plus')}
            </button>
          </div>
          <div class="sb-thread-list">
            ${ephemeralRows}
          </div>
        ` : ''}

        ${!lanGuest ? `
          <div class="sb-resources">
            <div class="sb-section-head personal-head">
              <span>个人工作台</span>
            </div>
            <button
              type="button"
              class="nav-item nav-suibi ${state.activeView === 'todo' ? 'active' : ''}"
              data-action="switch-view"
              data-view="todo"
              data-tip="${collapsed ? esc(suibiCollapsedTip) : ''}"
            >
              <span class="nav-ico">${icon('feather')}${dueRemindCount > 0 ? '<span class="nav-ico-dot"></span>' : ''}</span>
              <span class="nav-label">载物随笔</span>
              <span class="nav-trail">
                ${dueRemindCount > 0
                  ? `<span class="nav-count-quiet is-alert tabular">${dueRemindCount}</span>`
                  : (todoCount > 0 ? `<span class="nav-count-quiet tabular">${todoCount}</span>` : '')}
              </span>
            </button>
          </div>
        ` : ''}
      </div>

      <div class="sb-footer">
        <span class="sb-footer-user" title="${esc(state.auth?.account ? (state.auth.account.display_name || state.auth.account.username) : '系统管理员')}">
          ${esc(state.auth?.account ? (state.auth.account.display_name || state.auth.account.username) : '系统管理员')}
        </span>
        <div class="sb-footer-tools">
          <div class="theme-menu-anchor">
            <button
              type="button"
              class="sb-footer-ico ${state.themeMenuOpen ? 'is-open' : ''}"
              id="themeToggleBtn"
              data-action="toggle-theme-menu"
              data-tip="切换主题配色：${esc(curTheme.name)}"
              aria-label="切换主题配色"
            >
              ${curTheme.scheme === 'dark' ? icon('sun') : icon('moon')}
            </button>
            ${state.themeMenuOpen ? `
              <div class="theme-popover" role="menu" aria-label="配色方案">
                <div class="theme-pop-group">深色模式</div>
                ${THEME_PRESETS.filter((tp) => tp.scheme === 'dark').map((tp) => `
                  <button
                    type="button"
                    class="theme-opt ${curTheme.id === tp.id ? 'active' : ''}"
                    data-action="select-theme"
                    data-theme-id="${tp.id}"
                  >
                    <span class="swatch-dot" style="background:${tp.bg};">
                      <span class="swatch-dot-core" style="background:${tp.accent};"></span>
                    </span>
                    <span class="theme-opt-info">
                      <span class="theme-opt-name">${esc(tp.name)}</span>
                      <span class="theme-opt-sub">${esc(tp.sub)}</span>
                    </span>
                    ${curTheme.id === tp.id ? `<span class="theme-opt-chk">${icon('checkSm')}</span>` : ''}
                  </button>
                `).join('')}
                <div class="theme-pop-group has-sep">浅色模式</div>
                ${THEME_PRESETS.filter((tp) => tp.scheme === 'light').map((tp) => `
                  <button
                    type="button"
                    class="theme-opt ${curTheme.id === tp.id ? 'active' : ''}"
                    data-action="select-theme"
                    data-theme-id="${tp.id}"
                  >
                    <span class="swatch-dot" style="background:${tp.bg};">
                      <span class="swatch-dot-core" style="background:${tp.accent};"></span>
                    </span>
                    <span class="theme-opt-info">
                      <span class="theme-opt-name">${esc(tp.name)}</span>
                      <span class="theme-opt-sub">${esc(tp.sub)}</span>
                    </span>
                    ${curTheme.id === tp.id ? `<span class="theme-opt-chk">${icon('checkSm')}</span>` : ''}
                  </button>
                `).join('')}
              </div>
            ` : ''}
          </div>
          ${!lanGuest ? `<button type="button" class="sb-footer-ico" data-action="open-modal" data-modal="settings" data-tip="管理员配置（模型 API / 项目 / 行程接口 / 账号 / 技能库 / 审计）" aria-label="管理员配置">${icon('settings')}</button>` : ''}
          ${state.auth?.account ? `<button type="button" class="sb-footer-ico" data-action="lan-logout" data-tip="${state.auth.isLocal ? '退出预览并返回本机管理员' : '退出登录'}" aria-label="退出登录">${icon('logout')}</button>` : ''}
        </div>
      </div>
      <div class="sb-resize-handle" data-sb-resize="1" title="拖拽调整侧边栏宽度（双击恢复默认）"></div>
    </aside>

    <header class="mobile-topbar">
      <button type="button" class="icon-btn" data-action="toggle-mobile-nav">${icon('menu')}</button>
      <div class="mobile-tabs">
        <button type="button" class="m-tab ${state.activeView === 'chat' ? 'active' : ''}" data-action="switch-view" data-view="chat">对话</button>
        ${projects.length > 0 ? `<button type="button" class="m-tab ${state.activeView === 'project' ? 'active' : ''}" data-action="select-project" data-id="${esc(state.activeProjectId || projects[0].id)}">项目</button>` : ''}
        ${!lanGuest ? `<button type="button" class="m-tab ${state.activeView === 'todo' ? 'active' : ''}" data-action="switch-view" data-view="todo">随笔</button>` : ''}
      </div>
      <div class="mobile-actions">
        ${!lanGuest ? `<button type="button" class="icon-btn" data-action="open-modal" data-modal="settings" aria-label="工作台设置">${icon('settings')}</button>` : ''}
        ${state.auth?.account ? `<button type="button" class="btn-ghost-xs sb-logout" data-action="lan-logout" aria-label="退出登录">${icon('external')}<span>退出</span></button>` : ''}
      </div>
    </header>
  `;
}
