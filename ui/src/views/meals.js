import { canEditSubTab, esc, hasBusinessAction, state } from '../state.js';
import { icon } from '../icons.js';

export const DEFAULT_MEAL_PRESETS = ['酒店自助', '自行安排·事后报销', '工作餐/简餐', '外出聚餐', '统一桌餐'];
export const MEAL_SLOTS = ['早餐', '午餐', '晚餐'];

const DEPT_PALETTE = [
  '#38bdf8', '#34d399', '#a78bfa', '#fb7185', '#2dd4bf',
  '#f472b6', '#60a5fa', '#fbbf24', '#c084fc', '#4ade80',
  '#f97316', '#94a3b8',
];

export function getMealUI(pid) {
  if (!state.mealsUI) state.mealsUI = {};
  if (!state.mealsUI[pid]) {
    state.mealsUI[pid] = {
      calCollapsed: false,
      activeKey: '',
      editDay: null,
      dayDraft: null,
      presetsDraft: null,
      editTableId: null,
      selectedGuestIds: [],
      lastClickedGuestId: '',
      lastClickedScope: '',
      menuPos: null,
      selectedDept: '',
      selectedRole: '',
      hoveredMealId: '',
      draftCfg: null,
      extraDays: [],
    };
  }
  const u = state.mealsUI[pid];
  if (!Array.isArray(u.selectedGuestIds)) u.selectedGuestIds = [];
  return u;
}

export function getMealPresets(board, ui) {
  if (Array.isArray(ui?.presetsDraft) && ui.presetsDraft.length) return ui.presetsDraft;
  const saved = board?.meal_presets;
  if (Array.isArray(saved) && saved.length) return saved;
  return DEFAULT_MEAL_PRESETS;
}

export function isGuestVip(g) {
  if (!g) return false;
  const vl = String(g.vip_level || '').trim().toLowerCase();
  if (vl && !['0', 'false', 'no', 'none', '普通', '否'].includes(vl)) return true;
  const ef = g.extra_fields || {};
  for (const [k, v] of Object.entries(ef)) {
    const ks = String(k || '').toLowerCase();
    if (ks.includes('vip') || ks.includes('主桌') || ks.includes('重要') || ks.includes('贵宾')) {
      const vs = String(v || '').trim().toLowerCase();
      if (vs && !['0', 'false', 'no', 'none', '否', '普通', '-'].includes(vs)) return true;
    }
  }
  return false;
}

export function isGuestHalal(g) {
  const d = String(g?.diet_note || g?.diet || '').trim();
  return ['清真', '回民', '回族', '穆斯林', '不吃猪', '忌猪'].some((t) => d.includes(t));
}

export function getGuestRole(g) {
  if (isGuestVip(g)) return 'vip';
  if (Number(g?.is_staff || 0) === 1) return 'staff';
  return 'client';
}

export function getDefaultDaySlots() {
  return {
    早餐: { mode: '酒店自助', note: '', need_seating: false },
    午餐: { mode: '自行安排·事后报销', note: '', need_seating: false },
    晚餐: { mode: '自行安排·事后报销', note: '', need_seating: false },
  };
}

export function getDayPlan(board, day) {
  const cal = board?.meal_calendar || {};
  const saved = cal[day];
  const def = getDefaultDaySlots();
  if (!saved || typeof saved !== 'object') return def;
  const out = {};
  for (const sl of MEAL_SLOTS) {
    const cur = saved[sl] || def[sl];
    out[sl] = {
      mode: String(cur.mode || def[sl].mode),
      note: String(cur.note || ''),
      need_seating: String(cur.mode || '') === '统一桌餐' ? Boolean(cur.need_seating) : false,
    };
  }
  return out;
}

export function collectCalendarDays(board, ui) {
  const daySet = new Set();
  for (const d of (board?.timeline_days || [])) {
    if (d) daySet.add(String(d));
  }
  for (const d of Object.keys(board?.meal_calendar || {})) {
    if (d) daySet.add(String(d));
  }
  for (const ml of (board?.meals || [])) {
    if (ml.meal_date) daySet.add(String(ml.meal_date));
  }
  for (const d of (ui?.extraDays || [])) {
    if (d) daySet.add(String(d));
  }
  return Array.from(daySet).sort();
}

export function getPresentGuestsForDate(board, dateStr) {
  const guests = (board?.guests || []).filter((g) => (g.attendance_status || 'confirmed') !== 'cancelled');
  if (!dateStr) return guests;
  const wins = board?.guest_trip_windows || {};
  return guests.filter((g) => {
    const w = wins[g.guest_id];
    if (!w || !w.has_trip_dates) return true;
    return String(w.check_in || '') <= dateStr && dateStr <= String(w.check_out || '');
  });
}

function fmtShortDate(ymd) {
  if (!ymd) return '未指定日期';
  const m = String(ymd).match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return ymd;
  return `${Number(m[2])}/${Number(m[3])}`;
}

function fmtWeekday(ymd) {
  const m = String(ymd || '').match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return '';
  const dt = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  return ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][dt.getDay()] || '';
}

function getDeptColorMap(guests) {
  const counts = {};
  for (const g of guests) {
    const d = String(g.dept || '未分部门').trim() || '未分部门';
    counts[d] = (counts[d] || 0) + 1;
  }
  const sorted = Object.entries(counts).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const map = {};
  sorted.forEach(([d], idx) => {
    map[d] = DEPT_PALETTE[idx % DEPT_PALETTE.length];
  });
  return { map, sorted };
}

export function getActiveSeatingConfig(board, ui, activeKey) {
  const saved = (board?.meal_seating_config || {})[activeKey];
  const base = {
    main_count: 1,
    main_cap: 12,
    std_cap: 10,
    main_fill: 'leave',
    staff_mode: 'with_dept',
    naming_mode: 'elegant',
    halal_sep: true,
    balanced_split: true,
  };
  return { ...base, ...(saved || {}), ...(ui.draftCfg || {}) };
}

export function renderMealsSubView(project, board) {
  const pid = project.id;
  const ui = getMealUI(pid);
  const canEdit = canEditSubTab('meals');
  const canEditVipDirect = hasBusinessAction('master.update');
  const meals = board?.meals || [];
  const guests = (board?.guests || []).filter((g) => (g.attendance_status || 'confirmed') !== 'cancelled');
  const guestMap = {};
  for (const g of (board?.guests || [])) guestMap[g.guest_id] = g;

  const days = collectCalendarDays(board, ui);

  // Collect all seating-enabled meal keys
  const seatingKeys = [];
  const seenKeys = new Set();
  for (const d of days) {
    const plan = getDayPlan(board, d);
    for (const sl of MEAL_SLOTS) {
      if (plan[sl]?.mode === '统一桌餐' && plan[sl]?.need_seating) {
        const k = `${d}|${sl}`;
        if (!seenKeys.has(k)) {
          seenKeys.add(k);
          seatingKeys.push({ key: k, date: d, slot: sl, label: `${fmtShortDate(d)} ${sl}`, note: plan[sl].note || '' });
        }
      }
    }
  }
  for (const ml of meals) {
    const d = String(ml.meal_date || '');
    const sl = String(ml.meal_slot || '晚餐');
    const k = `${d}|${sl}`;
    if (!seenKeys.has(k)) {
      seenKeys.add(k);
      seatingKeys.push({ key: k, date: d, slot: sl, label: d ? `${fmtShortDate(d)} ${sl}` : `默认 · ${sl}`, note: '' });
    }
  }

  if (!ui.activeKey || !seenKeys.has(ui.activeKey)) {
    ui.activeKey = seatingKeys[0]?.key || (days[0] ? `${days[0]}|晚餐` : '|晚餐');
  }
  const [activeDate, activeSlot] = ui.activeKey.split('|');
  const activeSlotObj = seatingKeys.find((x) => x.key === ui.activeKey) || {
    key: ui.activeKey,
    date: activeDate,
    slot: activeSlot || '晚餐',
    label: activeDate ? `${fmtShortDate(activeDate)} ${activeSlot || '晚餐'}` : `默认 · ${activeSlot || '晚餐'}`,
    note: '',
  };

  const activeTables = meals.filter(
    (ml) => String(ml.meal_date || '') === String(activeDate || '') && String(ml.meal_slot || '晚餐') === String(activeSlot || '晚餐')
  );
  const presentGuests = getPresentGuestsForDate(board, activeDate);
  const seatedIds = new Set();
  for (const ml of activeTables) {
    for (const sl of (ml.slots || [])) {
      if (sl.type === 'guest' && sl.guest_id) seatedIds.add(sl.guest_id);
    }
  }
  const unseatedGuests = presentGuests.filter((g) => !seatedIds.has(g.guest_id));
  const dietGuests = presentGuests.filter((g) => String(g.diet_note || g.diet || '').trim());

  const { map: deptColorMap, sorted: deptSorted } = getDeptColorMap(presentGuests.length ? presentGuests : guests);
  const roleCounts = { vip: 0, client: 0, staff: 0 };
  for (const g of presentGuests) roleCounts[getGuestRole(g)]++;

  const cfg = getActiveSeatingConfig(board, ui, ui.activeKey);
  const searchRaw = String(state.mealsSearch?.[pid] || '');
  const searchQ = searchRaw.trim().toLowerCase();
  const selSet = new Set(ui.selectedGuestIds || []);

  // Calendar section
  const calHeaderHtml = `
    <div class="ml2-cal-head">
      <div class="ml2-cal-head-l">
        <span class="ml2-section-title">全周期用餐日历</span>
        <span class="ml2-meta-chip tabular">${days.length} 天</span>
        <span class="ml2-meta-chip is-amber tabular">需预排桌 ${seatingKeys.length} 餐</span>
      </div>
      <div class="ml2-cal-head-r">
        ${canEdit ? `<button type="button" class="ml2-btn-sm" data-action="ml2-add-day" data-id="${esc(pid)}">+ 添加日期</button>` : ''}
        <button type="button" class="ml2-btn-sm" data-action="ml2-toggle-cal" data-id="${esc(pid)}">${ui.calCollapsed ? '展开日历' : '收起日历'}</button>
      </div>
    </div>
  `;

  let calBodyHtml = '';
  if (ui.calCollapsed) {
    calBodyHtml = `
      <div class="ml2-cal-compact">
        ${seatingKeys.length ? seatingKeys.map((sk) => `
          <button type="button" class="ml2-slot-tab ${sk.key === ui.activeKey ? 'is-active' : ''}" data-action="ml2-select-slot" data-id="${esc(pid)}" data-key="${esc(sk.key)}">
            <span>${esc(sk.label)}</span>
          </button>
        `).join('') : `<span class="meta-caption">尚未开启预排桌餐次，展开日历点击某日即可设置「统一桌餐 · 启用预排桌」。</span>`}
      </div>
    `;
  } else {
    calBodyHtml = days.length === 0 ? `
      <div class="ml2-cal-empty">暂无项目日期，请先录入行程或点击右上角「+ 添加日期」。</div>
    ` : `
      <div class="ml2-cal-grid">
        ${days.map((d) => {
          const plan = getDayPlan(board, d);
          const dayCnt = getPresentGuestsForDate(board, d).length;
          const isEditing = ui.editDay === d;
          return `
            <div class="ml2-day-card ${isEditing ? 'is-editing' : ''} ${canEdit ? 'is-clickable' : ''}"
                 ${canEdit ? `data-action="ml2-open-day" data-id="${esc(pid)}" data-date="${esc(d)}"` : ''}>
              <div class="ml2-day-top">
                <div class="ml2-day-date"><strong>${esc(fmtShortDate(d))}</strong><span>${esc(fmtWeekday(d))}</span></div>
                <span class="ml2-day-cnt tabular">${dayCnt}人</span>
              </div>
              <div class="ml2-day-slots">
                ${MEAL_SLOTS.map((sl) => {
                  const info = plan[sl];
                  const k = `${d}|${sl}`;
                  const isSeat = info.mode === '统一桌餐' && info.need_seating;
                  const isAct = isSeat && ui.activeKey === k;
                  const dispText = info.note ? `${info.mode} · ${info.note}` : info.mode;
                  return `
                    <div class="ml2-day-slot ${isSeat ? 'is-seating' : ''} ${isAct ? 'is-active' : ''}"
                         ${isSeat ? `data-action="ml2-select-slot" data-id="${esc(pid)}" data-key="${esc(k)}"` : ''}
                         title="${esc(dispText)}">
                      <span class="ml2-slot-lbl">${sl[0]}</span>
                      <span class="ml2-slot-val">${esc(dispText)}</span>
                      ${isSeat ? `<span class="ml2-slot-tag">排桌</span>` : ''}
                    </div>
                  `;
                }).join('')}
              </div>
            </div>
          `;
        }).join('')}
      </div>
    `;
  }

  // Day edit modal (no data-action on backdrop; uses data-ml2-backdrop="day" checked strictly on ev.target)
  let dayModalHtml = '';
  if (ui.editDay && canEdit) {
    const ed = ui.editDay;
    const plan = ui.dayDraft || getDayPlan(board, ed);
    const presets = getMealPresets(board, ui);
    const dayCnt = getPresentGuestsForDate(board, ed).length;
    dayModalHtml = `
      <div class="ml2-modal-backdrop" data-ml2-backdrop="day" data-id="${esc(pid)}">
        <div class="ml2-modal">
          <div class="ml2-modal-head">
            <div>
              <strong>${esc(ed)} ${esc(fmtWeekday(ed))} 用餐安排</strong>
              <span class="meta-caption tabular" style="margin-left:8px;">当日在场 ${dayCnt} 人</span>
            </div>
            <button type="button" class="ml2-icon-btn" data-action="ml2-close-day" data-id="${esc(pid)}">${icon('close')}</button>
          </div>
          <div class="ml2-modal-body">
            ${MEAL_SLOTS.map((sl) => {
              const info = plan[sl] || { mode: '自行安排·事后报销', note: '', need_seating: false };
              const isBanquet = info.mode === '统一桌餐';
              return `
                <div class="ml2-edit-slot-box" data-ml2-slot-box="${esc(sl)}">
                  <div class="ml2-edit-slot-head">
                    <strong>${esc(sl)}</strong>
                  </div>
                  <div class="ml2-preset-row">
                    ${presets.map((pm) => `
                      <span class="ml2-preset-wrap ${info.mode === pm ? 'is-active' : ''}">
                        <button type="button" class="ml2-preset-btn ${info.mode === pm ? 'is-active' : ''}" data-action="ml2-pick-preset" data-id="${esc(pid)}" data-slot="${esc(sl)}" data-mode="${esc(pm)}">${esc(pm)}</button>
                        ${pm !== '统一桌餐' ? `<button type="button" class="ml2-preset-del" data-action="ml2-del-preset" data-id="${esc(pid)}" data-mode="${esc(pm)}" title="删除此用餐形式">×</button>` : ''}
                      </span>
                    `).join('')}
                    <button type="button" class="ml2-preset-add" data-action="ml2-add-preset" data-id="${esc(pid)}" data-slot="${esc(sl)}" title="新增自定义用餐形式">+ 自定义</button>
                  </div>
                  ${isBanquet ? `
                    <div class="ml2-banquet-sub">
                      <span class="ml2-banquet-arrow">↳</span>
                      <label class="ml2-switch-wrap">
                        <input type="checkbox" data-ml2-field="need_seating" data-id="${esc(pid)}" data-slot="${esc(sl)}" ${info.need_seating ? 'checked' : ''} />
                        <span class="ml2-switch-track"></span>
                        <span class="ml2-switch-txt">启用预排桌</span>
                      </label>
                      <span class="ml2-banquet-hint">开启后将当日在场人员纳入下方排桌工作台</span>
                    </div>
                  ` : ''}
                  <input type="text" class="ml2-input" data-ml2-field="note" data-id="${esc(pid)}" data-slot="${esc(sl)}" value="${esc(info.note)}" placeholder="补充说明（如：各自酒店用早 / 集中至宴会厅欢迎晚宴）" />
                </div>
              `;
            }).join('')}
          </div>
          <div class="ml2-modal-foot">
            <button type="button" class="ml2-btn-sm" data-action="ml2-close-day" data-id="${esc(pid)}">取消</button>
            <button type="button" class="ml2-btn-primary" data-action="ml2-save-day" data-id="${esc(pid)}" data-date="${esc(ed)}">保存当日安排</button>
          </div>
        </div>
      </div>
    `;
  }

  // Table edit modal
  let tableModalHtml = '';
  if (ui.editTableId && canEdit) {
    const t = activeTables.find((x) => x.meal_id === ui.editTableId);
    if (t) {
      const isMain = Number(t.is_main || 0) === 1 || t.table_kind === 'main';
      tableModalHtml = `
        <div class="ml2-modal-backdrop" data-ml2-backdrop="table" data-id="${esc(pid)}">
          <div class="ml2-modal ml2-modal-sm">
            <div class="ml2-modal-head">
              <strong>编辑餐桌</strong>
              <button type="button" class="ml2-icon-btn" data-action="ml2-close-table-modal" data-id="${esc(pid)}">${icon('close')}</button>
            </div>
            <div class="ml2-modal-body">
              <label class="ml2-field-lbl">桌号 / 雅称
                <input type="text" class="ml2-input" id="ml2-edit-tno" value="${esc(t.table_no || '')}" placeholder="如：高山流水 或 1号桌" />
              </label>
              <label class="ml2-field-lbl">桌型座位数
                <select class="ml2-select" id="ml2-edit-tcap">
                  ${[6, 8, 10, 12, 14, 16, 18, 20].map((n) => `<option value="${n}" ${Number(t.capacity || 10) === n ? 'selected' : ''}>${n} 座</option>`).join('')}
                </select>
              </label>
              <label class="ml2-switch-wrap" style="margin-top:4px;">
                <input type="checkbox" id="ml2-edit-tmain" ${isMain ? 'checked' : ''} />
                <span class="ml2-switch-track"></span>
                <span class="ml2-switch-txt">设为主桌</span>
              </label>
            </div>
            <div class="ml2-modal-foot ml2-modal-foot-split">
              <button type="button" class="ml2-btn-danger" data-action="ml2-delete-table" data-id="${esc(pid)}" data-meal-id="${esc(t.meal_id)}">删除此桌</button>
              <div style="display:flex;gap:8px;">
                <button type="button" class="ml2-btn-sm" data-action="ml2-close-table-modal" data-id="${esc(pid)}">取消</button>
                <button type="button" class="ml2-btn-primary" data-action="ml2-save-table" data-id="${esc(pid)}" data-meal-id="${esc(t.meal_id)}">保存</button>
              </div>
            </div>
          </div>
        </div>
      `;
    }
  }

  // Floating context popover near clicked guest(s)
  let popoverHtml = '';
  const validSel = (ui.selectedGuestIds || []).filter((id) => guestMap[id]);
  if (validSel.length > 0 && canEdit) {
    const singleG = validSel.length === 1 ? guestMap[validSel[0]] : null;
    const singleVip = singleG ? isGuestVip(singleG) : false;
    const curTable = singleG
      ? activeTables.find((t) => (t.slots || []).some((s) => s.type === 'guest' && s.guest_id === singleG.guest_id))
      : null;
    const pos = ui.menuPos || { x: 260, y: 200 };
    const vw = typeof window !== 'undefined' ? window.innerWidth : 1280;
    const vh = typeof window !== 'undefined' ? window.innerHeight : 800;
    const popW = 286;
    const popH = singleG ? 168 : 136;
    const left = Math.max(12, Math.min(pos.x + 10, vw - popW - 14));
    const top = Math.max(12, Math.min(pos.y + 12, vh - popH - 14));

    popoverHtml = `
      <div class="ml2-popover" style="left:${Math.round(left)}px;top:${Math.round(top)}px;" data-ml2-popover="1">
        <div class="ml2-pop-head">
          <div class="ml2-pop-who">
            ${singleG ? `<strong>${esc(singleG.name)}</strong><span>${esc(singleG.dept || '未分部门')}</span>` : `<strong>已选中 ${validSel.length} 人</strong><span>Ctrl/Shift 可继续增减</span>`}
          </div>
          <button type="button" class="ml2-icon-btn" data-action="ml2-clear-guest" data-id="${esc(pid)}">${icon('close')}</button>
        </div>
        <div class="ml2-pop-row">
          <select class="ml2-select ml2-select-sm" id="ml2-move-target" style="flex:1;min-width:0;">
            <option value="">移回待排池</option>
            ${activeTables.map((t) => `<option value="${esc(t.meal_id)}" ${curTable?.meal_id === t.meal_id ? 'selected' : ''}>${esc(t.table_no)} (${(t.slots || []).length}/${t.capacity || 10})</option>`).join('')}
          </select>
          <button type="button" class="ml2-btn-primary" data-action="ml2-confirm-move" data-id="${esc(pid)}">${validSel.length > 1 ? `移入(${validSel.length})` : '确认移动'}</button>
        </div>
        ${singleG ? `
          <div class="ml2-pop-foot">
            ${canEditVipDirect ? `
              <button type="button" class="ml2-btn-sm ${singleVip ? 'is-amber-on' : ''}" data-action="ml2-toggle-vip" data-id="${esc(pid)}" data-guest-id="${esc(singleG.guest_id)}">${singleVip ? '取消 VIP' : '设为 VIP'}</button>
            ` : `
              <button type="button" class="ml2-btn-sm" data-action="ml2-propose-vip" data-id="${esc(pid)}" data-guest-id="${esc(singleG.guest_id)}">${singleVip ? '申请取消 VIP（协同）' : '申请设为 VIP（协同）'}</button>
            `}
            <span class="ml2-pop-tip">Ctrl多选 · Shift连选</span>
          </div>
        ` : ''}
      </div>
    `;
  }

  // Main workbench
  const workbenchHtml = `
    <div class="ml2-workbench">
      <div class="ml2-main">
        <div class="ml2-bar">
          <div class="ml2-bar-left">
            ${seatingKeys.length > 1 ? `
              <div class="ml2-slot-switcher">
                ${seatingKeys.map((sk) => `
                  <button type="button" class="ml2-slot-tab ${sk.key === ui.activeKey ? 'is-active' : ''}" data-action="ml2-select-slot" data-id="${esc(pid)}" data-key="${esc(sk.key)}">${esc(sk.label)}</button>
                `).join('')}
              </div>
            ` : `<strong class="ml2-active-title">${esc(activeSlotObj.label)}</strong>`}
            <span class="ml2-stat-chip tabular">在场 ${presentGuests.length} · 已排 ${seatedIds.size} · ${activeTables.length} 桌</span>
          </div>
          <div class="ml2-bar-right">
            <div class="search-box">
              <span class="ico-search">${icon('search')}</span>
              <input type="text" class="search-input" data-field="meals-search" data-id="${esc(pid)}" placeholder="搜姓名 / 部门 / 桌号 / 忌口…" value="${esc(searchRaw)}" />
              ${searchRaw ? `<button type="button" class="search-clear" data-action="clear-sub-search" data-target="meals" data-id="${esc(pid)}">${icon('close')}</button>` : ''}
            </div>
            ${canEdit ? `
              <button type="button" class="ml2-btn-sm" data-action="ml2-add-table" data-id="${esc(pid)}">+ 加空桌</button>
              <button type="button" class="ml2-btn-primary" data-action="ml2-auto-assign" data-id="${esc(pid)}">按规则粗排</button>
            ` : '<span class="lan-ro-pill">只读</span>'}
          </div>
        </div>

        ${canEdit ? `
          <div class="ml2-strategy">
            <label class="ml2-strat-item"><span>主桌</span>
              <select class="ml2-select ml2-select-xs" data-action="ml2-cfg-change" data-id="${esc(pid)}" data-cfg="main_count">
                <option value="0" ${Number(cfg.main_count) === 0 ? 'selected' : ''}>不设主桌</option>
                <option value="1" ${Number(cfg.main_count) === 1 ? 'selected' : ''}>1 桌</option>
                <option value="2" ${Number(cfg.main_count) === 2 ? 'selected' : ''}>2 桌</option>
                <option value="3" ${Number(cfg.main_count) === 3 ? 'selected' : ''}>3 桌</option>
              </select>
            </label>
            ${Number(cfg.main_count) > 0 ? `
              <label class="ml2-strat-item"><span>主桌座</span>
                <select class="ml2-select ml2-select-xs" data-action="ml2-cfg-change" data-id="${esc(pid)}" data-cfg="main_cap">
                  ${[8, 10, 12, 14, 16].map((n) => `<option value="${n}" ${Number(cfg.main_cap) === n ? 'selected' : ''}>${n}座</option>`).join('')}
                </select>
              </label>
              <label class="ml2-strat-item"><span>主桌空位</span>
                <select class="ml2-select ml2-select-xs" data-action="ml2-cfg-change" data-id="${esc(pid)}" data-cfg="main_fill">
                  <option value="leave" ${cfg.main_fill === 'leave' ? 'selected' : ''}>留空位</option>
                  <option value="fill" ${cfg.main_fill === 'fill' ? 'selected' : ''}>自动补位</option>
                </select>
              </label>
            ` : ''}
            <label class="ml2-strat-item"><span>普通桌</span>
              <select class="ml2-select ml2-select-xs" data-action="ml2-cfg-change" data-id="${esc(pid)}" data-cfg="std_cap">
                ${[8, 10, 12, 14, 16].map((n) => `<option value="${n}" ${Number(cfg.std_cap) === n ? 'selected' : ''}>${n}座</option>`).join('')}
              </select>
            </label>
            <label class="ml2-strat-item"><span>员工</span>
              <select class="ml2-select ml2-select-xs" data-action="ml2-cfg-change" data-id="${esc(pid)}" data-cfg="staff_mode">
                <option value="with_dept" ${cfg.staff_mode === 'with_dept' ? 'selected' : ''}>随部门陪餐</option>
                <option value="separate" ${cfg.staff_mode === 'separate' ? 'selected' : ''}>单设工作桌</option>
              </select>
            </label>
            <button type="button" class="ml2-toggle-chip ${cfg.naming_mode === 'elegant' ? 'is-on' : ''}" data-action="ml2-cfg-toggle" data-id="${esc(pid)}" data-cfg="naming_mode">雅称桌名：${cfg.naming_mode === 'elegant' ? '开' : '关'}</button>
            <button type="button" class="ml2-toggle-chip ${cfg.halal_sep ? 'is-on' : ''}" data-action="ml2-cfg-toggle" data-id="${esc(pid)}" data-cfg="halal_sep">清真专桌：${cfg.halal_sep ? '开' : '关'}</button>
            <button type="button" class="ml2-toggle-chip ${cfg.balanced_split ? 'is-on' : ''}" data-action="ml2-cfg-toggle" data-id="${esc(pid)}" data-cfg="balanced_split">均衡拆桌：${cfg.balanced_split ? '开' : '关'}</button>
          </div>
        ` : ''}

        ${activeTables.length === 0 ? `
          <div class="ml2-empty-box">当前餐次尚未排桌${canEdit ? '，点击「按规则粗排」或「+ 加空桌」开始配置' : ''}。</div>
        ` : `
          <div class="ml2-table-grid" data-ml2-grid="${esc(pid)}">
            ${activeTables.map((t) => {
              const slots = t.slots || [];
              const cap = Math.max(1, Number(t.capacity || 10));
              const isMain = Number(t.is_main || 0) === 1 || t.table_kind === 'main';
              const isHalal = t.table_kind === 'halal' || String(t.table_no || '').includes('清真');
              const isLocked = Number(t.locked || 0) === 1;
              const guestObjs = slots.map((sl) => (sl.type === 'guest' ? guestMap[sl.guest_id] : null)).filter(Boolean);

              const deptCounts = {};
              for (const g of guestObjs) {
                const dn = String(g.dept || '未分部门').trim() || '未分部门';
                deptCounts[dn] = (deptCounts[dn] || 0) + 1;
              }
              const deptEntries = Object.entries(deptCounts).sort((a, b) => b[1] - a[1]);
              const deptListAttr = deptEntries.map(([d, c]) => `${d}:${c}`).join('|');

              let cardDim = false;
              let cardMatch = false;
              if (ui.selectedDept) {
                if (deptCounts[ui.selectedDept]) cardMatch = true;
                else cardDim = true;
              }
              if (ui.selectedRole) {
                const hasRole = guestObjs.some((g) => getGuestRole(g) === ui.selectedRole);
                if (hasRole) cardMatch = true;
                else cardDim = true;
              }
              if (searchQ) {
                const hay = `${t.table_no || ''} ${guestObjs.map((g) => `${g.name} ${g.dept || ''} ${g.diet_note || ''}`).join(' ')}`.toLowerCase();
                if (hay.includes(searchQ)) cardMatch = true;
                else cardDim = true;
              }

              const emptyCnt = Math.max(0, cap - slots.length);
              return `
                <div class="ml2-table-card ${isMain ? 'is-main' : ''} ${isHalal ? 'is-halal' : ''} ${isLocked ? 'is-locked' : ''} ${cardDim ? 'is-dim' : ''} ${cardMatch ? 'is-match' : ''}"
                     data-ml2-table-id="${esc(t.meal_id)}"
                     data-ml2-table-name="${esc(t.table_no || '')}"
                     data-ml2-table-depts="${esc(deptListAttr)}">
                  <div class="ml2-dept-bar">
                    ${deptEntries.length ? deptEntries.map(([dn, cnt]) => {
                      const pct = (cnt / Math.max(cap, slots.length)) * 100;
                      const col = deptColorMap[dn] || '#64748b';
                      return `<span class="ml2-dept-seg" style="width:${pct.toFixed(2)}%;background:${col}" title="${esc(dn)} ${cnt}人"></span>`;
                    }).join('') : ''}
                  </div>
                  <div class="ml2-t-head">
                    <div class="ml2-t-title-wrap">
                      <button type="button" class="ml2-t-name" ${canEdit ? `data-action="ml2-open-table-modal" data-id="${esc(pid)}" data-meal-id="${esc(t.meal_id)}"` : ''} title="${canEdit ? '点击编辑桌号/座位数' : ''}">${esc(t.table_no || t.meal_id)}</button>
                      ${isMain ? `<span class="ml2-tag-main">主桌</span>` : ''}
                      ${isHalal ? `<span class="ml2-tag-halal">清真</span>` : ''}
                    </div>
                    <div class="ml2-t-ctrl">
                      <span class="ml2-cap-badge ${slots.length > cap ? 'is-over' : ''} tabular">${slots.length}/${cap}座</span>
                      ${canEdit ? `
                        <button type="button" class="ml2-mini-btn ${isMain ? 'is-amber-on' : ''}" data-action="ml2-toggle-main" data-id="${esc(pid)}" data-meal-id="${esc(t.meal_id)}" title="切换为主桌/普通桌">
                          <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M2.5 12h11l-1-6.5-3 2.5L8 3.5 6.5 8l-3-2.5L2.5 12z"/></svg>
                        </button>
                        <button type="button" class="ml2-mini-btn ${isLocked ? 'is-lock-on' : ''}" data-action="ml2-toggle-lock" data-id="${esc(pid)}" data-meal-id="${esc(t.meal_id)}" title="${isLocked ? '已锁定（粗排不覆盖），点击解锁' : '点击锁定此桌'}">
                          <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="3.5" y="7" width="9" height="6.5" rx="1.2"/><path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2"/></svg>
                        </button>
                      ` : ''}
                    </div>
                  </div>
                  <div class="ml2-chips" data-ml2-scope="${esc(t.meal_id)}">
                    ${slots.map((sl) => {
                      if (sl.type === 'placeholder') {
                        return `<span class="ml2-chip is-ph">${esc(sl.label || '占位')}</span>`;
                      }
                      const g = guestMap[sl.guest_id];
                      if (!g) return '';
                      const role = getGuestRole(g);
                      const diet = String(g.diet_note || g.diet || '').trim();
                      const halal = isGuestHalal(g);
                      const isSel = selSet.has(g.guest_id);
                      const isHit = searchQ && `${g.name} ${g.dept || ''} ${diet}`.toLowerCase().includes(searchQ);
                      return `
                        <button type="button" class="ml2-chip is-${role} ${isSel ? 'is-selected' : ''} ${isHit ? 'is-hit' : ''}"
                                ${canEdit ? `data-action="ml2-select-guest" data-id="${esc(pid)}" data-guest-id="${esc(g.guest_id)}" data-scope="${esc(t.meal_id)}"` : ''}
                                title="${esc(`${g.name} · ${g.dept || '未分部门'}${role === 'vip' ? ' · VIP' : role === 'staff' ? ' · 工作人员' : ' · 客户'}${diet ? ' · 忌口：' + diet : ''}`)}">
                          <span class="ml2-chip-name">${esc(g.name)}</span>
                          ${role === 'vip' ? `<span class="ml2-badge-vip">VIP</span>` : ''}
                          ${halal ? `<span class="ml2-badge-halal">清</span>` : (diet ? `<span class="ml2-badge-diet">忌</span>` : '')}
                        </button>
                      `;
                    }).join('')}
                    ${emptyCnt > 0 ? `<span class="ml2-empty-seat tabular">空位 ×${emptyCnt}</span>` : ''}
                  </div>
                </div>
              `;
            }).join('')}
          </div>
        `}

        ${unseatedGuests.length > 0 ? `
          <div class="ml2-unseated">
            <div class="ml2-unseated-head">
              <strong>待排人员（${unseatedGuests.length} 人）</strong>
            </div>
            <div class="ml2-chips" data-ml2-scope="__unseated__">
              ${unseatedGuests.slice(0, 80).map((g) => {
                const role = getGuestRole(g);
                const isSel = selSet.has(g.guest_id);
                return `
                  <button type="button" class="ml2-chip is-${role} ${isSel ? 'is-selected' : ''}"
                          ${canEdit ? `data-action="ml2-select-guest" data-id="${esc(pid)}" data-guest-id="${esc(g.guest_id)}" data-scope="__unseated__"` : ''}
                          title="${esc(`${g.name} · ${g.dept || '未分部门'}`)}">
                    <span class="ml2-chip-name">${esc(g.name)}</span>
                    ${role === 'vip' ? `<span class="ml2-badge-vip">VIP</span>` : ''}
                  </button>
                `;
              }).join('')}
              ${unseatedGuests.length > 80 ? `<span class="meta-caption">… 另有 ${unseatedGuests.length - 80} 人</span>` : ''}
            </div>
          </div>
        ` : ''}

        ${dietGuests.length > 0 ? `
          <div class="ml2-diet-strip ml-diet-banner">
            <span class="ml2-diet-lbl">特殊忌口 (${dietGuests.length})</span>
            <div class="ml2-diet-items">
              ${dietGuests.map((g) => `<span class="ml2-diet-item"><strong>${esc(g.name)}</strong> ${esc(g.diet_note || g.diet)}</span>`).join('')}
            </div>
          </div>
        ` : ''}
      </div>

      ${(() => {
        const hovTbl = ui.hoveredMealId ? activeTables.find((x) => x.meal_id === ui.hoveredMealId) : null;
        const hovDepts = {};
        if (hovTbl) {
          for (const sl of (hovTbl.slots || [])) {
            if (sl.type === 'guest' && guestMap[sl.guest_id]) {
              const dn = String(guestMap[sl.guest_id].dept || '未分部门').trim() || '未分部门';
              hovDepts[dn] = (hovDepts[dn] || 0) + 1;
            }
          }
        }
        const hovKeys = Object.keys(hovDepts);
        const statusTxt = hovTbl ? `${hovTbl.table_no || ''} · 含 ${hovKeys.length} 个部门` : '部门色带图例';
        return `
      <aside class="ml2-legend" data-ml2-legend="${esc(pid)}">
        <div class="ml2-legend-status" data-ml2-hover-status="${esc(pid)}">${esc(statusTxt)}</div>
        <div class="ml2-legend-list">
          ${deptSorted.map(([dn, cnt]) => {
            const col = deptColorMap[dn] || '#64748b';
            const isSel = ui.selectedDept === dn;
            const isHovHit = hovTbl && Object.prototype.hasOwnProperty.call(hovDepts, dn);
            const isHovDim = hovTbl && !isHovHit && hovKeys.length > 0;
            return `
              <button type="button" class="ml2-leg-row ${isSel ? 'is-active' : ''} ${isHovHit ? 'is-hover-hit' : ''} ${isHovDim ? 'is-hover-dim' : ''}"
                      data-action="ml2-filter-dept" data-id="${esc(pid)}" data-dept="${esc(dn)}" data-ml2-leg-dept="${esc(dn)}">
                <span class="ml2-leg-swatch" style="background:${col}"></span>
                <span class="ml2-leg-name">${esc(dn)}</span>
                <span class="ml2-leg-cnt tabular" data-ml2-leg-cnt="${esc(dn)}">${cnt}</span>
              </button>
            `;
          }).join('')}
        </div>`;
      })()}
        <div class="ml2-legend-sub">身份卡片底色</div>
        <div class="ml2-legend-list">
          <button type="button" class="ml2-leg-row ${ui.selectedRole === 'vip' ? 'is-active' : ''}" data-action="ml2-filter-role" data-id="${esc(pid)}" data-role="vip">
            <span class="ml2-leg-card-swatch is-vip"></span>
            <span class="ml2-leg-name">VIP 嘉宾</span>
            <span class="ml2-leg-cnt tabular">${roleCounts.vip}</span>
          </button>
          <button type="button" class="ml2-leg-row ${ui.selectedRole === 'client' ? 'is-active' : ''}" data-action="ml2-filter-role" data-id="${esc(pid)}" data-role="client">
            <span class="ml2-leg-card-swatch is-client"></span>
            <span class="ml2-leg-name">客户</span>
            <span class="ml2-leg-cnt tabular">${roleCounts.client}</span>
          </button>
          <button type="button" class="ml2-leg-row ${ui.selectedRole === 'staff' ? 'is-active' : ''}" data-action="ml2-filter-role" data-id="${esc(pid)}" data-role="staff">
            <span class="ml2-leg-card-swatch is-staff"></span>
            <span class="ml2-leg-name">工作人员</span>
            <span class="ml2-leg-cnt tabular">${roleCounts.staff}</span>
          </button>
        </div>
      </aside>
    </div>
  `;

  return `
    <div class="ws-content ml2-root" data-ml2-root="${esc(pid)}">
      <section class="ml2-cal-panel">
        ${calHeaderHtml}
        ${calBodyHtml}
      </section>
      ${workbenchHtml}
      ${popoverHtml}
      ${dayModalHtml}
      ${tableModalHtml}
    </div>
  `;
}
