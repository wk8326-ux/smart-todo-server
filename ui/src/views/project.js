import { renderFieldReportsModal, renderLogisticsSubView, renderReconcileModal } from './logistics.js';
import { MODULE_LABELS, renderCollabSubView, renderMasterEditModal, renderArchivedGuestsModal, renderMasterRemoveModal, renderMasterExportModal, renderMasterSubView, renderSheetImportModal } from './chat.js';
import { renderDashboardSubView } from './dashboard.js';

const STAGE_INFO = {
  L1: { label: 'L1 汇总', desc: '前期 · 汇总查重与公共字段补齐' },
  L2: { label: 'L2 核验', desc: '中期 · 基础强校验与公式防覆盖' },
  L3: { label: 'L3 保障', desc: '后期 · 航班接送机住宿用餐联动' },
};
const CAT_LABEL_MAP = {
  data_conflict: '数据冲突',
  missing_info: '信息缺失',
  action_approval: '动作审批',
  exception_alert: '异常预警',
};

import { icon } from '../icons.js';
import { baseName, calcCycleProgress, esc, renderMarkdownLite, formatElapsed, getMasterTables, getPlaybook, getTask, isLanGuest, state } from '../state.js';

export function buildTimelineVersionMap(project) {
  const nodeIdToVersion = new Map();
  const versionNumToNodeIds = new Map();
  const versions = Array.isArray(project?.versions) ? project.versions : [];
  const timeline = Array.isArray(project?.timeline) ? project.timeline : [];
  const mergedTimeline = timeline.filter((n) => n && n.merged);
  const usedNodeIds = new Set();

  const bindNode = (nodeId, ver) => {
    if (!nodeId || !ver) return;
    nodeIdToVersion.set(nodeId, ver);
    usedNodeIds.add(nodeId);
    const vNum = ver.version;
    if (!versionNumToNodeIds.has(vNum)) versionNumToNodeIds.set(vNum, new Set());
    versionNumToNodeIds.get(vNum).add(nodeId);
  };

  const mergedIdSet = new Set(mergedTimeline.map((n) => n.id).filter(Boolean));
  for (const v of versions) {
    for (const nid of Array.isArray(v.timeline_node_ids) ? v.timeline_node_ids : []) {
      if (mergedIdSet.has(nid)) bindNode(nid, v);
    }
  }

  for (const v of versions) {
    if (Array.isArray(v.timeline_node_ids) && v.timeline_node_ids.length > 0) continue;

    for (const inf of v.input_files || []) {
      const infPath = String(inf.path || '').trim();
      const infName = String(inf.name || '').trim();
      const infOrig = String(inf.orig_name || '').trim();
      const matchFile = mergedTimeline.find((n) => {
        if (usedNodeIds.has(n.id) || n.kind !== 'file') return false;
        const nPath = String(n.path || '').trim();
        const nName = String(n.name || '').trim();
        const nOrig = String(n.orig_name || '').trim();
        if (infPath && nPath && infPath === nPath) return true;
        if (infName && nName && infName === nName) return true;
        if (infOrig && nOrig && infOrig === nOrig) return true;
        return false;
      });
      if (matchFile) bindNode(matchFile.id, v);
    }

    const promptNote = String(v.prompt_note || '').trim();
    if (promptNote) {
      const lines = promptNote.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
      for (const line of lines) {
        let matchNote = mergedTimeline.find((n) => {
          if (usedNodeIds.has(n.id) || n.kind !== 'note') return false;
          return String(n.text || '').trim() === line;
        });
        if (!matchNote) {
          matchNote = mergedTimeline.find((n) => {
            if (usedNodeIds.has(n.id) || n.kind !== 'note') return false;
            const nTxt = String(n.text || '').trim();
            return nTxt && (nTxt.startsWith(line) || line.startsWith(nTxt));
          });
        }
        if (matchNote) bindNode(matchNote.id, v);
      }
    }
  }
  return { nodeIdToVersion, versionNumToNodeIds };
}
export function resolveActiveProjectSummary(project, mapInfo) {
  const versions = Array.isArray(project?.versions) ? project.versions : [];
  const timeline = Array.isArray(project?.timeline) ? project.timeline : [];
  const mergedTimeline = timeline.filter((n) => n && n.merged);
  const latestVersion = versions.length > 0 ? versions[versions.length - 1] : null;
  const selectedNodeId = state.projSelectedNodeByTask?.[project?.id] || '';

  if (selectedNodeId) {
    const selNode = timeline.find((n) => n && n.id === selectedNodeId);
    if (selNode) {
      const matchedVer = mapInfo.nodeIdToVersion.get(selectedNodeId) || null;
      if (matchedVer) {
        const isLatest = Boolean(latestVersion && matchedVer.version === latestVersion.version);
        const hi = mapInfo.versionNumToNodeIds.get(matchedVer.version);
        return {
          isLatest,
          isMissingArchive: false,
          versionNum: matchedVer.version,
          statsDelta: matchedVer.stats_delta || '',
          text: matchedVer.summary || (isLatest ? project.ai_summary || '' : ''),
          metaLabel: `v${matchedVer.version} · ${selNode.time_label || matchedVer.time_label || ''}`,
          highlightedNodeIds: hi && hi.size > 0 ? hi : new Set([selectedNodeId]),
        };
      }
      return {
        isLatest: false,
        isMissingArchive: true,
        versionNum: 0,
        statsDelta: '',
        text: '该早期批次未留存单轮 AI 回复原文（可点右上角「详情」查看变更与冲突）',
        metaLabel: selNode.time_label || '',
        highlightedNodeIds: new Set([selectedNodeId]),
      };
    }
  }

  const latestText = String(project?.ai_summary || (latestVersion && latestVersion.summary) || '').trim();
  let highlightedNodeIds = new Set();
  if (latestVersion) {
    const hi = mapInfo.versionNumToNodeIds.get(latestVersion.version);
    if (hi && hi.size > 0) highlightedNodeIds = hi;
  }
  if (highlightedNodeIds.size === 0 && mergedTimeline.length > 0 && latestText) {
    const lastMerged = mergedTimeline[mergedTimeline.length - 1];
    if (lastMerged?.id) highlightedNodeIds = new Set([lastMerged.id]);
  }

  return {
    isLatest: true,
    isMissingArchive: false,
    versionNum: latestVersion?.version || 0,
    statsDelta: project?.stats_delta || latestVersion?.stats_delta || '',
    text: latestText,
    metaLabel: '',
    highlightedNodeIds,
  };
}

export function groupTimelineIntoBatches(nodes) {
  const groups = [];
  for (const n of nodes) {
    const key = `${n.merged ? 'm' : 'p'}::${n.time_label || '未标注'}`;
    const last = groups[groups.length - 1];
    if (last && last.key === key) {
      last.items.push(n);
    } else {
      groups.push({ key, merged: Boolean(n.merged), timeLabel: n.time_label || '刚刚', items: [n] });
    }
  }
  return groups;
}

export function renderBatchEntry(task, n) {
  const lanGuest = isLanGuest();
  const isMerged = Boolean(n.merged);
  if (n.kind === 'file') {
    const isEditingDept = state.editingDeptNodeId === n.id;
    const deptDraft = state.deptDrafts[n.id] || '';
    return `
      <div class="batch-entry">
        <button type="button" class="tl-file-link" ${lanGuest ? 'disabled' : `data-action="open-local-path" data-path="${esc(n.path)}" data-tip="${state.isStandaloneWeb ? '下载到电脑' : '单击用本机软件打开'}"`}>
          ${esc(n.name || baseName(n.path))}
        </button>
        ${n.row_count > 0 ? `<span class="meta-caption">${n.row_count}行</span>` : ''}
        ${n.note ? `<span class="tl-note-badge">${esc(n.note)}</span>` : ''}
        ${(!isMerged && !lanGuest) ? `
          <button type="button" class="tl-del-btn" style="opacity:0.7;" data-action="remove-node" data-task-id="${esc(task.id)}" data-node-id="${esc(n.id)}" data-tip="撤回此条">
            ${icon('close')}
          </button>
        ` : ''}
        ${(n.needs_dept && !lanGuest) ? (
          isEditingDept ? `
            <div class="tl-dept-edit">
              <input type="text" class="tl-dept-input" data-field="node-dept" data-task-id="${esc(task.id)}" data-node-id="${esc(n.id)}" placeholder="输入部门名称回车…" value="${esc(deptDraft)}" />
              <button type="button" class="btn-primary btn-xs" data-action="save-node-dept" data-task-id="${esc(task.id)}" data-node-id="${esc(n.id)}">确定</button>
            </div>
          ` : `
            <button type="button" class="tl-warn-tag" data-action="start-edit-dept" data-node-id="${esc(n.id)}">${icon('alert')} 待补部门</button>
          `
        ) : ''}
      </div>
    `;
  }
  return `
    <div class="batch-entry">
      <span class="body-text">${esc(n.text || '')}</span>
      ${(!isMerged && !lanGuest) ? `
        <button type="button" class="tl-del-btn" style="opacity:0.7;" data-action="remove-node" data-task-id="${esc(task.id)}" data-node-id="${esc(n.id)}" data-tip="删除说明">
          ${icon('close')}
        </button>
      ` : ''}
    </div>
  `;
}
export function renderProjectView() {
  const project = getTask(state.activeProjectId);
  if (!project) {
    return `
      <div class="view-page project-page">
        <div class="empty-state">
          <div class="empty-ico">${icon('briefcase')}</div>
          <div class="empty-title">暂无活跃项目</div>
          <p class="meta-caption">管理员可在左下角「工作台设置 → 项目管理」中新建或恢复项目。</p>
        </div>
      </div>
    `;
  }

  const lanGuest = isLanGuest();
  const board = state.logisticsBoards?.[project.id] || null;
  const rawSub = state.projectSubTab?.[project.id] || 'master';
  const activeSubTab = rawSub === 'overview' ? 'master' : rawSub;
  const modLabel = MODULE_LABELS[activeSubTab] || (activeSubTab === 'collab' ? '变更协同流' : '汇总表维护');
  const pendingCollab = (state.collab?.requestsByProject?.[project.id] || []).filter((r) => r.status === 'pending').length;
  const isTrips = activeSubTab === 'trips';
  const isDash = activeSubTab === 'dashboard';
  const tripsDir = state.logisticsTripsDir?.[project.id] || 'arrival';
  const l1MoreOpen = Boolean(state.l1MoreOpen);
  const refreshAction = isDash ? 'dash-refresh' : 'reload-logistics-board';

  return `
    <div class="view-page project-page">
      <header class="l1-header">
        <div class="l1-left">
          <span class="bc-project">${esc(project.title)}</span>
          <span class="bc-sep" aria-hidden="true">/</span>
          <h1 class="bc-module">${esc(modLabel)}</h1>
          ${isTrips ? `
            <div class="dir-slider" data-dir="${esc(tripsDir)}" role="tablist" aria-label="去程返程切换">
              <span class="dir-slider-thumb" aria-hidden="true"></span>
              <button type="button" class="dir-slider-btn ${tripsDir === 'arrival' ? 'is-active' : ''}" data-action="set-logistics-dir" data-id="${esc(project.id)}" data-dir="arrival">去程</button>
              <button type="button" class="dir-slider-btn ${tripsDir === 'departure' ? 'is-active' : ''}" data-action="set-logistics-dir" data-id="${esc(project.id)}" data-dir="departure">返程</button>
            </div>
          ` : ''}
          ${lanGuest ? '<span class="lan-ro-pill">协作者视图</span>' : ''}
        </div>

        <div class="l1-right">
          <button
            type="button"
            class="ui-btn"
            data-action="${refreshAction}"
            data-id="${esc(project.id)}"
            data-tip="刷新当前模块数据"
          >
            ${icon('refresh')}<span>刷新</span>
          </button>
          <button
            type="button"
            class="ui-btn ${state.collabDrawer?.open ? 'is-active' : ''}"
            data-action="open-collab-drawer"
            data-id="${esc(project.id)}"
            data-tip="打开变更协同流抽屉，查看汇总表变动知会与模块跟进状态"
          >
            ${icon('bell')}<span>协同</span>
            ${pendingCollab > 0 ? `<span class="count-pill tabular">${pendingCollab}</span>` : ''}
          </button>
          <div class="menu-wrap l1-more-wrap">
            <button
              type="button"
              class="btn-ico ${l1MoreOpen ? 'is-active' : ''}"
              data-action="toggle-l1-more"
              data-tip="更多通用功能：项目对话 / 展开表单 / 导出表格"
              aria-label="更多通用功能"
            >
              ${icon('more')}
            </button>
            <div class="popover-menu ${l1MoreOpen ? 'is-open' : ''}" data-stop-prop="1">
              <button type="button" class="pop-item" data-action="chat-new-project-thread" data-id="${esc(project.id)}">
                ${icon('messageCircle')}<span>项目对话</span>
              </button>
              ${!isDash && activeSubTab !== 'collab' ? `
                <button type="button" class="pop-item" data-action="open-sheet-drawer" data-id="${esc(project.id)}" data-module="${esc(activeSubTab)}">
                  ${icon('sheet')}<span>展开表单</span>
                </button>
                <button type="button" class="pop-item" data-action="sheet-export-standard" data-id="${esc(project.id)}" data-module="${esc(activeSubTab)}">
                  ${icon('exportUp')}<span>导出标准表</span>
                </button>
                <button type="button" class="pop-item" data-action="open-sheet-import" data-id="${esc(project.id)}" data-module="${esc(activeSubTab)}">
                  ${icon('paperclip')}<span>校验并导入</span>
                </button>
                <button type="button" class="pop-item" data-action="export-logistics-excel" data-id="${esc(project.id)}" data-kind="${esc(activeSubTab === 'master' ? 'all' : activeSubTab)}">
                  ${icon('external')}<span>导出原始全表</span>
                </button>
              ` : ''}
            </div>
          </div>
        </div>
      </header>

      ${(() => {
        const drill = state.dashboard.drillByProject?.[project.id];
        if (!drill || drill.module !== activeSubTab) return '';
        return `<div class="db-drill-banner"><div class="db-section-top"><strong>态势筛选 · ${esc(drill.label)} · ${drill.ids.length} 人</strong><button type="button" class="ui-btn" data-action="dash-clear-drill">清除筛选</button></div><div class="db-name-list">${drill.people.map(g=>`<span>${esc(g.name)}</span>`).join('') || '<span>暂无匹配人员</span>'}</div></div>`;
      })()}
      ${activeSubTab === 'dashboard'
        ? renderDashboardSubView(project)
        : activeSubTab === 'collab'
          ? renderCollabSubView(project)
          : activeSubTab === 'master'
            ? renderMasterSubView(project)
            : renderLogisticsSubView(project, activeSubTab)}
      ${renderFieldReportsModal(project, board)}
      ${renderReconcileModal(project, board)}
      ${renderMasterEditModal()}
      ${renderMasterRemoveModal()}
      ${renderMasterExportModal()}
      ${renderArchivedGuestsModal()}
      ${renderSheetImportModal()}
    </div>
  `;
}
