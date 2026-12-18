import { icon } from '../icons.js';
import { baseName, esc, renderMarkdownLite, formatBytes, getArchivedProjects, getArchivedQuickTasks, getProjects, getQuickTasks, getTask, getTaskMode, renderRenamePreviewLocal, state } from '../state.js';

export function ensureProjectConfigDraft(project) {
  if (!project) return null;
  if (!state.configDrafts[project.id]) {
    state.configDrafts[project.id] = {
      title: project.title || '',
      start_at: project.start_at || '',
      due_at: (project.due_at || '').slice(0, 10),
      workspace_dir: project.workspace_dir || '',
      playbook_id: project.playbook_id || '',
      auto_rename_enabled: Boolean(project.auto_rename_enabled),
      rename_template: project.rename_template || '{部门}{时间}',
      rename_field_regex: project.rename_field_regex || '',
      session_label: project.session_label || '',
      linked_tables: Array.isArray(project.linked_tables)
        ? project.linked_tables.map((t) => ({ ...t, usage: t.usage || '' }))
        : [],
      scanned_tables: [],
      new_table_path: '',
      new_table_role: 'master',
      new_table_usage: '',
      stage_columns: {
        L1: [...(project.stage_columns?.L1 || [])],
        L2: [...(project.stage_columns?.L2 || [])],
        L3: [...(project.stage_columns?.L3 || [])],
        check: [...(project.stage_columns?.check || [])],
        ignore: [...(project.stage_columns?.ignore || [])],
      },
      dirty: false,
    };
  }
  return state.configDrafts[project.id];
}

export function renderQuickDrawer(task) {
  const quickList = getQuickTasks();
  const idx = quickList.findIndex((t) => t.id === task.id);
  const hasPrev = idx > 0;
  const hasNext = idx >= 0 && idx < quickList.length - 1;
  const fileNodes = (task.timeline || []).filter((n) => n.kind === 'file');
  const noteNodes = (task.timeline || []).filter((n) => n.kind === 'note');
  const versions = [...(task.versions || [])].reverse();
  const logs = [...(task.run_logs || [])].reverse();

  return `
    <div class="drawer-head">
      <div class="drawer-head-left">
        <span class="drawer-kicker">快捷处理 · 任务详情</span>
        <h2 class="drawer-title">${esc(task.title)}</h2>
      </div>
      <div class="drawer-head-actions">
        ${quickList.length > 1 ? `
          <button type="button" class="icon-btn-sm" ${hasPrev ? '' : 'disabled'} data-action="drawer-step" data-dir="-1" data-tip="上一条快捷任务 (↑)">
            ${icon('chevronUp')}
          </button>
          <button type="button" class="icon-btn-sm" ${hasNext ? '' : 'disabled'} data-action="drawer-step" data-dir="1" data-tip="下一条快捷任务 (↓)">
            ${icon('chevronDown')}
          </button>
        ` : ''}
        <button type="button" class="icon-btn-sm ${state.drawerPinned ? 'is-active' : ''}" data-action="toggle-drawer-pin" data-tip="${state.drawerPinned ? '当前分栏锁定模式 · 点击切回覆盖模式' : '当前覆盖模式 · 点击切换分栏锁定模式'}" style="${state.drawerPinned ? 'color:var(--accent);background:var(--accent-bg);' : ''}">${icon('pin')}</button>
        <button type="button" class="icon-btn-sm" data-action="close-drawer" data-tip="关闭抽屉 (Esc)">
          ${icon('close')}
        </button>
      </div>
    </div>

    ${renderDrawerPinnedMetrics(task)}
    <div class="drawer-body">
      <section class="drw-sec">
        <div class="drw-sec-title">完整 AI 执行报告</div>
        ${task.ai_summary
          ? `<div class="drw-report-box">${renderMarkdownLite(task.ai_summary)}</div>`
          : `<div class="drw-empty">尚无执行报告</div>`}
      </section>

      ${logs.length > 0 ? `
        <section class="drw-sec">
          <div class="drw-sec-title">运行与异常日志 <span class="tabular">${logs.length}</span></div>
          <div class="drw-logs">
            ${logs.map((lg) => `
              <div class="drw-log-row level-${esc(lg.level || 'info')}">
                <span class="drw-log-time tabular">${esc(lg.time)}</span>
                <span class="drw-log-msg">${esc(lg.message)}</span>
              </div>
            `).join('')}
          </div>
        </section>
      ` : ''}

      <section class="drw-sec">
        <div class="drw-sec-title">指令溯源与路由</div>
        <div class="drw-kv-row">
          <span class="drw-k">文件路线</span>
          <span class="drw-v">${task.file_route === 'inplace' ? '原地处理' : '副本隔离'}</span>
        </div>
        ${task.original_prompt ? `
          <div class="drw-orig-box">
            <div class="drw-orig-label">优化前口语原话</div>
            <div class="drw-orig-body">${esc(task.original_prompt)}</div>
          </div>
        ` : ''}
        ${noteNodes.length > 0 ? `
          <div class="drw-note-list">
            ${noteNodes.map((n) => `
              <div class="drw-note-item">
                <span class="drw-note-time tabular">${esc(n.time_label)}</span>
                <span class="drw-note-txt">${esc(n.text)}</span>
              </div>
            `).join('')}
          </div>
        ` : ''}
      </section>

      <section class="drw-sec">
        <div class="drw-sec-title">原始输入附件 <span class="tabular">${fileNodes.length}</span></div>
        ${fileNodes.length > 0 ? `
          <div class="drw-files">
            ${fileNodes.map((f) => `
              <div class="drw-file-item">
                <div class="drw-file-top">
                  <button type="button" class="tl-file-link" data-action="open-local-path" data-path="${esc(f.path)}">
                    ${esc(f.orig_name || f.name)}
                  </button>
                  <div class="drw-file-meta">
                    ${f.row_count > 0 ? `<span class="tabular">${f.row_count}行</span>` : ''}
                    <button type="button" class="icon-btn-sm" data-action="open-local-path" data-reveal="1" data-path="${esc(f.path)}" data-tip="${state.isStandaloneWeb ? '下载文件' : '打开所在文件夹'}">
                      ${icon('folder')}
                    </button>
                  </div>
                </div>
                ${Array.isArray(f.headers) && f.headers.length > 0 ? `
                  <div class="drw-headers-line">表头：${esc(f.headers.join(' · '))}</div>
                ` : ''}
              </div>
            `).join('')}
          </div>
        ` : `<div class="drw-empty">纯文字任务，无原始文件附件</div>`}
      </section>

      <section class="drw-sec">
        <div class="drw-sec-title">产出版本线 <span class="tabular">${versions.length}</span></div>
        ${versions.length > 0 ? `
          <div class="drw-versions">
            ${versions.map((v) => `
              <div class="drw-ver-item">
                <div class="drw-ver-head">
                  <span class="chip-ver tabular">v${v.version}</span>
                  <span class="drw-ver-time tabular">${esc(v.time_label)}</span>
                  ${v.stats_delta ? `<span class="chip-delta tabular">${esc(v.stats_delta)}</span>` : ''}
                </div>
                ${v.prompt_note ? `<div class="drw-ver-note">触发说明：${esc(v.prompt_note)}</div>` : ''}
                ${v.summary ? `<div class="drw-ver-sum">${esc(v.summary)}</div>` : ''}
                ${(v.artifacts || []).length > 0 ? `
                  <div class="drw-ver-arts">
                    ${v.artifacts.map((art) => `
                      <button type="button" class="output-chip" data-action="open-local-path" data-path="${esc(art.path)}">
                        <span class="chip-ico">${icon('fileText')}</span>
                        <span class="chip-name">${esc(art.name || baseName(art.path))}</span>
                        <span class="chip-ext">${icon('external')}</span>
                      </button>
                      <button type="button" class="icon-btn-sm" data-action="open-local-path" data-reveal="1" data-path="${esc(art.path)}" data-tip="${state.isStandaloneWeb ? '下载文件' : '在资源管理器中定位'}">
                        ${icon('folder')}
                      </button>
                    `).join('')}
                  </div>
                ` : ''}
              </div>
            `).join('')}
          </div>
        ` : `<div class="drw-empty">尚未产出结果版本</div>`}
      </section>
    </div>
  `;
}
export function buildLegacyAuditRows(task) {
  const masterPath =
    task.master_file
    || (task.linked_tables || []).find((t) => t.role === 'master')?.path
    || '';
  const latestArts = Array.isArray(task.artifacts) && task.artifacts.length > 0
    ? task.artifacts
    : (masterPath ? [{ name: baseName(masterPath), path: masterPath }] : []);

  const parseMs = (iso) => {
    const t = Date.parse(iso || '');
    return Number.isFinite(t) ? t : 0;
  };

  const timeline = [...(task.timeline || [])]
    .filter((n) => n && n.merged !== false)
    .sort((a, b) => parseMs(a.created_at) - parseMs(b.created_at));

  const batches = [];
  const FIVE_MIN_MS = 5 * 60 * 1000;

  for (const n of timeline) {
    const nMs = parseMs(n.created_at);
    const last = batches[batches.length - 1];
    const sameBatch = Boolean(
      last
      && (
        (nMs > 0 && last.endMs > 0 && (nMs - last.endMs) <= FIVE_MIN_MS)
        || (n.time_label && last.time_label && n.time_label === last.time_label)
      ),
    );
    const cur = sameBatch
      ? last
      : (() => {
          const item = {
            version: batches.length + 1,
            isLegacy: true,
            status: 'done',
            time_label: n.time_label || '',
            startMs: nMs,
            endMs: nMs,
            input_files: [],
            prompt_note: '',
            _notes: [],
            _noteSet: new Set(),
            conflicts: [],
            artifacts: [],
            stats_delta: '',
            summary: '',
            backup_snapshot: '',
            output_snapshot: '',
          };
          batches.push(item);
          return item;
        })();

    if (nMs > 0) {
      if (cur.startMs === 0 || nMs < cur.startMs) cur.startMs = nMs;
      if (nMs > cur.endMs) cur.endMs = nMs;
    }
    if (n.kind === 'file') {
      cur.input_files.push({
        name: n.name || baseName(n.path),
        orig_name: n.orig_name || n.name || '',
        path: n.path || '',
        row_count: Number(n.row_count || 0),
      });
      const txt = String(n.note || '').trim();
      if (txt && !cur._noteSet.has(txt)) {
        cur._noteSet.add(txt);
        cur._notes.push(txt);
      }
    } else {
      const txt = String(n.text || '').trim();
      if (txt && !cur._noteSet.has(txt)) {
        cur._noteSet.add(txt);
        cur._notes.push(txt);
      }
    }
  }

  for (const b of batches) {
    b.prompt_note = b._notes.join('\n');
    delete b._notes;
    delete b._noteSet;
  }

  const resolved = [...(task.resolved_conflicts || [])]
    .sort((a, b) => parseMs(a.resolved_at) - parseMs(b.resolved_at));

  if (batches.length === 0) {
    if (task.ai_summary || task.stats_delta || latestArts.length > 0 || resolved.length > 0) {
      return [{
        version: 1,
        isLegacy: true,
        status: 'done',
        time_label: (task.updated_at || '').slice(5, 16).replace('T', ' '),
        input_files: [],
        prompt_note: '',
        conflicts: resolved.map((rc) => ({
          desc: rc.desc || '',
          choice: rc.choice || '',
          resolved_at: rc.resolved_at || '',
        })),
        artifacts: latestArts,
        stats_delta: task.stats_delta || '',
        summary: task.ai_summary || '',
        backup_snapshot: '',
        output_snapshot: '',
      }];
    }
    return [];
  }

  for (const rc of resolved) {
    const rMs = parseMs(rc.resolved_at);
    let targetBatch = batches[0];
    if (rMs > 0) {
      for (const b of batches) {
        if (b.startMs > 0 && b.startMs <= rMs) {
          targetBatch = b;
        }
      }
    } else {
      targetBatch = batches[batches.length - 1];
    }
    targetBatch.conflicts.push({
      desc: rc.desc || '',
      choice: rc.choice || '',
      resolved_at: rc.resolved_at || '',
    });
  }

  const lastIdx = batches.length - 1;
  batches.forEach((b, idx) => {
    b.artifacts = latestArts;
    if (idx === lastIdx) {
      b.stats_delta = task.stats_delta || '';
      b.summary = task.ai_summary || '';
    } else {
      b.summary = '旧版历史批次（v1.0.10 以前未留存当轮明细）';
    }
  });

  return [...batches].reverse();
}

export const VALID_CONFLICT_TAGS = new Set(['核减', '保留', '覆盖', '重复跳过', '残缺跳过', '待确认']);
export function parseConflictDisplay(cf, isPending = false) {
  const desc = String(cf?.desc || '').trim();
  const choice = String(cf?.choice || '').trim();
  const rawTag = String(cf?.action_tag || '').trim();

  let tag = '待确认';
  let tagType = 'warn';
  if (choice) {
    if (VALID_CONFLICT_TAGS.has(rawTag)) {
      tag = rawTag;
    } else if (/核减|退出|删除|移除/.test(choice)) {
      tag = '核减';
    } else if (/覆盖|改用新表|更新/.test(choice)) {
      tag = '覆盖';
    } else if (/残缺|草稿|空行/.test(choice)) {
      tag = '残缺跳过';
    } else if (/重复|暂不录入|跳过/.test(choice)) {
      tag = '重复跳过';
    } else if (/保留|维持|保持/.test(choice)) {
      tag = '保留';
    } else if (/残缺|草稿|空行/.test(desc)) {
      tag = '残缺跳过';
    } else if (/完全一致|重复/.test(desc)) {
      tag = '重复跳过';
    } else {
      tag = '已处理';
    }
    tagType = (tag === '核减' || tag === '覆盖' || tag === '待确认') ? 'warn' : 'info';
  } else if (!isPending) {
    tag = '待确认';
    tagType = 'warn';
  }

  let count = Number(cf?.affected_count || 0);
  if (!Number.isFinite(count) || count <= 0) {
    const cleaned = desc.replace(/第\s*\d+\s*行/g, '').replace(/[（(]\s*\d+\s*行\s*[)）]/g, '');
    const mTotal = cleaned.match(/共\s*(\d{1,3})\s*[人条]/);
    const mCnt = cleaned.match(/(\d{1,3})\s*[人条]/);
    const picked = mTotal ? Number(mTotal[1]) : (mCnt ? Number(mCnt[1]) : 1);
    count = (picked >= 1 && picked <= 999) ? picked : 1;
  }
  const unit = tag === '残缺跳过' ? '条' : '人';

  let dept = String(cf?.dept || '').trim();
  if (!dept) {
    const mDept = desc.match(/「([^」]*(?:部|局|组|处|院|办|科|室|队)[^」]*)」/);
    if (mDept) dept = mDept[1];
  }

  let title = String(cf?.target_name || '').trim();
  if (!title) {
    const mPeopleList = desc.match(/^([^\s，。、「」]{2,4}(?:[、,]\s*[^\s，。、「」]{2,4}){1,6})\s*(?:等?\s*\d+\s*人)/);
    if (mPeopleList) {
      const names = mPeopleList[1].split(/[、,]/).map((s) => s.trim()).filter(Boolean);
      title = names.length > 2 ? `${names[0]}、${names[1]} 等${count}人` : `${names.join('、')}`;
    } else {
      const brackets = [...desc.matchAll(/「([^」]{2,14})」/g)].map((m) => m[1]);
      const personHit = brackets.find((b) => b !== dept && !/(?:邀请人|部门|主表|分表)/.test(b));
      if (personHit) {
        title = personHit;
      } else {
        title = desc.length > 18 ? `${desc.slice(0, 18)}…` : desc;
      }
    }
  }

  let meta = String(cf?.meta || '').trim();
  if (!meta) {
    const parts = [];
    const mRow = desc.match(/(?:主表|分表)?第\s*\d+(?:[~～\-]\d+)?\s*行/);
    if (mRow) parts.push(mRow[0]);
    const mInv = desc.match(/邀请人[：:]\s*([^\s，。）)]+)/);
    if (mInv) parts.push(`邀请人: ${mInv[1]}`);
    if (/完全一致/.test(desc)) parts.push('其余字段完全一致');
    if (/全为空|残缺/.test(desc)) parts.push('字段残缺');
    if (/未包含主表原有/.test(desc)) parts.push('新版分表缺失');
    meta = parts.join(' · ');
    if (!meta) {
      meta = desc.length > 42 ? `${desc.slice(0, 42)}…` : desc;
    }
  }

  return {
    tag,
    tagType,
    count,
    unit,
    title,
    dept,
    meta,
    choice,
    fullText: desc,
  };
}
export function summarizeConflictBadges(conflicts, isPending = false) {
  const list = Array.isArray(conflicts) ? conflicts : [];
  if (list.length === 0) {
    return [{ tag: '无异常', text: '无异常', type: 'ok' }];
  }
  const map = new Map();
  for (const cf of list) {
    const parsed = parseConflictDisplay(cf, isPending);
    const key = `${parsed.tag}::${parsed.unit}`;
    if (!map.has(key)) {
      map.set(key, { tag: parsed.tag, unit: parsed.unit, count: 0, type: parsed.tagType });
    }
    map.get(key).count += parsed.count;
  }
  return [...map.values()].map((item) => ({
    tag: item.tag,
    text: `${item.tag} ${item.count}${item.unit}`,
    type: item.type,
  }));
}
export function parseDeltaInfo(statsDelta, inputFiles = [], promptNote = '') {
  const raw = String(statsDelta || '').trim();
  if (!raw) {
    return { deltaText: '', totalText: '', deltaType: 'none', suspicious: false };
  }

  let deltaText = '';
  let deltaType = 'raw';
  const mBoth = raw.match(/\+\s*(\d+)\s*\/\s*-\s*(\d+)/);
  if (mBoth) {
    const pos = Number(mBoth[1]);
    const neg = Number(mBoth[2]);
    if (pos > 0 && neg > 0) {
      deltaText = `+${pos}/-${neg}`;
      deltaType = 'pos';
    } else if (pos > 0) {
      deltaText = `+${pos}`;
      deltaType = 'pos';
    } else if (neg > 0) {
      deltaText = `-${neg}`;
      deltaType = 'neg';
    } else {
      deltaText = '±0';
      deltaType = 'zero';
    }
  } else {
    const mSign = raw.match(/([+\-±]\s*\d+)/);
    if (mSign) {
      const compact = mSign[1].replace(/\s+/g, '');
      const num = Number(compact.replace('±', ''));
      if (compact.startsWith('±') || num === 0) {
        deltaText = '±0';
        deltaType = 'zero';
      } else if (compact.startsWith('-')) {
        deltaText = compact;
        deltaType = 'neg';
      } else {
        deltaText = compact.startsWith('+') ? compact : `+${compact}`;
        deltaType = 'pos';
      }
    }
  }

  let totalText = '';
  const mTotal = raw.match(/(?:共\s*)?(\d+)\s*人/);
  if (mTotal) {
    totalText = `${mTotal[1]}人`;
  }

  if (!deltaText && !totalText) {
    deltaText = raw;
  }

  const isPromptOnly = !Array.isArray(inputFiles) || inputFiles.length === 0;
  const note = String(promptNote || '').trim();
  const hasCountIntent = /(?:增|加|添|录|删|减|退|剔|除|移除|导入|合并)/.test(note);
  const suspicious = Boolean(isPromptOnly && !hasCountIntent && (deltaType === 'pos' || deltaType === 'neg'));

  return { deltaText, totalText, deltaType, suspicious };
}

export function renderProjectDrawerReportTab(task) {
  const realVersions = task.versions || [];
  const hasRealVersions = realVersions.length > 0;
  const rows = hasRealVersions ? [...realVersions].reverse() : buildLegacyAuditRows(task);
  const masterTarget =
    task.master_file
    || (task.linked_tables || []).find((t) => t.role === 'master')?.path
    || '';

  if (rows.length === 0) {
    return `
      <section class="drw-sec">
        <div class="drw-sec-title">轮次变更总账</div>
        <div class="drw-empty">暂无执行记录；后续每次合并分表或指令修改，将按紧凑时间线记录文件行数、异常短词与产物人数变化。</div>
      </section>
    `;
  }

  const rowKeys = rows.map((v, idx) => (v.isLegacy ? `leg_${v.version || idx}` : `ver_${v.version || idx}`));
  const defaultOpenKeys = rows
    .map((v, idx) => (idx === 0 || v.status === 'pending_conflict' ? rowKeys[idx] : ''))
    .filter(Boolean);
  const expandedList = Array.isArray(state.auditExpandedByTask[task.id])
    ? state.auditExpandedByTask[task.id]
    : defaultOpenKeys;
  const expandedSet = new Set(expandedList);
  const allExpanded = rowKeys.every((k) => expandedSet.has(k));
  const defaultKeysAttr = defaultOpenKeys.join(',');
  const allKeysAttr = rowKeys.join(',');

  return `
    <section class="drw-sec">
      <div class="drw-sec-head">
        <div class="audit-head-left">
          <span class="drw-sec-title">轮次变更总账 <span class="tabular">${rows.length}</span></span>
          <span class="drw-help">外层核对行数、异常短词与人数变动 · 点开看明细</span>
        </div>
        <button
          type="button"
          class="btn-secondary btn-xs"
          data-action="toggle-audit-all"
          data-task-id="${esc(task.id)}"
          data-all-keys="${esc(allKeysAttr)}"
          data-mode="${allExpanded ? 'collapse' : 'expand'}"
        >
          ${allExpanded ? '全部收起' : '全部展开'}
        </button>
      </div>

      <div class="audit-list">
        ${rows.map((v, rowIdx) => {
          const rKey = rowKeys[rowIdx];
          const isOpen = expandedSet.has(rKey);
          const isPending = v.status === 'pending_conflict';
          const files = v.input_files || [];
          const cfs = v.conflicts || [];
          const arts = v.artifacts || [];
          const verLabel = v.isLegacy ? `历史${v.version || ''}` : `v${v.version || '?'}`;
          const totalInputRows = files.reduce((acc, f) => acc + Number(f.row_count || 0), 0);
          const badges = summarizeConflictBadges(cfs, isPending);
          const deltaInfo = parseDeltaInfo(v.stats_delta, files, v.prompt_note);

          const primaryArt = arts[0] || null;
          const hasVerSnap = Boolean(rowIdx > 0 && v.output_snapshot);
          const primaryOpenPath = hasVerSnap
            ? v.output_snapshot
            : (primaryArt?.path || masterTarget || '');
          const primaryOpenTip = hasVerSnap
            ? '单击打开本轮落盘产物快照'
            : (v.isLegacy && rowIdx > 0
              ? '旧版未留存当轮快照，点击打开当前主表'
              : '单击打开本轮最终产物');

          const rbTarget = masterTarget || arts[0]?.path || '';
          const rbKey = v.backup_snapshot && rbTarget ? `${v.backup_snapshot}::${rbTarget}` : '';
          const confirming = Boolean(rbKey && state.confirmRollbackKey === rbKey);

          let inputPillHtml = '';
          if (files.length > 0) {
            const rowPart = totalInputRows > 0 ? ` · ${totalInputRows}行` : '';
            inputPillHtml = `
              <span class="audit-input-pill tabular">
                ${icon('fileText')}
                <span>${files.length}文件${rowPart}</span>
              </span>
              ${v.prompt_note ? `
                <span class="audit-note-ico" data-tip="提示词：${esc(v.prompt_note)}">
                  ${icon('messageCircle')}
                </span>
              ` : ''}
            `;
          } else if (v.prompt_note) {
            const shortPrompt = v.prompt_note.length > 14 ? `${v.prompt_note.slice(0, 14)}…` : v.prompt_note;
            inputPillHtml = `
              <span class="audit-input-pill is-prompt" data-tip="纯指令：${esc(v.prompt_note)}">
                ${icon('messageCircle')}
                <span>指令：${esc(shortPrompt)}</span>
              </span>
            `;
          } else {
            inputPillHtml = `<span class="audit-input-pill is-empty">无新增输入</span>`;
          }

          return `
            <div class="audit-card ${isOpen ? 'is-open' : ''} ${isPending ? 'is-pending' : ''}">
              <div
                role="button"
                tabindex="0"
                class="audit-row-head"
                data-action="toggle-audit-row"
                data-task-id="${esc(task.id)}"
                data-row-key="${esc(rKey)}"
                data-default-keys="${esc(defaultKeysAttr)}"
              >
                <div class="audit-row-left">
                  <span class="audit-chev">${icon('chevronRight')}</span>
                  <span class="audit-ver-tag tabular">${esc(verLabel)}</span>
                  <span class="audit-ver-time tabular">${esc(v.time_label || '')}</span>
                  ${inputPillHtml}
                  <div class="audit-badge-group">
                    ${badges.map((b) => `
                      <span class="audit-pill is-${esc(b.type)} tabular">
                        ${b.type === 'ok' ? icon('checkSm') : icon('alert')}
                        <span>${esc(b.text)}</span>
                      </span>
                    `).join('')}
                  </div>
                </div>

                <div class="audit-row-right">
                  ${deltaInfo.deltaText ? `
                    <span
                      class="audit-delta-pill is-${esc(deltaInfo.suspicious ? 'danger' : deltaInfo.deltaType)} tabular"
                      ${deltaInfo.suspicious ? 'data-tip="纯信息修改出现人数变动，请核对是否出错"' : ''}
                    >${esc(deltaInfo.deltaText)}</span>
                  ` : ''}
                  ${deltaInfo.totalText ? `<span class="audit-total-text tabular">${esc(deltaInfo.totalText)}</span>` : ''}
                  ${primaryOpenPath ? `
                    <button
                      type="button"
                      class="icon-btn-sm"
                      data-action="open-local-path"
                      data-path="${esc(primaryOpenPath)}"
                      data-tip="${esc(primaryOpenTip)}"
                    >
                      ${icon('external')}
                    </button>
                  ` : ''}
                </div>
              </div>

              ${isOpen ? `
                <div class="audit-row-body">
                  <div class="audit-sub-row">
                    <span class="audit-sub-label">本轮输入</span>
                    <div class="audit-sub-chips">
                      ${files.length > 0 ? files.map((f) => `
                        <button
                          type="button"
                          class="audit-file-btn"
                          data-action="open-local-path"
                          data-path="${esc(f.path)}"
                          data-tip="单击打开${f.orig_name && f.orig_name !== f.name ? esc(`（原文件：${f.orig_name}）`) : ''}"
                        >
                          ${icon('fileText')}
                          <span class="audit-file-name">${esc(f.name || baseName(f.path))}</span>
                          ${f.orig_name && f.orig_name !== f.name ? `<span class="audit-orig-hint">原:${esc(f.orig_name)} →</span>` : ''}${f.row_count > 0 ? `<span class="audit-file-rows tabular">${f.row_count}行</span>` : ''}
                        </button>
                      `).join('') : `<span class="audit-empty-cell">无新增分表</span>`}
                      ${v.prompt_note ? `
                        <span class="audit-prompt-chip">${icon('messageCircle')} <span>${esc(v.prompt_note)}</span></span>
                      ` : ''}
                    </div>
                  </div>

                  <div class="audit-sub-block">
                    <div class="audit-sub-label">异常与人工确认</div>
                    ${cfs.length === 0 ? `
                      <div class="audit-ok-quiet">校验通过，本轮无异常项</div>
                    ` : `
                      <div class="audit-ex-list">
                        ${cfs.map((cf, cfIdx) => {
                          const ex = parseConflictDisplay(cf, isPending);
                          const rawKey = `${task.id}::${rKey}::${cf.id || cfIdx}`;
                          const showRaw = Boolean(state.auditRawExpanded[rawKey]);
                          return `
                            <div class="audit-ex-card">
                              <div class="audit-ex-top">
                                <div class="audit-ex-who">
                                  <span class="audit-ex-name">${esc(ex.title)}</span>
                                  ${ex.dept ? `<span class="audit-ex-dot">·</span><span class="audit-ex-dept">${esc(ex.dept)}</span>` : ''}
                                  ${ex.count > 1 ? `<span class="audit-ex-cnt tabular">${ex.count}${ex.unit}</span>` : ''}
                                </div>
                                <span class="audit-pill is-${esc(ex.tagType)}">
                                  ${ex.choice ? icon('checkSm') : icon('alert')}
                                  <span>${esc(ex.tag)}${ex.choice && ex.choice !== ex.tag ? ` · ${esc(ex.choice.length > 14 ? `${ex.choice.slice(0, 14)}…` : ex.choice)}` : ''}</span>
                                </span>
                              </div>
                              <div class="audit-ex-sub">
                                <span class="audit-ex-meta">${esc(ex.meta)}</span>
                                <button
                                  type="button"
                                  class="btn-ghost-xs"
                                  data-action="toggle-audit-raw"
                                  data-raw-key="${esc(rawKey)}"
                                >
                                  ${showRaw ? '收起' : '原话'}
                                </button>
                              </div>
                              ${showRaw ? `
                                <div class="audit-ex-raw">
                                  <div>${esc(ex.fullText)}</div>
                                  ${ex.choice ? `<div class="audit-ex-raw-choice">人工决议：${esc(ex.choice)}</div>` : ''}
                                </div>
                              ` : ''}
                            </div>
                          `;
                        }).join('')}
                      </div>
                    `}
                  </div>

                  <div class="audit-out-bar">
                    <div class="audit-out-head">
                      <div class="audit-out-left">
                        ${primaryArt ? `
                          <button
                            type="button"
                            class="audit-art-chip"
                            data-action="open-local-path"
                            data-path="${esc(primaryOpenPath)}"
                            data-tip="${esc(primaryOpenTip)}"
                          >
                            ${icon('sheet')}
                            <span class="audit-art-name">${esc(primaryArt.name || baseName(primaryArt.path))}</span>
                            ${v.stats_delta ? `<span class="chip-delta tabular">${esc(v.stats_delta)}</span>` : ''}
                          </button>
                        ` : (v.stats_delta ? `<span class="chip-delta tabular">${esc(v.stats_delta)}</span>` : '')}
                      </div>
                      <div class="audit-out-actions">
                        ${primaryOpenPath ? `
                          <button
                            type="button"
                            class="btn-secondary btn-xs"
                            data-action="open-local-path"
                            data-path="${esc(primaryOpenPath)}"
                          >
                            ${icon('external')} <span>打开</span>
                          </button>
                        ` : ''}
                        ${rbKey ? (confirming ? `
                          <button type="button" class="btn-danger btn-xs" data-action="confirm-rollback-snapshot" data-task-id="${esc(task.id)}" data-snap="${esc(v.backup_snapshot)}" data-target="${esc(rbTarget)}">
                            确认
                          </button>
                          <button type="button" class="btn-secondary btn-xs" data-action="cancel-rollback-snapshot">取消</button>
                        ` : `
                          <button type="button" class="btn-secondary btn-xs" data-action="ask-rollback-snapshot" data-key="${esc(rbKey)}" data-tip="回滚到本轮改前快照（回滚前自动备份当前主表）">
                            ${icon('rotateCcw')} <span>回滚</span>
                          </button>
                        `) : ''}
                      </div>
                    </div>
                    ${arts.length > 1 ? `
                      <div class="audit-sub-chips" style="margin-top:4px;">
                        ${arts.slice(1).map((a) => `
                          <button type="button" class="audit-file-btn" data-action="open-local-path" data-path="${esc(a.path)}">
                            ${icon('fileText')}
                            <span class="audit-file-name">${esc(a.name || baseName(a.path))}</span>
                          </button>
                        `).join('')}
                      </div>
                    ` : ''}
                    ${v.summary ? `<div class="audit-art-sum">${renderMarkdownLite(v.summary)}</div>` : ''}
                  </div>
                </div>
              ` : ''}
            </div>
          `;
        }).join('')}
      </div>
      ${(() => {
        const audit = task.post_write_audit && task.post_write_audit.ok ? task.post_write_audit : null;
        const locks = Array.isArray(task.field_locks) ? task.field_locks : [];
        const autoNotes = Array.isArray(task.auto_resolved_notes) ? task.auto_resolved_notes : [];
        return `
          ${audit ? `
            <div class="workbench-audit-card">
              <div class="wb-audit-head">
                <span>最新表格核对</span>
                <span class="meta-caption tabular">${esc(audit.computed_delta || '')}${audit.modified_cells ? ` · 变动 ${audit.modified_cells} 处` : ''}</span>
              </div>
              ${(audit.added_names || []).length ? `<div class="wb-audit-line">新增：${esc(audit.added_names.slice(0, 8).join('、'))}${audit.added_names.length > 8 ? ' 等' : ''}</div>` : ''}
              ${(audit.removed_names || []).length ? `<div class="wb-audit-line is-warn">较上版减少：${esc(audit.removed_names.slice(0, 8).join('、'))}${audit.removed_names.length > 8 ? ' 等' : ''}</div>` : ''}
            </div>
          ` : ''}

          ${locks.length > 0 ? `
            <details class="cfg-details wb-extra-details">
              <summary><span>已保护的人工修改</span><span class="meta-caption">${locks.length} 项</span></summary>
              <div class="wb-lock-list">
                ${locks.map((lk) => `
                  <div class="wb-lock-row">
                    <span class="wb-lock-text">${esc(lk.entity_key)} · ${esc(lk.field)}：${esc(lk.value)}</span>
                    <button type="button" class="btn-ghost-xs" data-action="unlock-field" data-task-id="${esc(task.id)}" data-entity="${esc(lk.entity_key)}" data-field="${esc(lk.field)}">解锁</button>
                  </div>
                `).join('')}
              </div>
            </details>
          ` : ''}

          ${autoNotes.length > 0 ? `
            <details class="cfg-details wb-extra-details">
              <summary><span>自动补全与静默处理</span><span class="meta-caption">${autoNotes.length} 项</span></summary>
              <ul class="wb-auto-list">
                ${autoNotes.slice(-15).reverse().map((n) => `<li>${esc(n.desc || '')}</li>`).join('')}
              </ul>
            </details>
          ` : ''}
        `;
      })()}
      ${!hasRealVersions ? `<p class="drw-help">以上为旧版记录按时间窗归并展示；后续新轮次将自动留存独立产物快照与核对摘要。</p>` : ''}
    </section>
  `;
}

export function renderProjectDrawerHistoryTab(task) {
  const allNodes = [...(task.timeline || [])].reverse();
  const snapshots = state.snapshotsByTask[task.id] || [];
  const logs = [...(task.run_logs || [])].reverse();
  const isLoading = state.loadingSnapshotsTaskId === task.id;

  return `
    <section class="drw-sec">
      <div class="drw-sec-head">
        <span class="drw-sec-title">真实主表快照与安全回滚</span>
        <button type="button" class="icon-btn-sm" data-action="refresh-snapshots" data-id="${esc(task.id)}" data-tip="扫描 .history 与 .ref 目录刷新快照">
          ${isLoading ? icon('loader') : icon('refresh')}
        </button>
      </div>
      <p class="drw-help">点击「回滚此版」前，系统会先自动将当前版本备份到 .history 目录，确保任何操作可逆。</p>
      ${snapshots.length > 0 ? `
        <div class="drw-snaps">
          ${snapshots.map((sp) => {
            const key = `${sp.snapshot_path}::${sp.target_path}`;
            const confirming = state.confirmRollbackKey === key;
            return `
              <div class="drw-snap-row">
                <div class="drw-snap-info">
                  <button type="button" class="tl-file-link" data-action="open-local-path" data-path="${esc(sp.snapshot_path)}" data-tip="打开旧版快照对比查看">
                    ${esc(sp.label)}
                  </button>
                  <div class="drw-snap-meta tabular">
                    <span>${esc(sp.time_label)}</span>
                    <span>·</span>
                    <span>${formatBytes(sp.size_bytes)}</span>
                    <span>·</span>
                    <span>目标: ${esc(sp.target_name)}</span>
                  </div>
                </div>
                <div class="drw-snap-actions">
                  ${confirming ? `
                    <button type="button" class="btn-danger btn-xs" data-action="confirm-rollback-snapshot" data-task-id="${esc(task.id)}" data-snap="${esc(sp.snapshot_path)}" data-target="${esc(sp.target_path)}">
                      确认
                    </button>
                    <button type="button" class="btn-secondary btn-xs" data-action="cancel-rollback-snapshot">取消</button>
                  ` : `
                    <button type="button" class="btn-secondary btn-xs" data-action="ask-rollback-snapshot" data-key="${esc(key)}" data-tip="回滚至此历史快照（回滚前先自动备份当前版）">
                      ${icon('rotateCcw')} <span>回滚</span>
                    </button>
                  `}
                </div>
              </div>
            `;
          }).join('')}
        </div>
      ` : `<div class="drw-empty">${isLoading ? '正在扫描备份快照…' : '暂无历史快照（每次派发汇总前会自动生成）'}</div>`}
    </section>

    <section class="drw-sec">
      <div class="drw-sec-title">运行与异常日志 <span class="tabular">${logs.length}</span></div>
      ${logs.length > 0 ? `
        <div class="drw-logs">
          ${logs.map((lg) => `
            <div class="drw-log-row level-${esc(lg.level || 'info')}">
              <span class="drw-log-time tabular">${esc(lg.time)}</span>
              <span class="drw-log-msg">${esc(lg.message)}</span>
            </div>
          `).join('')}
        </div>
      ` : `<div class="drw-empty">暂无运行、回滚或表头告警记录</div>`}
    </section>

    <section class="drw-sec">
      <div class="drw-sec-title">全部时间轴归档 <span class="tabular">${allNodes.length}</span></div>
      ${allNodes.length > 0 ? `
        <div class="drw-full-tl">
          ${allNodes.map((n) => `
            <div class="drw-tl-row">
              <span class="drw-log-time tabular">${esc(n.time_label)}</span>
              <span class="drw-tl-badge ${n.merged ? 'merged' : 'pending'}">${n.merged ? '已并' : '待并'}</span>
              <div class="drw-tl-main">
                ${n.kind === 'file' ? `
                  <button type="button" class="tl-file-link" data-action="open-local-path" data-path="${esc(n.path)}">
                    ${esc(n.name)}
                  </button>
                  ${n.orig_name && n.orig_name !== n.name ? `<span class="drw-tl-orig">原名: ${esc(n.orig_name)}</span>` : ''}
                  ${n.note ? `<div class="drw-tl-note">${esc(n.note)}</div>` : ''}
                  ${n.rename_skipped_reason ? `<div class="drw-tl-warn">${esc(n.rename_skipped_reason)}</div>` : ''}
                ` : `
                  <span>${esc(n.text)}</span>
                `}
              </div>
            </div>
          `).join('')}
        </div>
      ` : `<div class="drw-empty">暂无投递记录</div>`}
    </section>
  `;
}


export function renderProjectDrawerConfigTab(task) {
  const cfg = ensureProjectConfigDraft(task);
  const previewName = renderRenamePreviewLocal(cfg.rename_template, cfg.title);
  const confirmingDelete = state.confirmDeleteTaskId === task.id;
  const placeholders = ['{部门}', '{Q列}', '{时间}', '{日期}', '{原名}', '{项目}'];

  return `
    <div class="drw-sec" style="gap:12px;">
      <input
        type="text"
        class="prop-title-input"
        data-cfg-task="${esc(task.id)}"
        data-cfg-field="title"
        value="${esc(cfg.title)}"
        placeholder="输入长期项目名称…"
      />

      <div class="prop-list">
        <div class="prop-row">
          <span class="prop-key">起止周期</span>
          <div class="prop-val">
            <div class="prop-date-range">
              <input type="date" class="prop-date-input" data-cfg-task="${esc(task.id)}" data-cfg-field="start_at" value="${esc(cfg.start_at)}" />
              <span class="meta-caption">→</span>
              <input type="date" class="prop-date-input" data-cfg-task="${esc(task.id)}" data-cfg-field="due_at" value="${esc(cfg.due_at)}" />
            </div>
          </div>
        </div>

        <div class="prop-row">
          <span class="prop-key">工作目录</span>
          <div class="prop-val">
            ${state.serverMode ? '<span class="meta-caption">服务器自动保存；通过下方上传关联表格</span>' : `<input type="text" class="prop-ghost-input mono" data-cfg-task="${esc(task.id)}" data-cfg-field="workspace_dir" placeholder="粘贴本地项目文件夹路径…" value="${esc(cfg.workspace_dir)}" />
            <span style="display:inline-flex;align-items:center;gap:4px;flex-shrink:0;"><button type="button" class="prop-ico-btn" data-action="scan-cfg-tables" data-id="${esc(task.id)}" data-tip="扫描目录中的表格">${icon('search')}</button>${cfg.workspace_dir ? `<button type="button" class="prop-ico-btn" data-action="open-local-path" data-path="${esc(cfg.workspace_dir)}" data-tip="打开文件夹">${icon('folder')}</button>` : ''}</span>`}
          </div>
        </div>

        ${cfg.scanned_tables.length > 0 ? `
          <div class="scan-results" style="margin:6px 0;">
            <div class="scan-head">扫描到的表格：</div>
            ${cfg.scanned_tables.map((st, sIdx) => `
              <div class="scan-item">
                <span class="scan-name">${esc(st.name)}</span>
                <button type="button" class="btn-secondary btn-xs" data-action="add-scanned-table" data-id="${esc(task.id)}" data-idx="${sIdx}">+ 主表</button>
                <button type="button" class="btn-secondary btn-xs" data-action="add-scanned-ref" data-id="${esc(task.id)}" data-idx="${sIdx}">+ 参考</button>
              </div>
            `).join('')}
          </div>
        ` : ''}

        <div class="prop-row is-top">
          <span class="prop-key">关联表格</span>
          <div class="prop-val is-col">
            ${cfg.linked_tables.length > 0 ? cfg.linked_tables.map((tbl, idx) => `
              <div class="prop-table-row">
                <button type="button" class="prop-role-pill ${tbl.role === 'master' ? 'is-master' : ''}" data-action="toggle-table-role" data-id="${esc(task.id)}" data-idx="${idx}" data-tip="点击切换 主表 / 参考">${tbl.role === 'master' ? '主表' : '参考'}</button>
                <button type="button" class="tl-file-link" style="flex:1;font-size:12px;" data-action="open-local-path" data-path="${esc(tbl.path)}">${esc(tbl.name || baseName(tbl.path))}</button>
                ${state.isStandaloneWeb ? `<label class="btn-secondary btn-xs">更新<input type="file" hidden accept=".xlsx,.xlsm,.xls,.csv" data-cloud-upload="table" data-task-id="${esc(task.id)}" data-role="${esc(tbl.role)}" data-replace-id="${esc(tbl.id)}" /></label>` : ''}
                <button type="button" class="prop-ico-btn danger" data-action="remove-cfg-table" data-id="${esc(task.id)}" data-idx="${idx}" data-tip="移除表格">${icon('close')}</button>
              </div>
              <input type="text" class="prop-ghost-input" style="font-size:11.5px;margin-left:4px;" data-cfg-task="${esc(task.id)}" data-cfg-table-idx="${idx}" data-cfg-table-field="usage" placeholder="${tbl.role === 'master' ? '补充主表口径或结构说明（可选）…' : '补充参考表用途（如：核对花名册）…'}" value="${esc(tbl.usage || '')}" />
            `).join('') : `<span class="meta-caption" style="padding:4px 0;">尚未关联表格</span>`}

            <div class="form-inline-group" style="margin-top:4px;">
              ${state.isStandaloneWeb ? `<label class="btn-secondary btn-xs">${icon('upload')} <span>上传并关联表格</span><input type="file" multiple accept=".xlsx,.xlsm,.xls,.csv" hidden data-cloud-upload="table" data-task-id="${esc(task.id)}" /></label>` : `<input type="text" class="prop-ghost-input" style="background:var(--bg-input);border-color:var(--border);" data-cfg-task="${esc(task.id)}" data-cfg-field="new_table_path" placeholder="+ 粘贴表格绝对路径…" value="${esc(cfg.new_table_path)}" />`}
              <select class="prop-role-select" data-cfg-task="${esc(task.id)}" data-cfg-field="new_table_role">
                <option value="master" ${cfg.new_table_role === 'master' ? 'selected' : ''}>主表</option>
                <option value="reference" ${cfg.new_table_role === 'reference' ? 'selected' : ''}>参考</option>
              </select>
              ${!state.isStandaloneWeb ? `<button type="button" class="prop-ico-btn" data-action="add-cfg-table" data-id="${esc(task.id)}" data-tip="添加关联表格">${icon('plus')}</button>` : ''}
            </div>
            ${state.isStandaloneWeb ? '<span class="meta-caption">上传立即保存在服务器；角色、用途和移除操作请点击保存。电脑上修改后，请点击对应表格的「更新」重新上传。</span>' : ''}
          </div>
        </div>
      </div>

      <details class="cfg-details">
        <summary><span>高级规则：分表自动重命名</span><span class="meta-caption">${cfg.auto_rename_enabled ? '已开启' : '已关闭'}</span></summary>
        <div class="drw-sec">
          <label class="switch-row">
            <input type="checkbox" data-cfg-task="${esc(task.id)}" data-cfg-field="auto_rename_enabled" ${cfg.auto_rename_enabled ? 'checked' : ''} />
            <span>拖入分表时自动识别字段重命名</span>
          </label>
          ${cfg.auto_rename_enabled ? `
            <div class="rename-rule-box">
              <input type="text" class="form-input" data-cfg-task="${esc(task.id)}" data-cfg-field="rename_template" value="${esc(cfg.rename_template)}" placeholder="支持 {列名} 或 {Q列}，如 {邀请人（部门）}{时间}" />
              <div class="placeholder-pills">
                ${placeholders.map((ph) => `<button type="button" class="tpl-pill" data-action="insert-rename-token" data-id="${esc(task.id)}" data-token="${esc(ph)}">${esc(ph)}</button>`).join('')}
              </div>
              <input type="text" class="form-input mono" data-cfg-task="${esc(task.id)}" data-cfg-field="rename_field_regex" value="${esc(cfg.rename_field_regex)}" placeholder="可选提取正则，留空自动匹配" />
              <div class="rename-preview-line"><span>预览：</span><code class="mono">${esc(previewName)}</code></div>
            </div>
          ` : ''}
        </div>
      </details>


      <details class="cfg-details">
        <summary>
          <span>高级规则：阶段列归属（L1–L3 渐进披露）</span>
          <span class="meta-caption">${(() => {
            const sc = cfg.stage_columns || {};
            const total = ['L1', 'L2', 'L3', 'check', 'ignore'].reduce((acc, k) => acc + ((sc[k] || []).length), 0);
            return total > 0 ? `已识别 ${total} 列` : '自动识别';
          })()}</span>
        </summary>
        <div class="drw-sec stage-col-sec">
          <div class="stage-col-toolbar">
            <span class="meta-caption">按列名自动归属，插列不失效；可随时微调各列所属阶段</span>
            <button type="button" class="btn-secondary btn-xs" data-action="detect-stage-columns" data-id="${esc(task.id)}">${icon('sparkles')} <span>识别</span></button>
          </div>
          ${(() => {
            const sc = cfg.stage_columns || {};
            const buckets = [
              { key: 'L1', label: 'L1 汇总' },
              { key: 'L2', label: 'L2 核验' },
              { key: 'L3', label: 'L3 保障' },
              { key: 'check', label: '校验列' },
              { key: 'ignore', label: '忽略' },
            ];
            const rows = [];
            for (const b of buckets) {
              for (const col of (sc[b.key] || [])) {
                rows.push({ col, bucket: b.key });
              }
            }
            if (!rows.length) {
              return `<div class="meta-caption">尚未识别主表表头，点击右上「识别」自动按语义归类。</div>`;
            }
            return `
              <div class="stage-col-list">
                ${rows.map((r) => `
                  <div class="stage-col-row">
                    <span class="stage-col-name" title="${esc(r.col)}">${esc(r.col)}</span>
                    <select class="prop-role-select stage-col-select" data-stage-col-task="${esc(task.id)}" data-stage-col-name="${esc(r.col)}">
                      ${buckets.map((b) => `<option value="${b.key}" ${r.bucket === b.key ? 'selected' : ''}>${b.label}</option>`).join('')}
                    </select>
                  </div>
                `).join('')}
              </div>
            `;
          })()}
        </div>
      </details>

      <details class="cfg-details">
        <summary><span>高级规则：关联会话与经验规范</span><span class="meta-caption">${esc(cfg.session_label || '默认')}</span></summary>
        <div class="prop-list">
          <div class="prop-row">
            <span class="prop-key">专属会话</span>
            <div class="prop-val">
              <input type="text" class="prop-ghost-input" data-cfg-task="${esc(task.id)}" data-cfg-field="session_label" value="${esc(cfg.session_label)}" placeholder="会话备注名…" />
              <button type="button" class="btn-secondary btn-xs" data-action="copy-connect-doorbell" data-id="${esc(task.id)}">${icon('bell')} <span>接入</span></button>
            </div>
          </div>
          <div class="prop-row">
            <span class="prop-key">经验规范</span>
            <div class="prop-val">
              <select class="prop-ghost-select" data-cfg-task="${esc(task.id)}" data-cfg-field="playbook_id">
                <option value="">（无绑定）</option>
                ${(state.playbooks || []).map((pb) => `<option value="${esc(pb.id)}" ${cfg.playbook_id === pb.id ? 'selected' : ''}>${esc(pb.name)}</option>`).join('')}
              </select>
              <button type="button" class="btn-secondary btn-xs" data-action="copy-distill">${icon('sparkles')} <span>蒸馏</span></button>
            </div>
          </div>
        </div>
      </details>

      <div class="drw-config-footer">
        <button type="button" class="btn-primary" data-action="save-project-config" data-id="${esc(task.id)}">${icon('check')} <span>保存</span></button>
        ${confirmingDelete ? `
          <div class="confirm-del-row">
            <button type="button" class="btn-danger btn-xs" data-action="confirm-delete-task" data-id="${esc(task.id)}">确认</button>
            <button type="button" class="btn-secondary btn-xs" data-action="cancel-delete-task">取消</button>
          </div>
        ` : `<button type="button" class="prop-ico-btn danger" data-action="ask-delete-task" data-id="${esc(task.id)}" data-tip="删除此项目">${icon('trash')}</button>`}
      </div>
    </div>
  `;
}


export function renderProjectDrawer(task) {
  const tab = state.drawerTab || 'report';
  return `
    <div class="drawer-head">
      <div class="drawer-head-left">
        <span class="drawer-kicker">长期项目 · 详情与配置</span>
        <h2 class="drawer-title">${esc(task.title)}</h2>
      </div>
      <div class="drawer-head-actions">
        <button type="button" class="icon-btn-sm ${state.drawerPinned ? 'is-active' : ''}" data-action="toggle-drawer-pin" data-tip="${state.drawerPinned ? '当前分栏锁定模式 · 点击切回覆盖模式' : '当前覆盖模式 · 点击切换分栏锁定模式'}" style="${state.drawerPinned ? 'color:var(--accent);background:var(--accent-bg);' : ''}">${icon('pin')}</button>
        <button type="button" class="icon-btn-sm" data-action="close-drawer" data-tip="关闭抽屉 (Esc)">
          ${icon('close')}
        </button>
      </div>
    </div>

    <div class="drawer-tabs">
      <button type="button" class="drw-tab ${tab === 'report' ? 'active' : ''}" data-action="set-drawer-tab" data-tab="report">变更总账</button>
      <button type="button" class="drw-tab ${tab === 'history' ? 'active' : ''}" data-action="set-drawer-tab" data-tab="history">快照与归档</button>
      <button type="button" class="drw-tab ${tab === 'config' ? 'active' : ''}" data-action="set-drawer-tab" data-tab="config">项目配置</button>
    </div>

    ${renderDrawerPinnedMetrics(task)}
    <div class="drawer-body">
      ${tab === 'report'
        ? renderProjectDrawerReportTab(task)
        : tab === 'history'
          ? renderProjectDrawerHistoryTab(task)
          : renderProjectDrawerConfigTab(task)}
    </div>
  `;
}

export function renderDrawerPinnedMetrics(task) {
  const isDedicated = getTaskMode(task) === 'dedicated';
  const primaryArt = (task.artifacts || [])[0] || (isDedicated && task.master_file ? { path: task.master_file, name: baseName(task.master_file) } : null);
  const latestV = (task.versions || [])[(task.versions || []).length - 1] || null;
  const rbTarget = task.master_file || primaryArt?.path || '';
  const rbKey = latestV?.backup_snapshot && rbTarget ? `${latestV.backup_snapshot}::${rbTarget}` : '';
  return `
    <div class="drawer-pinned-metrics">
      <div class="metric-strip">
        <div class="metric-kv">
          <span class="metric-k">终态</span>
          <span class="metric-v">${task.status === 'review' ? '待验收' : task.status === 'running' ? '处理中' : task.status === 'done' ? '已归档' : '待派发'}</span>
        </div>
        <div class="metric-kv">
          <span class="metric-k">路由 / 模型</span>
          <span class="metric-v">${esc(isDedicated ? (task.session_label || '专属会话') : (task.file_route === 'inplace' ? '原地' : '副本隔离'))}</span>
        </div>
        <div class="metric-kv">
          <span class="metric-k">变动</span>
          <span class="metric-v" style="color:var(--done);">${esc(task.stats_delta || (latestV?.stats_delta) || '—')}</span>
        </div>
      </div>
      <div class="hero-actions-right">
        ${rbKey ? `
          <button type="button" class="btn-secondary" data-action="ask-rollback-snapshot" data-key="${esc(rbKey)}" data-tip="一键回滚到改前快照">
            ${icon('rotateCcw')} <span>回滚</span>
          </button>
        ` : ''}
        ${primaryArt ? `
          <button type="button" class="btn-primary" data-action="open-local-path" data-path="${esc(primaryArt.path)}">
            ${icon('external')} <span>打开</span>
          </button>
        ` : ''}
      </div>
    </div>
  `;
}

export function renderCompactDiffTable(task) {
  const files = (task.timeline || []).filter((n) => n.kind === 'file');
  if (files.length === 0) return '';
  return `
    <section class="drw-sec">
      <div class="drw-sec-title">变更对照台账 <span class="tabular">${files.length}</span></div>
      <table class="diff-table">
        <thead>
          <tr><th>原文件 → 改后文件名</th><th>行数 / 增量</th></tr>
        </thead>
        <tbody>
          ${files.map((f) => `
            <tr>
              <td>
                <span>${esc(f.orig_name || f.name)}</span>
                ${f.orig_name && f.orig_name !== f.name ? `<span class="diff-arrow">→</span><span class="diff-after">${esc(f.name)}</span>` : ''}
              </td>
              <td class="tabular">
                ${f.row_count > 0 ? `<span class="diff-delta-pos">${f.row_count}行</span>` : '—'}
              </td>
            </tr>
          `).join('')}
        </tbody>
      </table>
    </section>
  `;
}

export function renderDrawerLogAccordion(task) {
  const logs = [...(task.run_logs || [])].reverse();
  const latest = logs[0] || null;
  const open = Boolean(state.logAccordionOpen);
  return `
    <div class="log-accordion">
      <button type="button" class="log-acc-trigger" data-action="toggle-log-accordion">
        <span style="display:inline-flex;align-items:center;gap:6px;flex-shrink:0;">
          ${icon('terminal')} <span>运行日志 (${logs.length})</span>
        </span>
        <span class="log-acc-latest">${latest ? `[${esc(latest.time)}] ${esc(latest.message)}` : '暂无终端日志'}</span>
        ${icon(open ? 'chevronDown' : 'chevronUp')}
      </button>
      ${open ? `
        <div class="log-acc-body">
          ${logs.length > 0 ? logs.map((lg) => `
            <div class="log-line level-${esc(lg.level || 'info')}">
              <span style="color:var(--text-3);flex-shrink:0;">[${esc(lg.time)}]</span>
              <span>${esc(lg.message)}</span>
            </div>
          `).join('') : '<div>暂无日志输出</div>'}
        </div>
      ` : ''}
    </div>
  `;
}

export function renderDrawer() {
  if (!state.drawerOpen || !state.drawerTaskId) return '';
  const task = getTask(state.drawerTaskId);
  if (!task) return '';
  const isDedicated = getTaskMode(task) === 'dedicated';
  const pinned = Boolean(state.drawerPinned);
  return `
    ${pinned ? '' : '<div class="drawer-backdrop" data-action="close-drawer"></div>'}
    <aside class="audit-drawer ${isDedicated ? 'is-wide' : ''} ${pinned ? 'is-pinned' : ''}" role="dialog" aria-label="任务详情抽屉">
      ${isDedicated ? renderProjectDrawer(task) : renderQuickDrawer(task)}
      ${renderDrawerLogAccordion(task)}
    </aside>
  `;
}


export function renderLanLoginScreen() {
  const lf = state.lanLoginForm || { username: '', password: '', error: '', submitting: false };
  return `
    <div class="lan-login-page">
      <div class="lan-login-card" role="dialog" aria-label="账号登录">
        <div class="lan-login-brand">
          <span class="brand-dot">${icon('nodeLogo')}</span>
          <div>
            <h2>zywoo工作节点</h2>
            <p>使用账号登录 · 按权限访问项目与板块</p>
          </div>
        </div>
        <div class="lan-login-fields">
          <label class="lan-field">
            <span>账号</span>
            <input type="text" class="form-input" data-lan-login="username" placeholder="请输入分配的用户名" value="${esc(lf.username)}" autocomplete="username" />
          </label>
          <label class="lan-field">
            <span>密码</span>
            <input type="password" class="form-input" data-lan-login="password" placeholder="请输入登录密码" value="${esc(lf.password)}" autocomplete="current-password" />
          </label>
          ${lf.error ? `<div class="lan-login-err">${icon('alert')} <span>${esc(lf.error)}</span></div>` : ''}
          <button type="button" class="btn-primary lan-login-btn" data-action="lan-login-submit" ${lf.submitting ? 'disabled' : ''}>
            ${lf.submitting ? icon('loader') : icon('check')} <span>${lf.submitting ? '验证中…' : '登录工作台'}</span>
          </button>
        </div>
      </div>
    </div>
  `;
}

function renderAccountSettingsTab() {
  const cfg = state.lanAccess || { enabled: false, accounts: [] };
  const projects = getProjects();
  const projectMap = Object.fromEntries(projects.map((p) => [p.id, p.title]));
  const projectHotels = state.projectHotels || {};
  const accounts = Array.isArray(cfg.accounts) ? cfg.accounts : [];
  const draft = state.lanAccountDraft;

  const PERM_ROWS = [
    { key: 'master', label: '汇总表维护（最高业务权限）', opts: [['none', '隐藏'], ['read', '只读'], ['edit', '增删改查']] },
    { key: 'overview', label: '总览与对话（含下载总表）', opts: [['none', '隐藏'], ['read', '只读']] },
    { key: 'trips', label: '航班信息', opts: [['none', '隐藏'], ['read', '只读'], ['edit', '可编辑']] },
    { key: 'rooms', label: '住宿分房', opts: [['none', '隐藏'], ['read', '只读'], ['edit', '可编辑']] },
    { key: 'transfers', label: '接送机', opts: [['none', '隐藏'], ['read', '只读'], ['edit', '可编辑']] },
    { key: 'meals', label: '用餐排桌', opts: [['none', '隐藏'], ['read', '只读'], ['edit', '可编辑']] },
  ];
  const PERM_TXT = { none: '隐藏', read: '只读', edit: '可编辑' };

  const draftHotels = [];
  if (draft) {
    const seenH = new Set();
    for (const pid of (draft.allowed_projects || [])) {
      const hList = (projectHotels[pid] && projectHotels[pid].length)
        ? projectHotels[pid]
        : (state.logisticsBoards?.[pid]?.hotels_config || state.logisticsBoards?.[pid]?.hotels || []);
      for (const h of hList) {
        if (h.id && !seenH.has(h.id)) {
          seenH.add(h.id);
          draftHotels.push({ id: h.id, name: h.name, proj: projectMap[pid] || '' });
        }
      }
    }
  }

  return `
    <div class="lan-settings-wrap">
      <div class="lan-acc-head">
        <span class="lan-sec-title">账号及权限配置（${accounts.length}）</span>
        ${!draft ? `<button type="button" class="btn-primary btn-xs" data-action="lan-new-account">${icon('plus')} <span>新增账号</span></button>` : ''}
      </div>

      ${draft ? `
        <div class="lan-draft-card">
          <div class="lan-draft-grid">
            <label class="lan-field">
              <span>用户名（登录用）</span>
              <input type="text" class="form-input" data-lan-draft="username" placeholder="如：hotel_a" value="${esc(draft.username || '')}" />
            </label>
            <label class="lan-field">
              <span>显示名称</span>
              <input type="text" class="form-input" data-lan-draft="display_name" placeholder="如：国际大酒店负责人" value="${esc(draft.display_name || '')}" />
            </label>
            <label class="lan-field">
              <span>登录密码${draft.id ? '（留空则不修改）' : '（必填）'}</span>
              <input type="password" class="form-input" data-lan-draft="password" autocomplete="new-password" placeholder="${draft.id ? '不修改请留空' : '设置登录密码'}" value="${esc(draft.password || '')}" />
            </label>
            <label class="lan-field lan-field-inline">
              <span>账号状态</span>
              <button type="button" class="btn-secondary btn-xs" data-action="lan-toggle-draft-enabled">${draft.enabled !== false ? '启用中' : '已停用'}</button>
            </label>
          </div>

          <div class="lan-draft-sec">
            <div class="lan-perm-row">
              <span class="lan-perm-name">账号角色</span>
              <div class="lan-perm-seg">
                <button type="button" class="lan-seg-btn ${(draft.role || 'member') !== 'admin' ? 'is-active' : ''}" data-action="lan-set-draft-role" data-val="member">协作者</button>
                <button type="button" class="lan-seg-btn ${draft.role === 'admin' ? 'is-active' : ''}" data-action="lan-set-draft-role" data-val="admin">管理员</button>
              </div>
            </div>
          </div>

          ${draft.role === 'admin' ? `<p class="meta-caption">系统管理与业务授权可分离。保留旧管理员兼容权限，或切换为仅系统管理。</p><button class="btn-secondary btn-xs" data-action="lan-system-only">${draft.system_only ? '仅系统管理（业务按下列授权）' : '兼容：系统及全部业务权限'}</button>` : ''}
          ${draft.role !== 'admin' || draft.system_only ? `
          <div class="lan-draft-sec">
            <div class="lan-draft-lbl">可见长期项目（仅勾选的项目对TA可见）</div>
            <div class="lan-check-grid">
              ${projects.length ? projects.map((p) => {
                const checked = (draft.allowed_projects || []).includes(p.id);
                return `
                  <button type="button" class="lan-chk-pill ${checked ? 'is-checked' : ''}" data-action="lan-toggle-draft-project" data-pid="${esc(p.id)}">
                    <span>${checked ? '✓' : '+'}</span>
                    <span>${esc(p.title)}</span>
                  </button>
                `;
              }).join('') : '<span class="meta-caption">暂无活跃长期项目</span>'}
            </div>
          </div>

          <div class="lan-draft-sec">
            <div class="lan-draft-lbl">板块权限（设为「可编辑」即自动作为该项目对应模块的协同跟进负责人；未设负责人的模块由管理员直接勾销）</div>
            <div class="lan-perm-grid">
              ${PERM_ROWS.map((row) => {
                const cur = (draft.permissions && draft.permissions[row.key]) || 'none';
                return `
                  <div class="lan-perm-row">
                    <span class="lan-perm-name">${row.label}</span>
                    <div class="lan-perm-seg">
                      ${row.opts.map(([val, lbl]) => `
                        <button type="button" class="lan-seg-btn ${cur === val ? 'is-active' : ''}" data-action="lan-set-draft-perm" data-key="${row.key}" data-val="${val}">${lbl}</button>
                      `).join('')}
                    </div>
                  </div>
                `;
              }).join('')}
            </div>
          </div>

          <details class="lan-draft-sec"><summary class="lan-draft-lbl">细分动作授权（界面与 Agent 共用）</summary>
            <p class="meta-caption">默认继承板块角色；高危动作单独审核，允许不代表可以绕过容量、日期或数据范围。</p>
            ${[['master.read','查看总表'],['master.create','新增人员'],['master.update','修改总表'],['master.remove','移出人员'],['master.approve','审批总表变更'],['rooms.read','查看住宿'],['rooms.assign','日常分酒店与房间'],['rooms.move','调整已有住宿'],['rooms.inventory','维护库存'],['rooms.checkin','登记入住'],['rooms.exception','审核夫妻/家属同住'],['rooms.close','封账'],['rooms.reopen','解锁封账'],['trips.read','查看行程'],['transfers.read','查看接送'],['transfers.edit','接送安排'],['meals.read','查看餐食'],['meals.edit','餐食安排'],['changes.propose','提出总表变更'],['collaboration.complete','完成协同跟进'],['exports.download','导出']].map(([key,label]) => `<div class="lan-perm-row"><span class="lan-perm-name">${label}</span><div class="lan-perm-seg">${[['inherit','继承'],['allow','允许'],['deny','禁止']].map(([v,l]) => `<button class="lan-seg-btn ${((draft.action_permissions || {})[key] === true ? 'allow' : (draft.action_permissions || {})[key] === false ? 'deny' : 'inherit') === v ? 'is-active' : ''}" data-action="lan-set-action-perm" data-key="${key}" data-val="${v}">${l}</button>`).join('')}</div></div>`).join('')}
          </details>

          ${(draft.permissions?.rooms || 'none') !== 'none' ? `
            <div class="lan-draft-sec">
              <div class="lan-draft-lbl">分房酒店可见性（不勾选 = 全部酒店可见；勾选指定酒店 = 仅管辖本店 + 共享「未分店」全员 + 「他店」冲突调配）</div>
              <div class="lan-check-grid">
                ${draftHotels.length ? draftHotels.map((h) => {
                  const checked = (draft.allowed_hotels || []).includes(h.id);
                  return `
                    <button type="button" class="lan-chk-pill ${checked ? 'is-checked' : ''}" data-action="lan-toggle-draft-hotel" data-hid="${esc(h.id)}">
                      <span>${checked ? '✓' : '+'}</span>
                      <span>${esc(h.name)}</span>
                    </button>
                  `;
                }).join('') : '<span class="meta-caption">所选项目尚未配置酒店（留空即默认全部酒店可见）</span>'}
              </div>
            </div>
          ` : ''}

          <div class="lan-draft-sec">
            <div class="lan-draft-lbl">AI 助手权限（共用动作授权，日常执行，高危人工审核）</div>
            <div class="lan-perm-row">
              <span class="lan-perm-name">助手能力</span>
              <div class="lan-perm-seg">
                ${[['none', '关闭'], ['read', '只读问答'], ['propose', '执行授权业务']].map(([val, lbl]) => `
                  <button type="button" class="lan-seg-btn ${(draft.ai_access || 'read') === val ? 'is-active' : ''}" data-action="lan-set-draft-ai-access" data-val="${val}">${lbl}</button>
                `).join('')}
              </div>
            </div>
          </div>
          ` : ''}

          <div class="lan-draft-sec">
            <div class="lan-draft-lbl">日 Token 关注阈值（仅用于监控看板标黄提醒，0 = 仅统计，不限制正常使用）</div>
            <input type="number" min="0" step="1000" class="form-input mono" style="max-width:220px;" data-lan-draft="daily_token_warn" placeholder="0（如 50000）" value="${Number(draft.daily_token_warn || 0) || ''}" />
          </div>

          <div class="lan-draft-sec">
            <label class="lan-draft-lbl" for="daily-token-limit">日 Token 硬上限（北京时间重置；默认 200000，0 = 关闭）</label>
            <input id="daily-token-limit" type="number" min="0" step="1000" class="form-input mono" style="max-width:220px;" data-lan-draft="daily_token_limit" value="${Number(draft.daily_token_limit ?? 200000)}" />
            <div class="meta-caption">每次模型请求先预留额度；不足即停止。断流、失败或未返回用量时保守计入预留额度，次日重置。</div>
          </div>

          <div class="modal-actions-row">
            <button type="button" class="btn-secondary btn-xs" data-action="lan-cancel-account">取消</button>
            <button type="button" class="btn-primary btn-xs" data-action="lan-save-account">${icon('check')} <span>保存账号</span></button>
          </div>
        </div>
      ` : ''}

      <div class="lan-acc-list">
        ${accounts.length ? accounts.map((a) => {
          const projNames = (a.allowed_projects || []).map((pid) => projectMap[pid] || pid);
          const hotelIds = a.allowed_hotels || [];
          const p = a.permissions || {};
          const permSummary = ['overview', 'trips', 'rooms', 'transfers', 'meals']
            .filter((k) => p[k] && p[k] !== 'none')
            .map((k) => {
              const nm = { overview: '总览', trips: '航班', rooms: '分房', transfers: '接送机', meals: '用餐' }[k];
              return `${nm}:${PERM_TXT[p[k]] || p[k]}`;
            });
          const aiMap = { none: '关闭', read: '只读问答', propose: '问答+草案' };
          const aiLbl = a.role === 'admin' ? '全权（问答+草案）' : (aiMap[a.ai_access || 'read'] || '只读问答');
          const usageRow = (state.serverOps?.aiUsage?.by_account || []).find((u) => u.account_id === a.id);
          const warnLim = Number(a.daily_token_warn || 0);
          const todayTok = Number(usageRow?.today_tokens || 0);
          const totalTok = Number(usageRow?.total_tokens || 0);
          const isWarn = warnLim > 0 && todayTok >= warnLim;
          return `
            <div class="lan-acc-card ${a.enabled === false ? 'is-disabled' : ''}">
              <div class="lan-acc-main">
                <div class="lan-acc-title-row">
                  <strong>${esc(a.display_name || a.username)}</strong>
                  <span class="meta-caption mono">@${esc(a.username)}</span>
                  ${a.role === 'admin' ? '<span class="api-status-pill is-ok">管理员</span>' : ''}
                  ${a.enabled === false ? '<span class="lan-lock-pill">已停用</span>' : ''}
                  ${isWarn ? '<span class="lan-lock-pill" style="color:var(--warn,#f59e0b);border-color:rgba(245,158,11,0.45);">今日用量已达关注值</span>' : ''}
                </div>
                <div class="lan-acc-meta">日 AI 硬上限：${Number(a.daily_token_limit ?? 200000) > 0 ? Number(a.daily_token_limit ?? 200000).toLocaleString() : '关闭'}</div>
                <div class="lan-acc-meta">项目：${a.role === 'admin' ? '全部项目（管理员）' : projNames.length ? esc(projNames.join('、')) : '未分配'}</div>
                <div class="lan-acc-meta">权限：${a.role === 'admin' ? '全部板块及账号管理' : permSummary.length ? esc(permSummary.join(' · ')) : '全部隐藏'}${a.role !== 'admin' && hotelIds.length ? ` · 限定 ${hotelIds.length} 家酒店` : ''}</div>
                <div class="lan-acc-meta tabular">AI 助手：${esc(aiLbl)} · 今日 ${todayTok.toLocaleString()} tok${warnLim > 0 ? ` / 关注 ${warnLim.toLocaleString()}` : ''} · 累计 ${totalTok.toLocaleString()} tok</div>
              </div>
              <div class="lan-acc-ops">
                ${state.isStandaloneWeb && a.role !== 'admin' && a.enabled !== false ? `<button type="button" class="btn-ghost-xs" data-action="lan-preview-account" data-aid="${esc(a.id)}" title="在本机浏览器直接预览此账号看到的受限界面">预览</button>` : ''}
                <button type="button" class="btn-ghost-xs" data-action="lan-edit-account" data-aid="${esc(a.id)}">编辑</button>
                <button type="button" class="btn-ghost-xs" style="color:var(--danger,#ef4444);" data-action="lan-delete-account" data-aid="${esc(a.id)}">删除</button>
              </div>
            </div>
          `;
        }).join('') : '<div class="meta-caption" style="text-align:center;padding:12px 0;">尚未创建账号，点击右上角「新增账号」开始配置。</div>'}
      </div>
    </div>
  `;
}

function formatUptime(sec) {
  const s = Math.max(0, Number(sec || 0));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d}天 ${h}小时`;
  if (h > 0) return `${h}小时 ${m}分`;
  return `${m}分钟`;
}

function formatAuditTs(ts) {
  if (!ts) return '-';
  try {
    const d = new Date(Number(ts) * 1000);
    const pad = (n) => String(n).padStart(2, '0');
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  } catch { return '-'; }
}

function renderOpsAuditSettingsTab() {
  const ops = state.serverOps || { loading: false, error: '', metrics: null, events: [], total: 0 };
  const m = ops.metrics;
  const events = Array.isArray(ops.events) ? ops.events : [];
  return `
    <div class="ops-panel">
      <div class="lan-acc-head">
        <span class="lan-sec-title">服务端运行状态与最近操作审计</span>
        <button type="button" class="btn-secondary btn-xs" data-action="refresh-server-ops" ${ops.loading ? 'disabled' : ''}>${ops.loading ? icon('loader') : icon('refresh')} <span>${ops.loading ? '刷新中…' : '刷新'}</span></button>
      </div>
      ${ops.error ? `<div class="lan-login-err">${icon('alert')} <span>${esc(ops.error)}</span></div>` : ''}
      ${m ? `
        <div class="ops-kpi-grid">
          <div class="ops-kpi-card">
            <span class="ops-kpi-lbl">当前版本 / 运行时长</span>
            <strong class="ops-kpi-val tabular">${esc(m.version || '-')}</strong>
            <span class="ops-kpi-sub">已运行 ${esc(formatUptime(m.uptime_sec))}</span>
          </div>
          <div class="ops-kpi-card">
            <span class="ops-kpi-lbl">活跃并发连接</span>
            <strong class="ops-kpi-val tabular">${Number(m.active_requests || 0)} / ${Number(m.max_requests || 24)}</strong>
            <span class="ops-kpi-sub">满载自动 503 保护</span>
          </div>
          <div class="ops-kpi-card">
            <span class="ops-kpi-lbl">磁盘剩余 / 上传占用</span>
            <strong class="ops-kpi-val tabular">${(Number(m.disk_free_mb || 0) / 1024).toFixed(1)} GB</strong>
            <span class="ops-kpi-sub">附件已用 ${Number(m.uploads_mb || 0).toFixed(1)} MB</span>
          </div>
          <div class="ops-kpi-card">
            <span class="ops-kpi-lbl">今日 AI Token / 审计总量</span>
            <strong class="ops-kpi-val tabular">${Number(ops.aiUsage?.totals?.today_tokens ?? m.ai_today_tokens ?? 0).toLocaleString()}</strong>
            <span class="ops-kpi-sub">今日 ${Number(ops.aiUsage?.totals?.today_calls ?? m.ai_today_calls ?? 0)} 次 · 缓存命中 ${Number(ops.aiUsage?.totals?.today_cached || 0).toLocaleString()}</span>
          </div>
        </div>
      ` : `<div class="drw-empty">${ops.loading ? '正在加载服务端指标…' : '暂无指标数据，点击右上角刷新'}</div>`}
      ${ops.aiUsage ? `
        <div class="ops-audit-wrap" style="margin-top:4px;">
          <div class="lan-acc-head" style="margin-bottom:6px;">
            <span class="lan-sec-title">按账号 AI Token 用量监控（近 7 天 ${Number(ops.aiUsage.totals?.week_tokens || 0).toLocaleString()} · 累计 ${Number(ops.aiUsage.totals?.total_tokens || 0).toLocaleString()} tok）</span>
          </div>
          ${(ops.aiUsage.by_account || []).length > 0 ? `
            <div class="meta-caption">含进行中预留及未返回完整用量的保守估算；次数按上游模型请求统计，含上下文压缩。北京时间次日恢复日额度。</div>
            <table class="ops-audit-table">
              <thead><tr><th>账号</th><th>AI 权限</th><th>今日 Token</th><th>近 7 天</th><th>累计</th><th>关注阈值</th><th>日硬上限</th></tr></thead>
              <tbody>
                ${(ops.aiUsage.by_account || []).map((u) => {
                  const aiLbl = { none: '关闭', read: '只读问答', propose: '问答+草案' }[u.ai_access] || u.ai_access || '只读问答';
                  const warn = Number(u.daily_token_warn || 0);
                  return `
                    <tr>
                      <td>${esc(u.display_name || u.username)} <span class="meta-caption mono">@${esc(u.username)}</span></td>
                      <td>${esc(aiLbl)}</td>
                      <td class="tabular">${Number(u.today_tokens || 0).toLocaleString()}${u.today_calls ? ` <span class="meta-caption">(${u.today_calls}次)</span>` : ''}</td>
                      <td class="tabular">${Number(u.week_tokens || 0).toLocaleString()}</td>
                      <td class="tabular">${Number(u.total_tokens || 0).toLocaleString()}</td>
                      <td class="tabular">${warn > 0 ? `<span class="ops-badge ${u.warn_exceeded ? 'is-denied' : 'is-ok'}">${warn.toLocaleString()}${u.warn_exceeded ? ' · 已达' : ''}</span>` : '<span class="meta-caption">仅监控</span>'}</td>
                      <td class="tabular">${Number(u.daily_token_limit) > 0 ? Number(u.daily_token_limit).toLocaleString() : '关闭'}${u.limit_exceeded ? ' · 已达' : ''}</td>
                    </tr>
                  `;
                }).join('')}
              </tbody>
            </table>
          ` : '<div class="drw-empty">暂无 AI 用量记录</div>'}
        </div>
      ` : ''}
      <div class="ops-audit-wrap">
        ${events.length > 0 ? `
          <table class="ops-audit-table">
            <thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>状态</th><th>耗时</th></tr></thead>
            <tbody>
              ${events.map((ev) => `
                <tr>
                  <td class="tabular">${esc(formatAuditTs(ev.ts))}</td>
                  <td>${esc(ev.actor_name || ev.actor_id || '-')}</td>
                  <td class="mono">${esc(ev.action || '-')}</td>
                  <td><span class="ops-badge is-${esc(ev.status || 'ok')}">${esc(ev.status || 'ok')}</span></td>
                  <td class="tabular">${Number(ev.duration_ms || 0)}ms</td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        ` : `<div class="drw-empty">${ops.loading ? '正在读取审计日志…' : '暂无审计记录'}</div>`}
      </div>
    </div>
  `;
}

function renderProjectsSettingsTab() {
  const active = getProjects();
  const archived = getArchivedProjects();
  return `
    <div class="proj-mgmt-tab">
      <div class="proj-mgmt-head">
        <div>
          <h4 style="margin:0 0 4px;">活跃项目（${active.length}）</h4>
          <span class="meta-caption">新建项目、起止周期、关联表格与归档统一在此管理，不再占用侧边栏和业务看板空间。</span>
        </div>
        <button type="button" class="btn-primary btn-xs" data-action="open-new-project">
          ${icon('plus')} <span>新建项目</span>
        </button>
      </div>
      ${active.length === 0 ? `
        <div class="empty-hint" style="padding:16px 0;">暂无活跃项目，点击右上角「新建项目」开始。</div>
      ` : `
        <div class="proj-mgmt-list">
          ${active.map((pr) => `
            <div class="proj-mgmt-row">
              <div class="proj-mgmt-info">
                <strong>${esc(pr.title)}</strong>
                <span class="meta-caption">${pr.start_at || pr.due_at ? `${esc(pr.start_at || '')} ~ ${esc((pr.due_at || '').slice(0, 10))}` : '未设周期'}</span>
              </div>
              <div class="proj-mgmt-actions">
                <button type="button" class="btn-secondary btn-xs" data-action="admin-open-project-config" data-id="${esc(pr.id)}">配置</button>
                <button type="button" class="btn-ghost-xs" data-action="archive-project" data-id="${esc(pr.id)}">归档</button>
              </div>
            </div>
          `).join('')}
        </div>
      `}

      <div class="proj-mgmt-head" style="margin-top:16px;">
        <h4 style="margin:0;">已归档项目（${archived.length}）</h4>
      </div>
      ${archived.length === 0 ? `
        <div class="meta-caption" style="padding:8px 0;">暂无已归档项目。</div>
      ` : `
        <div class="proj-mgmt-list">
          ${archived.map((pr) => `
            <div class="proj-mgmt-row is-archived">
              <div class="proj-mgmt-info">
                <strong>${esc(pr.title)}</strong>
                <span class="meta-caption">已归档</span>
              </div>
              <div class="proj-mgmt-actions">
                <button type="button" class="btn-secondary btn-xs" data-action="restore-archived" data-id="${esc(pr.id)}">恢复</button>
              </div>
            </div>
          `).join('')}
        </div>
      `}
    </div>
  `;
}

function renderTripsConfigSettingsTab() {
  const projects = getProjects();
  const activeProj = getTask(state.activeProjectId) || projects[0] || null;
  const pid = activeProj?.id || '';
  const board = pid ? (state.logisticsBoards?.[pid] || null) : null;
  const colMap = { ...(board?.trip_column_map || {}), ...(pid ? (state.logisticsColMapDraft?.[pid] || {}) : {}) };
  const workerCfg = board?.worker_config || {
    worker_url: '',
    has_token: false,
    configured: false,
    train_worker_url: '',
    train_has_token: false,
    proxy_url: '',
    enable_12306: false,
    insecure_ssl: false,
    cache_count: 0,
  };
  const workerDraft = state.logisticsWorkerDraft || {
    worker_url: workerCfg.worker_url || '',
    worker_token: '',
    train_worker_url: workerCfg.train_worker_url || '',
    train_worker_token: '',
    proxy_url: workerCfg.proxy_url ?? '',
    enable_12306: Boolean(workerCfg.enable_12306),
    insecure_ssl: Boolean(workerCfg.insecure_ssl),
  };
  const isSyncing = Boolean(state.logisticsSyncingAll || state.logisticsApplyingTemplates);

  return `
    <div class="ops-panel" style="display:flex;flex-direction:column;gap:16px;">
      <div style="display:flex;flex-direction:column;gap:8px;">
        <div class="lan-acc-head">
          <span class="lan-sec-title">航班 / 12306 查询接口 (Worker)</span>
          <span class="api-status-pill ${workerCfg.configured ? 'is-ok' : 'is-warn'}">${workerCfg.configured ? `已就绪 · 缓存 ${workerCfg.cache_count || 0} 条` : '未配置'}</span>
        </div>
        <div class="lg-worker-fields">
          <label>
            <span>航班 Worker 地址</span>
            <input type="text" class="rm2-input" data-worker-field="worker_url" value="${esc(workerDraft.worker_url || '')}" placeholder="https://flight-lookup.xxx.workers.dev" />
          </label>
          <label>
            <span>航班密钥（AUTH_TOKEN，${state.serverMode ? '仅存服务器' : '仅存本机'}）</span>
            <input type="password" class="rm2-input" data-worker-field="worker_token" value="${esc(workerDraft.worker_token || '')}" placeholder="${workerCfg.has_token ? '已保存（留空保持不变）' : '填写 AUTH_TOKEN'}" />
          </label>
          <label>
            <span>12306 火车 Worker 地址</span>
            <input type="text" class="rm2-input" data-worker-field="train_worker_url" value="${esc(workerDraft.train_worker_url || '')}" placeholder="填写火车查询服务地址" />
          </label>
          <label>
            <span>12306 密钥（选填，留空保持不变）</span>
            <input type="password" class="rm2-input" data-worker-field="train_worker_token" value="${esc(workerDraft.train_worker_token || '')}" placeholder="${workerCfg.train_has_token ? '已保存（留空保持不变）' : '若 Worker 配了 AUTH_TOKEN 则填写'}" />
          </label>
          <label>
            <span>${state.serverMode ? '服务端代理' : '本地代理'}（留空直连）</span>
            <input type="text" class="rm2-input tabular" data-worker-field="proxy_url" value="${esc(workerDraft.proxy_url ?? '')}" placeholder="http://127.0.0.1:10808" />
          </label>
          <label class="lg-worker-check">
            <input type="checkbox" data-worker-field="insecure_ssl" ${workerDraft.insecure_ssl ? 'checked' : ''} />
            <span>兼容代理（跳过 SSL 证书校验）</span>
          </label>
        </div>
        <div class="modal-actions-row">
          <button type="button" class="btn-secondary btn-xs" data-action="test-worker-config" data-kind="flight" data-id="${esc(pid)}">测航班</button>
          <button type="button" class="btn-secondary btn-xs" data-action="test-worker-config" data-kind="train" data-id="${esc(pid)}">测12306</button>
          <button type="button" class="btn-primary btn-xs" data-action="save-worker-config" data-id="${esc(pid)}">${icon('check')} <span>保存接口</span></button>
        </div>
      </div>

      ${activeProj ? `
        <div style="display:flex;flex-direction:column;gap:8px;padding-top:12px;border-top:1px solid var(--hairline);">
          <div class="lan-acc-head">
            <span class="lan-sec-title">原表列映射 · ${esc(activeProj.title)}</span>
            <span class="meta-caption">只读原表，留空则按表头自动识别</span>
          </div>
          <div class="lg-colmap-grid">
            <label><span>去程时间列</span><input type="text" maxlength="3" class="rm2-input tabular" data-colmap-key="arr_time_col" data-id="${esc(pid)}" value="${esc(colMap.arr_time_col || '')}" placeholder="如 T" /></label>
            <label><span>去程航班列</span><input type="text" maxlength="3" class="rm2-input tabular" data-colmap-key="arr_no_col" data-id="${esc(pid)}" value="${esc(colMap.arr_no_col || '')}" placeholder="如 U" /></label>
            <label><span>返程时间列</span><input type="text" maxlength="3" class="rm2-input tabular" data-colmap-key="dep_time_col" data-id="${esc(pid)}" value="${esc(colMap.dep_time_col || '')}" placeholder="如 V" /></label>
            <label><span>返程航班列</span><input type="text" maxlength="3" class="rm2-input tabular" data-colmap-key="dep_no_col" data-id="${esc(pid)}" value="${esc(colMap.dep_no_col || '')}" placeholder="如 W" /></label>
            <label><span>备注列</span><input type="text" maxlength="3" class="rm2-input tabular" data-colmap-key="remark_col" data-id="${esc(pid)}" value="${esc(colMap.remark_col || '')}" placeholder="如 Y" /></label>
          </div>
          <div class="modal-actions-row">
            <button type="button" class="btn-primary btn-xs" ${isSyncing ? 'disabled' : ''} data-action="sync-trips-all" data-id="${esc(pid)}">${isSyncing ? icon('loader') : icon('refresh')} <span>保存并同步行程</span></button>
          </div>
        </div>
      ` : '<div class="meta-caption">暂无活跃项目，创建项目后可配置原表列映射。</div>'}
    </div>
  `;
}

export function renderSettingsModal() {
  const sf = state.settingsForm;
  const po = state.promptOptimizer || {};
  const tr = sf.testResult;
  const tab = state.settingsModalTab || 'general';
  const apiReady = Boolean(String(po.base_url || '').trim() && po.has_api_key);
  const fbReady = Boolean(String(po.fallback_base_url || '').trim() && po.has_fallback_api_key);
  const cs = po.circuit_status || {};
  const pCirc = cs.primary || {};
  const fCirc = cs.fallback || {};
  const pOpen = pCirc.state === 'open' && Number(pCirc.remaining_seconds || 0) > 0;
  const fOpen = fCirc.state === 'open' && Number(fCirc.remaining_seconds || 0) > 0;
  const fbTr = sf.fallbackTestResult;
  const wsTr = sf.webSearchTestResult;
  const wsMode = sf.web_search_mode || po.web_search_mode || 'auto';
  const wsReady = wsMode !== 'off' && (
    (wsMode === 'tavily' && po.has_tavily_api_key)
    || (wsMode === 'searxng' && Boolean(String(po.searxng_url || '').trim()))
    || (wsMode === 'auto' && (po.has_tavily_api_key || Boolean(String(po.searxng_url || '').trim())))
  );
  const wsBadge = wsMode === 'off'
    ? '已关闭'
    : (po.has_tavily_api_key && po.searxng_url
      ? 'Tavily + SearXNG 双引擎就绪'
      : (po.has_tavily_api_key ? 'Tavily 就绪' : (po.searxng_url ? 'SearXNG 就绪' : '未配置')));
  const pbCount = (state.playbooks || []).length;
  const tplCount = (state.templates || []).length;

  return `
    <div class="modal-backdrop" data-action="close-modal"></div>
    <div class="modal-card ${tab === 'accounts' || tab === 'ops' || tab === 'projects' || tab === 'trips' ? 'modal-card-wide' : ''}" role="dialog" aria-label="管理员配置">
      <div class="modal-head">
        <div class="lan-settings-head">
          <h3>管理员配置</h3>
          <div class="lan-settings-tabs">
            <button type="button" class="lan-stab ${tab === 'general' ? 'is-active' : ''}" data-action="settings-tab" data-tab="general">模型与常规</button>
            <button type="button" class="lan-stab ${tab === 'projects' ? 'is-active' : ''}" data-action="settings-tab" data-tab="projects">项目管理</button>
            <button type="button" class="lan-stab ${tab === 'trips' ? 'is-active' : ''}" data-action="settings-tab" data-tab="trips">行程接口</button>
            <button type="button" class="lan-stab ${tab === 'accounts' ? 'is-active' : ''}" data-action="settings-tab" data-tab="accounts">账号与权限</button>
            ${state.isStandaloneWeb ? `<button type="button" class="lan-stab ${tab === 'ops' ? 'is-active' : ''}" data-action="settings-tab" data-tab="ops">运行与审计</button>` : ''}
          </div>
        </div>
        <button type="button" class="icon-btn-sm" data-action="close-modal">${icon('close')}</button>
      </div>
      <div class="modal-body" style="display:flex;flex-direction:column;gap:12px;">
        ${tab === 'projects' ? renderProjectsSettingsTab() : tab === 'trips' ? renderTripsConfigSettingsTab() : tab === 'accounts' ? renderAccountSettingsTab() : tab === 'ops' ? renderOpsAuditSettingsTab() : `
        <div class="prop-list">
          <div class="prop-row">
            <span class="prop-key">主线路状态</span>
            <div class="prop-val" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <span class="api-status-pill ${pOpen ? 'is-warn' : (apiReady ? 'is-ok' : 'is-warn')}">${pOpen ? `熔断中 · 剩余 ${pCirc.remaining_minutes || 1} 分钟（已切备用）` : (apiReady ? `已就绪 · ${esc(po.masked_api_key || 'Key 已保存')}` : (po.base_url ? '缺少 API Key（请粘贴并保存）' : '未配置'))}</span>
              ${pOpen ? `<button type="button" class="btn-secondary btn-xs" data-action="probe-llm-failover" data-slot="primary" ${sf.probing ? 'disabled' : ''}>${sf.probing ? icon('loader') : icon('rotateCcw')} <span>立即探测恢复</span></button>` : ''}
            </div>
          </div>
          <div class="prop-row">
            <span class="prop-key">API URL</span>
            <div class="prop-val" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
              <input type="text" class="prop-ghost-input mono" style="flex:1;min-width:180px;" data-set-field="base_url" autocomplete="off" placeholder="https://api.siliconflow.cn/v1" value="${esc(sf.base_url)}" />
              <button type="button" class="btn-ghost-xs" data-action="apply-llm-preset" data-preset="siliconflow">硅基流动</button>
              <button type="button" class="btn-ghost-xs" data-action="apply-llm-preset" data-preset="deepseek">DeepSeek</button>
            </div>
          </div>
          <div class="prop-row">
            <span class="prop-key">API Key</span>
            <div class="prop-val">
              <input type="password" class="prop-ghost-input mono" data-set-field="api_key" autocomplete="new-password" placeholder="${po.has_api_key ? esc(`已保存 (${po.masked_api_key})`) : '粘贴 sk-... 密钥后点下方保存'}" value="${esc(sf.api_key)}" />
            </div>
          </div>
          <div class="prop-row">
            <span class="prop-key">主模型</span>
            <div class="prop-val">
              <input type="text" class="prop-ghost-input mono" data-set-field="model" placeholder="deepseek-chat / Qwen/Qwen2.5-72B-Instruct" value="${esc(sf.model)}" />
            </div>
          </div>
          <div class="prop-row">
            <span class="prop-key">快模型</span>
            <div class="prop-val">
              <input type="text" class="prop-ghost-input mono" data-set-field="fast_model" placeholder="可选，用于快速问答与长对话摘要压缩（留空沿用主模型）" value="${esc(sf.fast_model || '')}" />
            </div>
          </div>
          <div class="prop-row">
            <span class="prop-key">工具步数上限</span>
            <div class="prop-val" style="display:flex;align-items:center;gap:8px;">
              <input type="number" min="1" max="100" class="prop-ghost-input mono" style="max-width:90px;" data-set-field="max_tool_steps" value="${Number(sf.max_tool_steps || 30)}" />
              <span class="meta-caption">单轮防死循环护栏（默认 30 步，最高 100 步）</span>
            </div>
          </div>
        </div>

        <details class="cfg-details" ${sf.fallback_enabled || fbReady ? 'open' : ''}>
          <summary>
            <span>备用 API（故障熔断自动切换 · 互为备用）</span>
            <span class="meta-caption">${sf.fallback_enabled ? (fOpen ? `备用熔断中 · 剩 ${fCirc.remaining_minutes || 1}m` : (fbReady ? '已启用并就绪' : '已启用 · 待填 Key')) : '未启用'}</span>
          </summary>
          <div class="prop-list" style="margin-top:8px;">
            <div class="prop-row">
              <span class="prop-key">故障转移</span>
              <div class="prop-val" style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;">
                <label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;font-size:12.5px;">
                  <input type="checkbox" data-set-field="fallback_enabled" ${sf.fallback_enabled ? 'checked' : ''} />
                  <span>主线路熔断时自动切备用并继续任务</span>
                </label>
                <span style="display:inline-flex;align-items:center;gap:5px;font-size:12px;color:var(--text-2);">
                  <span>熔断冷却</span>
                  <input type="number" min="1" max="1440" class="prop-ghost-input mono" style="width:62px;" data-set-field="failover_cooldown_minutes" value="${Number(sf.failover_cooldown_minutes || 20)}" />
                  <span>分钟后自动探活切回</span>
                </span>
              </div>
            </div>
            <div class="prop-row">
              <span class="prop-key">备用状态</span>
              <div class="prop-val" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                <span class="api-status-pill ${fOpen ? 'is-warn' : (fbReady ? 'is-ok' : 'is-warn')}">${fOpen ? `熔断中 · 剩余 ${fCirc.remaining_minutes || 1} 分钟` : (fbReady ? `已就绪 · ${esc(po.masked_fallback_api_key || 'Key 已保存')}` : (po.fallback_base_url ? '缺少备用 API Key' : '未配置'))}</span>
                ${fOpen ? `<button type="button" class="btn-secondary btn-xs" data-action="probe-llm-failover" data-slot="fallback" ${sf.probing ? 'disabled' : ''}>${sf.probing ? icon('loader') : icon('rotateCcw')} <span>立即探测</span></button>` : ''}
              </div>
            </div>
            <div class="prop-row">
              <span class="prop-key">备用 URL</span>
              <div class="prop-val" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <input type="text" class="prop-ghost-input mono" style="flex:1;min-width:180px;" data-set-field="fallback_base_url" autocomplete="off" placeholder="https://api.deepseek.com/v1" value="${esc(sf.fallback_base_url || '')}" />
                <button type="button" class="btn-ghost-xs" data-action="apply-llm-preset" data-preset="siliconflow" data-slot="fallback">硅基流动</button>
                <button type="button" class="btn-ghost-xs" data-action="apply-llm-preset" data-preset="deepseek" data-slot="fallback">DeepSeek</button>
              </div>
            </div>
            <div class="prop-row">
              <span class="prop-key">备用 Key</span>
              <div class="prop-val">
                <input type="password" class="prop-ghost-input mono" data-set-field="fallback_api_key" autocomplete="new-password" placeholder="${po.has_fallback_api_key ? esc(`已保存 (${po.masked_fallback_api_key})`) : '粘贴备用 sk-... 密钥后点保存'}" value="${esc(sf.fallback_api_key || '')}" />
              </div>
            </div>
            <div class="prop-row">
              <span class="prop-key">备用主模型</span>
              <div class="prop-val">
                <input type="text" class="prop-ghost-input mono" data-set-field="fallback_model" placeholder="留空沿用主模型，如 deepseek-chat" value="${esc(sf.fallback_model || '')}" />
              </div>
            </div>
            <div class="prop-row">
              <span class="prop-key">备用快模型</span>
              <div class="prop-val">
                <input type="text" class="prop-ghost-input mono" data-set-field="fallback_fast_model" placeholder="可选（留空沿用备用主模型）" value="${esc(sf.fallback_fast_model || '')}" />
              </div>
            </div>
            <div class="prop-row">
              <span class="prop-key">备用连通性</span>
              <div class="prop-val" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                <button type="button" class="btn-secondary btn-xs" data-action="test-optimizer-conn" data-slot="fallback" ${sf.testingFallback ? 'disabled' : ''}>${sf.testingFallback ? icon('loader') : icon('radio')} <span>测试备用线路</span></button>
                ${fbTr ? `<span class="meta-caption" style="color:${fbTr.ok ? 'var(--ok, #4ade80)' : 'var(--err, #f87171)'};">${fbTr.ok ? `连通成功 · ${fbTr.latency_ms} ms` : esc(fbTr.error)}</span>` : ''}
              </div>
            </div>
          </div>
        </details>

        <details class="cfg-details" open>
          <summary>
            <span>联网搜索（Tavily 优先 + 自建 SearXNG 自动兜底）</span>
            <span class="meta-caption">${esc(wsBadge)}</span>
          </summary>
          <div class="prop-list" style="margin-top:8px;">
            <div class="prop-row">
              <span class="prop-key">搜索模式</span>
              <div class="prop-val" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                <select class="prop-ghost-input" style="max-width:280px;" data-set-field="web_search_mode">
                  <option value="auto" ${wsMode === 'auto' ? 'selected' : ''}>自动（Tavily 优先，失败自动切 SearXNG）</option>
                  <option value="tavily" ${wsMode === 'tavily' ? 'selected' : ''}>仅 Tavily</option>
                  <option value="searxng" ${wsMode === 'searxng' ? 'selected' : ''}>仅自建 SearXNG</option>
                  <option value="off" ${wsMode === 'off' ? 'selected' : ''}>关闭联网搜索</option>
                </select>
                <span class="api-status-pill ${wsReady ? 'is-ok' : 'is-warn'}">${esc(wsBadge)}</span>
              </div>
            </div>
            <div class="prop-row">
              <span class="prop-key">Tavily Key</span>
              <div class="prop-val" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <input type="password" class="prop-ghost-input mono" style="flex:1;min-width:180px;" data-set-field="tavily_api_key" autocomplete="new-password" placeholder="${po.has_tavily_api_key ? esc(`已保存 (${po.masked_tavily_api_key})`) : '可选：粘贴 tvly-... 密钥（免费 1000 次/月）'}" value="${esc(sf.tavily_api_key || '')}" />
                <a class="btn-ghost-xs" href="https://app.tavily.com/" target="_blank" rel="noopener noreferrer" style="text-decoration:none;">申请 Key ↗</a>
              </div>
            </div>
            <div class="prop-row">
              <span class="prop-key">SearXNG 地址</span>
              <div class="prop-val">
                <input type="text" class="prop-ghost-input mono" data-set-field="searxng_url" autocomplete="off" placeholder="http://127.0.0.1:8888" value="${esc(sf.searxng_url ?? po.searxng_url ?? 'http://127.0.0.1:8888')}" />
              </div>
            </div>
            <div class="prop-row">
              <span class="prop-key">连通性</span>
              <div class="prop-val" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                <button type="button" class="btn-secondary btn-xs" data-action="test-web-search-conn" ${sf.testingWebSearch ? 'disabled' : ''}>${sf.testingWebSearch ? icon('loader') : icon('radio')} <span>测试联网搜索</span></button>
                ${wsTr ? (() => {
                  const d = wsTr.details || {};
                  const parts = [];
                  if (d.tavily) parts.push(d.tavily.ok ? `Tavily OK (${d.tavily.latency_ms}ms/${d.tavily.count}条)` : (d.tavily.skipped ? 'Tavily 未填 Key' : `Tavily 失败: ${d.tavily.error}`));
                  if (d.searxng) parts.push(d.searxng.ok ? `SearXNG OK (${d.searxng.latency_ms}ms/${d.searxng.count}条)` : (d.searxng.skipped ? 'SearXNG 未配置' : `SearXNG 失败: ${d.searxng.error}`));
                  const txt = parts.length ? parts.join(' ｜ ') : (wsTr.error || '测试完成');
                  return `<span class="meta-caption" style="color:${wsTr.ok ? 'var(--ok, #4ade80)' : 'var(--err, #f87171)'};">${esc(txt)}</span>`;
                })() : ''}
              </div>
            </div>
          </div>
        </details>

        <details class="cfg-details" ${sf.agentEvalOpen ? 'open' : ''}>
          <summary>
            <span>Agent 运行体检与日志导出（近 7 天）</span>
            <span class="meta-caption">${sf.agentEval ? `通过率 ${Math.round((sf.agentEval.pass_rate || 0) * 100)}% · ${sf.agentEval.total_turns || 0} 轮` : '按需加载'}</span>
          </summary>
          <div class="drw-sec" style="gap:8px;">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <button type="button" class="btn-secondary btn-xs" data-action="refresh-agent-eval" ${sf.agentEvalLoading ? 'disabled' : ''}>${sf.agentEvalLoading ? icon('loader') : icon('rotateCcw')} <span>刷新近 7 天体检</span></button>
              <button type="button" class="btn-secondary btn-xs" data-action="export-agent-traces">${icon('download')} <span>导出 JSONL 诊断日志</span></button>
            </div>
            ${sf.agentEvalError ? `<div class="meta-caption" style="color:var(--err, #f87171);">${esc(sf.agentEvalError)}</div>` : ''}
            ${sf.agentEval ? `
              <div class="prop-list" style="margin-top:4px;">
                <div class="prop-row">
                  <span class="prop-key">运行概览</span>
                  <div class="prop-val">
                    <span class="meta-caption" style="color:var(--text-1);">共 ${Number(sf.agentEval.total_turns || 0)} 轮 · 通过 ${Number(sf.agentEval.passed_turns || 0)} 轮 (${Math.round((sf.agentEval.pass_rate || 0) * 100)}%) · 均步 ${Number(sf.agentEval.avg_tools || 0)} · 均耗 ${Number(sf.agentEval.avg_latency_ms || 0)}ms · 缓存命中 ${Math.round((sf.agentEval.cache_hit_rate || 0) * 100)}%</span>
                  </div>
                </div>
                ${(sf.agentEval.failure_buckets || []).length ? `
                  <div class="prop-row">
                    <span class="prop-key">异常分布</span>
                    <div class="prop-val">
                      <span class="meta-caption" style="color:var(--warn, #fbbf24);">${sf.agentEval.failure_buckets.slice(0, 5).map(b => `${esc(b.issue)}(${Number(b.count || 0)})`).join(' · ')}</span>
                    </div>
                  </div>
                ` : ''}
                ${(sf.agentEval.suggestions || []).length ? `
                  <div class="prop-row">
                    <span class="prop-key">优化建议</span>
                    <div class="prop-val">
                      <span class="meta-caption" style="color:var(--text-2);">${esc(sf.agentEval.suggestions[0])}</span>
                    </div>
                  </div>
                ` : ''}
              </div>
            ` : '<div class="meta-caption" style="color:var(--text-3);">点击「刷新近 7 天体检」查看工具步数、缓存命中率与潜在异常；可随时导出已脱敏 JSONL 日志做离线评估。</div>'}
          </div>
        </details>

        <div class="prop-list">
          <div class="prop-row">
            <span class="prop-key">路径策略</span>
            <div class="prop-val">
              <span class="meta-caption" style="color:var(--text-2);">${state.isStandaloneWeb ? '上传副本保存在服务器；导出文件通过浏览器下载' : 'Desktop → 原地 · WeChat/外部 → 副本（支持单文件点击切换）'}</span>
            </div>
          </div>
          <div class="prop-row">
            <span class="prop-key">系统提醒</span>
            <div class="prop-val">
              <span class="body-text" style="flex:1;">${state.isStandaloneWeb ? '浏览器通知（页面打开时）' : 'Windows 右下角弹窗通知'}</span>
              <button type="button" class="btn-secondary btn-xs" data-action="test-reminder-toast">${icon('bell')} <span>测试</span></button>
            </div>
          </div>
          <div class="prop-row">
            <span class="prop-key">扩展工具</span>
            <div class="prop-val" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
              <button type="button" class="btn-secondary btn-xs" data-action="open-modal" data-modal="playbooks">${icon('sparkles')} <span>技能库 (${pbCount})</span></button>
              <button type="button" class="btn-secondary btn-xs" data-action="open-modal" data-modal="automation">${icon('zap')} <span>自动化</span></button>
              <button type="button" class="btn-secondary btn-xs" data-action="open-modal" data-modal="templates">${icon('sliders')} <span>短词模板 (${tplCount})</span></button>
            </div>
          </div>
        </div>

        <details class="cfg-details" ${sf.show_sys_prompt ? 'open' : ''}>
          <summary><span>高级：提示词优化规则 (System Prompt)</span><span class="meta-caption">${po.system_prompt ? '自定义' : '默认'}</span></summary>
          <div class="drw-sec">
            <textarea rows="4" class="form-textarea" data-set-field="system_prompt">${esc(sf.system_prompt)}</textarea>
            <div><button type="button" class="btn-secondary btn-xs" data-action="reset-opt-sys-prompt">${icon('rotateCcw')} <span>重置</span></button></div>
          </div>
        </details>

        ${tr ? `
          <div class="test-result-box ${tr.ok ? 'ok' : 'err'}">
            ${tr.ok ? `${icon('check')} <span>连通成功 · ${tr.latency_ms} ms</span>` : `${icon('alert')} <span>${esc(tr.error)}</span>`}
          </div>
        ` : ''}

        <div class="modal-actions-row">
          <button type="button" class="btn-secondary" data-action="test-optimizer-conn" data-slot="primary" ${sf.testing ? 'disabled' : ''}>${sf.testing ? icon('loader') : icon('radio')} <span>测试主线路</span></button>
          <button type="button" class="btn-primary" data-action="save-optimizer-settings">${icon('check')} <span>保存</span></button>
        </div>
        `}
      </div>
    </div>
  `;
}



export function renderTemplatesModal() {
  const tf = state.tplForm;
  const list = state.templates || [];
  const formOpen = Boolean(state.tplFormOpen || tf.id);
  return `
    <div class="modal-backdrop" data-action="close-modal"></div>
    <div class="modal-card" role="dialog" aria-label="短词指令模板">
      <div class="modal-head">
        <h3>短词指令模板 <span class="meta-caption">${list.length}</span></h3>
        <div style="display:flex;align-items:center;gap:4px;">
          <button type="button" class="icon-btn-sm" data-action="toggle-tpl-form" data-tip="新增模板">${icon('plus')}</button>
          <button type="button" class="icon-btn-sm" data-action="close-modal">${icon('close')}</button>
        </div>
      </div>
      <div class="modal-body" style="display:flex;flex-direction:column;gap:12px;">
        ${formOpen ? `
          <div class="drw-sec" style="padding-bottom:12px;border-bottom:1px solid var(--hairline);">
            <input type="text" class="prop-title-input" style="font-size:14px;" data-tpl-field="name" placeholder="胶囊短词名称（2~4字，如：对账）" value="${esc(tf.name)}" />
            <textarea rows="3" class="form-textarea" data-tpl-field="content" placeholder="点击胶囊后自动填入的标准指令正文…">${esc(tf.content)}</textarea>
            <div class="modal-actions-row" style="margin-top:4px;">
              <button type="button" class="btn-secondary btn-xs" data-action="reset-template-form">取消</button>
              <button type="button" class="btn-primary btn-xs" data-action="save-template">${icon('check')} <span>保存</span></button>
            </div>
          </div>
        ` : ''}

        <div>
          ${list.map((tpl) => `
            <div class="flat-modal-row">
              <div class="tpl-manage-info">
                <strong>${esc(tpl.name)}</strong>
                <span>${esc(tpl.content)}</span>
              </div>
              <div class="tpl-manage-btns">
                <button type="button" class="icon-btn-sm" data-action="edit-template" data-id="${esc(tpl.id)}" data-tip="编辑">${icon('edit')}</button>
                <button type="button" class="icon-btn-sm danger" data-action="delete-template" data-id="${esc(tpl.id)}" data-tip="删除">${icon('trash')}</button>
              </div>
            </div>
          `).join('')}
        </div>
      </div>
    </div>
  `;
}



export function renderPlaybooksModal() {
  const pf = state.pbForm;
  const list = state.playbooks || [];
  const formOpen = Boolean(state.pbFormOpen || state.editingPlaybookId);
  return `
    <div class="modal-backdrop" data-action="close-modal"></div>
    <div class="modal-card modal-lg" role="dialog" aria-label="经验规范池">
      <div class="modal-head">
        <h3>经验规范池 <span class="meta-caption">${list.length}</span></h3>
        <div style="display:flex;align-items:center;gap:6px;">
          <button type="button" class="btn-secondary btn-xs" data-action="copy-distill" data-tip="复制会话蒸馏指令">${icon('sparkles')} <span>蒸馏</span></button>
          <button type="button" class="icon-btn-sm" data-action="toggle-pb-form" data-tip="新增经验规范">${icon('plus')}</button>
          <button type="button" class="icon-btn-sm" data-action="close-modal">${icon('close')}</button>
        </div>
      </div>
      <div class="modal-body" style="display:flex;flex-direction:column;gap:12px;">
        ${formOpen ? `
          <div class="drw-sec" style="padding-bottom:12px;border-bottom:1px solid var(--hairline);">
            <input type="text" class="prop-title-input" style="font-size:14px;" data-pb-field="name" placeholder="经验规范名称…" value="${esc(pf.name)}" />
            ${state.isStandaloneWeb ? `<label class="btn-secondary btn-xs">上传母版文件<input type="file" hidden data-cloud-upload="template" /></label><span class="meta-caption">${esc(baseName(pf.template_path) || '尚未上传母版')} · 上传后保存规范</span>` : `<input type="text" class="form-input mono" data-pb-field="template_path" placeholder="母版文件或目录绝对路径" value="${esc(pf.template_path)}" />`}
            <textarea rows="2" class="form-textarea" data-pb-field="guardrail" placeholder="红线保护（严禁修改的公式、结构等）">${esc(pf.guardrail)}</textarea>
            <textarea rows="3" class="form-textarea" data-pb-field="steps" placeholder="标准操作步骤（每行一步）">${esc(pf.steps)}</textarea>
            <div class="modal-actions-row" style="margin-top:4px;">
              <button type="button" class="btn-secondary btn-xs" data-action="reset-playbook-form">取消</button>
              <button type="button" class="btn-primary btn-xs" data-action="save-playbook">${icon('check')} <span>保存</span></button>
            </div>
          </div>
        ` : ''}

        <div>
          ${list.length > 0 ? list.map((pb) => {
            const confirming = state.confirmDeletePbId === pb.id;
            return `
              <div class="flat-modal-row">
                <div class="tpl-manage-info">
                  <strong>${esc(pb.name)}</strong>
                  <span>${esc(pb.guardrail || pb.template_path || '暂无摘要')}</span>
                </div>
                <div class="tpl-manage-btns">
                  <button type="button" class="icon-btn-sm" data-action="edit-playbook" data-id="${esc(pb.id)}" data-tip="编辑">${icon('edit')}</button>
                  ${confirming
                    ? `<button type="button" class="btn-danger btn-xs" data-action="confirm-delete-playbook" data-id="${esc(pb.id)}">确认</button>`
                    : `<button type="button" class="icon-btn-sm danger" data-action="ask-delete-playbook" data-id="${esc(pb.id)}" data-tip="删除">${icon('trash')}</button>`}
                </div>
              </div>
            `;
          }).join('') : `<div class="meta-caption">暂无经验规范</div>`}
        </div>
      </div>
    </div>
  `;
}


export function renderArchiveModal() {
  const tab = state.archiveTab || 'quick';
  const archivedQuick = getArchivedQuickTasks();
  const archivedProj = getArchivedProjects();
  const list = tab === 'project' ? archivedProj : archivedQuick;

  return `
    <div class="modal-backdrop" data-action="close-modal"></div>
    <div class="modal-card modal-lg" role="dialog" aria-label="历史归档库">
      <div class="modal-head">
        <h3>历史归档库</h3>
        <button type="button" class="icon-btn-sm" data-action="close-modal">${icon('close')}</button>
      </div>
      <div class="modal-body">
        <div class="seg-switch ${tab === 'project' ? 'is-right' : ''}" style="margin-bottom:12px;">
          <span class="seg-thumb"></span>
          <button type="button" class="seg-btn ${tab === 'quick' ? 'active' : ''}" data-action="set-archive-tab" data-tab="quick">
            已验收快捷任务 <span class="tabular">${archivedQuick.length}</span>
          </button>
          <button type="button" class="seg-btn ${tab === 'project' ? 'active' : ''}" data-action="set-archive-tab" data-tab="project">
            已归档项目 <span class="tabular">${archivedProj.length}</span>
          </button>
        </div>

        <div class="tpl-manage-list">
          ${list.length > 0 ? list.map((t) => `
            <div class="flat-modal-row">
              <div class="tpl-manage-info">
                <strong>${esc(t.title)}</strong>
                <span>${esc(t.ai_summary || (t.completed_at || '').slice(0, 10) || '已归档')}</span>
              </div>
              <div class="tpl-manage-btns">
                ${(t.artifacts || [])[0] ? `
                  <button type="button" class="btn-secondary btn-xs" data-action="open-local-path" data-path="${esc(t.artifacts[0].path)}">
                    ${icon('external')} <span>打开</span>
                  </button>
                ` : ''}
                <button type="button" class="btn-secondary btn-xs" data-action="restore-archived" data-id="${esc(t.id)}">
                  ${icon('rotateCcw')} <span>恢复</span>
                </button>
                <button type="button" class="icon-btn-sm danger" data-action="delete-task" data-id="${esc(t.id)}" data-tip="彻底删除">
                  ${icon('trash')}
                </button>
              </div>
            </div>
          `).join('') : `<div class="drw-empty">暂无归档记录</div>`}
        </div>
      </div>
    </div>
  `;
}


export function renderNewProjectModal() {
  const f = state.newProjectForm;
  const previewName = renderRenamePreviewLocal(f.rename_template, f.title);
  return `
    <div class="modal-backdrop" data-action="close-modal"></div>
    <div class="modal-card" role="dialog" aria-label="新建长期项目">
      <div class="modal-head">
        <span class="meta-caption">新建长期项目</span>
        <button type="button" class="icon-btn-sm" data-action="close-modal">${icon('close')}</button>
      </div>
      <div class="modal-body" style="display:flex;flex-direction:column;gap:12px;">
        <input type="text" class="prop-title-input" data-np-field="title" placeholder="项目名称，例如：12月公益三部考勤汇总" value="${esc(f.title)}" />

        <div class="prop-list">
          <div class="prop-row">
            <span class="prop-key">起止周期</span>
            <div class="prop-val">
              <div class="prop-date-range">
                <input type="date" class="prop-date-input" data-np-field="start_at" value="${esc(f.start_at)}" />
                <span class="meta-caption">→</span>
                <input type="date" class="prop-date-input" data-np-field="due_at" value="${esc(f.due_at)}" />
              </div>
            </div>
          </div>
          <div class="prop-row">
            <span class="prop-key">工作目录</span>
            <div class="prop-val">
              ${state.serverMode ? '<span class="meta-caption">自动保存在服务器；创建后在项目设置中上传主表和参考表</span>' : `<input type="text" class="prop-ghost-input mono" data-np-field="workspace_dir" placeholder="可选，本地目录绝对路径…" value="${esc(f.workspace_dir)}" />`}
            </div>
          </div>
          <div class="prop-row">
            <span class="prop-key">专属会话</span>
            <div class="prop-val">
              <input type="text" class="prop-ghost-input" data-np-field="session_label" placeholder="可选，例如：考勤汇总专席" value="${esc(f.session_label)}" />
            </div>
          </div>
          <div class="prop-row">
            <span class="prop-key">经验规范</span>
            <div class="prop-val">
              <select class="prop-ghost-select" data-np-field="playbook_id">
                <option value="">（不绑定，沿用会话上下文）</option>
                ${(state.playbooks || []).map((pb) => `<option value="${esc(pb.id)}" ${f.playbook_id === pb.id ? 'selected' : ''}>${esc(pb.name)}</option>`).join('')}
              </select>
            </div>
          </div>
        </div>

        <details class="cfg-details">
          <summary><span>高级规则：分表自动重命名</span><span class="meta-caption">${f.auto_rename_enabled ? '已开启' : '默认关闭'}</span></summary>
          <div class="drw-sec">
            <label class="switch-row">
              <input type="checkbox" data-np-field="auto_rename_enabled" ${f.auto_rename_enabled ? 'checked' : ''} />
              <span>拖入分表时自动识别字段重命名</span>
            </label>
            ${f.auto_rename_enabled ? `
              <div class="rename-rule-box">
                <input type="text" class="form-input" data-np-field="rename_template" value="${esc(f.rename_template)}" placeholder="支持 {列名} 或 {Q列}，如 {邀请人（部门）}{时间}" />
                <div class="rename-preview-line"><span>预览：</span><code class="mono">${esc(previewName)}</code></div>
              </div>
            ` : ''}
          </div>
        </details>

        <div class="modal-actions-row">
          <button type="button" class="btn-secondary" data-action="close-modal">取消</button>
          <button type="button" class="btn-primary" data-action="create-new-project">${icon('plus')} <span>创建</span></button>
        </div>
      </div>
    </div>
  `;
}


export function renderHandoffModal() {
  const todo = getTask(state.handoffTodoId);
  if (!todo) return '';
  const projects = getProjects();
  const linkCount = Array.isArray(todo.links) ? todo.links.length : 0;
  return `
    <div class="modal-backdrop" data-action="close-modal"></div>
    <div class="modal-card modal-sm" role="dialog" aria-label="转交 AI 处理或探讨">
      <div class="modal-head">
        <h3>转交 AI 处理或探讨</h3>
        <button type="button" class="icon-btn-sm" data-action="close-modal">${icon('close')}</button>
      </div>
      <div class="modal-body">
        <p class="drw-help">当前随笔：<strong>${esc(todo.title)}</strong></p>
        ${todo.body ? `<p class="drw-help" style="margin-top:4px;">含多行正文（${todo.body.length} 字）${linkCount > 0 ? ` 与 ${linkCount} 个网页链接` : ''}</p>` : (linkCount > 0 ? `<p class="drw-help" style="margin-top:4px;">附带 ${linkCount} 个网页链接，将一并带入</p>` : '')}
        <div class="handoff-options">
          <label class="handoff-opt ${state.handoffTargetId === '__chat__' ? 'active' : ''}">
            <input type="radio" name="handoffTarget" value="__chat__" ${state.handoffTargetId === '__chat__' ? 'checked' : ''} data-action="pick-handoff-target" />
            <div>
              <strong>新建 AI 独立讨论</strong>
              <span>直接新建一个干净的独立讨论会话，带入正文与链接畅聊，原随笔保持保留</span>
            </div>
          </label>
          <label class="handoff-opt ${state.handoffTargetId === '__quick__' ? 'active' : ''}">
            <input type="radio" name="handoffTarget" value="__quick__" ${state.handoffTargetId === '__quick__' ? 'checked' : ''} data-action="pick-handoff-target" />
            <div>
              <strong>发送至「快捷处理」去执行交付</strong>
              <span>带入快捷输入框补附件或指令，AI 验收后自动勾选完成原随笔</span>
            </div>
          </label>
          ${projects.map((p) => `
            <label class="handoff-opt ${state.handoffTargetId === p.id ? 'active' : ''}">
              <input type="radio" name="handoffTarget" value="${esc(p.id)}" ${state.handoffTargetId === p.id ? 'checked' : ''} data-action="pick-handoff-target" />
              <div>
                <strong>追加到长期项目：${esc(p.title)}</strong>
                <span>将随笔内容填入该项目的投递说明框</span>
              </div>
            </label>
          `).join('')}
        </div>
        <div class="modal-actions-row">
          <button type="button" class="btn-secondary" data-action="close-modal">${icon('close')} <span>取消</span></button>
          <button type="button" class="btn-primary" data-action="confirm-handoff">${icon('arrowRight')} <span>确认</span></button>
        </div>
      </div>
    </div>
  `;
}
export function renderAutomationModal() {
  const auto = state.automationModal || { loading: false, jobs: [] };
  const jobs = Array.isArray(auto.jobs) ? auto.jobs : [];
  return `
    <div class="modal-backdrop" data-action="close-modal"></div>
    <div class="modal-card modal-lg" role="dialog" aria-modal="true" aria-label="自动化与 Agent 队列">
      <div class="modal-head">
        <div>
          <h3>自动化与 Agent 任务队列</h3>
          <div class="meta-caption" style="margin-top:2px;">平台确定性规则路由 · 外部 Agent Worker 消费队列</div>
        </div>
        <button type="button" class="icon-btn-sm" data-action="close-modal" aria-label="关闭">${icon('close')}</button>
      </div>
      <div class="modal-body">
          <div class="auto-rules-grid">
            <div class="auto-rule-card">
              <div class="auto-rule-head">
                <span class="auto-rule-name">L0 基础信息静默变更</span>
                <span class="collab-badge is-muted">已启用</span>
              </div>
              <p class="auto-rule-desc">手机号、备注、单位抬头修正等无下游依赖变更直接落库并记入审计日志，不打扰模块负责人。</p>
            </div>
            <div class="auto-rule-card">
              <div class="auto-rule-head">
                <span class="auto-rule-name">L1 跨模块事实状态门禁</span>
                <span class="collab-badge is-ok">已启用</span>
              </div>
              <p class="auto-rule-desc">当人员已排航班/分房/排桌时，任何行程变动或删人操作自动生成跨模块审批单，按职责推送至对应负责人确认。</p>
            </div>
          </div>

          <div class="auto-jobs-head">
            <h4>服务端 Agent 任务队列（最近 ${jobs.length} 条）</h4>
            <button type="button" class="btn-ghost-xs" data-action="refresh-automation-jobs">${auto.loading ? '刷新中…' : '刷新队列'}</button>
          </div>
          ${jobs.length === 0 ? `
            <div class="empty-hint" style="padding:20px 0;">当前队列暂无记录。未配置直连 API 时，对话区发送的任务会自动入队等待外部 Worker 认领。</div>
          ` : `
            <div class="auto-jobs-list">
              ${jobs.slice(0, 20).map((j) => `
                <div class="auto-job-row">
                  <div class="auto-job-main">
                    <code>${esc(j.job_id || '')}</code>
                    <span class="auto-job-kind">${esc(j.kind || 'general')}</span>
                    <span class="auto-job-prompt">${esc((j.prompt || '').slice(0, 80))}</span>
                  </div>
                  <span class="collab-badge ${j.status === 'completed' ? 'is-ok' : j.status === 'failed' ? 'is-err' : 'is-pending'}">${esc(j.status || 'queued')}</span>
                </div>
              `).join('')}
            </div>
          `}
      </div>
    </div>
  `;
}
export function renderModal() {
  switch (state.modal) {
    case 'settings':
      return renderSettingsModal();
    case 'templates':
      return renderTemplatesModal();
    case 'playbooks':
      return renderPlaybooksModal();
    case 'archive':
      return renderArchiveModal();
    case 'new-project':
      return renderNewProjectModal();
    case 'handoff':
      return renderHandoffModal();
    case 'automation':
      return renderAutomationModal();
    default:
      return '';
  }
}
export function renderGlobalDropOverlay() {
  const targetHint = state.activeView === 'project' && state.activeProjectId
    ? `松开文件即加入当前长期项目「${getTask(state.activeProjectId)?.title || ''}」`
    : '松开文件即加入「快捷处理」待派发区';
  return `
    <div id="globalDropOverlay" class="global-drop-overlay">
      <div class="global-drop-box">
        <div class="global-drop-ico">${icon('paperclip')}</div>
        <div class="global-drop-title">拖放表格或文档到工作台</div>
        <div class="global-drop-sub">${esc(targetHint)}</div>
      </div>
    </div>
  `;
}
