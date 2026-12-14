import { icon } from '../icons.js';
import { esc, getSubTabPerm, getTask, isLanGuest, renderMarkdownLite, state } from '../state.js';

export const MODULE_LABELS = {
  dashboard: '项目态势',
  master: '汇总表维护',
  trips: '航班信息',
  transfers: '接送机安排',
  rooms: '住宿安排',
  meals: '餐食安排',
};

const EFFORT_OPTIONS = [
  { id: 'fast', label: '快速' },
  { id: 'balanced', label: '均衡' },
  { id: 'deep', label: '深度' },
];

function fmtTs(ts) {
  if (!ts) return '';
  try {
    const d = new Date(Number(ts) * 1000);
    const pad = (n) => String(n).padStart(2, '0');
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  } catch {
    return '';
  }
}

export function renderChatView() {
  const c = state.chat;
  const activeThread = (c.threads || []).find((t) => t.thread_id === c.activeThreadId) || null;
  const scope = activeThread ? activeThread.scope : (c.activeScope || 'ephemeral');
  const projectId = activeThread ? (activeThread.project_id || '') : (c.activeProjectId || '');
  const project = projectId ? getTask(projectId) : null;
  const messages = activeThread ? (c.messagesByThread?.[activeThread.thread_id] || []) : [];
  const lanGuest = isLanGuest();
  const models = Array.isArray(c.models) && c.models.length > 0 ? c.models : ['gpt-4o-mini'];
  const curModel = (activeThread && activeThread.model) || c.selectedModel || c.defaultModel || models[0];
  const curEffort = (activeThread && activeThread.effort) || c.selectedEffort || 'balanced';
  const playbooks = Array.isArray(state.playbooks) ? state.playbooks : [];
  const attachments = Array.isArray(c.attachments) ? c.attachments : [];
  const canSend = (Boolean((c.draftText || '').trim()) || attachments.length > 0) && !c.sending;
  const pendingCollab = project
    ? (state.collab?.requestsByProject?.[project.id] || []).filter((r) => r.status === 'pending').length
    : 0;

  const starters = scope === 'project' && project
    ? [
        { label: '汇总待办缺口', prompt: `请结合「${project.title}」当前项目状态，梳理缺失航班、待分房与潜在冲突项。` },
        { label: '评估行程变更影响', prompt: '如果某位嘉宾的到达航班延误至今晚 20:00，需要同步通知哪些保障模块并确认什么事项？' },
        { label: '起草跨模块协同单', prompt: '请帮我起草一条人员行程变更的跨模块协同确认清单（含汇总表、航班、接送机、住宿、餐食）。' },
      ]
    : [
        { label: '整理会议纪要', prompt: '帮我把下面零散的沟通记录整理成“结论 / 待办 / 负责人”结构：' },
        { label: '起草通知话术', prompt: '帮我写一段简明得体的嘉宾行程确认通知，提醒核对航班号与抵达时间。' },
        { label: '核对字段规范', prompt: '请帮我检查一份即将导入系统的嘉宾名单，核对姓名、部门、手机号与航班时间是否缺失。' },
      ];

  const projectQuickLinks = project
    ? [
        { key: 'dashboard', label: '态势' },
        { key: 'master', label: '汇总表' },
        { key: 'trips', label: '航班' },
        { key: 'transfers', label: '接送机' },
        { key: 'rooms', label: '住宿' },
        { key: 'meals', label: '餐食' },
      ].filter((it) => !lanGuest || (it.key === 'dashboard' ? true : (it.key === 'master' ? !state.auth?.account?.allowed_hotels?.length : getSubTabPerm(it.key) !== 'none')))
    : [];

  return `
    <div class="view-page chat-page">
      <header class="chat-topbar">
        <div class="chat-topbar-left">
          <span class="chat-scope-pill ${scope === 'project' ? 'is-project' : 'is-ephemeral'}">
            <span class="chat-scope-dot"></span>
            ${scope === 'project' && project
              ? `项目会话 · ${esc(project.title)}`
              : '临时会话 · 无项目上下文'}
          </span>
          ${activeThread ? `<span class="chat-thread-title" title="${esc(activeThread.title)}">${esc(activeThread.title)}</span>` : ''}
        </div>
        <div class="chat-topbar-right">
          ${projectQuickLinks.length > 0 ? `
            <div class="chat-proj-jumps">
              ${projectQuickLinks.map((it) => `
                <button
                  type="button"
                  class="chat-jump-btn"
                  data-action="set-project-subtab"
                  data-id="${esc(project.id)}"
                  data-subtab="${it.key}"
                >${it.label}</button>
              `).join('')}
            </div>
            <button
              type="button"
              class="chat-jump-btn is-collab"
              data-action="open-collab-drawer"
              data-id="${esc(project.id)}"
            >审批流${pendingCollab > 0 ? ` (${pendingCollab})` : ''}</button>
          ` : ''}
          <button
            type="button"
            class="btn-ghost-xs"
            data-action="${scope === 'project' && project ? 'chat-new-project-thread' : 'chat-new-ephemeral'}"
            ${scope === 'project' && project ? `data-id="${esc(project.id)}"` : ''}
          >
            ${icon('plus')} <span>新对话</span>
          </button>
        </div>
      </header>

      <div class="chat-stream" id="chatStream">
        <div class="chat-stream-inner">
          ${messages.length === 0 ? `
            <div class="chat-empty-hero">
              <div class="chat-hero-badge">${icon('nodeLogo')}</div>
              <h1 class="chat-hero-title">
                ${scope === 'project' && project
                  ? `${esc(project.title)} · 项目协同对话`
                  : '有什么可以帮你处理？'}
              </h1>
              <p class="chat-hero-sub">
                ${scope === 'project' && project
                  ? '会话仅对你本人可见，自动按你的模块权限加载项目上下文与系统提示词；跨模块变更通过右上角「审批流」由各负责人确认。'
                  : '临时会话不挂载任何项目上下文，适合日常问答、文本润色与独立草拟，互不污染项目记忆。'}
              </p>
              ${!c.apiConfigured ? `
                <div class="chat-api-hint">
                  <span>当前未配置直连模型 API：发送的消息将自动进入服务端 Agent 任务队列，或可在</span>
                  ${!lanGuest
                    ? `<button type="button" class="chat-inline-link" data-action="open-modal" data-modal="settings">工作台设置</button>`
                    : '<span>管理员设置</span>'}
                  <span>中配置 OpenAI 兼容接口以启用即时回复。</span>
                </div>
              ` : ''}
              <div class="chat-starter-grid">
                ${starters.map((st) => `
                  <button
                    type="button"
                    class="chat-starter-card"
                    data-action="chat-use-starter"
                    data-prompt="${esc(st.prompt)}"
                  >
                    <span class="chat-starter-label">${esc(st.label)}</span>
                    <span class="chat-starter-text">${esc(st.prompt)}</span>
                  </button>
                `).join('')}
              </div>
            </div>
          ` : `
            <div class="chat-msg-list">
              ${messages.map((m) => {
                const isUser = m.role === 'user';
                const atts = Array.isArray(m.attachments) ? m.attachments : [];
                const tcs = Array.isArray(m.tool_calls) ? m.tool_calls : [];
                return `
                  <article class="chat-msg ${isUser ? 'is-user' : 'is-assistant'}">
                    ${!isUser ? `<div class="chat-avatar is-ai">${icon('nodeLogo')}</div>` : ''}
                    <div class="chat-bubble-wrap">
                      <div class="chat-bubble">
                        ${atts.length > 0 ? `
                          <div class="chat-msg-atts">
                            ${atts.map((a) => `<span class="chat-att-chip">${icon('fileText')} ${esc(a.name || '附件')}</span>`).join('')}
                          </div>
                        ` : ''}
                        <div class="chat-bubble-body">
                          ${isUser ? `<div class="chat-user-text">${esc(m.content || '').replace(/\n/g, '<br>')}</div>` : renderMarkdownLite(m.content || '')}
                        </div>
                        ${tcs.length > 0 ? `
                          <div class="chat-tool-cards">
                            ${tcs.map((tc) => {
                              if (tc.kind === 'change_request') {
                                return `
                                  <div class="chat-tool-pill">
                                    <span class="chat-tool-dot"></span>
                                    <span>已生成 ${esc(tc.impact_level || 'L1')} 审批草案：<strong>${esc(tc.target_entity || '')}</strong> · ${esc(tc.summary || '')}</span>
                                    ${tc.project_id ? `<button type="button" class="btn-ghost-xs" data-action="open-collab-drawer" data-id="${esc(tc.project_id)}">查看审批流</button>` : ''}
                                  </div>
                                `;
                              }
                              if (tc.kind === 'tool_call') {
                                const toolNames = {
                                  get_project_overview: '项目态势总览',
                                  search_guests: '嘉宾名单检索',
                                  list_logistics_exceptions: '异常与冲突排查',
                                  search_project_rules: '项目规则检索',
                                  propose_change_request: '起草变更提案',
                                };
                                return `
                                  <div class="chat-tool-pill">
                                    <span class="chat-tool-dot"></span>
                                    <span>已调用：${esc(toolNames[tc.tool] || tc.tool || '业务工具')}</span>
                                  </div>
                                `;
                              }
                              if (tc.kind === 'usage') {
                                return `
                                  <div class="chat-tool-pill" style="opacity:0.78;">
                                    <span class="tabular">本次用量：${Number(tc.total_tokens || 0).toLocaleString()} tok（入 ${Number(tc.input_tokens || 0).toLocaleString()} / 出 ${Number(tc.output_tokens || 0).toLocaleString()}${tc.cached_tokens ? ` / 缓存 ${Number(tc.cached_tokens).toLocaleString()}` : ''}）· ${Number(tc.latency_ms || 0)}ms</span>
                                  </div>
                                `;
                              }
                              return `
                                <div class="chat-tool-pill">
                                  <span class="chat-tool-dot"></span>
                                  <span>Agent 队列任务：<code>${esc(tc.job_id || '')}</code> · ${esc(tc.status || 'queued')}</span>
                                </div>
                              `;
                            }).join('')}
                          </div>
                        ` : ''}
                      </div>
                      <div class="chat-msg-meta">
                        ${!isUser && m.model ? `<span>${esc(m.model)}</span>` : ''}
                        ${!isUser && m.effort ? `<span>${esc(EFFORT_OPTIONS.find((e) => e.id === m.effort)?.label || m.effort)}</span>` : ''}
                        ${m.created_at ? `<span class="tabular">${fmtTs(m.created_at)}</span>` : ''}
                      </div>
                    </div>
                  </article>
                `;
              }).join('')}
              ${c.sending ? `
                <article class="chat-msg is-assistant is-pending">
                  <div class="chat-avatar is-ai">${icon('nodeLogo')}</div>
                  <div class="chat-bubble-wrap">
                    <div class="chat-bubble ${c.streamText ? '' : 'chat-thinking'}">
                      ${Array.isArray(c.streamTools) && c.streamTools.length > 0 ? `
                        <div class="chat-tool-cards" style="margin-bottom:${c.streamText ? '8px' : '0'};">
                          ${c.streamTools.map((st) => `
                            <div class="chat-tool-pill">
                              <span class="chat-tool-dot"></span>
                              <span>${st.done ? '已完成' : '正在调用'}：${esc(st.label || st.tool)}</span>
                            </div>
                          `).join('')}
                        </div>
                      ` : ''}
                      ${c.streamText ? `<div class="chat-bubble-body">${renderMarkdownLite(c.streamText)}</div>` : (c.streamTools?.length ? '' : '正在思考中…')}
                    </div>
                  </div>
                </article>
              ` : ''}
            </div>
          `}
        </div>
      </div>

      <div class="chat-composer-dock">
        <div class="chat-composer-card">
          ${c.error ? `<div class="chat-composer-err">${esc(c.error)}</div>` : ''}
          ${attachments.length > 0 ? `
            <div class="chat-staged-atts">
              ${attachments.map((a, idx) => `
                <span class="chat-att-chip">
                  ${icon('fileText')}
                  <span>${esc(a.name || '附件')}</span>
                  <button type="button" class="chat-att-rm" data-action="chat-remove-attachment" data-idx="${idx}" aria-label="移除附件">×</button>
                </span>
              `).join('')}
            </div>
          ` : ''}

          <textarea
            id="chatDraftInput"
            class="chat-textarea"
            rows="2"
            data-field="chat-draft"
            placeholder="${scope === 'project' && project ? `向「${esc(project.title)}」项目助手提问或起草协同变更…（Enter 发送，Shift+Enter 换行）` : '输入临时对话内容…（Enter 发送，Shift+Enter 换行）'}"
          >${esc(c.draftText || '')}</textarea>

          <div class="chat-composer-bar">
            <div class="chat-bar-left">
              <div class="chat-plus-anchor">
                <button
                  type="button"
                  class="chat-plus-btn ${c.plusMenuOpen ? 'is-open' : ''}"
                  data-action="chat-toggle-plus-menu"
                  data-tip="上传附件或引用技能"
                  aria-label="添加附件或技能"
                >
                  ${icon('plus')}
                </button>
                ${c.plusMenuOpen ? `
                  <div class="chat-plus-menu" role="menu">
                    <button type="button" class="chat-plus-item" data-action="chat-trigger-upload">
                      ${icon('paperclip')} <span>上传本地附件</span>
                    </button>
                    ${playbooks.slice(0, 5).map((pb) => `
                      <button type="button" class="chat-plus-item" data-action="chat-insert-skill" data-name="${esc(pb.name)}">
                        ${icon('layers')} <span>引用技能：${esc(pb.name)}</span>
                      </button>
                    `).join('')}
                    ${scope === 'project' && project ? `
                      <button type="button" class="chat-plus-item" data-action="open-collab-drawer" data-id="${esc(project.id)}">
                        ${icon('checkSm')} <span>打开跨模块审批流</span>
                      </button>
                    ` : ''}
                  </div>
                ` : ''}
              </div>
              <input type="file" id="chatAttachInput" class="sr-only-input" multiple />
            </div>

            <div class="chat-bar-right">
              <label class="chat-ctrl-pill" title="切换模型">
                <select class="chat-select" data-field="chat-model" aria-label="选择模型">
                  ${models.map((m) => `<option value="${esc(m)}" ${m === curModel ? 'selected' : ''}>${esc(m)}</option>`).join('')}
                </select>
              </label>
              <label class="chat-ctrl-pill" title="推理强度">
                <select class="chat-select chat-select-effort" data-field="chat-effort" aria-label="推理强度">
                  ${EFFORT_OPTIONS.map((opt) => `<option value="${opt.id}" ${opt.id === curEffort ? 'selected' : ''}>${opt.label}</option>`).join('')}
                </select>
              </label>
              <button
                type="button"
                class="chat-send-btn ${canSend ? 'is-ready' : ''}"
                data-action="chat-send"
                ${canSend ? '' : 'disabled'}
                aria-label="发送消息"
                title="发送 (Enter)"
              >
                ${c.sending ? '…' : icon('send')}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  `;
}

export function renderMasterSubView(project) {
  const pid = project.id;
  const board = state.logisticsBoards?.[pid] || null;
  const guests = Array.isArray(board?.guests) ? board.guests : [];
  const trips = Array.isArray(board?.trips) ? board.trips : [];
  const rooms = Array.isArray(board?.rooms) ? board.rooms : [];
  const conflicts = Array.isArray(board?.conflicts) ? board.conflicts : [];
  const counts = board?.counts || { total: guests.length, missing_trip: 0, unassigned_room: 0, conflicts: 0 };

  const arrTripSet = new Set();
  for (const tr of trips) {
    if (tr && tr.direction !== 'departure' && tr.transport_no) arrTripSet.add(tr.guest_id);
  }
  const roomByGuest = {};
  for (const rm of rooms) {
    for (const sl of (rm.slots || [])) {
      if (sl.type === 'guest' && sl.guest_id) {
        roomByGuest[sl.guest_id] = rm.hotel || rm.room_no || '已分房';
      }
    }
  }
  const conflictGuestSet = new Set();
  for (const c of conflicts) {
    if (c && c.target_id) conflictGuestSet.add(c.target_id);
  }

  const enriched = guests.map((g) => {
    const gid = g.guest_id || '';
    const phone = String(g.mobile || g.phone || '').trim();
    const arrF = String(g.arrival?.flight || g.arr_flight || '').trim();
    const hasTrip = Boolean(arrF || arrTripSet.has(gid) || g.self_travel);
    const hotelLbl = String(roomByGuest[gid] || g.hotel || g.hotel_name || '').trim();
    const hasRoom = Boolean(hotelLbl);
    const hasPhone = Boolean(phone);
    const hasDept = Boolean(String(g.dept || g.department || '').trim());
    const isVip = Boolean(g.is_vip || /vip|重要|领导|嘉宾/i.test(`${g.role || ''} ${g.title || ''} ${g.tags || ''} ${g.note || ''}`));
    const diet = String(g.diet_note || g.diet || '').trim();
    const hasConflict = conflictGuestSet.has(gid);
    const isCancelled = (g.attendance_status || 'confirmed') === 'cancelled';

    const missing = [];
    if (!hasPhone) missing.push('缺手机');
    if (!hasDept) missing.push('缺部门');
    if (!isCancelled && !hasTrip) missing.push('缺航班');
    if (!isCancelled && !hasRoom) missing.push('缺分房');
    const score = 4 - missing.length;
    return { g, gid, phone, arrF, hasTrip, hotelLbl, hasRoom, hasPhone, isVip, diet, hasConflict, isCancelled, missing, score };
  });

  const activeList = enriched.filter((x) => !x.isCancelled);
  const statMissingTrip = activeList.filter((x) => !x.hasTrip).length;
  const statMissingRoom = activeList.filter((x) => !x.hasRoom).length;
  const statMissingPhone = activeList.filter((x) => !x.hasPhone).length;
  const statVip = activeList.filter((x) => x.isVip).length;
  const statDiet = activeList.filter((x) => Boolean(x.diet)).length;
  const statConflict = activeList.filter((x) => x.hasConflict).length;

  const filterKey = state.masterFilter?.[pid] || 'all';
  const q = String(state.masterSearch?.[pid] || '').trim().toLowerCase();

  let filtered = enriched.filter((x) => {
    if (filterKey === 'missing_trip' && (x.isCancelled || x.hasTrip)) return false;
    if (filterKey === 'missing_room' && (x.isCancelled || x.hasRoom)) return false;
    if (filterKey === 'missing_phone' && (x.isCancelled || x.hasPhone)) return false;
    if (filterKey === 'vip' && !x.isVip) return false;
    if (filterKey === 'diet' && !x.diet) return false;
    if (filterKey === 'conflict' && !x.hasConflict) return false;
    if (q) {
      const hay = `${x.g.name || ''} ${x.g.dept || x.g.department || ''} ${x.phone} ${x.g.role || ''} ${x.diet} ${x.g.note || ''}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  // Exception-first sorting: conflicts & missing fields bubble to top
  filtered.sort((a, b) => {
    if (a.hasConflict !== b.hasConflict) return a.hasConflict ? -1 : 1;
    if (a.score !== b.score) return a.score - b.score;
    return String(a.g.name || '').localeCompare(String(b.g.name || ''), 'zh-Hans-CN');
  });

  const triageBtn = (key, label, cnt, warn = false) => `
    <button type="button" class="tag-tab ${filterKey === key ? 'is-active' : ''} ${warn && cnt > 0 ? 'is-warn' : ''}" data-action="master-set-filter" data-id="${esc(pid)}" data-filter="${key}">
      <span>${label}</span><span class="cnt tabular">${cnt}</span>
    </button>
  `;
  const masterQ = String(state.masterSearch?.[pid] || '');

  return `
    <div class="master-view">
      <section class="l2-toolbar mv-triage-bar" aria-label="汇总表筛选与搜索">
        <div class="l2-left">
          <div class="tag-tabs" role="tablist">
            ${triageBtn('all', '全部', counts.total || guests.length, false)}
            ${triageBtn('missing_trip', '待补航班', statMissingTrip, true)}
            ${triageBtn('missing_room', '待分房', statMissingRoom, true)}
            ${triageBtn('missing_phone', '缺手机', statMissingPhone, true)}
            ${statConflict > 0 ? triageBtn('conflict', '有冲突', statConflict, true) : ''}
            ${statVip > 0 ? triageBtn('vip', '重要嘉宾', statVip, false) : ''}
            ${statDiet > 0 ? triageBtn('diet', '特殊忌口', statDiet, false) : ''}
          </div>
        </div>
        <div class="l2-right">
          <div class="search-box">
            <span class="ico-search">${icon('search')}</span>
            <input
              type="text"
              class="search-input"
              data-field="master-search"
              data-id="${esc(pid)}"
              placeholder="搜姓名 / 部门 / 手机号…"
              value="${esc(masterQ)}"
              aria-label="搜索汇总表"
            />
            ${masterQ ? `<button type="button" class="search-clear" data-action="clear-sub-search" data-target="master" data-id="${esc(pid)}" aria-label="清空">${icon('close')}</button>` : ''}
          </div>
        </div>
      </section>

      <div class="ws-content">
      <div class="master-table-wrap">
        ${filtered.length === 0 ? `
          <div class="collab-empty">
            <p>${guests.length === 0 ? '当前项目尚未导入汇总表数据。' : '当前筛选条件下无异常或匹配人员。'}</p>
            <p class="collab-empty-sub">点击右上角「展开表单」可按字段规范导入或导出汇总表，也可以直接在项目会话中让 Agent 协助整理。</p>
          </div>
        ` : `
          <table class="master-table">
            <thead>
              <tr>
                <th>姓名 / 身份</th>
                <th>部门</th>
                <th>手机号</th>
                <th>信息完整度</th>
                <th>航班与住宿</th>
                <th>忌口 / 备注</th>
                <th style="text-align:right;">协同</th>
              </tr>
            </thead>
            <tbody>
              ${filtered.slice(0, 200).map((x) => {
                const pct = Math.round((x.score / 4) * 100);
                return `
                  <tr class="${x.hasConflict ? 'is-conflict-row' : ''}">
                    <td>
                      <div class="mv-name-cell">
                        <strong>${esc(x.g.name || '')}</strong>
                        ${x.g.sex || x.g.gender ? `<span class="meta-caption">${esc(x.g.sex || x.g.gender)}</span>` : ''}
                        ${x.isVip ? '<span class="mv-tag is-vip">VIP</span>' : ''}
                        ${x.hasConflict ? '<span class="mv-tag is-err">冲突</span>' : ''}
                      </div>
                    </td>
                    <td>${esc(x.g.dept || x.g.department || '—')}</td>
                    <td class="tabular">${x.phone ? esc(x.phone) : '<span class="mv-miss-txt">待补</span>'}</td>
                    <td>
                      <div class="mv-score-wrap">
                        <div class="mv-score-bar"><div class="mv-score-fill ${x.score === 4 ? 'is-ok' : 'is-warn'}" style="width:${pct}%"></div></div>
                        <span class="meta-caption tabular">${x.score}/4</span>
                        ${x.missing.length ? `<div class="mv-miss-tags">${x.missing.map((m) => `<span class="mv-miss-tag">${m}</span>`).join('')}</div>` : ''}
                      </div>
                    </td>
                    <td>
                      <div class="mv-status-pair">
                        ${x.hasTrip ? `<span class="collab-badge is-ok">${esc(x.arrF || '已就绪')}</span>` : '<span class="collab-badge is-pending">待补航班</span>'}
                        ${x.hasRoom ? `<span class="collab-badge is-ok">${esc(x.hotelLbl)}</span>` : '<span class="collab-badge is-pending">待分房</span>'}
                      </div>
                    </td>
                    <td class="master-note-cell">
                      ${x.diet ? `<span class="mv-tag is-diet">忌口：${esc(x.diet)}</span> ` : ''}
                      <span>${esc(x.g.note || x.g.remarks || '')}</span>
                    </td>
                    <td style="text-align:right;">
                      <button
                        type="button"
                        class="btn-ghost-xs"
                        data-action="master-propose-collab"
                        data-id="${esc(pid)}"
                        data-entity="${esc(`${x.g.name || ''}${x.g.dept ? `（${x.g.dept}）` : ''}`)}"
                        data-tip="针对该人员发起跨模块变更提案"
                      >发起变更</button>
                    </td>
                  </tr>
                `;
              }).join('')}
            </tbody>
          </table>
        `}
      </div>
      </div>
    </div>
  `;
}
export function renderCollabSubView(project) {
  const pid = project.id;
  const reqs = state.collab.requestsByProject?.[pid] || [];
  const form = state.collab.form || { target_entity: '', summary: '', impact_level: 'L1', affected_modules: ['trips', 'transfers'] };
  const lanGuest = isLanGuest();

  const statusBadge = (st) => {
    if (st === 'approved') return '<span class="collab-badge is-ok">全部已确认</span>';
    if (st === 'auto_applied') return '<span class="collab-badge is-muted">L0 静默生效</span>';
    if (st === 'rejected') return '<span class="collab-badge is-err">已驳回 · 待协调</span>';
    return '<span class="collab-badge is-pending">待跨模块确认</span>';
  };

  return `
    <div class="collab-view">
      <div class="collab-head">
        <div>
          <h2 class="collab-title">跨模块审批流</h2>
          <p class="collab-sub">L0 基础信息静默生效；L1 涉及汇总表、航班、接送机、住宿或餐食的变更，由各模块负责人一键确认后同步落库。</p>
        </div>
        <div class="collab-head-actions">
          <button type="button" class="btn-ghost-xs" data-action="collab-refresh" data-id="${esc(pid)}">刷新</button>
          <button type="button" class="btn-primary btn-xs" data-action="collab-toggle-composer">
            ${icon('plus')} <span>发起变更提案</span>
          </button>
        </div>
      </div>

      ${state.collab.composerOpen ? `
        <div class="collab-composer-card">
          <div class="collab-form-row">
            <label class="collab-field">
              <span>变更对象（人员 / 批次）</span>
              <input type="text" class="input-sm" data-field="collab-target" placeholder="例如：张三（研发部）" value="${esc(form.target_entity || '')}" />
            </label>
            <label class="collab-field">
              <span>影响分级</span>
              <select class="input-sm" data-field="collab-impact">
                <option value="L1" ${form.impact_level !== 'L0' ? 'selected' : ''}>L1 · 跨模块人工审批</option>
                <option value="L0" ${form.impact_level === 'L0' ? 'selected' : ''}>L0 · 基础信息静默生效</option>
              </select>
            </label>
          </div>
          <label class="collab-field">
            <span>变更内容与建议方案</span>
            <textarea class="input-sm" rows="2" data-field="collab-summary" placeholder="例如：航班改签至明晚 20:00 抵达，建议原 2 号接机车移出并改派 5 号车，同时取消当日晚餐。">${esc(form.summary || '')}</textarea>
          </label>
          ${form.impact_level !== 'L0' ? `
            <div class="collab-mod-checks">
              <span class="collab-mod-label">需确认的关联模块：</span>
              ${['master', 'trips', 'transfers', 'rooms', 'meals'].map((m) => {
                const checked = (form.affected_modules || []).includes(m);
                return `
                  <label class="collab-chk-pill ${checked ? 'is-checked' : ''}">
                    <input type="checkbox" data-field="collab-mod" data-mod="${m}" ${checked ? 'checked' : ''} />
                    <span>${MODULE_LABELS[m]}</span>
                  </label>
                `;
              }).join('')}
            </div>
          ` : ''}
          <div class="collab-form-foot">
            <button type="button" class="btn-ghost-xs" data-action="collab-toggle-composer">取消</button>
            <button type="button" class="btn-primary btn-xs" data-action="collab-submit" data-id="${esc(pid)}">提交协同提案</button>
          </div>
        </div>
      ` : ''}

      <div class="collab-list">
        ${reqs.length === 0 ? `
          <div class="collab-empty">
            <p>当前项目暂无跨模块变更提案。</p>
            <p class="collab-empty-sub">任意模块负责人或 AI 会话发起跨模块变更后，将统一在此流转确认。</p>
          </div>
        ` : reqs.map((r) => `
          <article class="collab-card">
            <div class="collab-card-top">
              <div class="collab-card-title-row">
                <span class="collab-entity">${esc(r.target_entity || '未命名对象')}</span>
                ${statusBadge(r.status)}
              </div>
              <span class="collab-meta tabular">发起人：${esc(r.proposer_name || '系统')} · ${fmtTs(r.created_at)}</span>
            </div>
            <div class="collab-card-summary">${esc(r.summary || '')}</div>
            <div class="collab-nodes">
              ${(r.approvals || []).map((ap) => {
                const mod = ap.module;
                const canDecide = ap.status === 'pending' && (!lanGuest || getSubTabPerm(mod) === 'edit');
                return `
                  <div class="collab-node is-${esc(ap.status)}">
                    <div class="collab-node-info">
                      <span class="collab-node-mod">${esc(MODULE_LABELS[mod] || mod)}</span>
                      <span class="collab-node-state">
                        ${ap.status === 'approved' ? `已确认（${esc(ap.approver || '负责人')}）` : ap.status === 'rejected' ? `已驳回（${esc(ap.approver || '负责人')}）` : '待负责人确认'}
                      </span>
                    </div>
                    ${canDecide ? `
                      <div class="collab-node-actions">
                        <button type="button" class="btn-primary btn-xs" data-action="collab-decide" data-req-id="${esc(r.req_id)}" data-mod="${esc(mod)}" data-decision="approved">同意并同步</button>
                        <button type="button" class="btn-ghost-xs" data-action="collab-decide" data-req-id="${esc(r.req_id)}" data-mod="${esc(mod)}" data-decision="rejected">驳回</button>
                      </div>
                    ` : ''}
                  </div>
                `;
              }).join('')}
            </div>
          </article>
        `).join('')}
      </div>
    </div>
  `;
}

export function renderSheetDrawer() {
  const sd = state.sheetDrawer;
  if (!sd || !sd.open) return '';
  const data = sd.data;
  const modLabel = data?.label || MODULE_LABELS[sd.module] || '模块表单';
  const reqCols = Array.isArray(data?.required_columns) ? data.required_columns : [];
  const optCols = Array.isArray(data?.optional_columns) ? data.optional_columns : [];
  const cols = Array.isArray(data?.columns) ? data.columns : [...reqCols, ...optCols];
  const allRows = Array.isArray(data?.rows) ? data.rows : [];
  const q = String(sd.search || '').trim().toLowerCase();
  const rows = q
    ? allRows.filter((r) => Object.values(r).some((v) => String(v || '').toLowerCase().includes(q)))
    : allRows;
  const exportKind = data?.export_kind || (sd.module === 'master' ? 'all' : sd.module);

  return `
    <div class="slide-drawer-backdrop" data-action="close-sheet-drawer">
      <aside class="slide-drawer slide-drawer-wide" role="dialog" aria-modal="true" aria-label="${esc(modLabel)}">
        <div class="slide-drawer-head">
          <div>
            <h3>${esc(modLabel)} · 标准表单</h3>
            <span class="meta-caption">共 ${data?.total ?? rows.length} 条记录 · 对外核对与导入导出以此表单字段为准</span>
          </div>
          <button type="button" class="icon-btn" data-action="close-sheet-drawer" aria-label="关闭">${icon('close')}</button>
        </div>

        <div class="sheet-schema-bar">
          <div class="sheet-schema-row">
            <span class="sheet-schema-lbl">必填字段：</span>
            ${reqCols.map((c) => `<span class="sheet-col-tag is-req">${esc(c)}</span>`).join('')}
            ${optCols.length > 0 ? `<span class="sheet-schema-lbl" style="margin-left:8px;">可选字段：</span>${optCols.map((c) => `<span class="sheet-col-tag">${esc(c)}</span>`).join('')}` : ''}
          </div>
        </div>

        <div class="sheet-drawer-toolbar">
          <input
            type="text"
            class="input-sm sheet-drawer-search"
            data-field="sheet-drawer-search"
            placeholder="筛选本表单记录…"
            value="${esc(sd.search || '')}"
          />
          <div class="sheet-drawer-actions">
            <button type="button" class="btn-ghost-xs" data-action="reload-sheet-drawer">刷新</button>
            <button
              type="button"
              class="btn-secondary btn-xs"
              data-action="export-logistics-excel"
              data-id="${esc(sd.projectId)}"
              data-kind="${esc(exportKind)}"
            >${icon('sheet')} <span>导出 Excel</span></button>
            ${data?.can_edit ? `
              <button
                type="button"
                class="btn-primary btn-xs"
                data-action="sheet-trigger-import"
                data-id="${esc(sd.projectId)}"
                data-module="${esc(sd.module)}"
              >${icon('paperclip')} <span>导入覆盖</span></button>
              <input
                type="file"
                id="sheetDrawerImportInput"
                class="sr-only-input"
                accept=".xlsx,.xlsm,.xls,.csv"
                data-cloud-upload="${sd.module === 'master' ? 'master' : 'table'}"
                data-task-id="${esc(sd.projectId)}"
                data-role="${esc(sd.module)}"
              />
            ` : '<span class="lan-ro-pill">只读表单</span>'}
          </div>
        </div>

        <div class="slide-drawer-body">
          ${sd.loading ? `
            <div class="collab-empty">正在加载「${esc(modLabel)}」表单数据…</div>
          ` : rows.length === 0 ? `
            <div class="collab-empty">暂无表单记录。</div>
          ` : `
            <div class="sheet-table-scroll">
              <table class="master-table sheet-drawer-table">
                <thead>
                  <tr>${cols.map((c) => `<th>${esc(c)}</th>`).join('')}</tr>
                </thead>
                <tbody>
                  ${rows.slice(0, 200).map((r) => `
                    <tr>${cols.map((c) => `<td>${esc(r[c] ?? '')}</td>`).join('')}</tr>
                  `).join('')}
                </tbody>
              </table>
            </div>
          `}
        </div>
      </aside>
    </div>
  `;
}

export function renderCollabDrawer() {
  const cd = state.collabDrawer;
  if (!cd || !cd.open || !cd.projectId) return '';
  const project = getTask(cd.projectId);
  if (!project) return '';
  return `
    <div class="slide-drawer-backdrop" data-action="close-collab-drawer">
      <aside class="slide-drawer" role="dialog" aria-modal="true" aria-label="跨模块审批流">
        <div class="slide-drawer-head">
          <div>
            <h3>${esc(project.title)} · 审批流</h3>
            <span class="meta-caption">任意模块发起变更提案 · 各负责模块一键拍板同步</span>
          </div>
          <button type="button" class="icon-btn" data-action="close-collab-drawer" aria-label="关闭">${icon('close')}</button>
        </div>
        <div class="slide-drawer-body">
          ${renderCollabSubView(project)}
        </div>
      </aside>
    </div>
  `;
}
