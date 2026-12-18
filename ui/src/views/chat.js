import { icon } from '../icons.js';
import { esc, getProjects, hasBusinessAction, getSubTabPerm, getTask, isLanGuest, renderMarkdownLite, state } from '../state.js';
import {
  buildEffectiveMasterGroupConfig,
  buildMasterDataset,
  MASTER_COL_GROUPS,
  MASTER_COLUMNS,
} from './master_data.js';

export { MASTER_COL_GROUPS, MASTER_COLUMNS, buildEffectiveMasterGroupConfig };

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
  const availableProjects = getProjects();
  const project = projectId ? getTask(projectId) : null;
  const messages = activeThread ? (c.messagesByThread?.[activeThread.thread_id] || []) : [];
  const lanGuest = isLanGuest();
  const models = Array.isArray(c.models) && c.models.length > 0 ? c.models : ['gpt-4o-mini'];
  const modelOptions = Array.isArray(c.modelOptions) && c.modelOptions.length > 0
    ? c.modelOptions
    : models.map((m) => ({ value: m, label: m }));
  const candModel = c.selectedModel || (activeThread && activeThread.model) || c.defaultModel || models[0];
  const curModel = models.includes(candModel) ? candModel : (models.includes(c.defaultModel) ? c.defaultModel : models[0]);
  const curEffort = (activeThread && activeThread.effort) || c.selectedEffort || 'balanced';
  const playbooks = Array.isArray(state.playbooks) ? state.playbooks : [];
  const attachments = Array.isArray(c.attachments) ? c.attachments : [];
  const activeRun = activeThread
    ? (c.runningThreads?.[activeThread.thread_id] || null)
    : (c.pendingRunKey ? (c.runningThreads?.[c.pendingRunKey] || null) : null);
  const isThreadSending = Boolean(activeRun);
  const hasUploadingAtts = attachments.some((a) => a && a.status === 'uploading');
  const hasErrorAtts = attachments.some((a) => a && a.status === 'error');
  const readyAttsCount = attachments.filter((a) => a && a.status !== 'uploading' && a.status !== 'error').length;
  const canSend = (Boolean((c.draftText || '').trim()) || readyAttsCount > 0) && !isThreadSending && !hasUploadingAtts && !hasErrorAtts;
  let lastUserIdx = -1;
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    if (messages[i]?.role === 'user') { lastUserIdx = i; break; }
  }
  const pendingCollab = project
    ? (state.collab?.requestsByProject?.[project.id] || []).filter((r) => r.status === 'pending').length
    : 0;

  const starters = scope === 'project' && project
    ? [
        { label: '核查缺口与冲突', prompt: `请结合「${project.title}」当前最新数据，按优先级梳理缺失航班、待分房与未处理冲突项。` },
        { label: '自定义导出 Excel', prompt: `帮我筛选「${project.title}」中待核对或重点嘉宾名单，按“姓名、部门、航班号、抵达时间、入住酒店”生成可下载的 Excel 表格。` },
        { label: '行程与变更核对', prompt: '请查看本项目最近的变更审计日志，并帮我核对近期行程变动人员的航班时刻与接送机安排。' },
      ]
    : [
        { label: '零散消息转 Excel', prompt: '帮我把下面群里零散的报名或行程消息整理成规范字段，并直接生成一个可下载的 Excel 表格：' },
        { label: '起草嘉宾通知', prompt: '帮我写一段简明得体的嘉宾接机与入住确认通知，突出集合时间、酒店位置与现场联系人。' },
        { label: '提炼会议行动项', prompt: '帮我把下面零散的沟通记录整理成“核心结论 / 待办清单 / 负责人与截止节点”：' },
      ];

  const projectQuickLinks = project
    ? [
        { key: 'dashboard', label: '态势' },
        { key: 'master', label: '汇总表' },
        { key: 'trips', label: '航班' },
        { key: 'transfers', label: '接送机' },
        { key: 'rooms', label: '住宿' },
        { key: 'meals', label: '餐食' },
      ].filter((it) => getSubTabPerm(it.key) !== 'none')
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
            >协同流${pendingCollab > 0 ? ` (${pendingCollab})` : ''}</button>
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

      <div class="chat-stream-wrap">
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
                  ? '会话仅对你本人可见，自动按你的模块权限加载项目上下文与参考表；汇总表变动会自动同步到右上角「协同流」知会下游模块跟进。'
                  : '临时会话不挂载任何项目上下文，适合日常问答、文本润色与独立草拟，互不污染项目记忆。'}
              </p>
      ${c.apiConfigLoaded && !c.apiConfigured ? `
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
              ${!activeThread ? `
                <div class="chat-mode-switch-wrap">
                  <div class="chat-mode-seg" role="tablist" aria-label="会话模式切换">
                    <button
                      type="button"
                      role="tab"
                      aria-selected="${scope !== 'project' ? 'true' : 'false'}"
                      class="chat-mode-seg-btn ${scope !== 'project' ? 'is-active' : ''}"
                      data-action="chat-set-new-scope"
                      data-scope="ephemeral"
                    >临时会话</button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected="${scope === 'project' ? 'true' : 'false'}"
                      class="chat-mode-seg-btn is-project-opt ${scope === 'project' ? 'is-active' : ''}"
                      data-action="chat-set-new-scope"
                      data-scope="project"
                      ${availableProjects.length === 0 ? 'disabled title="当前暂无可访问的项目"' : ''}
                    ><span class="chat-mode-seg-dot"></span>项目会话</button>
                  </div>
                  ${scope === 'project' && availableProjects.length > 0 ? `
                    <div class="chat-proj-dropdown ${c.projMenuOpen ? 'is-open' : ''}">
                      <button
                        type="button"
                        class="chat-proj-trigger"
                        data-action="chat-toggle-proj-menu"
                        aria-haspopup="listbox"
                        aria-expanded="${c.projMenuOpen ? 'true' : 'false'}"
                        title="切换绑定项目"
                      >
                        <span class="chat-proj-trigger-label">${esc(project ? project.title : availableProjects[0].title)}</span>
                        <span class="chat-proj-chevron">${icon('chevronDown')}</span>
                      </button>
                      ${c.projMenuOpen ? `
                        <div class="chat-proj-menu" role="listbox" aria-label="选择绑定项目">
                          ${availableProjects.map((p) => `
                            <button
                              type="button"
                              role="option"
                              aria-selected="${p.id === projectId ? 'true' : 'false'}"
                              class="chat-proj-item ${p.id === projectId ? 'is-active' : ''}"
                              data-action="chat-select-new-project"
                              data-id="${esc(p.id)}"
                            >
                              <span class="chat-proj-item-label">${esc(p.title)}</span>
                              ${p.id === projectId ? `<span class="chat-proj-check">${icon('checkSm')}</span>` : ''}
                            </button>
                          `).join('')}
                        </div>
                      ` : ''}
                    </div>
                  ` : ''}
                </div>
              ` : ''}
            </div>
          ` : `
            <div class="chat-msg-list">
              ${messages.map((m, msgIdx) => {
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
                        ${!isUser ? (() => {
                          const dlFiles = [];
                          const seenUrl = new Set();
                          for (const tc of tcs) {
                            if (tc?.tool === 'generate_chat_file' && tc?.result?.download_url) {
                              const u = String(tc.result.download_url);
                              if (!seenUrl.has(u)) {
                                seenUrl.add(u);
                                dlFiles.push({
                                  url: u,
                                  filename: String(tc.result.filename || '导出文件'),
                                  format: String(tc.result.format || '').toUpperCase(),
                                  rows: Number(tc.result.row_count || 0),
                                });
                              }
                            }
                          }
                          const rawTxt = String(m.content || '');
                          const reLink = /\[([^\]]+)\]\((\/api\/chat\/download\/[a-f0-9]{16,32})\)/g;
                          let lm;
                          while ((lm = reLink.exec(rawTxt)) !== null) {
                            const u = lm[2];
                            if (!seenUrl.has(u)) {
                              seenUrl.add(u);
                              const lbl = lm[1].replace(/^下载\s*/, '').trim() || '导出文件';
                              const extMatch = lbl.match(/\.([a-zA-Z0-9]+)$/);
                              dlFiles.push({
                                url: u,
                                filename: lbl,
                                format: extMatch ? extMatch[1].toUpperCase() : 'FILE',
                                rows: 0,
                              });
                            }
                          }
                          if (!dlFiles.length) return '';
                          return `
                            <div class="chat-download-cards">
                              ${dlFiles.map((f) => `
                                <a class="chat-download-card" href="${esc(f.url)}" download="${esc(f.filename)}" target="_blank" rel="noopener">
                                  <span class="chat-dl-icon">${icon('sheet')}</span>
                                  <span class="chat-dl-info">
                                    <span class="chat-dl-name">${esc(f.filename)}</span>
                                    <span class="chat-dl-sub">${esc(f.format || 'FILE')}${f.rows > 0 ? ` · ${f.rows} 行` : ''} · 点击下载</span>
                                  </span>
                                  <span class="chat-dl-btn">${icon('exportUp')}<span>下载</span></span>
                                </a>
                              `).join('')}
                            </div>
                          `;
                        })() : ''}
                        ${tcs.length > 0 ? (() => {
                          const toolNames = {
                            get_project_overview: '项目态势总览',
                            search_guests: '汇总表名单检索',
                            search_reference_tables: '项目参考表检索',
                            read_chat_attachment: '读取对话附件',
                            reconcile_table_with_master: '外部表对账快照',
                            apply_reconcile_job: '快照批量落库',
                            batch_upsert_master_guests_tool: '批量写入总表',
                            upsert_master_guest_tool: '汇总表权威写入',
                            remove_master_guest_tool: '汇总表权威移出',
                            get_module_summary: '模块态势摘要',
                            get_accommodation_context: '住宿库存核查',
                            set_guest_room_preferences: '设置住宿偏好',
                            prepare_business_plan: '预演业务方案',
                            execute_business_plan: '执行业务方案',
                            list_logistics_exceptions: '异常与冲突排查',
                            search_project_rules: '项目规则检索',
                            propose_change_request: '发布变更协同',
                            get_project_change_log: '项目变更审计日志',
                            lookup_transport_schedule: '航班/车次时刻查询',
                            web_search: '联网搜索',
                            generate_chat_file: '生成导出文件',
                            run_data_script: '沙箱数据加工与制表',
                          };
                          const foldedTools = [];
                          let totalToolCalls = 0;
                          const primaryCards = [];
                          for (const tc of tcs) {
                            if (!tc) continue;
                            if (tc.kind === 'tool_call') {
                              totalToolCalls += 1;
                              const prev = foldedTools[foldedTools.length - 1];
                              if (prev && prev.tool === tc.tool) {
                                prev._count += 1;
                              } else {
                                foldedTools.push({ ...tc, _count: 1 });
                              }
                            } else {
                              primaryCards.push(tc);
                            }
                          }
                          const liveFeed = project ? (state.collab?.requestsByProject?.[project.id] || []) : [];
                          const toolSummaryLabels = foldedTools.slice(0, 3).map((t) => `${toolNames[t.tool] || t.tool || '工具'}${t._count > 1 ? ` ×${t._count}` : ''}`).join(' · ');
                          const curThreadId = activeThread?.thread_id || '';
                          return `
                          <div class="chat-tool-cards">
                            ${primaryCards.map((tc) => {
                              if (tc.kind === 'master_upsert') {
                                const autoHint = Array.isArray(tc.autofilled_fields) && tc.autofilled_fields.length > 0
                                  ? ` · 已自动补齐：${tc.autofilled_fields.join('、')}`
                                  : '';
                                return `
                                  <div class="chat-tool-pill">
                                    <span class="chat-tool-dot"></span>
                                    <span>已${tc.created ? '新增至' : '更新'}汇总表：<strong>${esc(tc.target_entity || '')}</strong>${esc(autoHint)}</span>
                                    ${tc.project_id ? `<button type="button" class="btn-ghost-xs" data-action="open-collab-drawer" data-id="${esc(tc.project_id)}">查看协同流</button>` : ''}
                                  </div>
                                `;
                              }
                              if (tc.kind === 'master_remove') {
                                return `
                                  <div class="chat-tool-pill">
                                    <span class="chat-tool-dot"></span>
                                    <span>已从汇总表移出：<strong>${esc(tc.target_entity || '')}</strong> · 已释放未封账保障并知会下游</span>
                                    ${tc.project_id ? `<button type="button" class="btn-ghost-xs" data-action="open-collab-drawer" data-id="${esc(tc.project_id)}">查看协同流</button>` : ''}
                                  </div>
                                `;
                              }
                              if (tc.kind === 'change_request') {
                                const crLbl = tc.impact_level === 'NOTIFY' ? '变更知会' : (tc.impact_level === 'L0' ? '留档记录' : '协同建议');
                                return `
                                  <div class="chat-tool-pill">
                                    <span class="chat-tool-dot"></span>
                                    <span>已发布${esc(crLbl)}：<strong>${esc(tc.target_entity || '')}</strong> · ${esc(tc.summary || '')}</span>
                                    ${tc.project_id ? `<button type="button" class="btn-ghost-xs" data-action="open-collab-drawer" data-id="${esc(tc.project_id)}">查看协同流</button>` : ''}
                                  </div>
                                `;
                              }
                              if (tc.kind === 'room_pref_updated') {
                                return `
                                  <div class="chat-tool-pill">
                                    <span class="chat-tool-dot"></span>
                                    <span>已更新住宿偏好：<strong>${esc(String(tc.updated_count || 0))} 项</strong></span>
                                  </div>
                                `;
                              }
                              if (tc.kind === 'business_plan') {
                                const planId = tc.plan_id || '';
                                const planPid = tc.project_id || project?.id || '';
                                const liveItem = liveFeed.find((r) => r && (r.id === planId || r.plan_id === planId));
                                const localDec = state.chat?.planDecisions?.[planId] || '';
                                const st = localDec || liveItem?.status || tc.status || 'pending';
                                const isPending = st === 'pending' || st === 'needs_review';
                                const isApplied = st === 'applied' || st === 'executed' || st === 'approved';
                                const isRolledBack = st === 'rolled_back';
                                const isRejected = st === 'rejected';
                                const reasons = Array.isArray(tc.summary) ? tc.summary.filter(Boolean).join('；') : String(tc.summary || '');
                                const cntText = tc.row_count ? `（涉及 ${tc.row_count} 人）` : '';
                                const stLabel = isRolledBack ? '已撤销回滚' : (isApplied ? '已执行落库' : (isRejected ? '已驳回' : '待人工确认'));
                                const prevState = state.chat?.planPreviews?.[planId] || null;
                                const canRollback = isApplied && (!tc.plan_kind || tc.plan_kind === 'master_upsert') && planId && planPid;
                                return `
                                  <div class="chat-plan-card ${isPending ? 'is-pending' : (isApplied ? 'is-applied' : 'is-rejected')}">
                                    <div class="chat-plan-card-head">
                                      <span class="chat-plan-badge">${esc(stLabel)}</span>
                                      <strong class="chat-plan-title">批量变更计划${esc(cntText)}</strong>
                                      ${planId ? `<code class="chat-plan-id">${esc(planId)}</code>` : ''}
                                    </div>
                                    ${reasons ? `<div class="chat-plan-reason">${esc(reasons)}</div>` : ''}
                                    <div class="chat-plan-actions">
                                      ${planId && planPid ? `
                                        <button
                                          type="button"
                                          class="chat-plan-btn is-preview"
                                          data-action="chat-toggle-plan-preview"
                                          data-plan-id="${esc(planId)}"
                                          data-id="${esc(planPid)}"
                                        >${prevState?.open ? '收起明细' : '查看明细'}</button>
                                      ` : ''}
                                      ${(() => {
                                        const subDec = state.chat?.planSubmitting?.[planId] || '';
                                        const isSub = Boolean(subDec);
                                        return `${isPending && planId && planPid ? `
                                          <button
                                            type="button"
                                            class="chat-plan-btn is-approve ${isSub ? 'is-loading' : ''}"
                                            data-action="chat-review-plan"
                                            data-plan-id="${esc(planId)}"
                                            data-id="${esc(planPid)}"
                                            data-thread-id="${esc(curThreadId)}"
                                            data-decision="approve"
                                            ${isSub ? 'disabled' : ''}
                                          >${subDec === 'approve' ? '执行中…' : '确认执行'}</button>
                                          <button
                                            type="button"
                                            class="chat-plan-btn is-reject ${isSub ? 'is-loading' : ''}"
                                            data-action="chat-review-plan"
                                            data-plan-id="${esc(planId)}"
                                            data-id="${esc(planPid)}"
                                            data-thread-id="${esc(curThreadId)}"
                                            data-decision="reject"
                                            ${isSub ? 'disabled' : ''}
                                          >${subDec === 'reject' ? '处理中…' : '驳回'}</button>
                                        ` : ''}${canRollback ? `
                                          <button
                                            type="button"
                                            class="chat-plan-btn is-reject ${isSub ? 'is-loading' : ''}"
                                            data-action="chat-rollback-plan"
                                            data-plan-id="${esc(planId)}"
                                            data-id="${esc(planPid)}"
                                            data-thread-id="${esc(curThreadId)}"
                                            ${isSub ? 'disabled' : ''}
                                          >${subDec === 'rollback' ? '撤销中…' : '撤销本次更新'}</button>
                                        ` : ''}`;
                                      })()}
                                    </div>
                                    ${prevState?.open ? `
                                      <div class="chat-plan-preview-box">
                                        ${prevState.loading ? '<div class="chat-plan-prev-empty">正在加载变更明细…</div>' : (
                                          prevState.error ? `<div class="chat-plan-prev-empty">${esc(prevState.error)}</div>` : `
                                            <div class="chat-plan-prev-meta">
                                              <span>共 <strong>${Number(prevState.data?.total || 0)}</strong> 人</span>
                                              ${prevState.data?.overwrite_count > 0 ? `<span class="is-ov-warn">覆盖已有非空字段：${prevState.data.overwrite_count} 人</span>` : '<span>无覆盖冲突</span>'}
                                            </div>
                                            <div class="chat-plan-prev-list">
                                              ${(prevState.data?.items || []).slice(0, 20).map((it) => `
                                                <div class="chat-plan-prev-row ${it.has_overwrite ? 'is-overwrite' : ''}">
                                                  <span class="chat-plan-prev-name">${esc(it.name || '')}${it.is_new ? ' <em>新增</em>' : ''}</span>
                                                  <span class="chat-plan-prev-changes">
                                                    ${(it.changes || []).map((ch) => `
                                                      <span class="chat-plan-diff-chip ${ch.is_overwrite ? 'is-overwrite' : ''}">${esc(ch.field)}: ${ch.before ? `${esc(String(ch.before))} → ` : ''}${esc(String(ch.after ?? ''))}</span>
                                                    `).join('')}
                                                  </span>
                                                </div>
                                              `).join('')}
                                            </div>
                                            ${prevState.data?.truncated ? '<div class="chat-plan-prev-empty">仅展示前 20 条明细</div>' : ''}
                                          `
                                        )}
                                      </div>
                                    ` : ''}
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
                            ${foldedTools.length > 0 ? `
                              <details class="chat-tools-fold">
                                <summary class="chat-tools-fold-sum">
                                  <span class="chat-tools-fold-caret">▸</span>
                                  <span>已调用 ${totalToolCalls} 次工具</span>
                                  <span class="chat-tools-fold-preview">（${esc(toolSummaryLabels)}${foldedTools.length > 3 ? ' …' : ''}）</span>
                                </summary>
                                <div class="chat-tools-fold-body">
                                  ${foldedTools.map((tc) => {
                                    const cntBadge = tc._count > 1 ? ` <span class="chat-tool-cnt">×${tc._count}</span>` : '';
                                    return `
                                      <div class="chat-tool-pill">
                                        <span class="chat-tool-dot"></span>
                                        <span>${esc(toolNames[tc.tool] || tc.tool || '业务工具')}${cntBadge}</span>
                                      </div>
                                    `;
                                  }).join('')}
                                </div>
                              </details>
                            ` : ''}
                          </div>
                        `;
                        })() : ''}
                      </div>
                      <div class="chat-msg-meta">
                        ${!isUser && m.model ? `<span>${esc(m.model)}</span>` : ''}
                        ${!isUser && m.effort ? `<span>${esc(EFFORT_OPTIONS.find((e) => e.id === m.effort)?.label || m.effort)}</span>` : ''}
                        ${m.created_at ? `<span class="tabular">${fmtTs(m.created_at)}</span>` : ''}
                        ${!isUser ? `
                          <button type="button" class="chat-msg-action-btn" data-action="chat-copy-msg" data-msg-idx="${msgIdx}" title="复制回复内容" aria-label="复制回复内容">
                            ${icon('copy')}<span>复制</span>
                          </button>
                          ${!isLanGuest() && m.msg_id && activeThread?.thread_id ? `
                            <button type="button" class="chat-msg-action-btn" data-action="chat-export-turn-trace" data-thread-id="${esc(activeThread.thread_id)}" data-msg-id="${esc(m.msg_id)}" title="导出本轮问答完整日志" aria-label="导出本轮问答日志">
                              ${icon('fileText')}<span>日志</span>
                            </button>
                          ` : ''}
                        ` : ''}
                        ${isUser && msgIdx === lastUserIdx && !isThreadSending && m.msg_id ? `
                          <button type="button" class="chat-msg-action-btn" data-action="chat-retry-msg" data-msg-id="${esc(m.msg_id)}" title="重新生成本轮回复" aria-label="重试本条提问">
                            ${icon('rotateCcw')}<span>重试</span>
                          </button>
                        ` : ''}
                      </div>
                    </div>
                  </article>
                `;
              }).join('')}
              ${activeRun ? (() => {
                const sTools = Array.isArray(activeRun.streamTools) ? activeRun.streamTools : [];
                const sText = String(activeRun.streamText || '');
                const activeTool = [...sTools].reverse().find((st) => !st.done);
                const stageText = sText
                  ? '正在生成回复…'
                  : (activeTool
                    ? `正在${activeTool.label || activeTool.tool}…`
                    : (sTools.length > 0 ? '正在整理工具结果…' : '正在思考分析…'));
                const elapsedSec = `${Math.max(0, (Date.now() - (activeRun.startedAt || Date.now())) / 1000).toFixed(1)}s`;
                return `
                <article class="chat-msg is-assistant is-pending" id="chatLivePendingArticle">
                  <div class="chat-avatar is-ai">${icon('nodeLogo')}</div>
                  <div class="chat-bubble-wrap">
                    <div id="chatLiveBubble" class="chat-bubble ${sText ? 'is-streaming-bubble' : 'chat-thinking'}">
                      <div class="chat-live-status">
                        <span class="chat-live-bars" aria-hidden="true"><span></span><span></span><span></span></span>
                        <span id="chatLiveStageLabel" class="chat-live-label">${esc(stageText)}</span>
                        <span id="chatLiveElapsed" class="chat-live-timer tabular">${elapsedSec}</span>
                      </div>
                      ${!sText ? '<div id="chatLiveShimmer" class="chat-live-shimmer" aria-hidden="true"></div>' : ''}
                      ${sTools.length > 0 ? (() => {
                        const grouped = [];
                        for (const st of sTools) {
                          const prev = grouped[grouped.length - 1];
                          if (prev && prev.tool === st.tool) {
                            prev.count += 1;
                            prev.done = prev.done && st.done;
                          } else {
                            grouped.push({ ...st, count: 1 });
                          }
                        }
                        return `
                        <div class="chat-tool-cards" style="margin-top:8px;margin-bottom:${sText ? '10px' : '0'};">
                          ${grouped.map((st) => `
                            <div class="chat-tool-pill ${st.done ? 'is-done' : 'is-running'}">
                              ${st.done ? '<span class="chat-tool-dot is-done"></span>' : '<span class="chat-tool-spinner" aria-hidden="true"></span>'}
                              <span>${st.done ? '已完成' : '正在调用'}：${esc(st.label || st.tool)}${st.count > 1 ? ` ×${st.count}` : ''}</span>
                            </div>
                          `).join('')}
                        </div>
                        `;
                      })() : ''}
                      <div id="chatLiveStreamBody" class="chat-bubble-body is-streaming" style="${sText ? '' : 'display:none;'}">${sText ? renderMarkdownLite(sText) : ''}</div>
                    </div>
                  </div>
                </article>
                `;
              })() : ''}
            </div>
          `}
        </div>
      </div>
      <button
        type="button"
        id="chatScrollBottomBtn"
        class="chat-scroll-bottom-btn"
        data-action="chat-scroll-bottom"
        aria-label="滚动到底部"
        title="滚动到底部"
      >
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="12" y1="5" x2="12" y2="19"/><polyline points="19 12 12 19 5 12"/></svg>
      </button>
      </div>

      <div class="chat-composer-dock">
        <div class="chat-composer-card" id="chatComposerCard">
          ${c.error ? `<div class="chat-composer-err">${esc(c.error)}</div>` : ''}
          ${attachments.length > 0 ? `
            <div class="chat-staged-atts">
              ${attachments.map((a, idx) => {
                const isUp = a.status === 'uploading';
                const isErr = a.status === 'error';
                return `
                <span class="chat-att-chip ${isUp ? 'is-uploading' : ''} ${isErr ? 'is-error' : ''}" title="${esc(isErr ? (a.error || '上传失败') : (a.name || '附件'))}">
                  ${isUp ? '<span class="chat-att-spinner" aria-hidden="true"></span>' : (isErr ? icon('alert') : icon('fileText'))}
                  <span class="chat-att-name">${esc(a.name || '附件')}</span>
                  ${isUp ? '<span class="chat-att-state">上传中…</span>' : ''}
                  ${isErr ? '<span class="chat-att-state">失败</span>' : ''}
                  <button type="button" class="chat-att-rm" data-action="chat-remove-attachment" data-idx="${idx}" aria-label="移除附件">×</button>
                </span>
              `;
              }).join('')}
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
              <button
                type="button"
                class="chat-plus-btn chat-attach-direct-btn"
                data-action="chat-trigger-upload"
                data-tip="添加本地文件（支持拖拽）"
                aria-label="添加本地文件"
              >
                ${icon('paperclip')}
              </button>
              <button
                type="button"
                class="chat-plus-btn chat-polish-btn ${c.polishing ? 'is-polishing' : ''}"
                data-action="chat-polish-draft"
                ${c.polishing || !String(c.draftText || '').trim() ? 'disabled' : ''}
                data-tip="AI 润色当前输入提示词（主备 API）"
                aria-label="润色提示词"
                title="润色当前提示词"
              >
                ${c.polishing ? '<span class="chat-att-spinner" aria-hidden="true"></span>' : icon('sparkles')}
              </button>
              ${c.lastRawDraft ? `
                <button
                  type="button"
                  class="chat-undo-polish-btn"
                  data-action="chat-undo-polish"
                  title="还原润色前的原话"
                >撤回润色</button>
              ` : ''}
              <input type="file" id="chatAttachInput" class="sr-only-input" multiple />
            </div>

            <div class="chat-bar-right">
              <label class="chat-ctrl-pill" title="切换模型">
                <select class="chat-select" data-field="chat-model" aria-label="选择模型">
                  ${modelOptions.map((opt) => `<option value="${esc(opt.value)}" ${opt.value === curModel ? 'selected' : ''}>${esc(opt.label)}</option>`).join('')}
                </select>
              </label>
              <label class="chat-ctrl-pill" title="推理强度">
                <select class="chat-select chat-select-effort" data-field="chat-effort" aria-label="推理强度">
                  ${EFFORT_OPTIONS.map((opt) => `<option value="${opt.id}" ${opt.id === curEffort ? 'selected' : ''}>${opt.label}</option>`).join('')}
                </select>
              </label>
              ${isThreadSending ? `
                <button
                  type="button"
                  class="chat-send-btn is-stop"
                  data-action="chat-stop"
                  aria-label="停止生成"
                  title="停止当前生成"
                >
                  ${icon('stop')}
                </button>
              ` : `
                <button
                  type="button"
                  class="chat-send-btn ${canSend ? 'is-ready' : ''}"
                  data-action="chat-send"
                  ${canSend ? '' : 'disabled'}
                  aria-label="发送消息"
                  title="${hasUploadingAtts ? '附件上传中…' : '发送 (Enter)'}"
                >
                  ${icon('send')}
                </button>
              `}
            </div>
          </div>
        </div>
      </div>
    </div>
  `;
}

export function renderMasterSubView(project) {
  const dataset = buildMasterDataset(project);
  const {
    pid,
    guests,
    syncAlerts,
    stats,
    filterKey,
    baseTotal,
    rows,
    allMasterCols,
    visibleCols,
    activeGroups,
    foldedGroups,
    hiddenSet,
  } = dataset;
  const canEditMaster = hasBusinessAction('master.update');
  const canCreateMaster = hasBusinessAction('master.create');
  const colMenuOpen = Boolean(state.masterColMenuOpen);
  const masterQ = String(state.masterSearch?.[pid] || '');
  const mobileMode = state.masterMobileMode === 'table' ? 'table' : 'cards';

  const triageBtn = (key, label, cnt, warn = false) => `
    <button type="button" class="tag-tab ${filterKey === key ? 'is-active' : ''} ${warn && cnt > 0 ? 'is-warn' : ''}" data-action="master-set-filter" data-id="${esc(pid)}" data-filter="${key}">
      <span>${label}</span><span class="cnt tabular">${cnt}</span>
    </button>
  `;

  const groupCfgOpen = state.masterGroupConfigOpen?.pid === pid;
  const renderGroupConfigModal = () => {
    if (!groupCfgOpen) return '';
    const newGrpName = String(state.masterGroupConfigOpen?.newGroupName || '');
    return `
      <div class="modal-backdrop" data-action="master-close-group-config"></div>
      <div class="modal-card modal-card-wide mv-group-modal" role="dialog" aria-label="配置列组折叠" data-stop-prop="1">
        <div class="modal-head">
          <h3>自定义列分组与字段归属</h3>
          <button type="button" class="icon-btn-sm" data-action="master-close-group-config">${icon('close')}</button>
        </div>
        <div class="modal-body mv-grp-modal-body">
          <div class="mv-grp-section">
            <div class="mv-grp-sec-title">列分组（点击可重命名，删除后该组字段转为常驻列）</div>
            <div class="mv-grp-tags-list">
              ${activeGroups.map((g) => {
                const totalCnt = allMasterCols.filter((c) => c.group === g.id).length;
                const visCnt = allMasterCols.filter((c) => c.group === g.id && !hiddenSet.has(c.key)).length;
                const hidCnt = totalCnt - visCnt;
                return `
                  <div class="mv-grp-tag-row">
                    <input
                      type="text"
                      class="rm2-input mv-grp-name-inp"
                      data-action-change="master-rename-group"
                      data-id="${esc(pid)}"
                      data-group="${esc(g.id)}"
                      value="${esc(g.label)}"
                      maxlength="16"
                    />
                    <span class="meta-caption tabular">${visCnt} 列${hidCnt > 0 ? `（另 ${hidCnt} 隐藏）` : ''}</span>
                    <button type="button" class="btn-ghost-danger btn-xs" data-action="master-delete-group" data-id="${esc(pid)}" data-group="${esc(g.id)}">删除</button>
                  </div>
                `;
              }).join('')}
            </div>
            <div class="mv-grp-add-row">
              <input
                type="text"
                class="rm2-input mv-grp-new-inp"
                data-field="master-new-group-name"
                data-id="${esc(pid)}"
                placeholder="新建列分组名称，如：票务信息"
                value="${esc(newGrpName)}"
                maxlength="16"
              />
              <button type="button" class="btn-secondary btn-xs" data-action="master-add-group" data-id="${esc(pid)}">+ 新建分组</button>
            </div>
          </div>
          <div class="mv-grp-section">
            <div class="mv-grp-sec-title">字段归属（共 ${allMasterCols.length} 列，含全部自定义列）</div>
            <div class="mv-grp-col-grid">
              ${allMasterCols.map((c) => {
                const isHidden = hiddenSet.has(c.key);
                return `
                <div class="mv-grp-col-item ${isHidden ? 'is-col-hidden' : ''}">
                  <div class="mv-grp-col-name" title="${esc(c.label)}">
                    <span>${esc(c.label)}</span>
                    ${c.extraName ? '<span class="mv-tag">自定义</span>' : ''}
                    <button
                      type="button"
                      class="mv-grp-vis-btn ${isHidden ? 'is-hidden' : ''}"
                      data-action="master-toggle-col"
                      data-col="${esc(c.key)}"
                      title="${isHidden ? '当前在「列显示」中被隐藏，点击恢复显示' : '点击隐藏此列'}"
                    >${isHidden ? '已隐藏' : '显示'}</button>
                  </div>
                  <select class="mv-grp-select" data-action-change="master-assign-col-group" data-id="${esc(pid)}" data-col="${esc(c.key)}">
                    <option value="" ${!c.group ? 'selected' : ''}>常驻（不分组）</option>
                    ${activeGroups.map((g) => `<option value="${esc(g.id)}" ${c.group === g.id ? 'selected' : ''}>${esc(g.label)}</option>`).join('')}
                  </select>
                </div>
              `;
              }).join('')}
            </div>
          </div>
        </div>
        <div class="modal-foot mv-grp-modal-foot">
          <button type="button" class="btn-ghost-xs" data-action="master-reset-group-config" data-id="${esc(pid)}">恢复默认分组</button>
          <button type="button" class="btn-primary btn-xs" data-action="master-close-group-config">完成</button>
        </div>
      </div>
    `;
  };

  const renderMobileCard = (r) => {
    const g = r._g || {};
    const isStaff = r.is_staff === '员工';
    const cleanTel = String(r.mobile || '').replace(/[^\d+]/g, '');
    const shortMd = (d) => String(d || '').replace(/^\d{4}-/, '');
    const arrParts = [r.arr_flight, [shortMd(r.arr_date), r.arr_time].filter(Boolean).join(' ')].filter(Boolean).join(' · ');
    const depParts = [r.dep_flight, [shortMd(r.dep_date), r.dep_time].filter(Boolean).join(' ')].filter(Boolean).join(' · ');
    const extraObj = g.extra_fields && typeof g.extra_fields === 'object' ? g.extra_fields : {};
    const extraEntries = Object.entries(extraObj).filter(([, v]) => String(v || '').trim() !== '');
    return `
      <article class="mv-mc ${r._hasConflict ? 'is-conflict' : ''} ${r._isCancelled ? 'is-cancelled' : ''}">
        <div class="mv-mc-head">
          <div class="mv-mc-title">
            <strong class="mv-mc-name">${esc(r.name)}</strong>
            <span class="mv-tag ${isStaff ? '' : 'is-subtle'}">${isStaff ? '员工' : '嘉宾'}</span>
            ${r._isVip ? '<span class="mv-tag is-vip">VIP</span>' : ''}
            ${r._hasConflict ? `<span class="mv-tag is-err" title="${esc(r._cfTip)}">冲突</span>` : ''}
            ${r._isCancelled ? '<span class="mv-tag is-err">未成行</span>' : ''}
          </div>
        </div>
        <div class="mv-mc-sub">
          <span class="mv-mc-dept">${esc(r.dept || '未填部门')}</span>
          ${r.mobile
            ? `<a class="mv-mc-tel tabular" href="tel:${esc(cleanTel)}">${esc(r.mobile)}</a>`
            : '<span class="mv-miss-txt">缺手机号</span>'}
        </div>
        <div class="mv-mc-grid">
          <div class="mv-mc-item">
            <span class="mv-mc-k">去程</span>
            <span class="mv-mc-v tabular">${arrParts ? esc(arrParts) : '<span class="mv-miss-txt">待补航班</span>'}</span>
          </div>
          <div class="mv-mc-item">
            <span class="mv-mc-k">返程</span>
            <span class="mv-mc-v tabular">${depParts ? esc(depParts) : '<span class="meta-caption">—</span>'}</span>
          </div>
          <div class="mv-mc-item">
            <span class="mv-mc-k">住宿</span>
            <span class="mv-mc-v">${r._hasRoom ? esc(r.hotel) : '<span class="mv-miss-txt">待分房</span>'}</span>
          </div>
          ${r.diet ? `
            <div class="mv-mc-item">
              <span class="mv-mc-k">忌口</span>
              <span class="mv-mc-v"><span class="mv-tag is-diet">${esc(r.diet)}</span></span>
            </div>
          ` : ''}
        </div>
        ${(extraEntries.length > 0 || r.note) ? `
          <details class="mv-mc-more">
            <summary>更多字段 (${extraEntries.length + (r.note && !extraObj['备注'] ? 1 : 0)})</summary>
            <div class="mv-mc-extra-list">
              ${extraEntries.map(([ek, ev]) => `<div class="mv-mc-extra-row"><span>${esc(ek)}</span><strong>${esc(ev)}</strong></div>`).join('')}
              ${r.note && !extraObj['备注'] ? `<div class="mv-mc-extra-row"><span>备注</span><strong>${esc(r.note)}</strong></div>` : ''}
            </div>
          </details>
        ` : ''}
        <div class="mv-mc-foot">
          ${canEditMaster && r._isCancelled ? `<button type="button" class="btn-ghost-danger btn-xs" data-action="master-remove" data-id="${esc(pid)}" data-gid="${esc(r._gid)}">彻底清除</button>` : ''}
          ${canEditMaster && !r._isCancelled ? `<button type="button" class="btn-secondary btn-xs" data-action="open-master-edit" data-id="${esc(pid)}" data-gid="${esc(r._gid)}">编辑</button>` : ''}
          ${!r._isCancelled ? `<button type="button" class="btn-ghost-xs" data-action="master-propose-collab" data-id="${esc(pid)}" data-entity="${esc(`${r.name}${r.dept ? `（${r.dept}）` : ''}`)}">协同</button>` : ''}
          ${hasBusinessAction('master.remove') && !r._isCancelled ? `<button type="button" class="btn-ghost-danger btn-xs" data-action="master-remove" data-id="${esc(pid)}" data-gid="${esc(r._gid)}">移出</button>` : ''}
        </div>
      </article>
    `;
  };

  const GRP_DOT_COLORS = { basic: '#3370FF', trips: '#00B42A', logistics: '#FF7D00' };
  const activeGroupPills = activeGroups
    .map((g, idx) => {
      const cnt = allMasterCols.filter((c) => c.group === g.id && !hiddenSet.has(c.key)).length;
      if (cnt === 0) return '';
      const isShown = !foldedGroups.has(g.id);
      const dotClr = GRP_DOT_COLORS[g.id] || ['#722ED1', '#14C9C9', '#F53F3F', '#3370FF'][idx % 4];
      return `<button type="button" class="mv-group-pill ${isShown ? 'is-shown' : ''}" data-action="master-toggle-col-group" data-group="${esc(g.id)}" title="${isShown ? `点击折叠「${esc(g.label)}」` : `点击展开「${esc(g.label)}」`}"><span class="mv-gp-dot" style="background:${dotClr}"></span><span>${esc(g.label)}</span><span class="mv-gp-cnt tabular">${cnt}</span></button>`;
    })
    .filter(Boolean)
    .join('');

  return `
    <div class="master-view is-mobile-${mobileMode}">
      <section class="l2-toolbar mv-triage-bar" aria-label="汇总表筛选与搜索">
        <div class="l2-left">
          <div class="tag-tabs" role="tablist">
            ${triageBtn('all', '全部', stats.all, false)}
            ${triageBtn('missing_trip', '待补航班', stats.missing_trip, true)}
            ${triageBtn('missing_room', '待分房', stats.missing_room, true)}
            ${triageBtn('missing_phone', '缺手机', stats.missing_phone, true)}
            ${stats.conflict > 0 ? triageBtn('conflict', '有冲突', stats.conflict, true) : ''}
            ${stats.vip > 0 ? triageBtn('vip', '重要嘉宾', stats.vip, false) : ''}
            ${stats.diet > 0 ? triageBtn('diet', '特殊忌口', stats.diet, false) : ''}
            ${stats.cancelled > 0 ? triageBtn('cancelled', '已退出', stats.cancelled, false) : ''}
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
              placeholder="搜姓名 / 部门 / 手机号 / 航班…"
              value="${esc(masterQ)}"
              aria-label="搜索汇总表"
            />
            <button type="button" class="search-clear" data-action="clear-sub-search" data-target="master" data-id="${esc(pid)}" aria-label="清空" style="${masterQ ? '' : 'display:none'}">${icon('close')}</button>
          </div>
          ${canEditMaster && syncAlerts.length > 0 ? `
            <button type="button" class="lg-act-btn is-warn-soft" data-action="resolve-all-sync-alerts" data-id="${esc(pid)}" data-tip="确认并消除全部 ${syncAlerts.length} 条历史同步变动提醒">
              ${icon('checkSm')}<span>消标 (${syncAlerts.length})</span>
            </button>
          ` : ''}
          <div class="mv-mobile-view-seg" role="group" aria-label="手机视图切换">
            <button type="button" class="mv-mseg-btn ${mobileMode === 'cards' ? 'is-active' : ''}" data-action="master-set-mobile-mode" data-mode="cards">卡片</button>
            <button type="button" class="mv-mseg-btn ${mobileMode === 'table' ? 'is-active' : ''}" data-action="master-set-mobile-mode" data-mode="table">表格</button>
          </div>
          <div class="menu-wrap master-col-wrap">
            <button type="button" class="ui-btn ${colMenuOpen ? 'is-active' : ''}" data-action="master-toggle-col-menu" data-tip="勾选显示或隐藏汇总表列（含原表全部字段）">
              ${icon('sliders')}<span>列显示${hiddenSet.size > 0 ? ` (${visibleCols.length}/${allMasterCols.length})` : ''}</span>
            </button>
            <div class="popover-menu master-col-menu ${colMenuOpen ? 'is-open' : ''}" data-stop-prop="1">
              <div class="master-col-head">
                <span>选择展示字段（共 ${allMasterCols.length} 列）</span>
                ${hiddenSet.size > 0 ? `<button type="button" class="btn-ghost-xs" data-action="master-reset-cols">全部显示</button>` : ''}
              </div>
              <div class="master-col-grid">
                ${allMasterCols.map((c) => {
                  const visible = !hiddenSet.has(c.key);
                  return `
                    <button type="button" class="pop-item master-col-opt ${visible ? 'is-checked' : ''}" data-action="master-toggle-col" data-col="${esc(c.key)}">
                      <span class="master-col-chk">${visible ? icon('checkSm') : ''}</span>
                      <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(c.label)}</span>
                    </button>
                  `;
                }).join('')}
              </div>
            </div>
          </div>
          <button type="button" class="ui-btn" data-action="master-open-group-config" data-id="${esc(pid)}" data-tip="创建或调整列分组">
            ${icon('sliders')}<span>分组</span>
          </button>
          <button type="button" class="ui-btn" data-action="open-master-export" data-id="${esc(pid)}" data-tip="选择导出列字段与顺序（默认对齐导入原表表头）">
            ${icon('exportUp')}<span>导出</span>
          </button>
          ${canEditMaster ? `
            <button type="button" class="ui-btn" data-action="open-sheet-import" data-id="${esc(pid)}" data-module="master" data-tip="导出修改后严格校验导入回写">
              ${icon('paperclip')}<span>导入</span>
            </button>
          ` : ''}
          ${canEditMaster ? `
            <button type="button" class="ui-btn" data-action="open-archived-guests" data-id="${esc(pid)}" data-tip="查看已移出人员并支持一键恢复在册">
              <span>已移出</span>
            </button>
          ` : ''}
          ${canCreateMaster ? `
            <button type="button" class="ui-btn" data-action="open-master-edit" data-id="${esc(pid)}" data-gid="" data-tip="直接在汇总表新增人员（权威落库）">
              ${icon('plus')}<span>新增</span>
            </button>
          ` : ''}
        </div>
      </section>

      <div class="ws-content">
        <div class="mv-mobile-cards" aria-label="移动端人员卡片列表">
          ${rows.length === 0 ? `
            <div class="collab-empty">
              <p>${guests.length === 0 ? '当前项目尚未导入汇总表数据。' : '当前筛选条件下无匹配人员。'}</p>
            </div>
          ` : `
            <div class="mv-mobile-summary-bar tabular">
              <span>${rows.length !== baseTotal ? `筛选 <strong>${rows.length}</strong> / 共 ${baseTotal} 人` : `共 <strong>${rows.length}</strong> 人`}</span>
            </div>
            <div class="mv-mc-list">
              ${rows.slice(0, 300).map((r) => renderMobileCard(r)).join('')}
            </div>
          `}
        </div>

        ${guests.length > 0 ? `
          <div class="mv-group-strip">
            <div class="mv-group-pills">${activeGroupPills}</div>
            <div class="mv-group-pills">
              <button type="button" class="btn-ghost-xs" data-action="master-reset-grid-layout" data-id="${esc(pid)}" title="恢复默认列宽与列顺序">重置布局</button>
            </div>
          </div>
          <div id="masterFilterChips" class="fs-filter-chips-bar" style="display:none"></div>
        ` : ''}

        <div class="master-table-wrap ${guests.length > 0 ? 'is-tabulator-wrap' : ''}">
          ${guests.length === 0 ? `
            <div class="collab-empty">
              <p>当前项目尚未导入汇总表数据。</p>
              <div class="db-empty-actions">${canEditMaster ? `<button type="button" class="ui-btn" data-action="open-sheet-import" data-id="${esc(pid)}" data-module="master">${icon('paperclip')}导入主表</button>` : ''}${canCreateMaster ? `<button type="button" class="ui-btn" data-action="open-master-edit" data-id="${esc(pid)}" data-gid="">${icon('plus')}新增人员</button>` : ''}</div>
            </div>
          ` : `
            <div id="masterTabulatorHost" class="workdesk-tabulator master-grid-host" data-pid="${esc(pid)}"></div>
          `}
        </div>
      </div>
      ${renderGroupConfigModal()}
    </div>
  `;
}

export function renderMasterEditModal() {
  const mm = state.masterEditModal;
  if (!mm) return '';
  return `
    <div class="modal-backdrop" data-action="close-master-edit"></div>
    <div class="modal-card modal-card-wide" role="dialog" aria-label="${mm.isNew ? '新增人员' : '编辑人员'}">
      <div class="modal-head">
        <h3>${mm.isNew ? '汇总表 · 新增人员' : `汇总表 · 权威编辑 · ${esc(mm.name || '')}`}</h3>
        <button type="button" class="icon-btn-sm" data-action="close-master-edit">${icon('close')}</button>
      </div>
      <div class="modal-body" style="display:flex;flex-direction:column;gap:14px;">
        <div class="meta-caption">汇总表为最高权威数据源，保存后将直接更新人员与去/返程航班并实时同步至接送机、住宿与餐食模块。</div>
        ${mm.error ? `<div class="lan-login-err">${icon('alert')} <span>${esc(mm.error)}</span></div>` : ''}
        <div class="me-grid">
          <label class="me-field"><span>姓名 *</span><input type="text" class="rm2-input" data-me-field="name" value="${esc(mm.name || '')}" placeholder="必填" /></label>
          <label class="me-field"><span>部门</span><input type="text" class="rm2-input" data-me-field="dept" value="${esc(mm.dept || '')}" placeholder="如：公益四部" /></label>
          <label class="me-field">
            <span>性别</span>
            <select class="rm2-input" data-me-field="gender">
              <option value="" ${!mm.gender ? 'selected' : ''}>未填</option>
              <option value="男" ${mm.gender === '男' ? 'selected' : ''}>男</option>
              <option value="女" ${mm.gender === '女' ? 'selected' : ''}>女</option>
            </select>
          </label>
          <label class="me-field"><span>手机号</span><input type="text" class="rm2-input tabular" data-me-field="mobile" value="${esc(mm.mobile || '')}" placeholder="11 位手机号" /></label>
          <label class="me-field"><span>身份证号</span><input type="text" class="rm2-input tabular" data-me-field="id_card" value="${esc(mm.id_card || '')}" placeholder="选填" /></label>
          <label class="me-field">
            <span>人员类型</span>
            <select class="rm2-input" data-me-field="is_staff">
              <option value="0" ${Number(mm.is_staff || 0) !== 1 ? 'selected' : ''}>客户 / 嘉宾</option>
              <option value="1" ${Number(mm.is_staff || 0) === 1 ? 'selected' : ''}>内部员工</option>
            </select>
          </label>
          <label class="me-field"><span>身份 / VIP 等级</span><input type="text" class="rm2-input" data-me-field="vip_level" value="${esc(mm.vip_level || '')}" placeholder="如：VIP / 嘉宾" /></label>
          <label class="me-field"><span>邀请人</span><input type="text" class="rm2-input" data-me-field="inviter" value="${esc(mm.inviter || '')}" placeholder="选填" /></label>
          <label class="me-field"><span>邀请人电话</span><input type="text" class="rm2-input tabular" data-me-field="inviter_phone" value="${esc(mm.inviter_phone || '')}" placeholder="选填" /></label>
          <label class="me-field"><span>饮食禁忌 / 忌口</span><input type="text" class="rm2-input" data-me-field="diet_note" value="${esc(mm.diet_note || '')}" placeholder="如：清真 / 不吃海鲜" /></label>
          <label class="me-field">
            <span>出席状态</span>
            <select class="rm2-input" data-me-field="attendance_status">
              <option value="confirmed" ${mm.attendance_status !== 'cancelled' ? 'selected' : ''}>正常出席</option>
              <option value="cancelled" ${mm.attendance_status === 'cancelled' ? 'selected' : ''}>未成行（自动释放未封账排房与派车）</option>
            </select>
          </label>
          <label class="me-field"><span>备注</span><input type="text" class="rm2-input" data-me-field="source_note" value="${esc(mm.source_note || '')}" placeholder="选填" /></label>
        </div>

        <div class="me-sec-title">去程航班 / 车次</div>
        <div class="me-grid">
          <label class="me-field"><span>去程日期</span><input type="date" class="rm2-input tabular" data-me-field="arr_date" value="${esc(mm.arr_date || '')}" /></label>
          <label class="me-field"><span>去程航班 / 车次号</span><input type="text" class="rm2-input tabular" data-me-field="arr_flight" value="${esc(mm.arr_flight || '')}" placeholder="单程 CZ8949；联程 CA8383 / MU5613" /></label>
          <label class="me-field"><span>去程时刻</span><input type="text" class="rm2-input tabular" data-me-field="arr_time" value="${esc(mm.arr_time || '')}" placeholder="07:00-11:35；隔夜联程 12-19 07:40-09:25 / 12-20 08:00-10:25" /></label>
          <label class="me-field"><span>去程航线</span><input type="text" class="rm2-input" data-me-field="arr_route" value="${esc(mm.arr_route || '')}" placeholder="如：北京大兴-黑河" /></label>
        </div>

        <div class="me-sec-title">返程航班 / 车次</div>
        <div class="me-grid">
          <label class="me-field"><span>返程日期</span><input type="date" class="rm2-input tabular" data-me-field="dep_date" value="${esc(mm.dep_date || '')}" /></label>
          <label class="me-field"><span>返程航班 / 车次号</span><input type="text" class="rm2-input tabular" data-me-field="dep_flight" value="${esc(mm.dep_flight || '')}" placeholder="如：CZ6658" /></label>
          <label class="me-field"><span>返程时刻</span><input type="text" class="rm2-input tabular" data-me-field="dep_time" value="${esc(mm.dep_time || '')}" placeholder="如：12:25-17:10" /></label>
          <label class="me-field"><span>返程航线</span><input type="text" class="rm2-input" data-me-field="dep_route" value="${esc(mm.dep_route || '')}" placeholder="如：黑河-北京大兴" /></label>
        </div>

        ${Array.isArray(mm.extraCols) && mm.extraCols.length > 0 ? `
          <div class="me-sec-title">原表扩展字段（与导入表格列同步）</div>
          <div class="me-grid">
            ${mm.extraCols.map((colLbl) => `
              <label class="me-field">
                <span>${esc(colLbl)}</span>
                <input type="text" class="rm2-input" data-me-extra="${esc(colLbl)}" value="${esc((mm.extra_fields && mm.extra_fields[colLbl]) || '')}" placeholder="选填" />
              </label>
            `).join('')}
          </div>
        ` : ''}

        <label class="me-field"><span>协同通知（数据始终同步）</span><select class="rm2-input" data-me-field="notification_mode"><option value="notify" ${mm.notification_mode !== 'silent' ? 'selected' : ''}>同步并通知相关模块</option><option value="silent" ${mm.notification_mode === 'silent' ? 'selected' : ''}>静默更新，只同步数据</option></select></label>
        <div class="modal-actions-row">
          <button type="button" class="btn-secondary" data-action="close-master-edit">取消</button>
          <button type="button" class="btn-primary" data-action="save-master-edit" ${mm.saving ? 'disabled' : ''}>
            ${mm.saving ? icon('loader') : icon('check')}<span>${mm.saving ? '保存中…' : '保存并同步全模块'}</span>
          </button>
        </div>
      </div>
    </div>
  `;
}

export function renderSheetImportModal() {
  const im = state.sheetImportModal;
  if (!im) return '';
  const modLabel = MODULE_LABELS[im.module] || '汇总表维护';
  const pv = im.preview;
  return `
    <div class="modal-backdrop" data-action="close-sheet-import"></div>
    <div class="modal-card modal-card-wide" role="dialog" aria-label="导入标准表格">
      <div class="modal-head">
        <h3>导入表格 · ${esc(modLabel)}</h3>
        <button type="button" class="icon-btn-sm" data-action="close-sheet-import">${icon('close')}</button>
      </div>
      <div class="modal-body" style="display:flex;flex-direction:column;gap:12px;">
        <div class="meta-caption">推荐流程：先点「下载当前标准表 (.xlsx)」→ 在 Excel 中修改或新增行 → 上传文件做严格字段校验预览 → 确认无误后一键落库（写入前自动备份）。</div>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <button type="button" class="ui-btn" data-action="sheet-export-standard" data-id="${esc(im.projectId)}" data-module="${esc(im.module)}" data-preset="standard">
            ${icon('exportUp')}<span>下载当前标准表 (.xlsx)</span>
          </button>
          <button type="button" class="ui-btn" data-action="sheet-import-pick-file" ${im.loading ? 'disabled' : ''}>
            ${im.loading ? icon('loader') : icon('paperclip')}<span>${im.loading ? '解析校验中…' : '选择 Excel / CSV 文件'}</span>
          </button>
          <input type="file" id="sheetImportFileInput" class="sr-only-input" accept=".xlsx,.xlsm,.csv" />
        </div>

        ${im.error ? `<div class="lan-login-err">${icon('alert')} <span>${esc(im.error)}</span></div>` : ''}

        ${pv ? `
          <div class="si-summary-strip tabular">
            <span>文件：<strong>${esc(pv.filename || '')}</strong></span>
            <span>识别列：${esc((pv.columns_detected || []).join('、'))}</span>
          </div>
          <div class="si-kpi-row tabular">
            <div class="si-kpi"><span class="meta-caption">新增</span><strong>${pv.to_add_count || 0}</strong></div>
            <div class="si-kpi"><span class="meta-caption">更新</span><strong>${pv.to_update_count || 0}</strong></div>
            <div class="si-kpi"><span class="meta-caption">无变化</span><strong>${pv.unchanged_count || 0}</strong></div>
            <div class="si-kpi ${pv.error_count > 0 ? 'is-err' : ''}"><span class="meta-caption">校验错误</span><strong>${pv.error_count || 0}</strong></div>
          </div>

          ${pv.errors?.length ? `
            <div class="si-box is-err">
              <div class="si-box-title">阻断性校验错误（请修正表格后重新上传，有错误时禁止入库）</div>
              <div class="si-list">
                ${pv.errors.map((e) => `<div class="si-row"><strong>第 ${e.row} 行 · ${esc(e.name)}</strong>：${esc((e.reasons || []).join('；'))}</div>`).join('')}
              </div>
            </div>
          ` : ''}

          ${pv.to_add?.length ? `
            <div class="si-box">
              <div class="si-box-title">将新增人员（${pv.to_add_count} 人）</div>
              <div class="si-list">
                ${pv.to_add.map((a) => `<div class="si-row">第 ${a.row} 行：<strong>${esc(a.name)}</strong>${a.dept ? ` · ${esc(a.dept)}` : ''}</div>`).join('')}
              </div>
            </div>
          ` : ''}

          ${pv.to_update?.length ? `
            <div class="si-box">
              <div class="si-box-title">将更新人员（${pv.to_update_count} 人）</div>
              <div class="si-list">
                ${pv.to_update.map((u) => `<div class="si-row">第 ${u.row} 行 · <strong>${esc(u.name)}</strong>：${esc((u.changes || []).join('；'))}</div>`).join('')}
              </div>
            </div>
          ` : ''}

          ${!pv.error_count && !pv.to_add_count && !pv.to_update_count ? `
            <div class="meta-caption" style="padding:12px 0;text-align:center;">表格校验通过，但与系统当前数据完全一致，无需写入。</div>
          ` : ''}
        ` : ''}

        <div class="modal-actions-row">
          <button type="button" class="btn-secondary" data-action="close-sheet-import">关闭</button>
          ${pv?.can_commit ? `
            <button type="button" class="btn-primary" data-action="sheet-import-commit" ${im.committing ? 'disabled' : ''}>
              ${im.committing ? icon('loader') : icon('check')}<span>${im.committing ? '正在写入…' : `确认导入（新增 ${pv.to_add_count} / 更新 ${pv.to_update_count}）`}</span>
            </button>
          ` : ''}
        </div>
      </div>
    </div>
  `;
}
const COLLAB_FIELD_LABELS = {
  name: '姓名',
  dept: '部门',
  gender: '性别',
  mobile: '手机号',
  id_card: '身份证号',
  is_staff: '人员类型',
  vip_level: '身份/VIP',
  diet_note: '饮食忌口',
  inviter: '邀请人',
  inviter_phone: '邀请人电话',
  attendance_status: '参会状态',
  source_note: '备注',
  arr_date: '去程日期',
  arr_flight: '去程班次',
  arr_time: '去程时刻',
  arr_route: '去程航线',
  arr_remark: '去程备注',
  dep_date: '返程日期',
  dep_flight: '返程班次',
  dep_time: '返程时刻',
  dep_route: '返程航线',
  dep_remark: '返程备注',
};

const COLLAB_ACTION_LABELS = {
  remove: '移出',
  add: '新增',
  update: '变更',
  room: '排房',
  transfer: '接送',
  meal: '餐食',
};

export function renderArchivedGuestsModal() {
  const am = state.archivedGuestsModal;
  if (!am || !am.open) return '';
  const list = Array.isArray(am.guests) ? am.guests : [];
  return `
    <div class="modal-backdrop" data-action="close-archived-guests"></div>
    <div class="modal-card archived-modal" role="dialog" aria-modal="true" aria-label="已移出人员恢复">
      <div class="modal-head">
        <h3>已移出名单 · 回收站（${list.length}）</h3>
        <button type="button" class="icon-btn-sm" data-action="close-archived-guests" aria-label="关闭">${icon('close')}</button>
      </div>
      <div class="modal-body archived-modal-body">
        <p class="rm-confirm-note">误删或重新参会的人员可在此一键恢复在册（同步恢复原去/返程行程；此前释放的房间/接送/餐位需按最新空位重新排期）。</p>
        ${am.loading ? '<div class="collab-empty">正在加载已移出名单…</div>' : list.length === 0 ? '<div class="collab-empty">当前没有已移出的人员记录。</div>' : `
          <div class="archived-list">
            ${list.map((g) => {
              const tripSummary = (Array.isArray(g.trips) ? g.trips : [])
                .map((t) => `${t.direction === 'departure' ? '返' : '去'} ${[t.trip_date, t.transport_no].filter(Boolean).join(' ')}`)
                .filter((s) => s.trim().length > 1)
                .join(' / ');
              const metaParts = [
                g.mobile ? `手机 ${g.mobile}` : '',
                g.id_card ? `证件 ${g.id_card}` : '',
                tripSummary ? `行程 ${tripSummary}` : '',
                g.removed_reason ? `原因 ${g.removed_reason}` : '',
              ].filter(Boolean);
              return `
                <div class="archived-row">
                  <div class="archived-info-col">
                    <div class="archived-info">
                      <strong>${esc(g.name || g.guest_id)}</strong>
                      ${g.dept ? `<span class="rm-confirm-dept">${esc(g.dept)}</span>` : ''}
                      ${Number(g.is_staff) === 1 ? '<span class="rm-confirm-tag">员工</span>' : '<span class="rm-confirm-tag">客户</span>'}
                      ${g.updated_at ? `<span class="cc-time tabular">${esc(String(g.updated_at).slice(0, 16).replace('T', ' '))}</span>` : ''}
                    </div>
                    ${metaParts.length ? `<div class="archived-meta tabular">${esc(metaParts.join(' · '))}</div>` : ''}
                  </div>
                  <button type="button" class="btn-secondary btn-xs" data-action="restore-archived-guest" data-id="${esc(am.projectId)}" data-gid="${esc(g.guest_id)}" ${am.busyId === g.guest_id ? 'disabled' : ''}>
                    ${am.busyId === g.guest_id ? '恢复中…' : '恢复在册'}
                  </button>
                </div>
              `;
            }).join('')}
          </div>
        `}
      </div>
    </div>
  `;
}

export function renderMasterRemoveModal() {
  const rm = state.masterRemoveModal;
  if (!rm || !rm.open) return '';
  const board = state.logisticsBoards?.[rm.projectId] || {};
  const guest = (board.guests || []).find((g) => g.guest_id === rm.guestId) || {};
  const name = rm.guestName || guest.name || rm.guestId;
  const dept = rm.dept || guest.dept || '';
  const tripsCnt = (board.trips || []).filter((t) => t.guest_id === rm.guestId && t.status !== 'cancelled').length;
  const staysCnt = (board.room_stays || []).filter((s) => s.guest_id === rm.guestId && s.status !== 'cancelled').length;
  const transfersCnt = (board.transfers || []).reduce((acc, v) => {
    const slots = Array.isArray(v.slots) ? v.slots : [];
    return acc + (slots.some((s) => s && s.guest_id === rm.guestId) ? 1 : 0);
  }, 0);
  const mealsCnt = (board.meals || []).reduce((acc, m) => {
    const slots = Array.isArray(m.slots) ? m.slots : [];
    return acc + (slots.some((s) => s && s.guest_id === rm.guestId) ? 1 : 0);
  }, 0);
  const hasSchedule = staysCnt > 0 || transfersCnt > 0 || mealsCnt > 0;

  return `
    <div class="modal-backdrop" data-action="close-master-remove-modal"></div>
    <div class="modal-card rm-confirm-modal" role="dialog" aria-modal="true" aria-label="移出人员确认">
      <div class="modal-head">
        <h3>移出人员 · ${esc(name)}</h3>
        <button type="button" class="icon-btn-sm" data-action="close-master-remove-modal" aria-label="关闭">${icon('close')}</button>
      </div>
      <div class="modal-body rm-confirm-body">
        <div class="rm-confirm-person">
          <strong class="rm-confirm-name">${esc(name)}</strong>
          ${dept ? `<span class="rm-confirm-dept">${esc(dept)}</span>` : ''}
          ${Number(guest.is_staff) === 1 ? '<span class="rm-confirm-tag">内部员工</span>' : '<span class="rm-confirm-tag">客户/嘉宾</span>'}
        </div>
        <div class="rm-confirm-impacts">
          <div class="rm-impact-chip ${tripsCnt ? 'has-val' : ''}"><span>行程</span><strong>${tripsCnt} 条</strong></div>
          <div class="rm-impact-chip ${staysCnt ? 'has-val is-warn' : ''}"><span>住宿</span><strong>${staysCnt} 间</strong></div>
          <div class="rm-impact-chip ${transfersCnt ? 'has-val is-warn' : ''}"><span>接送</span><strong>${transfersCnt} 趟</strong></div>
          <div class="rm-impact-chip ${mealsCnt ? 'has-val is-warn' : ''}"><span>餐食</span><strong>${mealsCnt} 席</strong></div>
        </div>
        <p class="rm-confirm-note">
          ${hasSchedule
            ? '移出后将立即归档该人员并自动释放上述未封账住宿、接送与餐食席位（已封账历史保留）。建议选择「移出并通知」同步下游模块负责人。'
            : '该人员当前无已排期住宿、接送或餐食安排。可直接「静默移出」（仅记日志，不建协同卡片）或「移出并通知」。'}
        </p>
        ${rm.error ? `<div class="lan-login-err">${icon('alert')} <span>${esc(rm.error)}</span></div>` : ''}
      </div>
      <div class="modal-foot rm-confirm-foot">
        <button type="button" class="btn-ghost-xs" data-action="close-master-remove-modal" ${rm.busy ? 'disabled' : ''}>取消</button>
        <div class="rm-confirm-actions">
          <button type="button" class="btn-secondary btn-xs" data-action="confirm-master-remove" data-mode="silent" ${rm.busy ? 'disabled' : ''}>${rm.busy ? '处理中…' : '静默移出'}</button>
          <button type="button" class="btn-danger btn-xs" data-action="confirm-master-remove" data-mode="notify" ${rm.busy ? 'disabled' : ''}>${rm.busy ? '处理中…' : '移出并通知'}</button>
        </div>
      </div>
    </div>
  `;
}

export const MASTER_EXPORT_STANDARD_COLS = [
  { key: '__seq__', label: '序号' },
  { key: '姓名', label: '姓名' },
  { key: '部门', label: '部门' },
  { key: '性别', label: '性别' },
  { key: '手机号', label: '手机号' },
  { key: '身份证号', label: '身份证号' },
  { key: '人员类型', label: '人员类型' },
  { key: '身份/职级', label: '身份/职级' },
  { key: '邀请人', label: '邀请人' },
  { key: '去程日期', label: '去程日期' },
  { key: '去程航班/车次', label: '去程航班/车次' },
  { key: '去程时间', label: '去程时间' },
  { key: '返程日期', label: '返程日期' },
  { key: '返程航班/车次', label: '返程航班/车次' },
  { key: '返程时间', label: '返程时间' },
  { key: '饮食禁忌/备注', label: '饮食禁忌/备注' },
  { key: '备注', label: '备注' },
];

const _MASTER_VIEW_KEY_TO_EXPORT = {
  dept: '部门',
  gender: '性别',
  mobile: '手机号',
  id_card: '身份证号',
  is_staff: '人员类型',
  vip_level: '身份/职级',
  inviter: '邀请人',
  arr_date: '去程日期',
  arr_flight: '去程航班/车次',
  arr_time: '去程时间',
  dep_date: '返程日期',
  dep_flight: '返程航班/车次',
  dep_time: '返程时间',
  diet: '饮食禁忌/备注',
  note: '备注',
};

export function buildMasterExportCatalog(board) {
  const catalog = [];
  const seen = new Set();
  const add = (key, label, source) => {
    const k = String(key || '').trim();
    const l = String(label || k).trim();
    if (!k || seen.has(k)) return;
    seen.add(k);
    catalog.push({ key: k, label: l, source });
  };
  for (const c of MASTER_EXPORT_STANDARD_COLS) {
    add(c.key, c.label, 'system');
  }
  const extraCols = Array.isArray(board?.master_extra_columns) ? board.master_extra_columns : [];
  for (const ec of extraCols) {
    const s = String(ec || '').trim();
    if (s) add(s, s, 'extra');
  }
  const impCols = Array.isArray(board?.master_import_columns) ? board.master_import_columns : [];
  for (const ic of impCols) {
    if (ic && ic.key) add(ic.key, ic.label || ic.key, 'import');
  }
  return catalog;
}

export function buildMasterExportPreset(pid, board, preset) {
  const impCols = Array.isArray(board?.master_import_columns)
    ? board.master_import_columns
        .filter((c) => c && String(c.key || '').trim())
        .map((c) => ({ key: String(c.key).trim(), label: String(c.label || c.key).trim() }))
    : [];
  const extraCols = Array.isArray(board?.master_extra_columns)
    ? board.master_extra_columns.map((c) => String(c || '').trim()).filter(Boolean)
    : [];

  if (preset === 'import' && impCols.length > 0) {
    return impCols;
  }
  if (preset === 'view') {
    const allMasterCols = [
      ...MASTER_COLUMNS,
      ...extraCols.map((lbl) => ({ key: `ext:${lbl}`, label: lbl, extraName: lbl })),
    ];
    const hidden = state.masterHiddenCols || {};
    const out = [{ key: '姓名', label: '姓名' }];
    const seen = new Set(['姓名']);
    for (const c of allMasterCols) {
      if (hidden[c.key]) continue;
      const expKey = c.extraName ? c.extraName : _MASTER_VIEW_KEY_TO_EXPORT[c.key];
      if (expKey && !seen.has(expKey)) {
        seen.add(expKey);
        out.push({ key: expKey, label: expKey });
      }
    }
    return out;
  }
  // 'standard' (all wide-table columns + extra columns, excluding __seq__)
  const out = [];
  const seen = new Set();
  for (const c of MASTER_EXPORT_STANDARD_COLS) {
    if (c.key === '__seq__') continue;
    seen.add(c.key);
    out.push({ key: c.key, label: c.label });
  }
  for (const ec of extraCols) {
    if (!seen.has(ec)) {
      seen.add(ec);
      out.push({ key: ec, label: ec });
    }
  }
  return out;
}

export function renderMasterExportModal() {
  const mx = state.masterExportModal;
  if (!mx || !mx.open) return '';
  const board = state.logisticsBoards?.[mx.projectId] || {};
  const impCols = Array.isArray(board.master_import_columns) ? board.master_import_columns : [];
  const hasImport = impCols.length > 0;
  const catalog = buildMasterExportCatalog(board);
  const selected = Array.isArray(mx.columns) ? mx.columns : [];
  const selectedKeys = new Set(selected.map((c) => c.key));
  const unselected = catalog.filter((c) => !selectedKeys.has(c.key));
  const impLabelByKey = {};
  for (const ic of impCols) {
    if (ic && ic.key) impLabelByKey[ic.key] = ic.label || ic.key;
  }

  return `
    <div class="modal-backdrop" data-action="close-master-export"></div>
    <div class="modal-card mexp-modal" role="dialog" aria-modal="true" aria-label="导出汇总表">
      <div class="modal-head">
        <h3>导出汇总表 · 自定义列与顺序</h3>
        <button type="button" class="icon-btn-sm" data-action="close-master-export" aria-label="关闭">${icon('close')}</button>
      </div>
      <div class="modal-body mexp-body">
        <div class="mexp-preset-bar">
          <span class="mexp-preset-lbl">快捷预设</span>
          <div class="mexp-preset-btns">
            ${hasImport ? `
              <button type="button" class="mexp-preset-btn ${mx.preset === 'import' ? 'is-active' : ''}" data-action="master-export-preset" data-preset="import">
                导入原表表头（${impCols.length}列）
              </button>
            ` : ''}
            <button type="button" class="mexp-preset-btn ${mx.preset === 'view' ? 'is-active' : ''}" data-action="master-export-preset" data-preset="view">
              当前显示列
            </button>
            <button type="button" class="mexp-preset-btn ${mx.preset === 'standard' ? 'is-active' : ''}" data-action="master-export-preset" data-preset="standard">
              全部宽表字段
            </button>
          </div>
        </div>
        ${!hasImport ? `<div class="mexp-hint">当前项目未检测到导入原表表头，已默认采用标准字段；可自由增删和拖拽排序。</div>` : ''}
        <div class="mexp-section-head">
          <span>已选导出列（${selected.length}）</span>
        </div>
        <div class="mexp-list" data-mexp-list="1">
          ${selected.length === 0 ? `<div class="mexp-empty">请至少从下方添加 1 个字段</div>` : selected.map((c, idx) => `
            <div class="mexp-item" draggable="true" data-mexp-idx="${idx}">
              <span class="mexp-drag" title="拖拽排序">⋮⋮</span>
              <span class="mexp-idx tabular">${idx + 1}</span>
              <span class="mexp-name">${esc(c.label)}</span>
              ${c.label !== c.key && c.key !== '__seq__' ? `<span class="mexp-mapped">对应：${esc(c.key)}</span>` : ''}
              <span class="mexp-item-ops">
                <button type="button" class="mexp-op-btn" data-action="master-export-move" data-idx="${idx}" data-dir="-1" ${idx === 0 ? 'disabled' : ''} title="上移">↑</button>
                <button type="button" class="mexp-op-btn" data-action="master-export-move" data-idx="${idx}" data-dir="1" ${idx === selected.length - 1 ? 'disabled' : ''} title="下移">↓</button>
                <button type="button" class="mexp-op-btn is-del" data-action="master-export-remove" data-idx="${idx}" title="移除此列">×</button>
              </span>
            </div>
          `).join('')}
        </div>
        <div class="mexp-section-head" style="margin-top:12px;">
          <span>可追加字段（点击添加到导出列末尾）</span>
        </div>
        <div class="mexp-pool">
          ${unselected.length === 0 ? `<span class="mexp-pool-empty">已包含全部可用字段</span>` : unselected.map((c) => {
            const lbl = impLabelByKey[c.key] || c.label;
            return `<button type="button" class="mexp-chip" data-action="master-export-add" data-key="${esc(c.key)}" data-label="${esc(lbl)}">+ ${esc(lbl)}</button>`;
          }).join('')}
        </div>
      </div>
      <div class="modal-foot mexp-foot">
        <span class="mexp-foot-note">已退出/未成行人员将按同样列顺序写入独立分表</span>
        <div class="mexp-foot-acts">
          <button type="button" class="btn-secondary btn-sm" data-action="close-master-export">取消</button>
          <button type="button" class="btn-primary btn-sm" data-action="master-export-download" ${selected.length === 0 ? 'disabled' : ''}>
            ${icon('exportUp')} <span>导出 Excel（${selected.length} 列）</span>
          </button>
        </div>
      </div>
    </div>
  `;
}

export function renderCollabSubView(project) {
  const pid = project.id;
  const allReqs = state.collab.requestsByProject?.[pid] || [];
  const lanGuest = isLanGuest();
  const isAdminView = !lanGuest || getSubTabPerm('master') === 'edit';
  const myEditMods = ['trips', 'transfers', 'rooms', 'meals'].filter((m) => getSubTabPerm(m) === 'edit');
  const activeTab = state.collab.activeTab === 'done' ? 'done' : 'todo';
  const justResolved = state.collab.justResolved || {};
  const openMenuId = state.collab.openMenuId || '';
  const defaultLvl = lanGuest ? 'L1' : 'NOTIFY';
  const form = state.collab.form || { target_entity: '', summary: '', impact_level: defaultLvl, affected_modules: ['trips', 'transfers', 'rooms', 'meals'] };
  const formLvl = form.impact_level || defaultLvl;

  const isModDone = (ap) => ap.status === 'approved' || ap.status === 'acknowledged' || ap.status === 'completed';

  const visibleReqs = allReqs.filter((r) => {
    if (isAdminView) return true;
    const aps = r.approvals || [];
    if (aps.some((a) => myEditMods.includes(a.module))) return true;
    if (r.status === 'pending' && r.owner && String(r.owner) === String(state.lanSession?.account?.id || '')) return true;
    return false;
  });

  const isCardDone = (r) => {
    if (r.status === 'rejected' || r.status === 'rolled_back') return true;
    if (r.status === 'pending') return false;
    const aps = r.approvals || [];
    if (isAdminView) {
      return aps.length === 0 || aps.every(isModDone);
    }
    const mine = aps.filter((a) => myEditMods.includes(a.module));
    return mine.length === 0 || mine.every(isModDone);
  };

  const todoList = [];
  const doneList = [];
  for (const r of visibleReqs) {
    const pinned = Boolean(justResolved[r.req_id]);
    const done = isCardDone(r);
    if (!done || pinned) {
      todoList.push(r);
    } else {
      doneList.push(r);
    }
  }
  const shownList = activeTab === 'todo' ? todoList : doneList;

  const fmtVal = (field, val) => {
    if (val === null || val === undefined || val === '') return '空';
    if (field === 'attendance_status') return val === 'cancelled' ? '未成行' : (val === 'confirmed' ? '已确认' : String(val));
    if (field === 'is_staff') return Number(val) === 1 ? '员工' : '客户';
    if (typeof val === 'object') {
      if (val.hotel || val.room) return `${val.hotel || ''} ${val.room || ''} (${val.check_in || ''}~${val.check_out || ''})`.trim();
      return JSON.stringify(val);
    }
    return String(val);
  };

  const getToneInfo = (r, myAps) => {
    const done = isCardDone(r);
    if (done && activeTab === 'done') {
      return {
        cls: 'is-tone-done',
        badge: r.status === 'rejected' ? '已驳回' : '已完结',
        actionTag: COLLAB_ACTION_LABELS[r.action_type] || '',
      };
    }
    if (r.status === 'pending') {
      return {
        cls: 'is-tone-approval',
        badge: '待审批',
        actionTag: COLLAB_ACTION_LABELS[r.action_type] || '提案',
      };
    }
    if (!isAdminView && myAps.length > 0 && myAps.every((a) => a.mode === 'fyi')) {
      return {
        cls: 'is-tone-fyi',
        badge: '仅知悉',
        actionTag: COLLAB_ACTION_LABELS[r.action_type] || '通知',
      };
    }
    const tier = r.impact_tier || (r.action_type === 'remove' ? 'high' : 'medium');
    if (tier === 'high') {
      return {
        cls: 'is-tone-high',
        badge: '高影响',
        actionTag: COLLAB_ACTION_LABELS[r.action_type] || '变更',
      };
    }
    if (tier === 'fyi') {
      return {
        cls: 'is-tone-fyi',
        badge: '仅知悉',
        actionTag: COLLAB_ACTION_LABELS[r.action_type] || '同步',
      };
    }
    return {
      cls: 'is-tone-medium',
      badge: '需跟进',
      actionTag: COLLAB_ACTION_LABELS[r.action_type] || '变更',
    };
  };

  const buildTitle = (r) => {
    const isPlan = r.impact_level === 'PLAN';
    if (!isPlan) return r.target_entity || '项目知会';
    const diffs = r.diffs || [];
    const names = diffs.map((d) => d.name).filter(Boolean);
    const actLbl = COLLAB_ACTION_LABELS[r.action_type] || '变更';
    if (names.length === 1) {
      const dept = diffs[0]?.dept ? `（${diffs[0].dept}）` : '';
      return `${actLbl} · ${names[0]}${dept}`;
    }
    if (names.length > 1) {
      return `${actLbl} ${names.length} 人 · ${names.slice(0, 2).join('、')}${names.length > 2 ? ' 等' : ''}`;
    }
    return `${actLbl} · ${MODULE_LABELS[r.module] || '业务变更'}`;
  };

  const buildImpactPills = (r) => {
    const pills = [];
    const results = r.results || [];
    let relR = 0; let relT = 0; let relM = 0; let cnTr = 0;
    for (const res of results) {
      if (!res || typeof res !== 'object') continue;
      relR += Number(res.released_rooms || 0);
      relT += Number(res.released_transfers || 0);
      relM += Number(res.released_meals || 0);
      cnTr += Number(res.cancelled_trips || 0);
    }
    if (relR > 0) pills.push(`释放住宿 ${relR} 间`);
    if (relT > 0) pills.push(`释放接送 ${relT} 趟`);
    if (relM > 0) pills.push(`清理餐位 ${relM} 席`);
    if (cnTr > 0) pills.push(`取消行程 ${cnTr} 条`);
    if (pills.length === 0 && r.status === 'pending' && r.action_type === 'remove') {
      const diffs = r.diffs || [];
      let estR = 0; let estT = 0; let estM = 0;
      for (const d of diffs) {
        if (d?.impact) {
          estR += Number(d.impact.room_stays || 0);
          estT += Number(d.impact.transfers || 0);
          estM += Number(d.impact.meals || 0);
        }
      }
      if (estR > 0) pills.push(`涉及住宿 ${estR} 间`);
      if (estT > 0) pills.push(`涉及接送 ${estT} 趟`);
      if (estM > 0) pills.push(`涉及餐位 ${estM} 席`);
    }
    return pills;
  };

  return `
    <div class="collab-view">
      <div class="collab-head">
        <div class="collab-tabs-bar" role="tablist">
          <button type="button" role="tab" aria-selected="${activeTab === 'todo'}" class="collab-tab-btn ${activeTab === 'todo' ? 'is-active' : ''}" data-action="collab-switch-tab" data-tab="todo">
            <span>待跟进</span>
            <span class="collab-tab-cnt">${todoList.length}</span>
          </button>
          <button type="button" role="tab" aria-selected="${activeTab === 'done'}" class="collab-tab-btn ${activeTab === 'done' ? 'is-active' : ''}" data-action="collab-switch-tab" data-tab="done">
            <span>已完成</span>
            <span class="collab-tab-cnt">${doneList.length}</span>
          </button>
        </div>
        <div class="collab-head-actions">
          ${isAdminView && todoList.length > 0 ? `<button type="button" class="btn-ghost-xs collab-approve-all-btn" data-action="collab-admin-approve-all" data-id="${esc(pid)}" data-count="${todoList.length}" title="以管理员身份一键通过当前全部待跟进项（含待审批与各模块待确认）">✓ 一键审核 (${todoList.length})</button>` : ''}
          <button type="button" class="btn-ghost-xs" data-action="collab-refresh" data-id="${esc(pid)}">刷新</button>
          <button type="button" class="btn-primary btn-xs" data-action="collab-toggle-composer">
            ${icon('plus')} <span>${lanGuest ? '提交协同' : '发布知会'}</span>
          </button>
        </div>
      </div>

      <div class="collab-legend-strip">
        <span class="collab-legend-dot is-approval">待审批</span>
        <span class="collab-legend-dot is-high">高影响</span>
        <span class="collab-legend-dot is-medium">需执行</span>
        <span class="collab-legend-dot is-fyi">仅知悉</span>
      </div>

      ${state.collab.composerOpen ? `
        <div class="collab-composer-card">
          <div class="collab-form-row">
            <label class="collab-field">
              <span>涉及对象（人员 / 批次）</span>
              <input type="text" class="input-sm collab-input" data-field="collab-target" placeholder="例如：郭乐飞（公益四部）" value="${esc(form.target_entity || '')}" />
            </label>
            <label class="collab-field">
              <span>协同类型</span>
              <select class="input-sm collab-select" data-field="collab-impact">
                ${!lanGuest ? `<option value="NOTIFY" ${formLvl === 'NOTIFY' ? 'selected' : ''}>文字知会 · 不执行业务修改</option>` : ''}
                <option value="L1" ${formLvl === 'L1' ? 'selected' : ''}>协同建议 · 需负责人核对处理</option>
                ${!lanGuest ? `<option value="L0" ${formLvl === 'L0' ? 'selected' : ''}>文字备注 · 不执行业务修改</option>` : ''}
              </select>
            </label>
          </div>
          <label class="collab-field">
            <span>变动说明与跟进要点</span>
            <textarea class="input-sm collab-textarea" rows="2" data-field="collab-summary" placeholder="例如：已新增工作人员郭乐飞（公益四部），请跟进航班登记、接送机、住宿与餐食安排。">${esc(form.summary || '')}</textarea>
          </label>
          ${formLvl !== 'L0' ? `
            <div class="collab-mod-checks">
              <span class="collab-mod-label">需知会跟进的模块：</span>
              ${(formLvl === 'NOTIFY' ? ['trips', 'transfers', 'rooms', 'meals'] : ['master', 'trips', 'transfers', 'rooms', 'meals']).map((m) => {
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
            <button type="button" class="btn-primary btn-xs" data-action="collab-submit" data-id="${esc(pid)}">${formLvl === 'NOTIFY' ? '发布知会' : '提交协同'}</button>
          </div>
        </div>
      ` : ''}

      <div class="collab-list">
        ${shownList.length === 0 ? `
          <div class="collab-empty">
            <p>${activeTab === 'todo' ? '当前没有待跟进的变更协同事项。' : '暂无已完成的协同记录。'}</p>
            <p class="collab-empty-sub">${activeTab === 'todo' ? '汇总表变动或跨模块提案会自动汇集于此，按影响等级分色展示。' : '各模块完成跟进或审批通过归档后将自动归入此处。'}</p>
          </div>
        ` : shownList.map((r) => {
          const isPlan = r.impact_level === 'PLAN';
          const diffs = r.diffs || [];
          const aps = r.approvals || [];
          const myAps = isAdminView ? aps : aps.filter((a) => myEditMods.includes(a.module));
          const assignedMods = new Set(r.assigned_modules || []);
          const tone = getToneInfo(r, myAps);
          const title = buildTitle(r);
          const impactPills = buildImpactPills(r);
          const resolvedInfo = justResolved[r.req_id];
          const allDone = isCardDone(r);
          const showForceClose = isPlan && isAdminView && r.status === 'applied' && !allDone;
          const showRollback = isPlan && isAdminView && r.status === 'applied' && r.can_rollback;
          const showMoreMenu = showForceClose || showRollback;

          const compactChanges = [];
          for (const d of diffs.slice(0, 3)) {
            for (const c of (d.changes || []).slice(0, 3)) {
              const flbl = COLLAB_FIELD_LABELS[c.field] || c.field;
              compactChanges.push({
                who: diffs.length > 1 ? (d.name || '') : '',
                field: flbl,
                before: fmtVal(c.field, c.before),
                after: fmtVal(c.field, c.after),
              });
            }
          }

          const agentPromptText = (() => {
            const modNames = myAps.filter((a) => !isModDone(a)).map((a) => MODULE_LABELS[a.module] || a.module).join('、');
            const detailLines = myAps.filter((a) => !isModDone(a) && a.detail).map((a) => `${MODULE_LABELS[a.module] || a.module}：${a.detail}`).join('；');
            return `请协助处理变更协同卡片「${title}」（涉及模块：${modNames || '当前模块'}）。${detailLines ? `影响说明：${detailLines}。` : ''}请检查当前排期并给出调整方案。`;
          })();

          return `
            <article class="cc-card ${tone.cls} ${resolvedInfo ? 'is-just-resolved' : ''}">
              <div class="cc-card-head">
                <div class="cc-head-left">
                  <span class="cc-pill">${esc(tone.badge)}${tone.actionTag ? ` · ${esc(tone.actionTag)}` : ''}</span>
                  <strong class="cc-title">${esc(title)}</strong>
                </div>
                <div class="cc-head-right">
                  <span class="cc-time tabular">${fmtTs(r.created_at)}</span>
                  ${showMoreMenu ? `
                    <div class="cc-menu-wrap">
                      <button type="button" class="cc-more-btn" data-action="collab-toggle-menu" data-id="${esc(r.req_id)}" aria-label="更多操作">···</button>
                      ${openMenuId === r.req_id ? `
                        <div class="cc-popover">
                          ${showForceClose ? `<button type="button" class="cc-pop-item" data-action="business-force-close" data-id="${esc(pid)}" data-plan="${esc(r.req_id)}">管理员代结归档</button>` : ''}
                          ${showRollback ? `<button type="button" class="cc-pop-item" data-action="business-rollback" data-id="${esc(pid)}" data-plan="${esc(r.req_id)}">${r.action_type === 'remove' ? '撤销移出并恢复' : '撤销本次变更'}</button>` : ''}
                        </div>
                      ` : ''}
                    </div>
                  ` : ''}
                </div>
              </div>

              <div class="cc-meta-line">
                <span>发起：${esc(r.proposer_name || '系统')}</span>
                ${r.origin_module ? `<span>来源模块：${esc(MODULE_LABELS[r.origin_module] || r.origin_module)}</span>` : ''}
                ${r.force_closed_by ? `<span>由 ${esc(r.force_closed_by)} 代结</span>` : ''}
                ${!isPlan ? '<span class="cc-manual-note">纯文本提醒 · 需手动录入</span>' : ''}
              </div>

              ${impactPills.length > 0 ? `
                <div class="cc-impact-pills">
                  ${impactPills.map((pl) => `<span class="cc-imp-tag">${esc(pl)}</span>`).join('')}
                </div>
              ` : ''}

              ${compactChanges.length > 0 ? `
                <div class="cc-diffs">
                  ${compactChanges.slice(0, 4).map((c) => `
                    <div class="cc-diff-row">
                      <span class="cc-diff-k">${c.who ? `${esc(c.who)} · ` : ''}${esc(c.field)}</span>
                      <span class="cc-diff-v"><del>${esc(c.before)}</del><em>→</em><ins>${esc(c.after)}</ins></span>
                    </div>
                  `).join('')}
                  ${diffs.length > 3 ? `<div class="cc-diff-more">其余 ${diffs.length - 3} 位人员变动已折叠</div>` : ''}
                </div>
              ` : (!isPlan && r.summary ? `<p class="cc-summary-txt">${esc(r.summary)}</p>` : '')}

              ${!isAdminView && myAps.some((a) => a.detail) ? `
                <div class="cc-mod-notice">
                  ${myAps.filter((a) => a.detail).map((a) => `<span><strong>${esc(MODULE_LABELS[a.module] || a.module)}：</strong>${esc(a.detail)}</span>`).join('')}
                </div>
              ` : ''}

              ${resolvedInfo ? `
                <div class="cc-resolved-banner">✓ ${esc(resolvedInfo.label)} · 切换页签后归档</div>
              ` : ''}

              <div class="cc-card-foot">
                ${r.status === 'pending' && isPlan ? `
                  ${r.can_review ? `
                    <div class="cc-btn-row">
                      <button type="button" class="btn-ghost-xs" data-action="business-review" data-id="${esc(pid)}" data-plan="${esc(r.req_id)}" data-decision="rejected">驳回</button>
                      <button type="button" class="btn-primary btn-xs" ${r.can_execute === false ? 'disabled title="存在未解决约束"' : ''} data-action="business-review" data-id="${esc(pid)}" data-plan="${esc(r.req_id)}" data-decision="approved">同意并执行</button>
                    </div>
                  ` : `<span class="cc-wait-hint">等待系统管理员审批</span>`}
                ` : isAdminView ? `
                  <div class="cc-circles-row">
                    <span class="cc-circles-lbl">涉及模块</span>
                    <div class="cc-nodes">
                      ${aps.length === 0 ? '<span class="cc-wait-hint">无下游跟进</span>' : aps.map((ap) => {
                        const shortLbl = { trips: '行程', transfers: '接送', rooms: '住宿', meals: '餐食' }[ap.module] || MODULE_LABELS[ap.module] || ap.module;
                        const doneMod = isModDone(ap);
                        const owners = (r.module_owners && r.module_owners[ap.module]) || [];
                        const isAssigned = assignedMods.has(ap.module);
                        const canClick = !doneMod;
                        const ownerTxt = owners.length ? `负责人：${owners.join('、')}` : '未指派负责人';
                        const tip = `${MODULE_LABELS[ap.module] || shortLbl} · ${ownerTxt}${ap.detail ? '｜' + ap.detail : ''}${doneMod ? '（已完成）' : (isAssigned ? '（点击圆圈可由管理员直接代核销）' : '（点击圆圈可直接勾销）')}`;
                        if (canClick) {
                          return `<button type="button" class="cc-node is-clickable" title="${esc(tip)}" data-action="${isPlan ? 'business-followup' : 'collab-decide'}" data-id="${esc(pid)}" data-plan="${esc(r.req_id)}" data-req-id="${esc(r.req_id)}" data-mod="${esc(ap.module)}" data-decision="${isPlan ? 'completed' : 'approved'}"><span class="cc-node-ring"></span><span class="cc-node-lbl">${esc(shortLbl)}</span></button>`;
                        }
                        return `<span class="cc-node ${doneMod ? 'is-done' : 'is-readonly'}" title="${esc(tip)}"><span class="cc-node-ring">${doneMod ? '✓' : ''}</span><span class="cc-node-lbl">${esc(shortLbl)}</span></span>`;
                      }).join('')}
                      ${showForceClose ? `<button type="button" class="btn-ghost-xs cc-quick-pass-btn" data-action="business-force-close" data-id="${esc(pid)}" data-plan="${esc(r.req_id)}" title="管理员一键代结本条全部模块">一键通过</button>` : ''}
                    </div>
                  </div>
                ` : `
                  <div class="cc-sub-actions">
                    ${myAps.filter((a) => !isModDone(a)).map((ap) => {
                      const isFyi = ap.mode === 'fyi';
                      return `
                        <div class="cc-btn-row">
                          ${!isFyi ? `<button type="button" class="btn-agent-xs" data-action="collab-handoff-agent" data-id="${esc(pid)}" data-prompt="${esc(agentPromptText)}">✦ 交给 Agent</button>` : ''}
                          <button type="button" class="${isFyi ? 'btn-teal-xs' : 'btn-primary btn-xs'}" data-action="${isPlan ? 'business-followup' : 'collab-decide'}" data-id="${esc(pid)}" data-plan="${esc(r.req_id)}" data-req-id="${esc(r.req_id)}" data-mod="${esc(ap.module)}" data-decision="${isFyi ? 'acknowledged' : (isPlan ? 'completed' : 'approved')}">
                            ✓ ${isFyi ? '已知悉' : '已完成'}${myAps.length > 1 ? ` (${esc(MODULE_LABELS[ap.module] || ap.module)})` : ''}
                          </button>
                        </div>
                      `;
                    }).join('') || '<span class="cc-done-hint">✓ 本模块已处理</span>'}
                  </div>
                `}
              </div>
            </article>
          `;
        }).join('')}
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
              data-action="sheet-export-standard"
              data-id="${esc(sd.projectId)}"
              data-module="${esc(sd.module)}"
            >${icon('exportUp')} <span>导出标准表</span></button>
            ${data?.can_edit ? `
              <button
                type="button"
                class="btn-primary btn-xs"
                data-action="open-sheet-import"
                data-id="${esc(sd.projectId)}"
                data-module="${esc(sd.module)}"
              >${icon('paperclip')} <span>校验并导入</span></button>
            ` : '<span class="lan-ro-pill">只读表单</span>'}
          </div>
        </div>

        <div class="slide-drawer-body">
          ${sd.loading ? `
            <div class="collab-empty">正在加载「${esc(modLabel)}」表单数据…</div>
          ` : rows.length === 0 ? `
            <div class="collab-empty">暂无表单记录。</div>
          ` : `
            <div id="sheetDrawerFilterChips" class="fs-filter-chips-bar" style="display:none;margin-bottom:8px;"></div>
            <div class="sheet-table-wrap is-tabulator-wrap">
              <div id="sheetDrawerTabulatorHost" class="workdesk-tabulator sheet-grid-host" data-pid="${esc(sd.projectId || '')}" data-module="${esc(sd.module || '')}"></div>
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
      <aside class="slide-drawer" role="dialog" aria-modal="true" aria-label="变更协同流">
        <div class="slide-drawer-head">
          <div>
            <h3>${esc(project.title)} · 变更协同流</h3>
            <span class="meta-caption">按影响等级整卡分色 · 待跟进与已完成清晰分流</span>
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
