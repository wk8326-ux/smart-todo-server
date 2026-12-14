import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { state } from './src/state.js';
import { renderProjectView } from './src/views/project.js';
import { renderSidebar } from './src/views/sidebar.js';
import { renderSettingsModal } from './src/views/overlays.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, '..');

// 1. Verify dist/web.html references exact existing hashed assets
const webHtml = fs.readFileSync(path.join(rootDir, 'dist', 'web.html'), 'utf8');
const refs = [...webHtml.matchAll(/\/assets\/(app\.[a-f0-9]+\.(?:js|css))/g)].map((m) => m[1]);
if (refs.length !== 2) {
  throw new Error(`Expected 2 hashed assets in dist/web.html, got ${refs.length}`);
}
for (const file of refs) {
  const full = path.join(rootDir, 'dist', 'assets', file);
  if (!fs.existsSync(full)) {
    throw new Error(`Missing built asset referenced by dist/web.html: ${file}`);
  }
}

// 2. Smoke-render every project sub-tab and both project-level modals
const pid = 'proj-smoke-1';
state.tasks = [{ id: pid, title: '冒烟测试项目', kind: 'project', status: 'idle', timeline: [], versions: [] }];
state.activeProjectId = pid;
state.logisticsBoards[pid] = {
  guests: [{ id: 'g1', name: '张三', dept: '技术部', phone: '13800138000' }],
  trips: [],
  hotels: [],
  rooms: [],
  meals: [],
  transfers: [],
  field_reports: [],
  master_reconcile: {},
  counts: { total: 1 },
};
state.dashboard.dataByProject = {
  [pid]: {
    modules: ['master','trips','transfers','rooms','meals'],
    generated_at: 1,
    kpi: {
      total_guests: 1,
      staff_count: 0,
      client_count: 1,
      vip_count: 0,
      trip_ready_pct: 100,
      missing_trip_count: 0,
      room_ready_pct: 100,
      missing_room_count: 0,
      meal_assigned_count: 0,
      diet_special_count: 0,
      pending_collab_count: 0,
      conflicts_count: 0,
    },
    demographics: { role_split: [], gender_split: [], top_depts: [] },
    hotels: [],
    diets: [],
    arrival_peaks: [],
    transfers_live: [],
    flights_live: [],
  },
};
state.fieldReportModal = { taskId: pid };
state.reconcileModal = { taskId: pid };

for (const tab of ['master', 'dashboard', 'collab', 'trips', 'rooms', 'transfers', 'meals']) {
  state.projectSubTab[pid] = tab;
  state.l1MoreOpen = tab === 'trips';
  const html = renderProjectView();
  if (!html || !html.includes('冒烟测试项目') || !html.includes('l1-header')) {
    throw new Error(`Empty or invalid render output for tab: ${tab}`);
  }
}

const sbHtml = renderSidebar();
if (!sbHtml || !sbHtml.includes('sb-footer-tools')) {
  throw new Error('Invalid sidebar render output');
}

for (const stab of ['general', 'projects', 'trips', 'accounts', 'ops']) {
  state.settingsModalTab = stab;
  const mHtml = renderSettingsModal();
  if (!mHtml || !mHtml.includes('管理员配置')) {
    throw new Error(`Invalid settings modal render output for tab: ${stab}`);
  }
}

console.log('UI smoke check passed:', refs.join(', '));
