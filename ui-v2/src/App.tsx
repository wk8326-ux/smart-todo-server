import * as React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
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
import { ChatWorkspace } from './components/ChatWorkspace';
import { LoginView } from './components/LoginView';
import { SettingsDialog } from './components/SettingsDialog';
import { Sidebar } from './components/Sidebar';
import { ToastProvider, TooltipProvider, useToast } from './components/ui/primitives';

const THEME_KEY = 'zywoo_v2_theme';
const SIDEBAR_COLLAPSED_KEY = 'zywoo_v2_sidebar_collapsed';
const ACTIVE_THREAD_KEY = 'zywoo_v2_active_thread';

function getInitialTheme(): 'light' | 'dark' {
  try {
    const saved = localStorage.getItem(THEME_KEY);
    if (saved === 'dark' || saved === 'light') return saved;
  } catch {
    // ignore
  }
  return 'light';
}

function WorkbenchApp() {
  const qc = useQueryClient();
  const { toast } = useToast();

  const [theme, setThemeState] = React.useState<'light' | 'dark'>(getInitialTheme);
  const [sidebarCollapsed, setSidebarCollapsed] = React.useState<boolean>(() => {
    try {
      return localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === '1';
    } catch {
      return false;
    }
  });
  const [mobileSidebarOpen, setMobileSidebarOpen] = React.useState(false);
  const [settingsOpen, setSettingsOpen] = React.useState(false);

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

  const setTheme = React.useCallback((next: 'light' | 'dark') => {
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

  const activeThread = React.useMemo(
    () => threads.find((t) => t.thread_id === activeThreadId) || null,
    [threads, activeThreadId],
  );

  // 若本地记住的会话已不存在，自动清空选中进入新对话空态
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

  // 4. 当前会话消息列表
  const messagesQuery = useQuery({
    queryKey: ['chat-messages', activeThreadId],
    queryFn: () => listChatMessages(activeThreadId),
    enabled: authenticated && Boolean(activeThreadId),
    staleTime: 10_000,
  });

  const handleSelectThread = (t: ChatThread) => {
    setActiveThreadId(t.thread_id);
    try {
      localStorage.setItem(ACTIVE_THREAD_KEY, t.thread_id);
    } catch {
      // ignore
    }
  };

  const handleStartNewChat = (scope: 'project' | 'ephemeral', projectId = '') => {
    setActiveThreadId('');
    setDraftScope({ scope, projectId });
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
        activeThreadId={activeThreadId}
        draftScope={draftScope}
        collapsed={sidebarCollapsed}
        mobileOpen={mobileSidebarOpen}
        theme={theme}
        onToggleCollapse={toggleSidebarCollapse}
        onCloseMobile={() => setMobileSidebarOpen(false)}
        onToggleTheme={() => setTheme(theme === 'light' ? 'dark' : 'light')}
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
        onOpenSettings={() => setSettingsOpen(true)}
      />

      {authQuery.data.is_admin && (
        <SettingsDialog
          open={settingsOpen}
          onOpenChange={setSettingsOpen}
          config={snapshotQuery.data?.prompt_optimizer}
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
  return (
    <TooltipProvider>
      <ToastProvider>
        <WorkbenchApp />
      </ToastProvider>
    </TooltipProvider>
  );
}
