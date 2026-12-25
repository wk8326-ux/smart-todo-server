import * as React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Archive,
  ArrowUpRight,
  BedDouble,
  Bus,
  ChevronDown,
  ChevronRight,
  Download,
  FolderKanban,
  GitPullRequest,
  LayoutDashboard,
  LogOut,
  MessageSquare,
  Moon,
  MoreHorizontal,
  PanelLeftClose,
  Pencil,
  Plane,
  Plus,
  Settings,
  Sparkles,
  StickyNote,
  Sun,
  Table2,
  Trash2,
  Utensils,
} from 'lucide-react';
import type { AuthSession, ChatThread, ProjectItem } from '../lib/api';
import {
  getCollabUnreadSummary,
  getLogisticsBoard,
  getProjectDashboard,
  listChatMessages,
  listCollabRequests,
} from '../lib/api';
import type { ProjectSubPage } from './DashboardView';
import { cn, formatRelativeDate } from '../lib/utils';
import {
  Button,
  Dialog,
  DialogContent,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  Input,
  Tooltip,
} from './ui/primitives';

export type ActiveViewState =
  | { kind: 'chat' }
  | { kind: 'todo' }
  | { kind: 'project_page'; projectId: string; page: ProjectSubPage };

interface SidebarProps {
  session: AuthSession;
  projects: ProjectItem[];
  threads: ChatThread[];
  activeView: ActiveViewState;
  activeThreadId: string;
  draftScope: { scope: 'project' | 'ephemeral'; projectId: string };
  collapsed: boolean;
  mobileOpen: boolean;
  theme: 'light' | 'dark';
  onToggleCollapse: () => void;
  onCloseMobile: () => void;
  onToggleTheme: () => void;
  todoCount?: number;
  onSelectTodo: () => void;
  onSelectProjectPage: (projectId: string, page: ProjectSubPage) => void;
  onSelectThread: (thread: ChatThread) => void;
  onStartNewChat: (scope: 'project' | 'ephemeral', projectId?: string) => void;
  onRenameThread: (threadId: string, newTitle: string) => Promise<void>;
  onArchiveThread: (threadId: string, archived: boolean) => Promise<void>;
  onDeleteThread: (threadId: string) => Promise<void>;
  onExportThreadTrace: (threadId: string) => void;
  onOpenSettings: () => void;
  onLogout: () => void;
}

const EXPANDED_PROJ_KEY = 'zywoo_v2_expanded_projects';

function canViewProjectPage(session: AuthSession, page: ProjectSubPage): boolean {
  if (session.is_admin && !session.account?.allowed_hotels?.length) return true;
  const p = session.account?.permissions || {};
  if (page === 'dashboard') return (p.overview || 'read') !== 'none';
  if (page === 'master') return (p.master || 'none') !== 'none';
  if (page === 'trips') return (p.trips || 'none') !== 'none';
  if (page === 'rooms') return (p.rooms || 'none') !== 'none';
  if (page === 'transfers') return (p.transfers || 'none') !== 'none';
  if (page === 'meals') return (p.meals || 'none') !== 'none';
  if (page === 'collab') return true;
  return true;
}

const PROJECT_PAGES: Array<{ id: ProjectSubPage; label: string; icon: React.ReactNode }> = [
  { id: 'dashboard', label: '态势总览', icon: <LayoutDashboard className="h-3.5 w-3.5 shrink-0 opacity-75" /> },
  { id: 'master', label: '人员总表', icon: <Table2 className="h-3.5 w-3.5 shrink-0 opacity-75" /> },
  { id: 'trips', label: '行程航班', icon: <Plane className="h-3.5 w-3.5 shrink-0 opacity-75" /> },
  { id: 'rooms', label: '住宿排房', icon: <BedDouble className="h-3.5 w-3.5 shrink-0 opacity-75" /> },
  { id: 'transfers', label: '接送排车', icon: <Bus className="h-3.5 w-3.5 shrink-0 opacity-75" /> },
  { id: 'meals', label: '餐食排桌', icon: <Utensils className="h-3.5 w-3.5 shrink-0 opacity-75" /> },
  { id: 'collab', label: '协同变更', icon: <GitPullRequest className="h-3.5 w-3.5 shrink-0 opacity-75" /> },
];

const COLLAB_SEEN_MAP_KEY = 'zywoo_v2_collab_seen_map';

function loadCollabSeenMap(): Record<string, number> {
  try {
    const raw = localStorage.getItem(COLLAB_SEEN_MAP_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function loadExpandedProjects(): Record<string, boolean> {
  try {
    const raw = localStorage.getItem(EXPANDED_PROJ_KEY);
    if (raw) return JSON.parse(raw);
  } catch {
    // ignore
  }
  return {};
}

export function Sidebar({
  session,
  projects,
  threads,
  activeView,
  activeThreadId,
  draftScope,
  collapsed,
  mobileOpen,
  theme,
  onToggleCollapse,
  onCloseMobile,
  onToggleTheme,
  todoCount = 0,
  onSelectTodo,
  onSelectProjectPage,
  onSelectThread,
  onStartNewChat,
  onRenameThread,
  onArchiveThread,
  onDeleteThread,
  onExportThreadTrace,
  onOpenSettings,
  onLogout,
}: SidebarProps) {
  const [expandedProjects, setExpandedProjects] = React.useState<Record<string, boolean>>(() =>
    loadExpandedProjects(),
  );
  const [showArchived, setShowArchived] = React.useState(false);
  const [openMenuThreadId, setOpenMenuThreadId] = React.useState('');
  const [renameTarget, setRenameTarget] = React.useState<ChatThread | null>(null);
  const [renameText, setRenameText] = React.useState('');
  const [renaming, setRenaming] = React.useState(false);

  React.useEffect(() => {
    if (projects.length > 0 && Object.keys(expandedProjects).length === 0) {
      const next = { [projects[0].id]: true };
      setExpandedProjects(next);
      try {
        localStorage.setItem(EXPANDED_PROJ_KEY, JSON.stringify(next));
      } catch {
        // ignore
      }
    }
  }, [projects, expandedProjects]);

  const toggleProject = (pid: string) => {
    setExpandedProjects((prev) => {
      const next = { ...prev, [pid]: !prev[pid] };
      try {
        localStorage.setItem(EXPANDED_PROJ_KEY, JSON.stringify(next));
      } catch {
        // ignore
      }
      return next;
    });
  };

  const visibleThreads = React.useMemo(
    () => threads.filter((t) => (showArchived ? true : !t.archived)),
    [threads, showArchived],
  );

  const ephemeralThreads = React.useMemo(
    () => visibleThreads.filter((t) => t.scope !== 'project'),
    [visibleThreads],
  );

  const projectThreadMap = React.useMemo(() => {
    const map = new Map<string, ChatThread[]>();
    for (const t of visibleThreads) {
      if (t.scope === 'project' && t.project_id) {
        const list = map.get(t.project_id) || [];
        list.push(t);
        map.set(t.project_id, list);
      }
    }
    return map;
  }, [visibleThreads]);

  const openRename = (t: ChatThread) => {
    setRenameTarget(t);
    setRenameText(t.title || '');
  };

  const submitRename = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!renameTarget || !renameText.trim()) return;
    setRenaming(true);
    try {
      await onRenameThread(renameTarget.thread_id, renameText.trim());
      setRenameTarget(null);
    } finally {
      setRenaming(false);
    }
  };

  const qc = useQueryClient();
  const displayName =
    session.account?.display_name || session.account?.username || (session.is_admin ? '管理员' : '协作者');

  const prefetchProjectPage = React.useCallback(
    (projectId: string, page: ProjectSubPage) => {
      if (page === 'dashboard') {
        qc.prefetchQuery({
          queryKey: ['project-dashboard', projectId],
          queryFn: () => getProjectDashboard(projectId),
          staleTime: 20_000,
        });
      } else if (page === 'collab') {
        qc.prefetchQuery({
          queryKey: ['collab-requests', projectId],
          queryFn: () => listCollabRequests(projectId),
          staleTime: 12_000,
        });
      } else {
        qc.prefetchQuery({
          queryKey: ['logistics-board', projectId],
          queryFn: () => getLogisticsBoard(projectId),
          staleTime: 15_000,
        });
      }
    },
    [qc],
  );

  const prefetchThread = React.useCallback(
    (threadId: string) => {
      if (!threadId) return;
      qc.prefetchQuery({
        queryKey: ['chat-messages', threadId],
        queryFn: () => listChatMessages(threadId),
        staleTime: 10_000,
      });
    },
    [qc],
  );
  const [collabSeenMap, setCollabSeenMap] = React.useState<Record<string, number>>(loadCollabSeenMap);

  React.useEffect(() => {
    const onSeen = () => setCollabSeenMap(loadCollabSeenMap());
    window.addEventListener('zywoo-collab-seen', onSeen);
    window.addEventListener('storage', onSeen);
    return () => {
      window.removeEventListener('zywoo-collab-seen', onSeen);
      window.removeEventListener('storage', onSeen);
    };
  }, []);

  const collabUnreadQuery = useQuery({
    queryKey: ['collab-unread-summary', session?.account?.id || 'admin'],
    queryFn: () => getCollabUnreadSummary(),
    enabled: Boolean(session?.authenticated),
    staleTime: 15_000,
    refetchInterval: 30_000,
  });
  const collabUnreadProjects = collabUnreadQuery.data?.projects || {};

  const avatarLetter = displayName.trim().slice(0, 1).toUpperCase() || 'Z';

  const renderThreadRow = (t: ChatThread, indent = false) => {
    const isActive = activeView.kind === 'chat' && t.thread_id === activeThreadId;
    const isMenuOpen = openMenuThreadId === t.thread_id;

    return (
      <div
        key={t.thread_id}
        className={cn(
          'group relative flex items-center gap-1.5 rounded-[6px] py-1.5 pr-1.5 text-[13px] transition-colors duration-100 cursor-pointer select-none',
          indent ? 'pl-7' : 'pl-2.5',
          isActive || isMenuOpen
            ? 'bg-[var(--bg-active)] text-[var(--text-primary)] font-medium'
            : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]',
        )}
        onMouseEnter={() => prefetchThread(t.thread_id)}
        onClick={() => {
          onSelectThread(t);
          onCloseMobile();
        }}
      >
        <MessageSquare className="h-3.5 w-3.5 shrink-0 opacity-60" />
        <span className="min-w-0 flex-1 truncate">{t.title || '未命名会话'}</span>

        {/* 固定宽度右侧槽位：日期与操作按钮平滑淡切，按钮永远保留在布局流中防止弹出菜单飘到左上角 */}
        <div
          className="relative flex h-6 min-w-[42px] shrink-0 items-center justify-end"
          onClick={(e) => e.stopPropagation()}
        >
          <span
            className={cn(
              'pointer-events-none whitespace-nowrap text-[11px] leading-none text-[var(--text-tertiary)] tabular-nums transition-opacity duration-100',
              isMenuOpen ? 'opacity-0' : 'opacity-100 group-hover:opacity-0',
            )}
          >
            {formatRelativeDate(t.updated_at)}
          </span>

          <DropdownMenu
            open={isMenuOpen}
            onOpenChange={(open) => setOpenMenuThreadId(open ? t.thread_id : '')}
          >
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                aria-label="会话操作"
                className={cn(
                  'absolute right-0 top-0 inline-flex h-6 w-6 items-center justify-center rounded-[5px] text-[var(--text-secondary)] hover:bg-[var(--bg-active)] hover:text-[var(--text-primary)] transition-opacity duration-100 cursor-pointer',
                  isMenuOpen ? 'opacity-100' : 'opacity-0 group-hover:opacity-100 focus-visible:opacity-100',
                )}
              >
                <MoreHorizontal className="h-3.5 w-3.5" />
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" sideOffset={4}>
              <DropdownMenuItem onSelect={() => openRename(t)}>
                <Pencil className="h-3.5 w-3.5 opacity-70" />
                <span>重命名</span>
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={() => onArchiveThread(t.thread_id, !t.archived)}>
                <Archive className="h-3.5 w-3.5 opacity-70" />
                <span>{t.archived ? '取消归档' : '归档会话'}</span>
              </DropdownMenuItem>
              {session.is_admin && (
                <DropdownMenuItem onSelect={() => onExportThreadTrace(t.thread_id)}>
                  <Download className="h-3.5 w-3.5 opacity-70" />
                  <span>导出会话日志</span>
                </DropdownMenuItem>
              )}
              <DropdownMenuSeparator />
              <DropdownMenuItem danger onSelect={() => onDeleteThread(t.thread_id)}>
                <Trash2 className="h-3.5 w-3.5" />
                <span>删除会话</span>
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>
    );
  };

  const innerContent = (
    <aside className="flex h-full w-[264px] shrink-0 flex-col border-r border-[var(--border-hairline)] bg-[var(--bg-sidebar)] text-[var(--text-primary)]">
      {/* 顶部工作区头 */}
      <div className="flex h-11 shrink-0 items-center justify-between px-3">
        <div className="flex min-w-0 items-center gap-2">
          <div className="flex h-5 w-5 shrink-0 items-center justify-center rounded-[5px] bg-[#2f2e2a] text-[11px] font-semibold text-white dark:bg-[#e5e5e3] dark:text-[#191919]">
            Z
          </div>
          <span className="truncate text-[13.5px] font-semibold tracking-tight">zywoo 工作台</span>
        </div>
        <Tooltip content="收起侧边栏" side="right">
          <button
            type="button"
            onClick={() => {
              onToggleCollapse();
              onCloseMobile();
            }}
            aria-label="收起侧边栏"
            className="inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
          >
            <PanelLeftClose className="h-4 w-4" />
          </button>
        </Tooltip>
      </div>

      {/* 主操作：新建临时对话 */}
      {session.account?.ai_access !== 'none' && (
      <div className="px-2.5 pb-2">
        <button
          type="button"
          onClick={() => {
            onStartNewChat('ephemeral');
            onCloseMobile();
          }}
          className={cn(
            'flex w-full items-center gap-2 rounded-[6px] px-2.5 py-1.5 text-[13px] font-medium transition-colors duration-150 cursor-pointer',
            activeView.kind === 'chat' && !activeThreadId && draftScope.scope === 'ephemeral'
              ? 'bg-[var(--bg-active)] text-[var(--text-primary)]'
              : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]',
          )}
        >
          <Sparkles className="h-3.5 w-3.5 text-[var(--accent)]" />
          <span>新建临时对话</span>
        </button>
      </div>
      )}

      {/* 导航滚动区 */}
      <div className="flex-1 overflow-y-auto px-2 pb-3 space-y-4">
        {/* 项目页面树 */}
        <div>
          <div className="flex items-center justify-between px-2 pb-1">
            <span className="text-[11.5px] font-medium text-[var(--text-tertiary)]">项目空间</span>
            <a
              href="/v1/"
              className="inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 text-[11px] text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors"
              title="切换回老版界面"
            >
              <span>老版</span>
              <ArrowUpRight className="h-3 w-3" />
            </a>
          </div>

          {projects.length === 0 ? (
            <div className="px-2.5 py-2 text-[12px] text-[var(--text-tertiary)]">暂无授权项目</div>
          ) : (
            <div className="space-y-1">
              {projects.map((proj) => {
                const isOpen = !!expandedProjects[proj.id];
                const pThreads = projectThreadMap.get(proj.id) || [];
                return (
                  <div key={proj.id}>
                    <div
                      className="group flex items-center gap-1 rounded-[6px] px-1.5 py-1.5 text-[13px] font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors cursor-pointer select-none"
                      onClick={() => toggleProject(proj.id)}
                    >
                      <span className="inline-flex h-4 w-4 shrink-0 items-center justify-center text-[var(--text-tertiary)]">
                        {isOpen ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
                      </span>
                      <FolderKanban className="h-3.5 w-3.5 shrink-0 text-[var(--text-secondary)]" />
                      <span className="min-w-0 flex-1 truncate">{proj.title}</span>
                      <Tooltip content="在该项目下新建 AI 对话" side="right">
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            if (!isOpen) toggleProject(proj.id);
                            onStartNewChat('project', proj.id);
                            onCloseMobile();
                          }}
                          className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded text-[var(--text-tertiary)] opacity-0 group-hover:opacity-100 hover:bg-[var(--bg-active)] hover:text-[var(--text-primary)] transition-opacity cursor-pointer"
                          aria-label="新建项目对话"
                        >
                          <Plus className="h-3.5 w-3.5" />
                        </button>
                      </Tooltip>
                    </div>

                    {isOpen && (
                      <div className="mt-0.5 space-y-0.5">
                        {/* 核心业务子页面 */}
                        {PROJECT_PAGES.filter((pg) => canViewProjectPage(session, pg.id)).map((pg) => {
                          const isPgActive =
                            activeView.kind === 'project_page' &&
                            activeView.projectId === proj.id &&
                            activeView.page === pg.id;
                          return (
                            <button
                              key={pg.id}
                              type="button"
                              onMouseEnter={() => prefetchProjectPage(proj.id, pg.id)}
                              onClick={() => {
                                onSelectProjectPage(proj.id, pg.id);
                                onCloseMobile();
                              }}
                              className={cn(
                                'flex w-full items-center gap-2 rounded-[6px] py-1.5 pl-7 pr-2 text-left text-[13px] transition-colors cursor-pointer',
                                isPgActive
                                  ? 'bg-[var(--bg-active)] font-medium text-[var(--text-primary)]'
                                  : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]',
                              )}
                            >
                              {pg.icon}
                              <span className="truncate flex-1">{pg.label}</span>
                              {pg.id === 'collab' &&
                                !isPgActive &&
                                Number(collabUnreadProjects[proj.id]?.latest_ts || 0) >
                                  Number(collabSeenMap[proj.id] || 0) && (
                                  <span
                                    title="有新的协同变更未查看"
                                    className="relative flex h-2 w-2 shrink-0"
                                  >
                                    <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-amber-400 opacity-75" />
                                    <span className="relative inline-flex h-2 w-2 rounded-full bg-amber-500" />
                                  </span>
                                )}
                            </button>
                          );
                        })}

                        {/* 项目 AI 会话分组 */}
                        <div className="pt-1.5">
                          <div className="flex items-center justify-between pl-7 pr-2 pb-0.5">
                            <span className="text-[11px] font-medium text-[var(--text-tertiary)]">项目会话</span>
                            <button
                              type="button"
                              onClick={() => {
                                onStartNewChat('project', proj.id);
                                onCloseMobile();
                              }}
                              className="inline-flex items-center gap-0.5 rounded px-1 py-0.5 text-[11px] text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                            >
                              <Plus className="h-3 w-3" />
                              <span>新对话</span>
                            </button>
                          </div>
                          {pThreads.length === 0 ? (
                            <div className="pl-7 py-1 text-[12px] text-[var(--text-tertiary)]">暂无项目对话</div>
                          ) : (
                            pThreads.map((t) => renderThreadRow(t, true))
                          )}
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* 临时会话 */}
        <div>
          <div className="flex items-center justify-between px-2 pb-1">
            <span className="text-[11.5px] font-medium text-[var(--text-tertiary)]">临时会话</span>
            {threads.some((t) => t.archived) && (
              <button
                type="button"
                onClick={() => setShowArchived((v) => !v)}
                className="text-[11px] text-[var(--text-tertiary)] hover:text-[var(--text-secondary)] cursor-pointer"
              >
                {showArchived ? '隐藏归档' : '显示归档'}
              </button>
            )}
          </div>
          {ephemeralThreads.length === 0 ? (
            <div className="px-2.5 py-1.5 text-[12px] text-[var(--text-tertiary)]">暂无历史记录</div>
          ) : (
            <div className="space-y-0.5">{ephemeralThreads.map((t) => renderThreadRow(t, false))}</div>
          )}
        </div>

        {/* 载物随笔（与项目空间、临时会话平级） */}
        {session.is_admin && (
          <div>
            <button
              type="button"
              onClick={() => {
                onSelectTodo();
                onCloseMobile();
              }}
              className={cn(
                'flex w-full items-center justify-between gap-2 rounded-[6px] px-2.5 py-1.5 text-[13px] transition-colors cursor-pointer',
                activeView.kind === 'todo'
                  ? 'bg-[var(--bg-active)] font-medium text-[var(--text-primary)]'
                  : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]',
              )}
            >
              <span className="flex items-center gap-2">
                <StickyNote className="h-3.5 w-3.5 shrink-0 opacity-75" />
                <span>载物随笔</span>
              </span>
              {todoCount > 0 && (
                <span className="text-[11px] text-[var(--text-tertiary)] tabular-nums">{todoCount}</span>
              )}
            </button>
          </div>
        )}
      </div>

      {/* 底部账号与快捷图标条 */}
      <div className="shrink-0 border-t border-[var(--border-hairline)] p-2">
        <div className="flex items-center justify-between gap-1 px-1">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                className="flex min-w-0 flex-1 items-center gap-2 rounded-[6px] px-1.5 py-1 text-left hover:bg-[var(--bg-hover)] transition-colors cursor-pointer"
              >
                <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-[var(--accent-soft)] text-[11.5px] font-semibold text-[var(--accent-text)]">
                  {avatarLetter}
                </span>
                <span className="min-w-0 flex-1 truncate text-[12.5px] font-medium text-[var(--text-primary)]">
                  {displayName}
                </span>
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start">
              <div className="px-2.5 py-1.5 text-[11.5px] text-[var(--text-tertiary)]">
                {session.is_admin ? '系统管理员' : '项目协作者'}
              </div>
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => { window.location.href = '/v1/'; }}>
                <ArrowUpRight className="h-3.5 w-3.5 opacity-70" />
                <span>切换回老版工作台</span>
              </DropdownMenuItem>
              {(!session.is_local || Boolean(session.account)) && (
                <DropdownMenuItem danger onSelect={onLogout}>
                  <LogOut className="h-3.5 w-3.5" />
                  <span>{session.is_local && session.account ? '退出预览并返回管理员' : '退出登录'}</span>
                </DropdownMenuItem>
              )}
            </DropdownMenuContent>
          </DropdownMenu>

          <div className="flex shrink-0 items-center gap-0.5">
            {session.is_admin && (
              <Tooltip content="工作台设置" side="top">
                <button
                  type="button"
                  onClick={() => {
                    onOpenSettings();
                    onCloseMobile();
                  }}
                  aria-label="工作台设置"
                  className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-[6px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
                >
                  <Settings className="h-3.5 w-3.5" />
                </button>
              </Tooltip>
            )}
            <Tooltip content={theme === 'light' ? '切换深色外观' : '切换浅色外观'} side="top">
              <button
                type="button"
                onClick={onToggleTheme}
                aria-label="切换主题"
                className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-[6px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
              >
                {theme === 'light' ? <Moon className="h-3.5 w-3.5" /> : <Sun className="h-3.5 w-3.5" />}
              </button>
            </Tooltip>
          </div>
        </div>
      </div>

      {/* 重命名会话弹窗 */}
      <Dialog open={!!renameTarget} onOpenChange={(open) => !open && setRenameTarget(null)}>
        <DialogContent title="重命名会话" className="w-[min(90vw,420px)]">
          <form onSubmit={submitRename} className="p-5 space-y-4">
            <Input
              autoFocus
              value={renameText}
              onChange={(e) => setRenameText(e.target.value)}
              placeholder="输入新的会话标题"
              maxLength={80}
            />
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onClick={() => setRenameTarget(null)}>
                取消
              </Button>
              <Button type="submit" variant="primary" disabled={renaming || !renameText.trim()}>
                {renaming ? '保存中…' : '保存'}
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </aside>
  );

  return (
    <>
      {!collapsed && <div className="hidden md:flex h-full">{innerContent}</div>}
      {mobileOpen && (
        <div className="fixed inset-0 z-40 flex md:hidden">
          <div className="animate-overlay-in fixed inset-0 bg-black/35" onClick={onCloseMobile} />
          <div className="relative z-10 flex h-full">{innerContent}</div>
        </div>
      )}
    </>
  );
}
