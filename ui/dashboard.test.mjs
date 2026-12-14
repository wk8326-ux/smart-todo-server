import assert from 'node:assert/strict';
import test from 'node:test';
import {restoreNavigation, accountStorageKey} from './src/navigation.js';
import {state, getSubTabPerm} from './src/state.js';
import {renderDashboardSubView, defaultDashboardLayout} from './src/views/dashboard.js';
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
