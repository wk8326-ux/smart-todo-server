import * as React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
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
} from './lib/api';
import { cn } from './lib/utils';
import { ChatWorkspace } from './components/ChatWorkspace';
import { CollabView } from './components/CollabView';
import { DashboardView, type ProjectSubPage } from './components/DashboardView';
import { LoginView } from './components/LoginView';
import { MasterTableView } from './components/MasterTableView';
import { MealsView } from './components/MealsView';
import { RoomsView } from './components/RoomsView';
import { SettingsDialog } from './components/SettingsDialog';
import { Sidebar, type ActiveViewState } from './components/Sidebar';
import { TodoView } from './components/TodoView';
import { TransfersView } from './components/TransfersView';
import { TripsView } from './components/TripsView';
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
    return raw.filter((t) => t && t.id && t.mode !== 'quick' && t.status !== 'archived');
  }, [snapshotQuery.data]);

  const threads = React.useMemo(() => threadsQuery.data?.threads || [], [threadsQuery.data]);

  // 验证持久化的项目视图依然有效
  React.useEffect(() => {
    if (
      snapshotQuery.isSuccess &&
      activeView.kind === 'project_page' &&
      !projects.some((p) => p.id === activeView.projectId)
    ) {
      setActiveView({ kind: 'chat' });
    }
  }, [snapshotQuery.isSuccess, activeView, projects, setActiveView]);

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
  });

  // 5. 同屏抽屉对话消息
  const drawerMessagesQuery = useQuery({
    queryKey: ['chat-messages', drawerThreadId],
    queryFn: () => listChatMessages(drawerThreadId),
    enabled: authenticated && activeView.kind === 'project_page' && aiDrawerOpen && Boolean(drawerThreadId),
    staleTime: 10_000,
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
    try {
      await updateChatThread({ thread_id: threadId, title: newTitle });
      await qc.invalidateQueries({ queryKey: ['chat-threads'] });
      toast('已更新标题', 'success');
    } catch (err) {
      toast(err instanceof Error ? err.message : '重命名失败', 'error');
    }
  };

  const handleArchiveThread = async (threadId: string, archived: boolean) => {
    try {
      await updateChatThread({ thread_id: threadId, archived });
      await qc.invalidateQueries({ queryKey: ['chat-threads'] });
      toast(archived ? '已归档会话' : '已恢复会话', 'success');
    } catch (err) {
      toast(err instanceof Error ? err.message : '操作失败', 'error');
    }
  };

  const handleDeleteThread = async (threadId: string) => {
    try {
      await deleteChatThread(threadId);
      if (activeThreadId === threadId) {
        setActiveThreadId('');
        try {
          localStorage.removeItem(ACTIVE_THREAD_KEY);
        } catch {
          // ignore
        }
      }
      await qc.invalidateQueries({ queryKey: ['chat-threads'] });
      toast('已删除会话', 'success');
    } catch (err) {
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

  return (
    <div className="flex h-full w-full overflow-hidden bg-[var(--bg-canvas)]">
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
          return m !== 'dedicated' && m !== 'project' && t.status !== 'done';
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
        <TodoView
          tasks={snapshotQuery.data?.tasks || []}
          sidebarCollapsed={sidebarCollapsed}
          onExpandSidebar={toggleSidebarCollapse}
          onOpenMobileSidebar={() => setMobileSidebarOpen(true)}
          onMutated={() => qc.invalidateQueries({ queryKey: ['app-snapshot'] })}
        />
      ) : activeView.kind === 'chat' ? (
        <ChatWorkspace
          session={authQuery.data}
          projects={projects}
          activeThread={activeThread}
          draftScope={draftScope}
          messages={activeThreadId ? messagesQuery.data?.messages || [] : []}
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
          {aiDrawerOpen && isDesktopLg ? (
            <Group
              orientation="horizontal"
              defaultLayout={aiSplitStorage.defaultLayout}
              onLayoutChanged={aiSplitStorage.onLayoutChanged}
              className="flex min-w-0 flex-1 overflow-hidden"
            >
              <Panel id="main-workspace" minSize="45%" className="flex min-w-0 flex-col overflow-hidden">
                <div className="flex h-full min-w-0 flex-col overflow-hidden">
                  {/* 统一 44px Notion 业务面包屑顶栏 */}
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
                        <span className="truncate font-medium text-[var(--text-primary)]">
                          {PAGE_LABELS[activeView.page]}
                        </span>
                      </div>
                    </div>

                    <div className="flex shrink-0 items-center gap-1.5">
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
                    </div>
                  </header>

                  {activeView.page === 'dashboard' && (
                    <DashboardView
                      projectId={activeView.projectId}
                      onNavigatePage={(pg, opts) => {
                        setNavFilterHint(opts?.filter ? { page: pg, filter: opts.filter, ts: Date.now() } : null);
                        setActiveView({ kind: 'project_page', projectId: activeView.projectId, page: pg });
                      }}
                      onUiContextChange={setActiveUiContext}
                    />
                  )}
                  {activeView.page === 'master' && (
                    <MasterTableView
                      projectId={activeView.projectId}
                      session={authQuery.data}
                      onUiContextChange={setActiveUiContext}
                    />
                  )}
                  {activeView.page === 'trips' && (
                    <TripsView
                      projectId={activeView.projectId}
                      session={authQuery.data}
                      initialFilter={navFilterHint?.page === 'trips' && navFilterHint.filter === 'multileg' ? 'multileg' : undefined}
                      onUiContextChange={setActiveUiContext}
                    />
                  )}
                  {activeView.page === 'rooms' && (
                    <RoomsView
                      projectId={activeView.projectId}
                      session={authQuery.data}
                      initialFocusFilter={navFilterHint?.page === 'rooms' && navFilterHint.filter === 'conflict' ? 'conflict' : undefined}
                      onUiContextChange={setActiveUiContext}
                    />
                  )}
                  {activeView.page === 'transfers' && (
                    <TransfersView
                      projectId={activeView.projectId}
                      session={authQuery.data}
                      initialFilter={navFilterHint?.page === 'transfers' && navFilterHint.filter === 'conflict' ? 'conflict' : undefined}
                      onUiContextChange={setActiveUiContext}
                    />
                  )}
                  {activeView.page === 'meals' && (
                    <MealsView
                      projectId={activeView.projectId}
                      session={authQuery.data}
                      onUiContextChange={setActiveUiContext}
                    />
                  )}
                  {activeView.page === 'collab' && (
                    <CollabView
                      projectId={activeView.projectId}
                      session={authQuery.data}
                      onUiContextChange={setActiveUiContext}
                    />
                  )}
                </div>
              </Panel>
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
            </Group>
          ) : (
            <>
              <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
                {/* 统一 44px Notion 业务面包屑顶栏 */}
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
                      <span className="truncate font-medium text-[var(--text-primary)]">
                        {PAGE_LABELS[activeView.page]}
                      </span>
                    </div>
                  </div>

                  <div className="flex shrink-0 items-center gap-1.5">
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
                  </div>
                </header>

                {activeView.page === 'dashboard' && (
                  <DashboardView
                    projectId={activeView.projectId}
                    onNavigatePage={(pg) => setActiveView({ kind: 'project_page', projectId: activeView.projectId, page: pg })}
                    onUiContextChange={setActiveUiContext}
                  />
                )}
                {activeView.page === 'master' && (
                  <MasterTableView
                    projectId={activeView.projectId}
                    session={authQuery.data}
                    onUiContextChange={setActiveUiContext}
                  />
                )}
                {activeView.page === 'trips' && (
                  <TripsView
                    projectId={activeView.projectId}
                    session={authQuery.data}
                    onUiContextChange={setActiveUiContext}
                  />
                )}
                {activeView.page === 'rooms' && (
                  <RoomsView
                    projectId={activeView.projectId}
                    session={authQuery.data}
                    onUiContextChange={setActiveUiContext}
                  />
                )}
                {activeView.page === 'transfers' && (
                  <TransfersView
                    projectId={activeView.projectId}
                    session={authQuery.data}
                    onUiContextChange={setActiveUiContext}
                  />
                )}
                {activeView.page === 'meals' && (
                  <MealsView
                    projectId={activeView.projectId}
                    session={authQuery.data}
                    onUiContextChange={setActiveUiContext}
                  />
                )}
                {activeView.page === 'collab' && (
                  <CollabView
                    projectId={activeView.projectId}
                    session={authQuery.data}
                    onUiContextChange={setActiveUiContext}
                  />
                )}
              </div>

              {aiDrawerOpen && !isDesktopLg && (
                <div className="fixed inset-0 z-40 flex justify-end bg-black/30">
                  <div className="h-full w-[min(92vw,420px)] bg-[var(--bg-canvas)] shadow-2xl">
                    <ChatWorkspace
                      drawerMode
                      session={authQuery.data}
                      projects={projects}
                      activeThread={drawerThread}
                      draftScope={{ scope: 'project', projectId: activeView.projectId }}
                      messages={drawerThreadId ? drawerMessagesQuery.data?.messages || [] : []}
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

      {authQuery.data.is_admin && (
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
        <WorkbenchApp theme={theme} onSetTheme={handleSetTheme} />
      </ToastProvider>
    </TooltipProvider>
  );
}
