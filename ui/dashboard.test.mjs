import assert from 'node:assert/strict';
import test from 'node:test';
import {restoreNavigation, accountStorageKey} from './src/navigation.js';
import {state, getSubTabPerm} from './src/state.js';
import {renderDashboardSubView, defaultDashboardLayout, dashboardDetails} from './src/views/dashboard.js';
import {CHART_TYPES} from './src/views/dashboard_charts.js';
const projects=[{id:'p'},{id:'q'}];
test('URL overrides saved view, validates stale permissions and unknown projects',()=>{
  const saved={activeView:'project',activeProjectId:'p',projectSubTab:{p:'dashboard',q:'rooms',deleted:'trips'}};
  assert.equal(restoreNavigation(saved,'',projects,()=>true,false).projectSubTab.p,'dashboard');
  const changed=restoreNavigation(saved,'?project=q&tab=trips',projects,t=>t!=='rooms',false);
  assert.equal(changed.activeProjectId,'q');assert.equal(changed.projectSubTab.q,'trips');
  const denied=restoreNavigation(saved,'?project=deleted&tab=rooms',projects,t=>t==='dashboard',false);
  assert.equal(denied.activeProjectId,'p');assert.equal(denied.projectSubTab.p,'dashboard');
  assert.equal(denied.projectSubTab.deleted,undefined);
  assert.equal(restoreNavigation({...saved,activeView:'chat'},'',projects,()=>true,false).activeView,'chat');
  assert.equal(restoreNavigation({...saved,activeView:'quick'},'',projects,()=>true,false).activeView,'project');
});

test('whole cycle is default, dates remain separate and all preset types retain detail actions',()=>{
  const modules=['master','trips','transfers','rooms','meals'];
  const guest={guest_id:'g',name:'测试人员'};
  const hotel={id:'h',name:'酒店',inventory_beds:4,occupied_beds:1,awaiting_beds:1,available_beds:3};
  const data={project_id:'cycle',modules,kpi:{},generated_at:1,
    arrival_peaks:[{date:'2026-12-15',hour:'10:00',count:1,flights:[{code:'CA1',time:'10:00',guests:[guest]}]}],
    departure_peaks:[{date:'2026-12-18',hour:'10:00',count:1,flights:[{code:'CA2',time:'10:00',guests:[guest]}]}],
    transfer_scatter_points:[{id:'a',date:'2026-12-15',time:'10:00',count:1,assigned:true,code:'CA1',guests:[guest]}, {id:'b',date:'2026-12-18',time:'10:00',count:1,assigned:false,code:'CA2',guests:[guest]}],
    room_timeline:['2026-12-15','2026-12-16','2026-12-17'].map(date=>({date,...hotel,hotels:[hotel]})),hotels:[hotel],
    demographics:{people_split:[{label:'普通嘉宾',count:1,key:'ordinary'}],top_depts:[]},layout:defaultDashboardLayout(modules)};
  state.dashboard.dataByProject.cycle=data;
  state.dashboard.direction='all';state.dashboard.chartDaysByProject={};state.dashboard.selectedDayByProject={};
  for(const [chart] of CHART_TYPES) {
    state.dashboard.layout=data.layout.map(w=>({...w,chart}));
    const html=renderDashboardSubView({id:'cycle'});
    assert.match(html,/全周期/);assert.match(html,/2026-12-18/);assert.match(html,/data-kind="room-night"|data-kind="rooms"/);
    assert.ok(!/NaN|undefined|Infinity/.test(html),chart);
    if(chart==='donut')assert.match(html,/床晚/);
  }
  const whole=dashboardDetails(data,'flight','all|all|all');
  assert.equal(whole.groups.length,2);assert.match(whole.title,/2 人次/);
  assert.equal(dashboardDetails(data,'flight','all|2026-12-18|all').groups.length,1);
  assert.equal(dashboardDetails(data,'room-night','2026-12-17').groups[0].day,'2026-12-17');
  state.dashboard.chartDaysByProject.cycle={flight:'2026-12-15'};
  const single=renderDashboardSubView({id:'cycle'});
  assert.match(single,/按小时/);
  state.dashboard.layout=null;
});
test('account storage does not collide, collaborator dashboard uses business capabilities',()=>{
  assert.notEqual(accountStorageKey({account:{id:'one'}},'navigation'),accountStorageKey({account:{id:'two'}},'navigation'));
  state.isStandaloneWeb=true;state.auth={isAdmin:false,account:{permissions:{rooms:'read'}},capabilities:{actions:['rooms.read']}};
  assert.equal(getSubTabPerm('dashboard'),'read');
  state.auth.capabilities.actions=[];assert.equal(getSubTabPerm('dashboard'),'none');
});
test('all six widgets render active facts and never display undefined or NaN',()=>{
  const modules=['master','trips','transfers','rooms','meals'];
  state.dashboard.dataByProject.p={modules,kpi:{total_guests:2},generated_at:1,arrival_peaks:[{date:'2026-12-15',hour:'12:00',count:2,flights:[]}],departure_peaks:[],hotels:[],demographics:{people_split:[],top_depts:[{name:'长部门名称',count:2,staff:1,clients:1}]},transfer_scatter_points:[],layout:defaultDashboardLayout(modules)};
  state.dashboard.layout=null;
  const html=renderDashboardSubView({id:'p'});
  assert.equal((html.match(/data-widget=/g)||[]).length,6);
  assert.match(html,/role="button" tabindex="0"/);
  assert.match(html,/db-dept-label/);assert.match(html,/db-dept-track/);
  assert.ok(!/NaN|undefined|鼠标悬停/.test(html));
});
