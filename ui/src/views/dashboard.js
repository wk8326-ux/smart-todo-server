import { icon } from '../icons.js';
import { esc, state } from '../state.js';

function safeNum(v) {
  const n = Number(v);
  return Number.isFinite(n) ? n : 0;
}

function clampPct(v, min = 0) {
  return Math.max(min, Math.min(100, safeNum(v)));
}

function renderTremorBarChart(peaks) {
  if (!Array.isArray(peaks) || peaks.length === 0) {
    return '<div class="tr-empty">暂无抵达时刻数据（录入航班或车次时间后自动生成波峰图）</div>';
  }
  const maxVal = Math.max(1, ...peaks.map((p) => Number(p.count || 0)));
  const barW = 28;
  const gap = 14;
  const padL = 12;
  const padR = 12;
  const padT = 22;
  const padB = 26;
  const chartH = 148;
  const totalW = Math.max(360, padL + padR + peaks.length * (barW + gap));
  const svgH = padT + chartH + padB;

  const gridLines = [0.25, 0.5, 0.75, 1].map((ratio) => {
    const y = (padT + chartH * (1 - ratio)).toFixed(1);
    return `<line x1="${padL}" y1="${y}" x2="${totalW - padR}" y2="${y}" class="tr-grid-line" />`;
  }).join('');

  const bars = peaks.map((p, idx) => {
    const cnt = Number(p.count || 0);
    const h = Math.max(4, Math.round((cnt / maxVal) * chartH));
    const x = padL + idx * (barW + gap) + Math.round(gap / 2);
    const y = padT + chartH - h;
    const tip = `${p.hour} 抵达 ${cnt} 人${Array.isArray(p.guests) && p.guests.length ? '：' + p.guests.join('、') : ''}`;
    return `
      <g class="tr-bar-group">
        <title>${esc(tip)}</title>
        <rect x="${x}" y="${y}" width="${barW}" height="${h}" rx="5" class="tr-bar-fill" />
        <text x="${x + barW / 2}" y="${y - 6}" text-anchor="middle" class="tr-bar-val tabular">${cnt}</text>
        <text x="${x + barW / 2}" y="${padT + chartH + 17}" text-anchor="middle" class="tr-bar-lbl tabular">${esc(p.hour.slice(0, 5))}</text>
      </g>
    `;
  }).join('');

  return `
    <div class="tr-chart-scroll">
      <svg class="tr-svg-chart" viewBox="0 0 ${totalW} ${svgH}" width="100%" height="${svgH}" role="img" aria-label="抵达波峰分布图">
        ${gridLines}
        <line x1="${padL}" y1="${padT + chartH}" x2="${totalW - padR}" y2="${padT + chartH}" class="tr-axis-line" />
        ${bars}
      </svg>
    </div>
  `;
}

function renderCategoryBar(segments) {
  const valid = (segments || []).filter((s) => Number(s.count || 0) > 0);
  if (valid.length === 0) return '<div class="tr-cat-bar is-empty"></div>';
  const palette = ['is-c1', 'is-c2', 'is-c3'];
  return `
    <div class="tr-cat-wrap">
      <div class="tr-cat-bar">
        ${valid.map((s, i) => `
          <div class="tr-cat-seg ${palette[i % palette.length]}" style="width:${clampPct(s.pct, 4)}%" title="${esc(s.label)}: ${safeNum(s.count)}人 (${clampPct(s.pct)}%)"></div>
        `).join('')}
      </div>
      <div class="tr-cat-legend tabular">
        ${valid.map((s, i) => `
          <span class="tr-cat-item">
            <i class="tr-dot ${palette[i % palette.length]}"></i>
            <span>${esc(s.label)}</span>
            <strong>${safeNum(s.count)}</strong>
            <span class="tr-muted">(${clampPct(s.pct)}%)</span>
          </span>
        `).join('')}
      </div>
    </div>
  `;
}

export function renderDashboardSubView(project) {
  const pid = project.id;
  const ds = state.dashboard || { mode: 'prep', fullscreen: false, loading: false, dataByProject: {}, errorByProject: {} };
  const data = ds.dataByProject?.[pid] || null;
  const dashErr = ds.errorByProject?.[pid] || '';
  const mode = ds.mode || 'prep';
  const isFs = Boolean(ds.fullscreen);

  if (ds.loading && !data) {
    return `
      <div class="tr-dash">
        <div class="tr-empty" style="padding:48px 20px;">正在聚合「${esc(project.title)}」实时项目态势…</div>
      </div>
    `;
  }

  const kpi = data?.kpi || {
    total_guests: 0,
    staff_count: 0,
    client_count: 0,
    vip_count: 0,
    trip_ready_count: 0,
    trip_ready_pct: 0,
    missing_trip_count: 0,
    room_assigned_count: 0,
    room_assigned_pct: 0,
    unassigned_room_count: 0,
    transfer_assigned_count: 0,
    meal_assigned_count: 0,
    diet_special_count: 0,
    pending_collab_count: 0,
    conflicts_count: 0,
  };
  const demo = data?.demographics || { role_split: [], gender_split: [], top_depts: [], vip_list: [] };
  const peaks = data?.arrival_peaks || [];
  const flightGroups = data?.flight_groups || [];
  const transfers = data?.transfer_schedule || [];
  const hotels = data?.hotels || [];
  const diets = data?.diet_summary || [];

  const maxDept = Math.max(1, ...(demo.top_depts || []).map((d) => Number(d.count || 0)));

  return `
    <div class="tr-dash ${isFs ? 'is-fullscreen' : ''}">
      <section class="l2-toolbar" aria-label="态势工具栏">
        <div class="l2-left">
          <div class="ico-switch" role="tablist" aria-label="态势模式切换">
            <button type="button" class="ico-sw-btn ${mode === 'prep' ? 'is-active' : ''}" data-action="dash-set-mode" data-mode="prep" data-tip="筹备汇报" aria-label="筹备汇报">${icon('report')}</button>
            <button type="button" class="ico-sw-btn ${mode === 'live' ? 'is-active' : ''}" data-action="dash-set-mode" data-mode="live" data-tip="现场调度大屏" aria-label="现场调度大屏">${icon('radar')}</button>
          </div>
          <span class="meta-note tabular">${mode === 'prep' ? '筹备汇报' : '现场调度大屏'} · ${safeNum(kpi.total_guests)} 人</span>
        </div>
        <div class="l2-right">
          ${isFs ? `
            <button type="button" class="ui-btn" data-action="dash-refresh" data-id="${esc(pid)}">
              ${icon('refresh')}<span>${ds.loading ? '刷新中…' : '刷新'}</span>
            </button>
          ` : ''}
          <button type="button" class="ui-btn" data-action="dash-toggle-fullscreen">
            ${icon('screen')}<span>${isFs ? '退出全屏' : '投屏'}</span>
          </button>
        </div>
      </section>

      <div class="ws-content">

      ${dashErr ? `
        <div class="trp-pending-card" style="margin-bottom:4px;">
          <div class="trp-pending-head">
            <div><strong>态势数据加载异常：</strong><span class="meta-caption">${esc(dashErr)}</span></div>
            <button type="button" class="btn-secondary btn-xs" data-action="dash-refresh" data-id="${esc(pid)}">重新拉取</button>
          </div>
        </div>
      ` : (!data && !ds.loading ? `
        <div class="trp-pending-card" style="margin-bottom:4px;">
          <div class="trp-pending-head">
            <div><strong>尚未拉取态势数据</strong><span class="meta-caption">点击右侧刷新即可从当前项目保障台账实时聚合</span></div>
            <button type="button" class="btn-primary btn-xs" data-action="dash-refresh" data-id="${esc(pid)}">立即聚合</button>
          </div>
        </div>
      ` : (data && kpi.total_guests === 0 ? `
        <div class="trp-pending-card" style="margin-bottom:4px;">
          <div class="trp-pending-head">
            <div><strong>当前项目保障台账暂无人员数据</strong><span class="meta-caption">请先在「汇总表维护」导入主表，或在「航班信息」点击「同步」拉取名单</span></div>
            <button type="button" class="btn-secondary btn-xs" data-action="set-project-subtab" data-id="${esc(pid)}" data-subtab="trips">去同步名单 →</button>
          </div>
        </div>
      ` : ''))}

      <!-- Tremor 4-Card KPI Row -->
      <section class="tr-kpi-grid tabular">
        <div class="tr-card tr-kpi-card">
          <div class="tr-kpi-top">
            <span class="tr-kpi-lbl">总接待人数</span>
            ${safeNum(kpi.vip_count) > 0 ? `<span class="tr-pill is-accent">VIP ${safeNum(kpi.vip_count)}</span>` : ''}
          </div>
          <div class="tr-kpi-val">${safeNum(kpi.total_guests)}</div>
          <div class="tr-kpi-sub">客户/嘉宾 ${safeNum(kpi.client_count)} · 工作人员 ${safeNum(kpi.staff_count)}</div>
        </div>

        <div class="tr-card tr-kpi-card">
          <div class="tr-kpi-top">
            <span class="tr-kpi-lbl">航班就绪率</span>
            <span class="tr-pill ${safeNum(kpi.missing_trip_count) > 0 ? 'is-warn' : 'is-ok'}">${safeNum(kpi.missing_trip_count) > 0 ? `待补 ${safeNum(kpi.missing_trip_count)}` : '已齐备'}</span>
          </div>
          <div class="tr-kpi-val">${clampPct(kpi.trip_ready_pct)}%</div>
          <div class="tr-prog-track"><div class="tr-prog-fill" style="width:${clampPct(kpi.trip_ready_pct)}%"></div></div>
        </div>

        <div class="tr-card tr-kpi-card">
          <div class="tr-kpi-top">
            <span class="tr-kpi-lbl">住宿分房率</span>
            <span class="tr-pill ${safeNum(kpi.unassigned_room_count) > 0 ? 'is-warn' : 'is-ok'}">${safeNum(kpi.unassigned_room_count) > 0 ? `待分 ${safeNum(kpi.unassigned_room_count)}` : '已分完'}</span>
          </div>
          <div class="tr-kpi-val">${clampPct(kpi.room_assigned_pct)}%</div>
          <div class="tr-prog-track"><div class="tr-prog-fill is-ok" style="width:${clampPct(kpi.room_assigned_pct)}%"></div></div>
        </div>

        <div class="tr-card tr-kpi-card">
          <div class="tr-kpi-top">
            <span class="tr-kpi-lbl">协同与预警</span>
            <button type="button" class="tr-link-btn" data-action="open-collab-drawer" data-id="${esc(pid)}">去审批 →</button>
          </div>
          <div class="tr-kpi-val ${safeNum(kpi.pending_collab_count) + safeNum(kpi.conflicts_count) > 0 ? 'is-accent-txt' : ''}">${safeNum(kpi.pending_collab_count) + safeNum(kpi.conflicts_count)}</div>
          <div class="tr-kpi-sub">待审批 ${safeNum(kpi.pending_collab_count)} · 冲突 ${safeNum(kpi.conflicts_count)} · 忌口 ${safeNum(kpi.diet_special_count)}</div>
        </div>
      </section>

      ${mode === 'prep' ? `
        <!-- Analytics 2-Column Grid -->
        <section class="tr-grid-2">
          <div class="tr-card">
            <div class="tr-card-head">
              <div>
                <h3 class="tr-card-title">航班 / 车次抵达波峰</h3>
                <p class="tr-card-sub">按抵达时段统计客流高峰，鼠标悬停查看该时段抵达名单</p>
              </div>
              <button type="button" class="tr-link-btn" data-action="set-project-subtab" data-id="${esc(pid)}" data-subtab="trips">航班看板 →</button>
            </div>
            ${renderTremorBarChart(peaks)}
          </div>

          <div class="tr-card">
            <div class="tr-card-head">
              <div>
                <h3 class="tr-card-title">人员画像与部门分布</h3>
                <p class="tr-card-sub">按总表“是否工作人员”区分客户与工作人员</p>
              </div>
              <button type="button" class="tr-link-btn" data-action="set-project-subtab" data-id="${esc(pid)}" data-subtab="master">汇总表 →</button>
            </div>
            <div class="tr-demo-stack">
              <div>
                <div class="tr-mini-lbl">身份构成</div>
                ${renderCategoryBar(demo.role_split)}
              </div>
              <div>
                <div class="tr-mini-lbl">性别分布</div>
                ${renderCategoryBar(demo.gender_split)}
              </div>
              <div>
                <div class="tr-mini-lbl">机构 / 部门 Top 8</div>
                ${(demo.top_depts || []).length === 0 ? '<div class="tr-empty-sm">暂无部门统计</div>' : `
                  <div class="tr-barlist tabular">
                    ${demo.top_depts.map((d) => `
                      <div class="tr-barlist-row">
                        <div class="tr-barlist-track">
                          <div class="tr-dept-stack" style="width:${clampPct(Math.round((safeNum(d.count) / maxDept) * 100), 6)}%"><span class="tr-dept-client" style="width:${safeNum(d.count) ? safeNum(d.clients)/safeNum(d.count)*100 : 0}%"></span><span class="tr-dept-staff" style="width:${safeNum(d.count) ? safeNum(d.staff)/safeNum(d.count)*100 : 0}%"></span></div>
                          <span class="tr-barlist-name">${esc(d.name)}</span>
                        </div>
                        <span class="tr-barlist-val">${safeNum(d.count)} <span class="tr-muted">客户 ${safeNum(d.clients)} · 工作人员 ${safeNum(d.staff)}</span></span>
                      </div>
                    `).join('')}
                  </div>
                `}
              </div>
            </div>
          </div>
        </section>

        <!-- Operational 2-Column Grid -->
        <section class="tr-grid-2">
          <div class="tr-card">
            <div class="tr-card-head">
              <div>
                <h3 class="tr-card-title">各酒店房态占用</h3>
                <p class="tr-card-sub">分店、分房与库存分别统计；当晚占用按所示日期，账面余床含锁房及预留，实际可分配须通过规则校验</p>
              </div>
              <button type="button" class="tr-link-btn" data-action="set-project-subtab" data-id="${esc(pid)}" data-subtab="rooms">分房看板 →</button>
            </div>
            ${hotels.length === 0 ? '<div class="tr-empty">尚未分配酒店房态</div>' : `
              <div style="overflow-x:auto"><table class="tr-hotel-table tabular"><thead><tr><th>酒店</th><th>分店人数</th><th>已分房 / 待分房</th><th>房间 / 床位库存</th><th>当晚占用 / 账面余床</th></tr></thead><tbody>
                ${hotels.map((h) => `<tr><td><strong>${esc(h.name)}</strong><div class="tr-muted">${esc(h.occupancy_day || '暂无住宿日期')}</div></td><td>${safeNum(h.guests)}</td><td>${safeNum(h.assigned_people)} / ${safeNum(h.pending_people)}</td><td>${safeNum(h.inventory_rooms)} 间 / ${safeNum(h.inventory_beds)} 床</td><td>${h.pct == null || !h.inventory_rooms ? '待核实' : `${clampPct(h.pct)}% · 余 ${safeNum(h.available_beds)} 床`}</td></tr>`).join('')}
              </tbody></table></div>
            `}
          </div>

          <div class="tr-card">
            <div class="tr-card-head">
              <div>
                <h3 class="tr-card-title">VIP 关注与餐食忌口</h3>
                <p class="tr-card-sub">重点嘉宾实时行程与餐饮特殊需求</p>
              </div>
              <button type="button" class="tr-link-btn" data-action="set-project-subtab" data-id="${esc(pid)}" data-subtab="meals">餐食看板 →</button>
            </div>
            ${diets.length > 0 ? `
              <div class="tr-diet-strip">
                ${diets.map((dt) => `
                  <span class="tr-diet-pill" title="${esc((dt.guests || []).join('、'))}">
                    <strong>${esc(dt.note)}</strong>
                    <span class="tabular">${safeNum(dt.count)}人</span>
                  </span>
                `).join('')}
              </div>
            ` : ''}
            ${(demo.vip_list || []).length === 0 ? '<div class="tr-empty">暂无标记 VIP 或重点嘉宾</div>' : `
              <div class="tr-vip-table-wrap">
                <table class="master-table">
                  <thead>
                    <tr><th>姓名</th><th>部门</th><th>航班</th><th>酒店</th></tr>
                  </thead>
                  <tbody>
                    ${demo.vip_list.slice(0, 8).map((v) => `
                      <tr>
                        <td><strong>${esc(v.name)}</strong></td>
                        <td>${esc(v.dept)}</td>
                        <td>${esc(v.flight)}</td>
                        <td>${esc(v.hotel)}</td>
                      </tr>
                    `).join('')}
                  </tbody>
                </table>
              </div>
            `}
          </div>
        </section>
      ` : `
        <!-- Live Field Dispatch Board: Vehicle Cards + Flight Clusters -->
        <section class="tr-live-sec">
          <div class="tr-sec-head">
            <div>
              <h3 class="tr-card-title">发车时刻表 · 车辆聚合卡片</h3>
              <p class="tr-card-sub">按车次聚合乘车人员，现场接机志愿者可一眼核对“谁和谁同车”</p>
            </div>
            <button type="button" class="tr-link-btn" data-action="set-project-subtab" data-id="${esc(pid)}" data-subtab="transfers">去接送机排车 →</button>
          </div>
          ${transfers.length === 0 ? `
            <div class="tr-card"><div class="tr-empty">暂无已派车次（在「接送机安排」分配车辆后，此处自动生成现场发车大屏）</div></div>
          ` : `
            <div class="tr-cluster-grid">
              ${transfers.map((tr) => `
                <article class="tr-card tr-cluster-card">
                  <div class="tr-cluster-head">
                    <div class="tr-cluster-time tabular">${esc(tr.time || '待定')}</div>
                    <div class="tr-cluster-meta">
                      <strong>${esc(tr.bus)}</strong>
                      <span class="tr-muted">${esc(tr.date || '')}</span>
                    </div>
                    <span class="tr-pill is-ok tabular">${safeNum(tr.count)} 人</span>
                  </div>
                  <div class="tr-guest-pills">
                    ${(tr.guests || []).map((g) => `
                      <span class="tr-guest-chip ${g.is_vip ? 'is-vip' : ''}" title="${esc(`${g.dept}${g.flight ? ' · ' + g.flight : ''}`)}">
                        ${esc(g.name)}
                      </span>
                    `).join('')}
                  </div>
                </article>
              `).join('')}
            </div>
          `}
        </section>

        <section class="tr-live-sec">
          <div class="tr-sec-head">
            <div>
              <h3 class="tr-card-title">同航班 / 车次聚合卡片</h3>
              <p class="tr-card-sub">按航班号聚合同行人员，遇延误或取消时一目了然影响名单</p>
            </div>
            <button type="button" class="tr-link-btn" data-action="set-project-subtab" data-id="${esc(pid)}" data-subtab="trips">去航班信息 →</button>
          </div>
          ${flightGroups.length === 0 ? `
            <div class="tr-card"><div class="tr-empty">暂无航班/车次记录</div></div>
          ` : `
            <div class="tr-cluster-grid">
              ${flightGroups.map((fg) => `
                <article class="tr-card tr-cluster-card">
                  <div class="tr-cluster-head">
                    <div class="tr-cluster-code tabular">${esc(fg.code)}</div>
                    <div class="tr-cluster-meta">
                      <span>${esc(fg.date || '')} ${esc(fg.time || '')}</span>
                    </div>
                    <span class="tr-pill tabular">${safeNum(fg.count)} 人</span>
                  </div>
                  <div class="tr-guest-pills">
                    ${(fg.guests || []).map((g) => `
                      <span class="tr-guest-chip ${g.is_vip ? 'is-vip' : ''}" title="${esc(g.dept)}">${esc(g.name)}</span>
                    `).join('')}
                  </div>
                </article>
              `).join('')}
            </div>
          `}
        </section>
      `}
      </div>
    </div>
  `;
}
