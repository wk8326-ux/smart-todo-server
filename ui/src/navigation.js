const TABS = ['dashboard', 'overview', 'master', 'trips', 'transfers', 'rooms', 'meals'];
export function accountStorageKey(auth, suffix) {
  return `zywoo:${auth?.account?.id || (auth?.isLocal ? 'local_admin' : 'anonymous')}:${suffix}:v2`;
}
export function restoreNavigation(saved, search, projects, permitted, isAdmin) {
  const qs = new URLSearchParams(search || '');
  const pids = new Set(projects.map(p => p.id));
  const tabs = TABS.filter(permitted);
  const projectSubTab = {};
  for (const [id, tab] of Object.entries(saved?.projectSubTab || {})) {
    if (pids.has(id) && tabs.includes(tab)) projectSubTab[id] = tab;
  }
  let pid = qs.has('project') ? qs.get('project') : saved?.activeProjectId;
  if (!pids.has(pid)) pid = isAdmin ? '' : projects[0]?.id || '';
  const requested = qs.has('tab') ? qs.get('tab') : projectSubTab[pid];
  if (pid) projectSubTab[pid] = tabs.includes(requested) ? requested : tabs[0] || 'overview';
  const views = isAdmin ? ['chat','quick','todo','project'] : ['chat','project'];
  const activeView = qs.has('project') && pid ? 'project' : views.includes(saved?.activeView) ? saved.activeView : pid ? 'project' : 'chat';
  return {activeView: activeView === 'project' && !pid ? 'chat' : activeView, activeProjectId:pid, projectSubTab};
}
export function readLocal(key, fallback = null) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}
export function writeLocal(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* private browsing */ }
}
