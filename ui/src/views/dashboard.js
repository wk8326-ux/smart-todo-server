import { icon } from '../icons.js';
import { esc, state } from '../state.js';

export const WIDGETS = [
  ['kpi_overview','全局就绪总览',12],['risk_radar','风险与待办雷达',6],
  ['flight_spline','航班波峰曲线',6],['transfer_scatter','接送机运力分布',6],
  ['rooms_donut','住宿水位结构',6],['people_meals','人员构成与餐食忌口',12],
];
export const defaultDashboardLayout = modules => WIDGETS.filter(([id]) => id === 'kpi_overview' || id === 'risk_radar' || id === 'flight_spline' && modules.includes('trips') || id === 'transfer_scatter' && modules.includes('transfers') || id === 'rooms_donut' && modules.includes('rooms') || id === 'people_meals' && modules.some(m => ['master','meals'].includes(m))).map(([id,,span])=>({id,enabled:true,span}));
const n = v => Math.max(0, Number(v) || 0);
const empty = text => `<p class="db-empty">${esc(text)}</p>`;
const attrs = (action, extra={}) => `data-action="${action}" ${Object.entries(extra).map(([k,v])=>`data-${k}="${esc(String(v))}"`).join(' ')}`;
const btn = (label,action,extra={}, cls='') => `<button type="button" class="db-btn ${cls}" ${attrs(action,extra)}>${label}</button>`;
const progress = (value,color='var(--accent)') => `<span class="db-track"><span style="width:${Math.min(100,n(value))}%;background:${color}"></span></span>`;
const jump = (label,key,cls='') => btn(esc(label),'dash-drill',{key},cls);
const colors = ['var(--accent)','var(--db-info)','var(--db-violet)','var(--text-3)'];

function donut(parts, label, keyPrefix) {
  const total = parts.reduce((sum,p)=>sum+n(p.count),0);
  let offset=0;
  const arcs = parts.map((p,i)=>{
    const fraction=total?n(p.count)/total:0, start=offset; offset+=fraction*100;
    return `<circle cx="80" cy="80" r="59" pathLength="100" fill="none" stroke="${colors[i%colors.length]}" stroke-width="13" stroke-dasharray="${fraction*100} ${100-fraction*100}" stroke-dashoffset="${-start}" transform="rotate(-90 80 80)"/>`;
  }).join('');
  return `<div class="db-donut-wrap"><svg class="db-donut" viewBox="0 0 160 160" role="img" aria-label="${esc(parts.map(p=>`${p.label} ${n(p.count)}`).join('，'))}"><circle cx="80" cy="80" r="59" fill="none" stroke="var(--bg-surface)" stroke-width="13"/>${arcs}<text x="80" y="80" class="db-donut-number">${total}</text><text x="80" y="102" class="db-donut-label">${esc(label)}</text></svg><div class="db-legend">${parts.map((p,i)=>btn(`<i style="background:${colors[i%colors.length]}"></i><span>${esc(p.label)}</span><strong>${n(p.count)}</strong>`,keyPrefix?'dash-drill':'dash-room-segment',keyPrefix?{key:keyPrefix+p.key}:{key:p.key},'db-legend-row')).join('')}</div></div>`;
}

function kpis(d) {
  const k=d.kpi, mods=d.modules || [];
  const cards = [
    ['master','有效总人数',k.total_guests,`VIP ${n(k.vip_count)} 人`,100,'master:all','人'],
    ['trips','航班齐备率',k.roundtrip_ready_pct,`去缺 ${n(k.missing_trip_count)} · 返缺 ${n(k.missing_dep_trip_count)}`,k.roundtrip_ready_pct,'trips:incomplete','%'],
    ['rooms','住宿分房率',k.room_assigned_pct,`${n(k.room_assigned_count)}/${n(k.needs_room_count)} 人 · ${(d.hotels||[]).length} 酒店/${(d.hotels||[]).reduce((s,h)=>s+n(h.inventory_rooms),0)} 房`,k.room_assigned_pct,'rooms:pending','%'],
    ['transfers','接送机覆盖率',k.transfer_coverage_pct,`${n(k.transfer_assigned_batch_count)}/${n(k.transfer_batch_count)} 批 · 待并 ${n(k.scatter_people_count)} 人`,k.transfer_coverage_pct,'transfers:pending','%'],
  ].filter(([m])=>mods.includes(m));
  return `<div class="db-section-top"><h2>全局就绪总览</h2>${btn(icon('grid')+'<span>切换布局</span>','dash-kpi-style',{},'db-style-toggle')}</div><div class="db-kpis ${state.dashboard.kpiStyle==='segment'?'is-segment':''}">${cards.map(([,label,value,sub,pct,key,unit])=>`<button type="button" class="db-kpi" ${attrs('dash-drill',{key})}><span>${label}</span><strong>${n(value)}<small>${unit}</small></strong>${progress(pct)}<span class="db-kpi-sub" title="${esc(sub)}">${esc(sub)}</span></button>`).join('')}</div>`;
}
function risks(d) {
  const k=d.kpi,mods=d.modules||[];
  const rows=[['跨模块审批单',k.pending_collab_count,'approvals'],['数据冲突告警',k.conflicts_count,'conflicts']];
  if(mods.includes('master'))rows.push(['缺手机号',k.missing_phone_count,'master:missing_phone']);
  if(mods.includes('trips'))rows.push(['多航段待核对',k.multileg_review_count,'trips:multileg']);
  return `<h2>风险与待办雷达</h2><div class="db-risks">${rows.map(([label,count,key])=>btn(`<span>${label}</span><strong class="${n(count)?'db-warning':''}">${n(count)}</strong>`,'dash-drill',{key},'db-risk')).join('')}</div>${details(d,'conflicts')}`;
}
function dateControls(d,widget,days) {
  const saved=state.dashboard.chartDays?.[widget];
  const day=days.includes(saved)?saved:days[0]||'';
  return {day,html:days.length>1?`<label class="db-date">日期<select aria-label="${widget==='flight'?'航班':'接送'}日期" data-dashboard-date="${widget}">${days.map(v=>`<option ${v===day?'selected':''} value="${esc(v)}">${esc(v)}</option>`).join('')}</select></label>`:`<span class="db-caption">${esc(day||'尚无日期')}</span>`};
}
function flight(d) {
  const dir=state.dashboard.direction, data=d[dir==='departure'?'departure_peaks':'arrival_peaks']||[];
  const {day,html}=dateControls(d,'flight',[...new Set(data.map(p=>p.date))].sort());
  const records=data.filter(p=>p.date===day);
  const first=Math.min(...records.map(p=>Number(p.hour.slice(0,2)))), last=Math.max(...records.map(p=>Number(p.hour.slice(0,2))));
  const peaks=records.length?Array.from({length:last-first+1},(_,i)=>records.find(p=>Number(p.hour.slice(0,2))===first+i)||{date:day,hour:String(first+i).padStart(2,'0')+':00',count:0,flights:[]}):[];
  const top=`<div class="db-section-top"><h2>航班波峰曲线</h2><div class="db-inline">${btn('去程','dash-direction',{dir:'arrival'},dir==='arrival'?'is-active':'')}${btn('返程','dash-direction',{dir:'departure'},dir==='departure'?'is-active':'')}</div></div><div class="db-section-top"><span class="db-caption">${dir==='arrival'?'抵达':'离港'}人数 · 点击时段看名单</span>${html}</div>`;
  if(!peaks.length)return top+empty('暂无有效航班时刻');
  const max=Math.max(1,...peaks.map(p=>n(p.count)));
  const hours=peaks.map(p=>Number(p.hour.slice(0,2))), lo=Math.max(0,Math.min(...hours)-1), hi=Math.min(23,Math.max(...hours)+1);
  const points=peaks.map((p,i)=>({x:42+(hours[i]-lo)/Math.max(1,hi-lo)*458,y:156-n(p.count)/max*120,p}));
  let path=`M ${points[0].x} ${points[0].y}`;
  for(let i=1;i<points.length;i++){const a=points[i-1],b=points[i],mid=(a.x+b.x)/2;path+=` C ${mid} ${a.y}, ${mid} ${b.y}, ${b.x} ${b.y}`;}
  const area=path+` L ${points.at(-1).x} 156 L ${points[0].x} 156 Z`;
  return top+`<svg class="db-chart" viewBox="0 0 540 196" aria-label="${esc(day)}航班波峰"><path d="${area}" fill="var(--accent-bg)"/><path d="${path}" stroke="var(--accent)" stroke-width="2" fill="none"/>${[0,max].map(v=>`<text x="28" y="${160-v/max*120}" text-anchor="end">${v}</text>`).join('')}${points.map(({x,y,p},i)=>`<g role="button" tabindex="0" aria-label="${esc(p.hour)} ${p.count} 人，展开班次" ${attrs('dash-select',{kind:'flight',key:dir+'|'+day+'|'+p.hour})}><circle cx="${x}" cy="${y}" r="15" fill="transparent"/><circle cx="${x}" cy="${y}" r="4" fill="var(--accent)"/><text x="${x}" y="${y-13}" text-anchor="middle">${p.count}</text>${(i%Math.max(1,Math.ceil(points.length/5))===0&&points.length-1-i>=Math.ceil(points.length/5))||i===points.length-1?`<text x="${x}" y="184" text-anchor="middle">${esc(p.hour)}</text>`:''}</g>`).join('')}</svg><div class="db-point-list">${records.map(p=>btn(`${esc(p.hour)} · ${p.count}人`,'dash-select',{kind:'flight',key:dir+'|'+day+'|'+p.hour},'db-chip')).join('')}</div>`+details(d,'flight');
}
function scatter(d) {
  const data=d.transfer_scatter_points||[];
  const {day,html}=dateControls(d,'transfer',[...new Set(data.map(p=>p.date))].sort());
  const points=data.filter(p=>p.date===day);
  const clock=p=>{const m=/^(\d{2}):(\d{2})/.exec(p.depart_time||p.time);return m?Number(m[1])+Number(m[2])/60:null;};
  const times=points.map(clock).filter(v=>v!==null),lo=Math.min(8,...times),hi=Math.max(22,...times),max=Math.max(1,...points.map(p=>p.count));
  const shade=p=>p.status==='conflict'?'var(--danger)':p.assigned?'var(--ok-text)':'var(--db-violet)';
  return `<div class="db-section-top"><h2>接送机运力分布</h2>${html}</div><p class="db-caption">绿：已安排 · 红：超载/撞车 · 紫：待并散客</p>${!points.length?empty('暂无接送批次'):`<svg class="db-chart" viewBox="0 0 540 204" aria-label="接送时段与批次人数">${[0,max].map(v=>`<text x="28" y="${163-v/max*120}" text-anchor="end">${v}</text>`).join('')}${[lo,(lo+hi)/2,hi].map(h=>`<text x="${48+(h-lo)/(hi-lo)*442}" y="194" text-anchor="middle">${String(Math.floor(h)).padStart(2,'0')}:00</text>`).join('')}${points.filter(p=>clock(p)!==null).map(p=>`<g tabindex="0" role="button" aria-label="${esc(p.code)} ${p.count} 人 ${esc(p.vehicle)}" ${attrs('dash-select',{kind:'transfer',key:p.id})}><circle cx="${48+(clock(p)-lo)/(hi-lo)*442}" cy="${160-p.count/max*120}" r="${Math.max(9,Math.sqrt(p.count/max)*19)}" fill="${shade(p)}" fill-opacity=".66"/><text x="${48+(clock(p)-lo)/(hi-lo)*442}" y="${164-p.count/max*120}" text-anchor="middle" class="db-bubble-label">${p.count}</text></g>`).join('')}</svg><div class="db-point-list">${points.map(p=>btn(`${esc(p.depart_time||p.time||'时刻待定')} · ${esc(p.code)} · ${p.count}人`,'dash-select',{kind:'transfer',key:p.id},'db-chip')).join('')}</div>`}${details(d,'transfer')}`;
}
function rooms(d) {
  const day=d.occupancy_day,hotels=d.hotels||[];
  return `<div class="db-section-top"><h2>住宿水位结构</h2><label class="db-date">住宿夜<input type="date" aria-label="住宿统计日期" data-dashboard-date="rooms" value="${esc(day||'')}"/></label></div><p class="db-caption">${esc(day||'暂无住宿日期')} 当晚床位 · 已分房按有效人员去重</p><div class="db-room-layout">${donut(d.room_waterline||[],'床位','')}<div class="db-hotels">${hotels.map(h=>`<button type="button" class="db-hotel" ${attrs('dash-hotel',{hid:h.id})}><span class="db-hotel-top"><span>${esc(h.name)}</span><strong>${h.occupied_beds}/${h.inventory_beds} 床</strong></span>${progress(h.pct,'var(--ok-text)')}<span class="db-hotel-sub">${h.inventory_rooms} 房 · 待入住 ${h.awaiting_beds} · ${h.closed?'已封账':'未封账'}${h.overbooked_beds?' · 超额 '+h.overbooked_beds:''}</span></button>`).join('')||empty('尚未录入酒店房间库存')}</div></div>${details(d,'rooms')}`;
}
function people(d) {
  const demo=d.demographics, k=d.kpi;
  return `<h2>人员构成与餐食忌口</h2><div class="db-people-layout">${demo?donut(demo.people_split||[],'有效人员','master:'):''}${demo?`<div class="db-departments"><div class="db-section-top"><h3>部门 Top 8</h3><span class="db-caption">金：客户 · 紫：工作人员</span></div>${(demo.top_depts||[]).map(p=>`<button type="button" class="db-department" title="客户 ${n(p.clients)} · 工作人员 ${n(p.staff)}" aria-label="${esc(p.name)}，共${p.count}人，客户${n(p.clients)}，工作人员${n(p.staff)}" ${attrs('dash-drill',{key:'master:dept:'+p.name})}><span class="db-dept-label"><span title="${esc(p.name)}">${esc(p.name)}</span><strong>${p.count}</strong></span><span class="db-dept-track"><i style="width:${100*n(p.clients)/Math.max(1,...demo.top_depts.map(d=>n(d.count)))}%;background:var(--accent)"></i><i style="width:${100*n(p.staff)/Math.max(1,...demo.top_depts.map(d=>n(d.count)))}%;background:var(--db-violet)"></i></span></button>`).join('')||empty('暂无部门数据')}</div>`:''}${(d.modules||[]).includes('meals')?`<div class="db-meal-summary"><h3>餐食安排</h3>${jump('待排桌 '+n(k.meal_pending_count)+' 人','meals:pending','db-meal-pending')}<p class="db-caption">特殊忌口 · 同一人员可有多项</p><div class="db-diets">${(d.diet_breakdown||[]).map(p=>jump(p.label+' '+p.count,'meals:diet:'+p.label,'db-chip')).join('')||empty('暂无特殊忌口')}</div></div>`:''}</div>`;
}
export function dashboardDetails(d,kind,key) {
  if(kind==='flight') {
    const [dir,day,hour]=key.split('|');
    const peak=(d[dir==='departure'?'departure_peaks':'arrival_peaks']||[]).find(p=>p.date===day&&p.hour===hour);
    return {title:`${day} ${hour} · ${peak?.count||0} 人`,groups:(peak?.flights||[]).map(p=>({title:p.code+' '+p.time,guests:p.guests}))};
  }
  if(kind==='transfer') {
    const p=(d.transfer_scatter_points||[]).find(p=>p.id===key);
    return {title:p?`${p.code} · ${p.vehicle} · ${p.count} 人`: '批次不存在',groups:p?[{title:`${p.date} ${p.depart_time||p.time||'时刻待定'} · ${p.direction==='arrival'?'接机':'送机'} · ${p.station}${p.overcapacity?' · 超载：拼车 '+p.pooled_riders+' / '+p.seats+' 座':''}${p.schedule_conflict?' · 车辆时段冲突':''}`,guests:p.guests}]:[]};
  }
  if(kind==='conflicts') return {title:'数据冲突告警',groups:(d.conflict_details||[]).map(c=>({title:c.desc,guests:[]}))};
  if(kind==='rooms') {
    const labels={checked_in:'已分入住中',awaiting:'已分待入住',available:'空余可调床位',reserved:'预留床位'};
    const field={checked_in:'checked_in_beds',awaiting:'awaiting_beds',available:'available_beds',reserved:'reserved_beds'}[key];
    return {title:`${d.occupancy_day||'暂无日期'} · ${labels[key]||''}`,groups:(d.hotels||[]).map(h=>({title:`${h.name} · ${n(h[field])} 床${h.closed?' · 已封账':''}`,guests:[]}))};
  }
  return {title:'',groups:[]};
}
function details(d,kind) {
  const sel=state.dashboard.selection;
  if(!sel||sel.kind!==kind)return '';
  const content=dashboardDetails(d,kind,sel.key);
  return `<div class="db-details" aria-live="polite"><div class="db-section-top"><strong>${esc(content.title)}</strong>${btn('收起','dash-select',{kind:'',key:''})}</div>${content.groups.map(g=>`<div class="db-detail-group"><span>${esc(g.title)}</span><div class="db-name-list">${(g.guests||[]).map(p=>`<span title="${esc(p.dept||'')}">${esc(p.name)}</span>`).join('')}</div></div>`).join('')}</div>`;
}
function customizer(d) {
  if(!state.dashboard.customizeOpen)return '';
  const layout=state.dashboard.layout||d.layout||[];
  return `<div class="db-drawer-backdrop" data-action="dash-custom-close"><aside class="db-customizer" role="dialog" aria-modal="true" aria-label="自定义看板" data-dashboard-drawer><div class="db-section-top"><h2>自定义看板</h2>${btn('关闭','dash-custom-close')}</div><p class="db-caption">按当前账号保存，权限变化后自动过滤。</p><div class="db-custom-list">${layout.map((w,i)=>`<div class="db-custom-row"><button type="button" class="db-widget-toggle" aria-pressed="${w.enabled}" ${attrs('dash-layout',{op:'toggle',wid:w.id})}>${icon(w.enabled?'check':'plus')}<span>${esc(WIDGETS.find(x=>x[0]===w.id)?.[1]||w.id)}</span></button><div class="db-inline">${btn('↑','dash-layout',{op:'up',wid:w.id},i===0?'is-disabled':'')}${btn('↓','dash-layout',{op:'down',wid:w.id},i===layout.length-1?'is-disabled':'')}${btn(w.span===12?'通栏':'半宽','dash-layout',{op:'span',wid:w.id})}</div></div>`).join('')}</div><p class="db-caption" role="status">${esc(state.dashboard.saveStatus||'')}</p>${btn('恢复默认','dash-layout',{op:'reset'})}</aside></div>`;
}
export function renderDashboardSubView(project) {
  const pid=project.id,d=state.dashboard.dataByProject[pid],error=state.dashboard.errorByProject[pid];
  if(!d)return `<div class="db-dashboard">${empty(state.dashboard.loading?'正在聚合项目态势…':error||'暂无态势数据')}${btn('重新加载','dash-refresh',{id:pid})}</div>`;
  const layout=state.dashboard.layout||d.layout||defaultDashboardLayout(d.modules||[]),renderers={kpi_overview:kpis,risk_radar:risks,flight_spline:flight,transfer_scatter:scatter,rooms_donut:rooms,people_meals:people};
  const live=state.dashboard.mode==='live';
  const shown=layout.filter(w=>w.enabled&&renderers[w.id]);
  const ordered=live?[...shown].sort((a,b)=>['risk_radar','transfer_scatter','flight_spline','rooms_donut','kpi_overview','people_meals'].indexOf(a.id)-['risk_radar','transfer_scatter','flight_spline','rooms_donut','kpi_overview','people_meals'].indexOf(b.id)):shown;
  return `<div class="db-dashboard ${state.dashboard.fullscreen?'is-fullscreen':''}"><div class="db-toolbar"><div class="db-inline">${btn(icon('grid')+'<span>筹备汇报</span>','dash-set-mode',{mode:'prep'},!live?'is-active':'')}${btn(icon('radar')+'<span>现场调度</span>','dash-set-mode',{mode:'live'},live?'is-active':'')}</div><div class="db-inline"><span class="db-updated">${state.dashboard.loading?'更新中…':new Date(d.generated_at*1000).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'})+' 更新'}</span>${btn(icon('settings')+'<span>自定义看板</span>','dash-custom-open')}${btn(icon('screen')+`<span>${state.dashboard.fullscreen?'退出投屏':'投屏'}</span>`,'dash-toggle-fullscreen')}</div></div>${error?`<p role="alert" class="db-error">${esc(error)}</p>`:''}<div class="db-grid">${ordered.map(w=>`<section class="db-widget span-${w.span===6?6:12}" data-widget="${w.id}">${renderers[w.id](d)}</section>`).join('')||empty('所有积木已隐藏，可在自定义看板中恢复。')}</div>${customizer(d)}</div>`;
}
