import { icon } from '../icons.js';
import { esc, state } from '../state.js';
import {chartPicker, chartType, DEFAULT_CHARTS, renderChart, palette} from './dashboard_charts.js';

export const WIDGETS = [
  ['kpi_overview','全局就绪总览',12],['risk_radar','风险与待办雷达',6],
  ['flight_spline','航班波峰曲线',6],['transfer_scatter','接送机运力分布',6],
  ['rooms_donut','住宿水位结构',6],['people_meals','人员构成与餐食忌口',12],
];
export const defaultDashboardLayout = modules => WIDGETS.filter(([id]) => id === 'kpi_overview' || id === 'risk_radar' || id === 'flight_spline' && modules.includes('trips') || id === 'transfer_scatter' && modules.includes('transfers') || id === 'rooms_donut' && modules.includes('rooms') || id === 'people_meals' && modules.some(m => ['master','meals'].includes(m))).map(([id,,span])=>({id,enabled:true,span,...(DEFAULT_CHARTS[id]?{chart:DEFAULT_CHARTS[id]}:{})}));
const n = v => Math.max(0, Number(v) || 0);
const empty = text => `<p class="db-empty">${esc(text)}</p>`;
const attrs = (action, extra={}) => `data-action="${action}" ${Object.entries(extra).map(([k,v])=>`data-${k}="${esc(String(v))}"`).join(' ')}`;
const btn = (label,action,extra={}, cls='') => `<button type="button" class="db-btn ${cls}" ${attrs(action,extra)}>${label}</button>`;
const progress = (value,color='var(--accent)') => `<span class="db-track"><span style="width:${Math.min(100,n(value))}%;background:${color}"></span></span>`;
const jump = (label,key,cls='') => btn(esc(label),'dash-drill',{key},cls);

const KPI_MODE_META = {
  cards: { label: '进度条', svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M4 8h16"/><path d="M4 16h11"/></svg>' },
  ring: { label: '环形进度', svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><circle cx="12" cy="12" r="9" opacity="0.35"/><path d="M12 3a9 9 0 1 1-6.36 2.64"/></svg>' },
  gauge: { label: '半圆仪表盘', svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M4 17a8 8 0 0 1 16 0"/><path d="m12 17 3.5-5.5"/></svg>' },
};

function renderKpiCard(label, value, sub, pct, key, unit, mode) {
  const val = n(value);
  const ratio = Math.min(100, n(pct));
  if (mode === 'ring') {
    const r = 25;
    const c = 2 * Math.PI * r;
    const offset = c * (1 - ratio / 100);
    const centerText = unit === '%' ? `${val}%` : `${val}`;
    return `<button type="button" class="db-kpi is-ring" ${attrs('dash-drill',{key})}><div class="db-kpi-ring-info"><span class="db-kpi-lbl">${label}</span><strong>${val}<small>${unit}</small></strong><span class="db-kpi-sub" title="${esc(sub)}">${esc(sub)}</span></div><div class="db-ring-box" aria-hidden="true"><svg class="db-ring-svg" viewBox="0 0 64 64"><circle class="db-ring-bg" cx="32" cy="32" r="${r}"/><circle class="db-ring-fg" cx="32" cy="32" r="${r}" stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${offset.toFixed(1)}"/></svg><span class="db-ring-center">${esc(centerText)}</span></div></button>`;
  }
  if (mode === 'gauge') {
    const r = 38;
    const halfC = Math.PI * r;
    const offset = halfC * (1 - ratio / 100);
    return `<button type="button" class="db-kpi is-gauge" ${attrs('dash-drill',{key})}><span class="db-kpi-lbl">${label}</span><div class="db-gauge-box"><svg class="db-gauge-svg" viewBox="0 0 104 54" aria-hidden="true"><path class="db-gauge-bg" d="M 14 48 A 38 38 0 0 1 90 48"/><path class="db-gauge-fg" d="M 14 48 A 38 38 0 0 1 90 48" stroke-dasharray="${halfC.toFixed(1)}" stroke-dashoffset="${offset.toFixed(1)}"/></svg><div class="db-gauge-center">${val}<small>${unit}</small></div></div><span class="db-kpi-sub" title="${esc(sub)}">${esc(sub)}</span></button>`;
  }
  return `<button type="button" class="db-kpi" ${attrs('dash-drill',{key})}><span class="db-kpi-lbl">${label}</span><strong>${val}<small>${unit}</small></strong>${progress(ratio)}<span class="db-kpi-sub" title="${esc(sub)}">${esc(sub)}</span></button>`;
}

function kpis(d) {
  const k=d.kpi, mods=d.modules || [];
  const cards = [
    ['master','有效总人数',k.total_guests,`VIP ${n(k.vip_count)} 人`,100,'master:all','人'],
    ['trips','航班齐备率',k.roundtrip_ready_pct,`去缺 ${n(k.missing_trip_count)} · 返缺 ${n(k.missing_dep_trip_count)}`,k.roundtrip_ready_pct,'trips:incomplete','%'],
    ['rooms','住宿分房率',k.room_assigned_pct,`${n(k.room_assigned_count)}/${n(k.needs_room_count)} 人 · ${(d.hotels||[]).length} 酒店/${(d.hotels||[]).reduce((s,h)=>s+n(h.inventory_rooms),0)} 房`,k.room_assigned_pct,'rooms:pending','%'],
    ['transfers','接送机覆盖率',k.transfer_coverage_pct,`${n(k.transfer_assigned_batch_count)}/${n(k.transfer_batch_count)} 批 · 待并 ${n(k.scatter_people_count)} 人`,k.transfer_coverage_pct,'transfers:pending','%'],
  ].filter(([m])=>mods.includes(m));
  const mode = KPI_MODE_META[state.dashboard.kpiStyle] ? state.dashboard.kpiStyle : 'cards';
  const meta = KPI_MODE_META[mode];
  return `<div class="db-section-top"><h2>全局就绪总览</h2>${btn(meta.svg+`<span>切换样式：${meta.label}</span>`,'dash-kpi-style',{},'db-style-toggle')}</div><div class="db-kpis is-mode-${mode}">${cards.map(([,label,value,sub,pct,key,unit])=>renderKpiCard(label,value,sub,pct,key,unit,mode)).join('')}</div>`;
}
function risks(d) {
  const k=d.kpi,mods=d.modules||[];
  const rows=[['跨模块审批单',k.pending_collab_count,'approvals'],['数据冲突告警',k.conflicts_count,'conflicts']];
  if(mods.includes('master'))rows.push(['缺手机号',k.missing_phone_count,'master:missing_phone']);
  if(mods.includes('trips'))rows.push(['多航段待核对',k.multileg_review_count,'trips:multileg']);
  return `<h2>风险与待办雷达</h2><div class="db-risks">${rows.map(([label,count,key])=>btn(`<span>${label}</span><strong class="${n(count)?'db-warning':''}">${n(count)}</strong>`,'dash-drill',{key},'db-risk')).join('')}</div>${details(d,'conflicts')}`;
}
const chartFor = (id,d) => chartType(id,(state.dashboard.layout||d.layout)?.find(w=>w.id===id)?.chart);
const stamp = (day,time='00:00') => Date.parse(day+'T'+time+':00Z');
const shortDay = day => day.slice(5).replace('-','/');
function cycleDays(days) {
  if(!days.length)return [];
  const start=stamp(days[0]),end=stamp(days.at(-1)),length=Math.round((end-start)/86400000)+1;
  if(!Number.isFinite(length)||length<1||length>3661)return days;
  return Array.from({length},(_,i)=>new Date(start+i*86400000).toISOString().slice(0,10));
}
function dateControls(d,widget,days) {
  const saved=widget==='rooms'?state.dashboard.selectedDayByProject[d.project_id]:state.dashboard.chartDaysByProject?.[d.project_id]?.[widget];
  const day=days.includes(saved)?saved:'';
  return {day,html:`<label class="db-date">范围<select aria-label="${{flight:'航班',transfer:'接送',rooms:'住宿'}[widget]}范围" data-dashboard-date="${widget}"><option value="" ${!day?'selected':''}>全周期${days.length?' · '+days.length+'天':''}</option>${days.map(v=>`<option ${v===day?'selected':''} value="${esc(v)}">${esc(v)}</option>`).join('')}</select></label>`};
}
function flight(d) {
  const dir=state.dashboard.direction||'all',type=chartFor('flight_spline',d);
  const directions=dir==='all'?['arrival','departure']:[dir];
  const peaks=directions.flatMap(direction=>(d[direction+'_peaks']||[]).map(p=>({...p,direction})));
  const days=cycleDays([...new Set(peaks.map(p=>p.date))].sort());
  const {day,html}=dateControls(d,'flight',days);
  const series=directions.map((direction,i)=>({label:direction==='arrival'?'去程抵达':'返程离港',color:palette[direction==='arrival'?0:1]}));
  let buckets;
  if(day) {
    buckets=Array.from({length:24},(_,hour)=>({label:day+' '+String(hour).padStart(2,'0')+':00',tick:String(hour).padStart(2,'0')+':00',key:String(hour).padStart(2,'0')+':00',date:day}));
  } else if(days.length) {
    buckets=cycleDays(days).map(date=>({label:date,tick:shortDay(date),key:'all',date}));
  } else buckets=[];
  const rows=buckets.map(b=>{const values=directions.map(direction=>peaks.filter(p=>p.date===b.date&&p.direction===direction&&(!day||p.hour===b.key)).reduce((sum,p)=>sum+n(p.count),0));return {...b,values,value:values.reduce((a,b)=>a+b,0),x:stamp(b.date,day?b.key:'00:00'),extra:{kind:'flight',key:dir+'|'+b.date+'|'+b.key}};});
  const donutRows=directions.map((direction,i)=>({label:series[i].label,value:peaks.filter(p=>p.direction===direction&&(!day||p.date===day)).reduce((sum,p)=>sum+n(p.count),0),color:series[i].color,extra:{kind:'flight',key:direction+'|'+(day||'all')+'|all'}}));
  return `<div class="db-section-top"><h2>航班波峰曲线</h2>${chartPicker('flight_spline',type)}</div><div class="db-section-top"><div class="db-inline">${[['all','去返程'],['arrival','去程'],['departure','返程']].map(([key,label])=>btn(label,'dash-direction',{dir:key},dir===key?'is-active':'')).join('')}</div>${html}</div><p class="db-caption">${day?'按小时':'全周期按日期'} · 人次（去返程分别计入） · 点击节点看班次</p>`+renderChart({type,rows,series,unit:'人次',donutRows,ariaLabel:'航班'+(day||'全周期')})+details(d,'flight');
}
function scatter(d) {
  const type=chartFor('transfer_scatter',d),data=d.transfer_scatter_points||[];
  const days=cycleDays([...new Set(data.map(p=>p.date))].sort());
  const {day,html}=dateControls(d,'transfer',days),points=data.filter(p=>!day||p.date===day);
  const status=p=>p.status==='conflict'?'conflict':p.assigned?'assigned':'pending';
  const statusRows=[['assigned','已安排','var(--ok-text)'],['conflict','超载 / 撞车','var(--danger)'],['pending','待派车 / 待并散客','var(--db-violet)']];
  const series=statusRows.map(([,label,color])=>({label,color}));
  const clock=p=>/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(p.depart_time||p.time||'')?p.depart_time||p.time:'';
  const scatterRows=points.filter(p=>clock(p)).map(p=>({label:p.date+' '+clock(p)+' '+p.code+' · '+(p.vehicle||'待派车')+' · '+(p.direction==='arrival'?'接机':'送机')+' · '+statusRows.find(([key])=>key===status(p))[1],tick:day?clock(p):shortDay(p.date),x:stamp(p.date,clock(p)),value:p.count,color:statusRows.find(([key])=>key===status(p))[2],extra:{kind:'transfer',key:p.id}})).sort((a,b)=>a.x-b.x);
  const buckets=day?Array.from({length:24},(_,hour)=>({date:day,time:String(hour).padStart(2,'0')+':00'})):days.map(date=>({date,time:''}));
  const grouped=buckets.map(({date,time})=>{const values=statusRows.map(([key])=>points.filter(p=>p.date===date&&status(p)===key&&(!time||clock(p).slice(0,2)===time.slice(0,2))).reduce((sum,p)=>sum+n(p.count),0));return {label:date+(time?' '+time:''),tick:time||shortDay(date),x:stamp(date,time||'00:00'),values,value:values.reduce((a,b)=>a+b,0),extra:{kind:'transfer-day',key:date+(time?'|'+time:'')}};});
  const tableRows=points.map(p=>({label:p.date+' '+(clock(p)||'时刻待定')+' '+p.code+' · '+(p.vehicle||'待派车')+' · '+statusRows.find(([key])=>key===status(p))[1],value:p.count,extra:{kind:'transfer',key:p.id}}));
  const donutRows=statusRows.map(([key,label,color])=>({label,color,value:points.filter(p=>status(p)===key).reduce((sum,p)=>sum+n(p.count),0),extra:{kind:'transfer-status',key:key+'|'+(day||'all')}}));
  return `<div class="db-section-top"><h2>接送机运力分布</h2>${chartPicker('transfer_scatter',type)}</div><div class="db-section-top"><span class="db-caption">${day?'单日时段':'全周期日期与时段'} · 人次 · 点击看批次</span>${html}</div>`+renderChart({type,rows:type==='scatter'?scatterRows:type==='table'?tableRows:grouped,series:['scatter','table'].includes(type)?[{label:'绿：已安排 · 红：超载/撞车 · 紫：待安排',color:'var(--text-3)'}]:series,unit:'人次',donutRows,ariaLabel:'接送机'+(day||'全周期')})+(points.some(p=>!clock(p))?`<p class="db-caption">以下批次时刻待定，未放入时间散点图</p><div class="db-point-list">${points.filter(p=>!clock(p)).map(p=>btn(esc(p.date+' '+p.code+' · '+p.count+'人'),'dash-select',{kind:'transfer',key:p.id},'db-chip')).join('')}</div>`:'')+details(d,'transfer')+details(d,'transfer-day')+details(d,'transfer-status');
}
function rooms(d) {
  const type=chartFor('rooms_donut',d),timeline=d.room_timeline||[];
  const {day,html}=dateControls(d,'rooms',timeline.map(p=>p.date));
  const facts=timeline.filter(p=>!day||p.date===day),unit=day?'床':'床晚';
  const segments=[['checked_in_beds','已分入住中','checked_in'],['awaiting_beds','已分待入住','awaiting'],['available_beds','空余可调床位','available'],['reserved_beds','预留床位','reserved']];
  const donutRows=segments.map(([field,label,key],i)=>({label,value:facts.reduce((sum,p)=>sum+n(p[field]),0),color:palette[i],extra:{kind:'rooms',key:key+'|'+(day||'all')}}));
  const rows=facts.map(p=>({label:p.date,tick:shortDay(p.date),x:stamp(p.date),value:p.occupied_beds,values:[p.occupied_beds,p.inventory_beds],extra:{kind:'room-night',key:p.date}}));
  const hotels=(d.hotels||[]).map(h=>{const nights=facts.flatMap(p=>p.hotels||[]).filter(p=>p.id===h.id);const sum=field=>nights.reduce((s,p)=>s+n(p[field]),0);return {...h,occupied_beds:sum('occupied_beds'),inventory_beds:sum('inventory_beds'),awaiting_beds:sum('awaiting_beds'),closed_nights:nights.filter(p=>p.closed).length,overbooked_beds:sum('overbooked_beds'),pct:100*sum('occupied_beds')/Math.max(1,sum('inventory_beds'))};});
  return `<div class="db-section-top"><h2>住宿水位结构</h2>${chartPicker('rooms_donut',type)}</div><div class="db-section-top"><span class="db-caption">${day?day+' 当晚':`全周期 ${facts.length} 天`} · ${type==='donut'?'结构按'+unit+'累计':'逐晚床位'}</span>${html}</div>${d.room_timeline_warning?`<p class="db-error">${esc(d.room_timeline_warning)}</p>`:''}`+renderChart({type,rows,series:[{label:'已安排床位',color:palette[0]},{label:'库存床位',color:palette[3]}],unit:'床',donutRows,donutUnit:unit,ariaLabel:'住宿'+(day||'全周期')})+`<div class="db-hotels">${hotels.map(h=>`<button type="button" class="db-hotel" ${attrs('dash-hotel',{hid:h.id,day})}><span class="db-hotel-top"><span>${esc(h.name)}</span><strong>${h.occupied_beds}/${h.inventory_beds} ${unit}</strong></span>${progress(h.pct,'var(--ok-text)')}<span class="db-hotel-sub">${n(h.inventory_rooms)} 房 · 待入住 ${h.awaiting_beds} ${unit} · ${h.closed_nights?'封账 '+h.closed_nights+' 天':'未封账'}${h.overbooked_beds?' · 超额 '+h.overbooked_beds+' '+unit:''}</span></button>`).join('')||empty('尚未录入酒店房间库存')}</div>`+details(d,'rooms')+details(d,'room-night');
}
function people(d) {
  const demo=d.demographics, k=d.kpi, type=chartFor('people_meals',d);
  const rows=(demo?.people_split||[]).map((p,i)=>({label:p.label,value:p.count,color:palette[i],action:'dash-drill',extra:{key:'master:'+p.key}}));
  return `<div class="db-section-top"><h2>人员构成与餐食忌口</h2>${demo?chartPicker('people_meals',type):''}</div><div class="db-people-layout">${demo?`<div class="db-people-chart"><p class="db-caption">人员类别 · 人数</p>${renderChart({type,rows,unit:'人',categorical:true,ariaLabel:'人员构成'})}</div>`:''}${demo?`<div class="db-departments"><div class="db-section-top"><h3>部门 Top 8</h3><span class="db-caption">金：客户 · 紫：工作人员</span></div>${(demo.top_depts||[]).map(p=>`<button type="button" class="db-department" title="客户 ${n(p.clients)} · 工作人员 ${n(p.staff)}" aria-label="${esc(p.name)}，共${p.count}人，客户${n(p.clients)}，工作人员${n(p.staff)}" ${attrs('dash-drill',{key:'master:dept:'+p.name})}><span class="db-dept-label"><span title="${esc(p.name)}">${esc(p.name)}</span><strong>${p.count}</strong></span><span class="db-dept-track"><i style="width:${100*n(p.clients)/Math.max(1,...demo.top_depts.map(d=>n(d.count)))}%;background:var(--accent)"></i><i style="width:${100*n(p.staff)/Math.max(1,...demo.top_depts.map(d=>n(d.count)))}%;background:var(--db-violet)"></i></span></button>`).join('')||empty('暂无部门数据')}</div>`:''}${(d.modules||[]).includes('meals')?`<div class="db-meal-summary"><h3>餐食安排</h3>${jump('待排桌 '+n(k.meal_pending_count)+' 人','meals:pending','db-meal-pending')}<p class="db-caption">特殊忌口 · 同一人员可有多项</p><div class="db-diets">${(d.diet_breakdown||[]).map(p=>jump(p.label+' '+p.count,'meals:diet:'+p.label,'db-chip')).join('')||empty('暂无特殊忌口')}</div></div>`:''}</div>`;
}
export function dashboardDetails(d,kind,key) {
  if(kind==='flight') {
    const [dir,day,hour]=key.split('|');
    const dirs=dir==='all'?['arrival','departure']:[dir];
    const peaks=dirs.flatMap(direction=>(d[direction+'_peaks']||[]).filter(p=>(day==='all'||p.date===day)&&(hour==='all'||p.hour===hour)).map(p=>({...p,direction})));
    return {title:`${day==='all'?'全周期':day} ${hour==='all'?'':hour} · ${peaks.reduce((sum,p)=>sum+n(p.count),0)} 人次`,groups:peaks.flatMap(p=>(p.flights||[]).map(f=>({title:p.date+' '+(p.direction==='arrival'?'抵达':'离港')+' '+f.code+' '+f.time,guests:f.guests})))};
  }
  if(kind==='transfer-day'||kind==='transfer-status') {
    const [status,day,hour]=kind==='transfer-status'?key.split('|'):['all',...key.split('|')];
    const points=(d.transfer_scatter_points||[]).filter(p=>(day==='all'||p.date===day)&&(!hour||(p.depart_time||p.time||'').slice(0,2)===hour.slice(0,2))&&(status==='all'||(p.status==='conflict'?'conflict':p.assigned?'assigned':'pending')===status));
    return {title:(day==='all'?'全周期':day)+' · '+points.reduce((sum,p)=>sum+n(p.count),0)+' 人次',groups:points.map(p=>({title:p.date+' '+(p.depart_time||p.time||'时刻待定')+' '+p.code+' · '+p.vehicle+' · '+(p.direction==='arrival'?'接机':'送机'),guests:p.guests}))};
  }
  if(kind==='transfer') {
    const p=(d.transfer_scatter_points||[]).find(p=>p.id===key);
    return {title:p?`${p.code} · ${p.vehicle} · ${p.count} 人`: '批次不存在',groups:p?[{title:`${p.date} ${p.depart_time||p.time||'时刻待定'} · ${p.direction==='arrival'?'接机':'送机'} · ${p.station}${p.overcapacity?' · 超载：拼车 '+p.pooled_riders+' / '+p.seats+' 座':''}${p.schedule_conflict?' · 车辆时段冲突':''}`,guests:p.guests}]:[]};
  }
  if(kind==='conflicts') return {title:'数据冲突告警',groups:(d.conflict_details||[]).map(c=>({title:c.desc,guests:[]}))};
  if(kind==='room-night') {
    const night=(d.room_timeline||[]).find(p=>p.date===key);
    return {title:key+' · 当晚床位',groups:(night?.hotels||[]).map(h=>({title:`${h.name} · 已安排 ${h.occupied_beds}/${h.inventory_beds} 床 · 待入住 ${h.awaiting_beds} · 空余 ${h.available_beds}${h.closed?' · 已封账':''}`,guests:[],hotel:h.id,day:key}))};
  }
  if(kind==='rooms') {
    const [segment,day]=key.split('|');
    const labels={checked_in:'已分入住中',awaiting:'已分待入住',available:'空余可调床位',reserved:'预留床位'};
    const field={checked_in:'checked_in_beds',awaiting:'awaiting_beds',available:'available_beds',reserved:'reserved_beds'}[segment];
    const facts=(d.room_timeline||[]).filter(p=>day==='all'||p.date===day);
    return {title:`${day==='all'?'全周期':day} · ${labels[segment]||''}`,groups:facts.flatMap(p=>(p.hotels||[]).map(h=>({title:`${p.date} ${h.name} · ${n(h[field])} 床${h.closed?' · 已封账':''}`,guests:[],hotel:h.id,day:p.date})))};
  }
  return {title:'',groups:[]};
}
function details(d,kind) {
  const sel=state.dashboard.selection;
  if(!sel||sel.kind!==kind)return '';
  const content=dashboardDetails(d,kind,sel.key);
  return `<div class="db-details" aria-live="polite"><div class="db-section-top"><strong>${esc(content.title)}</strong>${btn('收起','dash-select',{kind:'',key:''})}</div>${content.groups.map(g=>`<div class="db-detail-group"><span>${esc(g.title)}</span>${g.hotel?btn('查看酒店','dash-hotel',{hid:g.hotel,day:g.day},'db-chip'):''}<div class="db-name-list">${(g.guests||[]).map(p=>`<span title="${esc(p.dept||'')}">${esc(p.name)}</span>`).join('')}</div></div>`).join('')}</div>`;
}
function customizer(d) {
  if(!state.dashboard.customizeOpen)return '';
  const layout=state.dashboard.layout||d.layout||[];
  return `<div class="db-drawer-backdrop" data-action="dash-custom-close"><aside class="db-customizer" role="dialog" aria-modal="true" aria-label="自定义看板" data-dashboard-drawer><div class="db-section-top"><h2>自定义看板</h2>${btn('关闭','dash-custom-close')}</div><p class="db-caption">按当前账号保存，权限变化后自动过滤。</p><div class="db-custom-list">${layout.map((w,i)=>`<div class="db-custom-row"><button type="button" class="db-widget-toggle" aria-pressed="${w.enabled}" ${attrs('dash-layout',{op:'toggle',wid:w.id})}>${icon(w.enabled?'check':'plus')}<span>${esc(WIDGETS.find(x=>x[0]===w.id)?.[1]||w.id)}</span></button><div class="db-inline">${btn('↑','dash-layout',{op:'up',wid:w.id},i===0?'is-disabled':'')}${btn('↓','dash-layout',{op:'down',wid:w.id},i===layout.length-1?'is-disabled':'')}${btn(w.span===12?'通栏':'半宽','dash-layout',{op:'span',wid:w.id})}${DEFAULT_CHARTS[w.id]?chartPicker(w.id,w.chart):''}</div></div>`).join('')}</div><p class="db-caption" role="status">${esc(state.dashboard.saveStatus||'')}</p>${btn('恢复默认','dash-layout',{op:'reset'})}</aside></div>`;
}
export function renderDashboardSubView(project) {
  const pid=project.id,d=state.dashboard.dataByProject[pid],error=state.dashboard.errorByProject[pid];
  if(!d)return `<div class="db-dashboard">${empty(state.dashboard.loading?'正在聚合项目态势…':error||'暂无态势数据')}${btn('重新加载','dash-refresh',{id:pid})}</div>`;
  const layout=state.dashboard.layout||d.layout||defaultDashboardLayout(d.modules||[]),renderers={kpi_overview:kpis,risk_radar:risks,flight_spline:flight,transfer_scatter:scatter,rooms_donut:rooms,people_meals:people};
  const live=state.dashboard.mode==='live';
  const shown=layout.filter(w=>w.enabled&&renderers[w.id]);
  const ordered=live?[...shown].sort((a,b)=>['risk_radar','transfer_scatter','flight_spline','rooms_donut','kpi_overview','people_meals'].indexOf(a.id)-['risk_radar','transfer_scatter','flight_spline','rooms_donut','kpi_overview','people_meals'].indexOf(b.id)):shown;
  return `<div class="db-dashboard ${state.dashboard.fullscreen?'is-fullscreen':''}"><div class="db-toolbar"><div class="db-inline">${btn(icon('grid')+'<span>筹备汇报</span>','dash-set-mode',{mode:'prep'},!live?'is-active':'')}${btn(icon('radar')+'<span>现场调度</span>','dash-set-mode',{mode:'live'},live?'is-active':'')}</div><div class="db-inline"><span class="db-updated">${state.dashboard.loading?'更新中…':new Date(d.generated_at*1000).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'})+' 更新'}</span>${state.dashboard.saveStatus?`<span class="db-caption" role="status">${esc(state.dashboard.saveStatus)}</span>`:''}${btn(icon('settings')+'<span>自定义看板</span>','dash-custom-open')}${btn(icon('screen')+`<span>${state.dashboard.fullscreen?'退出投屏':'投屏'}</span>`,'dash-toggle-fullscreen')}</div></div>${error?`<p role="alert" class="db-error">${esc(error)}</p>`:''}<div class="db-grid">${ordered.map(w=>`<section class="db-widget span-${w.span===6?6:12}" data-widget="${w.id}">${renderers[w.id](d)}</section>`).join('')||empty('所有积木已隐藏，可在自定义看板中恢复。')}</div>${customizer(d)}</div>`;
}
