import {esc} from '../state.js';

export const CHART_TYPES = [['line','折线图'],['area','面积图'],['scatter','散点图'],['bar','柱形图'],['donut','环形图'],['table','明细表']];
export const DEFAULT_CHARTS = {flight_spline:'area',transfer_scatter:'scatter',rooms_donut:'line',people_meals:'donut'};
export const chartType = (id, value) => CHART_TYPES.some(([key])=>key===value) ? value : DEFAULT_CHARTS[id];
export const palette = ['var(--accent)','var(--db-info)','var(--db-violet)','var(--text-3)'];
const num = value => Math.max(0,Number(value)||0);
const actionAttrs = row => `data-action="${row.action||'dash-select'}" ${Object.entries(row.extra||{}).map(([k,v])=>`data-${k}="${esc(String(v))}"`).join(' ')}`;
const label = row => `${row.label} · ${num(row.value)}${row.unit||''}`;

export function chartPicker(id, value) {
  return `<label class="db-date db-chart-picker">图形<select aria-label="${{flight_spline:'航班',transfer_scatter:'接送',rooms_donut:'住宿',people_meals:'人员构成'}[id]}图形" data-dashboard-chart="${id}">${CHART_TYPES.map(([key,text])=>`<option value="${key}" ${key===chartType(id,value)?'selected':''}>${text}</option>`).join('')}</select></label>`;
}

function legend(series) {
  return `<div class="db-chart-legend">${series.map((s,i)=>`<span><i style="background:${s.color||palette[i%4]}"></i>${esc(s.label)}</span>`).join('')}</div>`;
}

export function renderDonut(rows, unit) {
  const total=rows.reduce((sum,r)=>sum+num(r.value),0);
  let offset=0;
  const arcs=rows.map((row,i)=>{
    const fraction=total?num(row.value)/total:0,start=offset;offset+=fraction*100;
    return `<g role="button" tabindex="0" aria-label="${esc(label({...row,unit}))}" ${actionAttrs(row)}><title>${esc(label({...row,unit}))}</title><circle cx="80" cy="80" r="59" pathLength="100" fill="none" stroke="${row.color||palette[i%4]}" stroke-width="13" stroke-dasharray="${fraction*100} ${100-fraction*100}" stroke-dashoffset="${-start}" transform="rotate(-90 80 80)"/></g>`;
  }).join('');
  return `<div class="db-donut-wrap"><svg class="db-donut db-chart-interactive" viewBox="0 0 160 160" aria-label="${esc(rows.map(r=>label({...r,unit})).join('，'))}"><circle cx="80" cy="80" r="59" fill="none" stroke="var(--bg-surface)" stroke-width="13"/>${arcs}<text x="80" y="80" class="db-donut-number">${total}</text><text x="80" y="102" class="db-donut-label">${esc(unit)}</text></svg><div class="db-legend">${rows.map((row,i)=>`<button type="button" class="db-btn db-legend-row" ${actionAttrs(row)}><i style="background:${row.color||palette[i%4]}"></i><span>${esc(row.label)}</span><strong>${num(row.value)}</strong></button>`).join('')}</div></div>`;
}

export function renderChart({type,rows,series,unit='人',donutRows,donutUnit=unit,ariaLabel='',categorical=false}) {
  if(type==='donut')return renderDonut(donutRows||rows,donutUnit);
  if(!rows.length)return '<p class="db-empty">暂无有效数据</p>';
  series=series||[{label:unit,color:palette[0]}];
  const values=row=>row.values||[num(row.value)];
  if(type==='table')return `<div class="db-data-table"><table><caption class="sr-only">${esc(ariaLabel)}</caption><thead><tr><th>${categorical?'分类':'日期 / 时段'}</th>${series.map(s=>`<th>${esc(s.label)}（${esc(unit)}）</th>`).join('')}<th>明细</th></tr></thead><tbody>${rows.map(row=>`<tr><th>${esc(row.label)}</th>${values(row).map(v=>`<td>${num(v)}</td>`).join('')}<td><button type="button" class="db-btn db-chip" ${actionAttrs(row)}>查看</button></td></tr>`).join('')}</tbody></table></div>`;
  const max=Math.max(1,...rows.flatMap(values)),left=46,width=438,top=28,base=166,height=128;
  const numeric=rows.every(r=>Number.isFinite(r.x)),lo=numeric?Math.min(...rows.map(r=>r.x)):0,hi=numeric?Math.max(...rows.map(r=>r.x)):rows.length-1;
  const x=(r,i)=>lo===hi?left+width/2:left+((numeric?r.x:i)-lo)/(hi-lo)*width;
  const y=v=>base-num(v)/max*height;
  const tickIndices=[...new Set(Array.from({length:Math.min(rows.length,4)},(_,i)=>Math.round(i*(rows.length-1)/Math.max(1,Math.min(rows.length,4)-1))))];
  // Time ticks follow the scale, not clustered batch indices (which can overlap).
  const tickCount=hi-lo>=86400000?Math.min(4,Math.floor((hi-lo)/86400000)+1):4;
  const ticks=numeric&&lo!==hi?Array.from({length:tickCount},(_,i)=>{
    const fraction=i/(tickCount-1),date=new Date(lo+(hi-lo)*fraction),iso=date.toISOString(),text=hi-lo>=86400000?iso.slice(5,10).replace('-','/'):iso.slice(11,16);
    return `<text x="${left+width*fraction}" y="193" text-anchor="${!i?'start':i===tickCount-1?'end':'middle'}"><title>${esc(iso.slice(0,16).replace('T',' '))}</title>${esc(text)}</text>`;
  }).join(''):tickIndices.map(i=>`<text x="${x(rows[i],i)}" y="193" text-anchor="${i===0?'start':i===rows.length-1?'end':'middle'}">${esc(rows[i].tick||rows[i].label)}</text>`).join('');
  const shapes=series.map((s,j)=>{
    const points=rows.map((r,i)=>({x:x(r,i),y:y(values(r)[j]),row:r,v:num(values(r)[j])}));
    const color=s.color||palette[j%4];
    const path=points.map((p,i)=>{
      if(!i)return `M ${p.x} ${p.y}`;
      const prev=points[i-1],mid=(prev.x+p.x)/2;
      return categorical?`L ${p.x} ${p.y}`:`C ${mid} ${prev.y}, ${mid} ${p.y}, ${p.x} ${p.y}`;
    }).join(' ');
    const stroke=(type==='line'||type==='area')?`${type==='area'?`<path d="${path} L ${points.at(-1).x} ${base} L ${points[0].x} ${base} Z" fill="${color}" fill-opacity=".10"/>`:''}<path d="${path}" stroke="${color}" stroke-width="2" fill="none"/>`:'';
    const barWidth=Math.min(32,width/Math.max(1,rows.length)/Math.max(1,series.length)*.65);
    return stroke+points.map((p,i)=>{
      const fill=p.row.color||color,offset=(j-(series.length-1)/2)*barWidth;
      return `<g role="button" tabindex="0" aria-label="${esc(p.row.label+' · '+s.label+' '+p.v+unit)}" ${actionAttrs(p.row)}><title>${esc(p.row.label+' · '+s.label+' '+p.v+unit)}</title>${type==='bar'?`<rect x="${p.x+offset-barWidth/2}" y="${p.y}" width="${barWidth}" height="${Math.max(2,base-p.y)}" rx="2" fill="${fill}"/>`:`<circle cx="${p.x}" cy="${p.y}" r="${type==='scatter'?Math.max(5,Math.sqrt(p.v/max)*14):12}" fill="${type==='scatter'?fill:'transparent'}" fill-opacity="${type==='scatter'?'.78':'1'}"/><circle cx="${p.x}" cy="${p.y}" r="3.5" fill="${fill}"/>`}${rows.length<=8&&series.length===1?`<text x="${p.x}" y="${Math.max(top-10,p.y-18)}" text-anchor="middle">${p.v}</text>`:''}</g>`;
    }).join('');
  }).join('');
  return legend(series)+`<svg class="db-chart db-chart-interactive" viewBox="0 0 540 210" aria-label="${esc(ariaLabel)}"><text x="14" y="14">${esc(unit)}</text>${[0,max].map(v=>`<text x="34" y="${y(v)+4}" text-anchor="end">${v}</text>`).join('')}${shapes}${ticks}</svg><div class="db-point-list">${rows.map(row=>`<button type="button" class="db-btn db-chip" ${actionAttrs(row)}>${esc(row.label)} · ${num(row.value)}${esc(unit)}</button>`).join('')}</div>`;
}
