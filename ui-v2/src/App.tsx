import * as React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  Eye,
  FolderKanban,
  Loader2,
  Menu,
  PanelLeftOpen,
  Sparkles,
} from 'lucide-react';
import {
  deleteChatThread,
  downloadTraceUrl,
  getAppSnapshot,
  getAuthMe,
  listChatMessages,
  listChatThreads,
  logout,
  updateChatThread,
  type ChatThread,
  type ActiveChatRun,
} from './lib/api';
import { cn } from './lib/utils';
import { ChatWorkspace } from './components/ChatWorkspace';
import type { ProjectSubPage } from './components/DashboardView';
import { LoginView } from './components/LoginView';
import { Sidebar, type ActiveViewState } from './components/Sidebar';

const DashboardView = React.lazy(() => import('./components/DashboardView').then((m) => ({ default: m.DashboardView })));
const MasterTableView = React.lazy(() => import('./components/MasterTableView').then((m) => ({ default: m.MasterTableView })));
const TripsView = React.lazy(() => import('./components/TripsView').then((m) => ({ default: m.TripsView })));
const RoomsView = React.lazy(() => import('./components/RoomsView').then((m) => ({ default: m.RoomsView })));
const TransfersView = React.lazy(() => import('./components/TransfersView').then((m) => ({ default: m.TransfersView })));
const MealsView = React.lazy(() => import('./components/MealsView').then((m) => ({ default: m.MealsView })));
const CollabView = React.lazy(() => import('./components/CollabView').then((m) => ({ default: m.CollabView })));
const TodoView = React.lazy(() => import('./components/TodoView').then((m) => ({ default: m.TodoView })));
const SettingsDialog = React.lazy(() => import('./components/SettingsDialog').then((m) => ({ default: m.SettingsDialog })));
import { Group, Panel, useDefaultLayout } from 'react-resizable-panels';
import { ResizeSeparator, ToastProvider, Tooltip, TooltipProvider, useToast } from './components/ui/primitives';

const THEME_KEY = 'zywoo_v2_theme';
const SIDEBAR_COLLAPSED_KEY = 'zywoo_v2_sidebar_collapsed';
const ACTIVE_THREAD_KEY = 'zywoo_v2_active_thread';
const ACTIVE_VIEW_KEY = 'zywoo_v2_active_view';
const AI_DRAWER_OPEN_KEY = 'zywoo_v2_ai_drawer_open';

const PAGE_LABELS: Record<ProjectSubPage, string> = {
  dashboard: '态势总览',
  master: '人员总表',
  trips: '行程航班',
  rooms: '住宿排房',
  transfers: '接送排车',
  meals: '餐食排桌',
  collab: '协同变更',
};

function getInitialTheme(): 'light' | 'dark' {
  try {
    const saved = localStorage.getItem(THEME_KEY);
    if (saved === 'dark' || saved === 'light') return saved;
  } catch {
    // ignore
  }
  return 'light';
}

function getInitialView(): ActiveViewState {
  try {
    const raw = localStorage.getItem(ACTIVE_VIEW_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed?.kind === 'todo') return { kind: 'todo' };
      if (parsed?.kind === 'project_page' && parsed.projectId && parsed.page) {
        return parsed;
      }
    }
  } catch {
    // ignore
  }
  return { kind: 'chat' };
}

function useIsDesktopLg(): boolean {
  const [ok, setOk] = React.useState(() =>
    typeof window !== 'undefined' ? window.matchMedia('(min-width: 1024px)').matches : true,
  );
  React.useEffect(() => {
    const mq = window.matchMedia('(min-width: 1024px)');
    const onChange = () => setOk(mq.matches);
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);
  return ok;
}

class AppErrorBoundary extends React.Component<
  { children: React.ReactNode; label?: string; onReset?: () => void },
  { hasError: boolean; message: string }
> {
  constructor(props: { children: React.ReactNode; label?: string; onReset?: () => void }) {
    super(props);
    this.state = { hasError: false, message: '' };
  }

  static getDerivedStateFromError(error: unknown) {
    return {
      hasError: true,
      message: error instanceof Error ? error.message : String(error || '页面渲染发生异常'),
    };
  }

  componentDidCatch(error: unknown) {
    // eslint-disable-next-line no-console
    console.error('[ui-v2 ErrorBoundary]', error);
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center bg-[var(--bg-canvas)]">
          <AlertTriangle className="h-8 w-8 text-[var(--status-red)]" />
          <div className="text-[14px] font-semibold text-[var(--text-primary)]">
            {this.props.label || '页面渲染异常'}
          </div>
          <div className="max-w-[460px] rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3 py-2 text-[12px] text-[var(--text-secondary)] break-words">
            {this.state.message}
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => {
                this.setState({ hasError: false, message: '' });
                this.props.onReset?.();
              }}
              className="rounded-full bg-[var(--btn-primary-bg)] px-3.5 py-1.5 text-[12.5px] font-medium text-[var(--btn-primary-text)] cursor-pointer"
            >
              重试
            </button>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="rounded-full border border-[var(--border-default)] bg-[var(--bg-elevated)] px-3.5 py-1.5 text-[12.5px] text-[var(--text-primary)] cursor-pointer"
            >
              刷新页面
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

const ALL_PROJECT_PAGES: ProjectSubPage[] = ['dashboard', 'master', 'trips', 'rooms', 'transfers', 'meals', 'collab'];

function canViewProjectPage(
  session: {
    is_admin?: boolean;
    account?: { system_only?: boolean; permissions?: Record<string, string> } | null;
    capabilities?: { modules?: string[] };
  } | null | undefined,
  page: ProjectSubPage,
): boolean {
  if (!session) return false;
  if (session.is_admin) return true;
  if (session.account?.system_only) return false;
  const mods = session.capabilities?.modules;
  if (Array.isArray(mods) && mods.length > 0) {
    if (page === 'dashboard') return true;
    if (page === 'collab') return mods.includes('collab') || mods.includes('collaboration') || mods.length > 0;
    return mods.includes(page);
  }
  const perms = session.account?.permissions;
  if (perms && typeof perms === 'object') {
    if (page === 'dashboard') return true;
    if (perms[page] === 'none') return false;
  }
  return true;
}

function WorkbenchApp({
  theme,
  onSetTheme,
}: {
  theme: 'light' | 'dark';
  onSetTheme: (next: 'light' | 'dark') => void;
}) {
  const qc = useQueryClient();
  const { toast } = useToast();
  const isDesktopLg = useIsDesktopLg();

  const [sidebarCollapsed, setSidebarCollapsed] = React.useState<boolean>(() => {
    try {
      return localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === '1';
    } catch {
      return false;
    }
  });
  const [mobileSidebarOpen, setMobileSidebarOpen] = React.useState(false);
  const [settingsOpen, setSettingsOpen] = React.useState(false);

  const [activeView, setActiveViewState] = React.useState<ActiveViewState>(getInitialView);
  const [aiDrawerOpen, setAiDrawerOpenState] = React.useState<boolean>(() => {
    try {
      return localStorage.getItem(AI_DRAWER_OPEN_KEY) === '1';
    } catch {
      return false;
    }
  });

  const [activeThreadId, setActiveThreadId] = React.useState<string>(() => {
    try {
      return localStorage.getItem(ACTIVE_THREAD_KEY) || '';
    } catch {
      return '';
    }
  });
  const [draftScope, setDraftScope] = React.useState<{ scope: 'project' | 'ephemeral'; projectId: string }>({
    scope: 'ephemeral',
    projectId: '',
  });
  // 右侧同屏抽屉按项目记忆独立会话 + 当前左侧画面实时上下文
  const [drawerThreadByProject, setDrawerThreadByProject] = React.useState<Record<string, string>>({});
  const [activeUiContext, setActiveUiContext] = React.useState('');
  const [navFilterHint, setNavFilterHint] = React.useState<{ page: ProjectSubPage; filter?: 'conflict' | 'multileg'; ts: number } | null>(null);

  const setActiveView = React.useCallback((next: ActiveViewState) => {
    setActiveViewState(next);
    try {
      localStorage.setItem(ACTIVE_VIEW_KEY, JSON.stringify(next));
    } catch {
      // ignore
    }
  }, []);

  const setAiDrawerOpen = React.useCallback((next: boolean) => {
    setAiDrawerOpenState(next);
    try {
      localStorage.setItem(AI_DRAWER_OPEN_KEY, next ? '1' : '0');
    } catch {
      // ignore
    }
  }, []);

  const setTheme = onSetTheme;
  const aiSplitStorage = useDefaultLayout({
    id: 'zywoo_v2_ai_split',
    panelIds: ['main-workspace', 'ai-drawer'],
  });

  React.useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
  }, [theme]);

  const toggleSidebarCollapse = () => {
    setSidebarCollapsed((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(SIDEBAR_COLLAPSED_KEY, next ? '1' : '0');
      } catch {
        // ignore
      }
      return next;
    });
  };

  // 1. 登录会话状态
  const authQuery = useQuery({
    queryKey: ['auth-me'],
    queryFn: getAuthMe,
    retry: false,
    staleTime: 60_000,
  });

  const authenticated = Boolean(authQuery.data?.authenticated);

  // 2. 项目与设置快照
  const snapshotQuery = useQuery({
    queryKey: ['app-snapshot'],
    queryFn: getAppSnapshot,
    enabled: authenticated,
    staleTime: 30_000,
  });

  // 3. 全部 AI 会话列表
  const threadsQuery = useQuery({
    queryKey: ['chat-threads'],
    queryFn: () => listChatThreads({ include_archived: true }),
    enabled: authenticated,
    staleTime: 15_000,
  });

  const projects = React.useMemo(() => {
    const raw = snapshotQuery.data?.tasks || [];
    return raw.filter((t) => {
      if (!t || !t.id) return false;
      const m = String(t.task_mode || t.mode || '').toLowerCase();
      return (m === 'dedicated' || m === 'project') && t.status !== 'done' && t.status !== 'archived';
    });
  }, [snapshotQuery.data]);

  const threads = React.useMemo(() => threadsQuery.data?.threads || [], [threadsQuery.data]);

  // 全局 401 自动登出（防止会话过期假死）
  const unauthToastAtRef = React.useRef(0);
  React.useEffect(() => {
    const onUnauth = () => {
      qc.setQueryData(['auth-me'], {
        ok: true,
        authenticated: false,
        is_local: false,
        server_mode: true,
        is_admin: false,
        account: null,
      });
      qc.removeQueries({ predicate: (q) => q.queryKey[0] !== 'auth-me' });
      const nowTs = Date.now();
      if (nowTs - unauthToastAtRef.current > 4000) {
        unauthToastAtRef.current = nowTs;
        toast('登录会话已过期，请重新登录', 'error');
      }
    };
    window.addEventListener('zywoo:unauthorized', onUnauth);
    return () => window.removeEventListener('zywoo:unauthorized', onUnauth);
  }, [qc, toast]);

  // 全局权限与路由守卫：验证持久化的项目/页面/随笔视图依然有效且有权访问
  React.useEffect(() => {
    const sess = authQuery.data;
    if (!sess?.authenticated) return;
    if (sess.account?.ai_access === 'none') {
      if (aiDrawerOpen) setAiDrawerOpen(false);
      if (activeView.kind === 'chat' && projects.length > 0) {
        const firstProj = projects[0];
        const fallback = ALL_PROJECT_PAGES.find((pg) => canViewProjectPage(sess, pg));
        if (firstProj && fallback) {
          setActiveView({ kind: 'project_page', projectId: firstProj.id, page: fallback });
          return;
        }
      }
    }
    if (activeView.kind === 'todo' && !sess.is_admin) {
      setActiveView({ kind: 'chat' });
      return;
    }
    if (activeView.kind === 'project_page') {
      if (snapshotQuery.isSuccess && !projects.some((p) => p.id === activeView.projectId)) {
        setActiveView({ kind: 'chat' });
        return;
      }
      if (!canViewProjectPage(sess, activeView.page)) {
        const fallback = ALL_PROJECT_PAGES.find((pg) => canViewProjectPage(sess, pg));
        if (fallback) {
          setActiveView({ kind: 'project_page', projectId: activeView.projectId, page: fallback });
        } else {
          setActiveView({ kind: 'chat' });
        }
      }
    }
  }, [authQuery.data, snapshotQuery.isSuccess, activeView, projects, setActiveView]);

  const activeThread = React.useMemo(
    () => threads.find((t) => t.thread_id === activeThreadId) || null,
    [threads, activeThreadId],
  );

  React.useEffect(() => {
    if (threadsQuery.isSuccess && activeThreadId && !threads.some((t) => t.thread_id === activeThreadId)) {
      setActiveThreadId('');
      try {
        localStorage.removeItem(ACTIVE_THREAD_KEY);
      } catch {
        // ignore
      }
    }
  }, [threadsQuery.isSuccess, activeThreadId, threads]);

  // 同屏抽屉绑定的项目与会话
  const currentProjectId = activeView.kind === 'project_page' ? activeView.projectId : '';
  const currentProject = React.useMemo(
    () => projects.find((p) => p.id === currentProjectId) || null,
    [projects, currentProjectId],
  );
  const currentProjectThreads = React.useMemo(
    () => threads.filter((t) => t.scope === 'project' && t.project_id === currentProjectId && !t.archived),
    [threads, currentProjectId],
  );
  const drawerThreadId = currentProjectId ? drawerThreadByProject[currentProjectId] || '' : '';
  const drawerThread = React.useMemo(
    () => currentProjectThreads.find((t) => t.thread_id === drawerThreadId) || null,
    [currentProjectThreads, drawerThreadId],
  );

  // 4. 全屏对话消息
  const messagesQuery = useQuery({
    queryKey: ['chat-messages', activeThreadId],
    queryFn: () => listChatMessages(activeThreadId),
    enabled: authenticated && activeView.kind === 'chat' && Boolean(activeThreadId),
    staleTime: 10_000,
    refetchInterval: (q) => (q.state.data?.active_run?.running ? 1500 : false),
  });

  // 5. 同屏抽屉对话消息
  const drawerMessagesQuery = useQuery({
    queryKey: ['chat-messages', drawerThreadId],
    queryFn: () => listChatMessages(drawerThreadId),
    enabled: authenticated && activeView.kind === 'project_page' && aiDrawerOpen && Boolean(drawerThreadId),
    staleTime: 10_000,
    refetchInterval: (q) => (q.state.data?.active_run?.running ? 1500 : false),
  });

  const handleSelectThread = (t: ChatThread) => {
    setActiveThreadId(t.thread_id);
    setActiveView({ kind: 'chat' });
    try {
      localStorage.setItem(ACTIVE_THREAD_KEY, t.thread_id);
    } catch {
      // ignore
    }
  };

  const handleStartNewChat = (scope: 'project' | 'ephemeral', projectId = '') => {
    setActiveThreadId('');
    setDraftScope({ scope, projectId });
    setActiveView({ kind: 'chat' });
    try {
      localStorage.removeItem(ACTIVE_THREAD_KEY);
    } catch {
      // ignore
    }
  };

  const handleRenameThread = async (threadId: string, newTitle: string) => {
    const key = ['chat-threads'];
    const prev = qc.getQueryData<{ threads?: ChatThread[] }>(key);
    if (prev?.threads) {
      qc.setQueryData(key, {
        ...prev,
        threads: prev.threads.map((t) => (t.thread_id === threadId ? { ...t, title: newTitle } : t)),
      });
    }
    try {
      await updateChatThread({ thread_id: threadId, title: newTitle });
      qc.invalidateQueries({ queryKey: key });
      toast('已更新标题', 'success');
    } catch (err) {
      if (prev) qc.setQueryData(key, prev);
      toast(err instanceof Error ? err.message : '重命名失败', 'error');
    }
  };

  const handleArchiveThread = async (threadId: string, archived: boolean) => {
    const key = ['chat-threads'];
    const prev = qc.getQueryData<{ threads?: ChatThread[] }>(key);
    if (prev?.threads) {
      qc.setQueryData(key, {
        ...prev,
        threads: prev.threads.map((t) => (t.thread_id === threadId ? { ...t, archived } : t)),
      });
    }
    try {
      await updateChatThread({ thread_id: threadId, archived });
      qc.invalidateQueries({ queryKey: key });
      toast(archived ? '已归档会话' : '已恢复会话', 'success');
    } catch (err) {
      if (prev) qc.setQueryData(key, prev);
      toast(err instanceof Error ? err.message : '操作失败', 'error');
    }
  };

  const handleDeleteThread = async (threadId: string) => {
    const key = ['chat-threads'];
    const prev = qc.getQueryData<{ threads?: ChatThread[] }>(key);
    const prevActive = activeThreadId;
    if (prev?.threads) {
      qc.setQueryData(key, {
        ...prev,
        threads: prev.threads.filter((t) => t.thread_id !== threadId),
      });
    }
    if (activeThreadId === threadId) {
      setActiveThreadId('');
      try {
        localStorage.removeItem(ACTIVE_THREAD_KEY);
      } catch {
        // ignore
      }
    }
    try {
      await deleteChatThread(threadId);
      qc.invalidateQueries({ queryKey: key });
      toast('已删除会话', 'success');
    } catch (err) {
      if (prev) qc.setQueryData(key, prev);
      if (prevActive === threadId) setActiveThreadId(prevActive);
      toast(err instanceof Error ? err.message : '删除失败', 'error');
    }
  };

  const handleProjectDataMutated = React.useCallback(
    (pid: string) => {
      qc.invalidateQueries({ queryKey: ['logistics-board', pid] });
      qc.invalidateQueries({ queryKey: ['project-dashboard', pid] });
      qc.invalidateQueries({ queryKey: ['collab-requests', pid] });
    },
    [qc],
  );

  const handleLogout = async () => {
    try {
      await logout();
      try {
        localStorage.removeItem(ACTIVE_VIEW_KEY);
        localStorage.removeItem(ACTIVE_THREAD_KEY);
        localStorage.removeItem('zywoo_v2_expanded_projects');
        localStorage.removeItem('zywoo_v2_dashboard_layout');
        localStorage.removeItem('zywoo_v2_dashboard_layout_v1');
        localStorage.removeItem('zywoo_v2_dashboard_kpi_style');
        localStorage.removeItem('zywoo_v2_dashboard_palette');
        localStorage.removeItem('zywoo_v2_dashboard_custom_colors');
        localStorage.removeItem('zywoo_v2_ai_drawer_open');
      } catch {
        // ignore
      }
      setActiveViewState({ kind: 'chat' });
      setActiveThreadId('');
      setNavFilterHint(null);
      setActiveUiContext('');
      setDrawerThreadByProject({});
      qc.clear();
      await qc.invalidateQueries({ queryKey: ['auth-me'] });
    } catch (err) {
      toast(err instanceof Error ? err.message : '退出失败', 'error');
    }
  };

  if (authQuery.isLoading) {
    return (
      <div className="flex h-full items-center justify-center bg-[var(--bg-canvas)] text-[13px] text-[var(--text-tertiary)] gap-2">
        <Loader2 className="h-4 w-4 animate-spin" />
        <span>正在加载工作台…</span>
      </div>
    );
  }

  if (!authenticated || !authQuery.data) {
    return (
      <LoginView
        theme={theme}
        onToggleTheme={() => setTheme(theme === 'light' ? 'dark' : 'light')}
        onLoggedIn={() => {
          qc.invalidateQueries({ queryKey: ['auth-me'] });
        }}
      />
    );
  }

  const isPreviewMode = Boolean(
    (authQuery.data.is_local && authQuery.data.account) ||
      (authQuery.data as unknown as Record<string, unknown>).preview_mode,
  );

  const renderProjectHeaderAndBody = () => {
    if (activeView.kind !== 'project_page') return null;
    const pid = activeView.projectId;
    const page = activeView.page;
    return (
      <div className="flex h-full min-w-0 flex-1 flex-col overflow-hidden">
        <header className="flex h-11 shrink-0 items-center justify-between border-b border-[var(--border-hairline)] px-3 md:px-4">
          <div className="flex min-w-0 items-center gap-1.5">
            <button
              type="button"
              onClick={() => setMobileSidebarOpen(true)}
              aria-label="打开菜单"
              className="inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] md:hidden cursor-pointer"
            >
              <Menu className="h-4 w-4" />
            </button>

            {sidebarCollapsed && (
              <Tooltip content="展开侧边栏" side="bottom">
                <button
                  type="button"
                  onClick={toggleSidebarCollapse}
                  aria-label="展开侧边栏"
                  className="hidden md:inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  <PanelLeftOpen className="h-4 w-4" />
                </button>
              </Tooltip>
            )}

            <div className="flex min-w-0 items-center gap-1.5 text-[13px]">
              <span className="inline-flex items-center gap-1 text-[var(--text-secondary)] shrink-0">
                <FolderKanban className="h-3.5 w-3.5 opacity-75" />
                <span className="max-w-[160px] truncate">{currentProject?.title || '项目'}</span>
              </span>
              <span className="text-[var(--text-tertiary)]">/</span>
              <span className="truncate font-medium text-[var(--text-primary)]">{PAGE_LABELS[page]}</span>
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-1.5">
            {authQuery.data.account?.ai_access !== 'none' && (
            <button
              type="button"
              onClick={() => setAiDrawerOpen(!aiDrawerOpen)}
              className={cn(
                'inline-flex h-7 items-center gap-1.5 rounded-full border px-3 text-[12.5px] font-medium transition-all duration-150 active:scale-[0.97] cursor-pointer',
                aiDrawerOpen
                  ? 'border-transparent bg-[var(--btn-primary-bg)] text-[var(--btn-primary-text)]'
                  : 'border-[var(--border-default)] bg-[var(--bg-elevated)] text-[var(--text-primary)] hover:bg-[var(--bg-hover)]',
              )}
            >
              <Sparkles className="h-3.5 w-3.5" />
              <span>AI 助手</span>
            </button>
            )}
          </div>
        </header>

        <AppErrorBoundary label={`${PAGE_LABELS[page]}渲染异常`}>
          <React.Suspense
            fallback={
              <div className="flex flex-1 items-center justify-center gap-2 text-[12.5px] text-[var(--text-tertiary)]">
                <Loader2 className="h-4 w-4 animate-spin" />
                <span>正在加载模块…</span>
              </div>
            }
          >
          {page === 'dashboard' && (
            <DashboardView
              projectId={pid}
              onNavigatePage={(pg, opts) => {
                setNavFilterHint(opts?.filter ? { page: pg, filter: opts.filter, ts: Date.now() } : null);
                setActiveView({ kind: 'project_page', projectId: pid, page: pg });
              }}
              onUiContextChange={setActiveUiContext}
            />
          )}
          {page === 'master' && (
            <MasterTableView projectId={pid} session={authQuery.data} onUiContextChange={setActiveUiContext} />
          )}
          {page === 'trips' && (
            <TripsView
              projectId={pid}
              session={authQuery.data}
              initialFilter={navFilterHint?.page === 'trips' && (navFilterHint.filter === 'multileg' || navFilterHint.filter === 'conflict') ? navFilterHint.filter : undefined}
              onUiContextChange={setActiveUiContext}
            />
          )}
          {page === 'rooms' && (
            <RoomsView
              projectId={pid}
              session={authQuery.data}
              initialFocusFilter={navFilterHint?.page === 'rooms' && navFilterHint.filter === 'conflict' ? 'conflict' : undefined}
              onUiContextChange={setActiveUiContext}
            />
          )}
          {page === 'transfers' && (
            <TransfersView
              projectId={pid}
              session={authQuery.data}
              initialFilter={navFilterHint?.page === 'transfers' && navFilterHint.filter === 'conflict' ? 'conflict' : undefined}
              onUiContextChange={setActiveUiContext}
            />
          )}
          {page === 'meals' && (
            <MealsView projectId={pid} session={authQuery.data} onUiContextChange={setActiveUiContext} />
          )}
          {page === 'collab' && (
            <CollabView projectId={pid} session={authQuery.data} onUiContextChange={setActiveUiContext} />
          )}
          </React.Suspense>
        </AppErrorBoundary>
      </div>
    );
  };

  return (
    <div className="flex h-full w-full flex-col overflow-hidden bg-[var(--bg-canvas)]">
      {isPreviewMode && authQuery.data.account && (
        <div className="flex shrink-0 items-center justify-between gap-2 border-b border-amber-500/35 bg-amber-500/15 px-4 py-1.5 text-[12px] text-amber-700 dark:text-amber-300">
          <div className="flex items-center gap-1.5 truncate">
            <Eye className="h-3.5 w-3.5 shrink-0" />
            <span className="truncate">
              正在预览账号：
              <strong>{authQuery.data.account.display_name || authQuery.data.account.username}</strong>
              {authQuery.data.account.allowed_hotels?.length
                ? `（限定 ${authQuery.data.account.allowed_hotels.length} 家酒店）`
                : ''}
            </span>
          </div>
          <button
            type="button"
            onClick={handleLogout}
            className="shrink-0 rounded-full border border-amber-500/40 bg-amber-500/20 px-2.5 py-0.5 text-[11.5px] font-medium hover:bg-amber-500/30 cursor-pointer"
          >
            退出预览
          </button>
        </div>
      )}
      <div className="flex min-h-0 flex-1 w-full overflow-hidden">
      <Sidebar
        session={authQuery.data}
        projects={projects}
        threads={threads}
        activeView={activeView}
        activeThreadId={activeThreadId}
        draftScope={draftScope}
        collapsed={sidebarCollapsed}
        mobileOpen={mobileSidebarOpen}
        theme={theme}
        onToggleCollapse={toggleSidebarCollapse}
        onCloseMobile={() => setMobileSidebarOpen(false)}
        onToggleTheme={() => setTheme(theme === 'light' ? 'dark' : 'light')}
        todoCount={(snapshotQuery.data?.tasks || []).filter((t) => {
          const m = String(t.task_mode || t.mode || '').toLowerCase();
          return (m === 'personal' || m === 'todo' || m === 'note') && t.status !== 'done' && t.status !== 'archived';
        }).length}
        onSelectTodo={() => setActiveView({ kind: 'todo' })}
        onSelectProjectPage={(projectId, page) => setActiveView({ kind: 'project_page', projectId, page })}
        onSelectThread={handleSelectThread}
        onStartNewChat={handleStartNewChat}
        onRenameThread={handleRenameThread}
        onArchiveThread={handleArchiveThread}
        onDeleteThread={handleDeleteThread}
        onExportThreadTrace={(tid) => {
          window.location.href = downloadTraceUrl({ threadId: tid });
        }}
        onOpenSettings={() => setSettingsOpen(true)}
        onLogout={handleLogout}
      />

      {activeView.kind === 'todo' ? (
        <React.Suspense fallback={null}><TodoView
          tasks={snapshotQuery.data?.tasks || []}
          sidebarCollapsed={sidebarCollapsed}
          onExpandSidebar={toggleSidebarCollapse}
          onOpenMobileSidebar={() => setMobileSidebarOpen(true)}
          onMutated={() => qc.invalidateQueries({ queryKey: ['app-snapshot'] })}
        /></React.Suspense>
      ) : activeView.kind === 'chat' ? (
        <ChatWorkspace
          session={authQuery.data}
          projects={projects}
          activeThread={activeThread}
          draftScope={draftScope}
          messages={activeThreadId ? messagesQuery.data?.messages || [] : []}
          activeRun={activeThreadId ? (messagesQuery.data?.active_run as ActiveChatRun | null | undefined) : null}
          loadingMessages={Boolean(activeThreadId) && messagesQuery.isLoading}
          modelOptions={threadsQuery.data?.model_options || []}
          defaultModel={threadsQuery.data?.default_model || ''}
          apiConfigured={threadsQuery.data?.api_configured ?? true}
          sidebarCollapsed={sidebarCollapsed}
          onExpandSidebar={toggleSidebarCollapse}
          onOpenMobileSidebar={() => setMobileSidebarOpen(true)}
          onThreadCreatedOrUpdated={(thr) => {
            if (thr.thread_id && thr.thread_id !== activeThreadId) {
              setActiveThreadId(thr.thread_id);
              try {
                localStorage.setItem(ACTIVE_THREAD_KEY, thr.thread_id);
              } catch {
                // ignore
              }
            }
            qc.invalidateQueries({ queryKey: ['chat-threads'] });
          }}
          onMessagesChanged={(tid) => {
            qc.invalidateQueries({ queryKey: ['chat-messages', tid] });
            qc.invalidateQueries({ queryKey: ['chat-threads'] });
          }}
          onProjectDataMutated={handleProjectDataMutated}
          onOpenCollab={(pid) => setActiveView({ kind: 'project_page', projectId: pid, page: 'collab' })}
          onOpenSettings={() => setSettingsOpen(true)}
        />
      ) : (
        /* 项目业务页面 + 右侧可自由拖宽 AI 同屏联动分栏 */
        <div className="flex min-w-0 flex-1 overflow-hidden">
          {isDesktopLg ? (
            <Group
              orientation="horizontal"
              defaultLayout={aiSplitStorage.defaultLayout}
              onLayoutChanged={aiSplitStorage.onLayoutChanged}
              className="flex min-w-0 flex-1 overflow-hidden"
            >
              <Panel id="main-workspace" minSize="45%" className="flex min-w-0 flex-col overflow-hidden">
                {renderProjectHeaderAndBody()}
              </Panel>
              {aiDrawerOpen && authQuery.data.account?.ai_access !== 'none' && (
                <>
                  <ResizeSeparator />
                  <Panel
                    id="ai-drawer"
                    defaultSize={400}
                    minSize={300}
                    maxSize="52%"
                    groupResizeBehavior="preserve-pixel-size"
                    className="bg-[var(--bg-canvas)]"
                  >
                <div className="h-full w-full">
                  <ChatWorkspace
                    drawerMode
                    session={authQuery.data}
                    projects={projects}
                    activeThread={drawerThread}
                    draftScope={{ scope: 'project', projectId: activeView.projectId }}
                    messages={drawerThreadId ? drawerMessagesQuery.data?.messages || [] : []}
                    activeRun={drawerThreadId ? (drawerMessagesQuery.data?.active_run as ActiveChatRun | null | undefined) : null}
                    loadingMessages={Boolean(drawerThreadId) && drawerMessagesQuery.isLoading}
                    modelOptions={threadsQuery.data?.model_options || []}
                    defaultModel={threadsQuery.data?.default_model || ''}
                    apiConfigured={threadsQuery.data?.api_configured ?? true}
                    sidebarCollapsed={sidebarCollapsed}
                    drawerThreads={currentProjectThreads}
                    uiContext={activeUiContext}
                    onCloseDrawer={() => setAiDrawerOpen(false)}
                    onSelectDrawerThread={(thr) =>
                      setDrawerThreadByProject((prev) => ({ ...prev, [activeView.projectId]: thr.thread_id }))
                    }
                    onNewDrawerThread={() =>
                      setDrawerThreadByProject((prev) => ({ ...prev, [activeView.projectId]: '' }))
                    }
                    onExpandSidebar={toggleSidebarCollapse}
                    onOpenMobileSidebar={() => setMobileSidebarOpen(true)}
                    onThreadCreatedOrUpdated={(thr) => {
                      if (thr.thread_id) {
                        setDrawerThreadByProject((prev) => ({ ...prev, [activeView.projectId]: thr.thread_id }));
                      }
                      qc.invalidateQueries({ queryKey: ['chat-threads'] });
                    }}
                    onMessagesChanged={(tid) => {
                      qc.invalidateQueries({ queryKey: ['chat-messages', tid] });
                      qc.invalidateQueries({ queryKey: ['chat-threads'] });
                    }}
                    onProjectDataMutated={handleProjectDataMutated}
                    onOpenCollab={(pid) => setActiveView({ kind: 'project_page', projectId: pid, page: 'collab' })}
                    onOpenSettings={() => setSettingsOpen(true)}
                  />
                </div>
                  </Panel>
                </>
              )}
            </Group>
          ) : (
            <>
              {renderProjectHeaderAndBody()}
              {aiDrawerOpen && !isDesktopLg && authQuery.data.account?.ai_access !== 'none' && (
                <div className="fixed inset-0 z-40 flex justify-end bg-black/30">
                  <div className="h-full w-[min(92vw,420px)] bg-[var(--bg-canvas)] shadow-2xl">
                    <ChatWorkspace
                      drawerMode
                      session={authQuery.data}
                      projects={projects}
                      activeThread={drawerThread}
                      draftScope={{ scope: 'project', projectId: activeView.projectId }}
                      messages={drawerThreadId ? drawerMessagesQuery.data?.messages || [] : []}
                      activeRun={drawerThreadId ? (drawerMessagesQuery.data?.active_run as ActiveChatRun | null | undefined) : null}
                      loadingMessages={Boolean(drawerThreadId) && drawerMessagesQuery.isLoading}
                      modelOptions={threadsQuery.data?.model_options || []}
                      defaultModel={threadsQuery.data?.default_model || ''}
                      apiConfigured={threadsQuery.data?.api_configured ?? true}
                      sidebarCollapsed={sidebarCollapsed}
                      drawerThreads={currentProjectThreads}
                      uiContext={activeUiContext}
                      onCloseDrawer={() => setAiDrawerOpen(false)}
                      onSelectDrawerThread={(thr) =>
                        setDrawerThreadByProject((prev) => ({ ...prev, [activeView.projectId]: thr.thread_id }))
                      }
                      onNewDrawerThread={() =>
                        setDrawerThreadByProject((prev) => ({ ...prev, [activeView.projectId]: '' }))
                      }
                      onExpandSidebar={toggleSidebarCollapse}
                      onOpenMobileSidebar={() => setMobileSidebarOpen(true)}
                      onThreadCreatedOrUpdated={(thr) => {
                        if (thr.thread_id) {
                          setDrawerThreadByProject((prev) => ({ ...prev, [activeView.projectId]: thr.thread_id }));
                        }
                        qc.invalidateQueries({ queryKey: ['chat-threads'] });
                      }}
                      onMessagesChanged={(tid) => {
                        qc.invalidateQueries({ queryKey: ['chat-messages', tid] });
                        qc.invalidateQueries({ queryKey: ['chat-threads'] });
                      }}
                      onProjectDataMutated={handleProjectDataMutated}
                      onOpenCollab={(pid) => setActiveView({ kind: 'project_page', projectId: pid, page: 'collab' })}
                      onOpenSettings={() => setSettingsOpen(true)}
                    />
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      )}

      </div>

      {authQuery.data.is_admin && settingsOpen && (
        <React.Suspense fallback={null}>
        <SettingsDialog
          open={settingsOpen}
          onOpenChange={setSettingsOpen}
          config={snapshotQuery.data?.prompt_optimizer}
          snapshot={snapshotQuery.data}
          projects={projects}
          activeProjectId={currentProjectId || projects[0]?.id || ''}
          isServerMode={Boolean(authQuery.data.server_mode)}
          theme={theme}
          onSetTheme={setTheme}
          onSaved={() => {
            qc.invalidateQueries({ queryKey: ['app-snapshot'] });
            qc.invalidateQueries({ queryKey: ['chat-threads'] });
          }}
        />
        </React.Suspense>
      )}
    </div>
  );
}

export default function App() {
  const [theme, setThemeState] = React.useState<'light' | 'dark'>(getInitialTheme);

  const handleSetTheme = React.useCallback((next: 'light' | 'dark') => {
    setThemeState(next);
    document.documentElement.setAttribute('data-theme', next);
    try {
      localStorage.setItem(THEME_KEY, next);
    } catch {
      // ignore
    }
  }, []);

  React.useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
  }, [theme]);

  return (
    <TooltipProvider>
      <ToastProvider theme={theme}>
        <AppErrorBoundary label="工作台加载异常"><WorkbenchApp theme={theme} onSetTheme={handleSetTheme} /></AppErrorBoundary>
      </ToastProvider>
    </TooltipProvider>
  );
}
