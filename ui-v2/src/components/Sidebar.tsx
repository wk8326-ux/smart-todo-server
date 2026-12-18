import * as React from 'react';
import {
  Archive,
  ArrowUpRight,
  ChevronDown,
  ChevronRight,
  Download,
  FolderKanban,
  LogOut,
  MessageSquare,
  Moon,
  MoreHorizontal,
  PanelLeftClose,
  Pencil,
  Plus,
  Settings,
  Sparkles,
  Sun,
  Trash2,
} from 'lucide-react';
import type { AuthSession, ChatThread, ProjectItem } from '../lib/api';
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

interface SidebarProps {
  session: AuthSession;
  projects: ProjectItem[];
  threads: ChatThread[];
  activeThreadId: string;
  draftScope: { scope: 'project' | 'ephemeral'; projectId: string };
  collapsed: boolean;
  mobileOpen: boolean;
  theme: 'light' | 'dark';
  onToggleCollapse: () => void;
  onCloseMobile: () => void;
  onToggleTheme: () => void;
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
  activeThreadId,
  draftScope,
  collapsed,
  mobileOpen,
  theme,
  onToggleCollapse,
  onCloseMobile,
  onToggleTheme,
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
  const [renameTarget, setRenameTarget] = React.useState<ChatThread | null>(null);
  const [renameText, setRenameText] = React.useState('');
  const [renaming, setRenaming] = React.useState(false);

  // 默认展开第一个项目，方便首屏直接看到项目会话结构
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

  const displayName =
    session.account?.display_name || session.account?.username || (session.is_admin ? '管理员' : '协作者');
  const avatarLetter = displayName.trim().slice(0, 1).toUpperCase() || 'Z';

  const renderThreadRow = (t: ChatThread, indent = false) => {
    const isActive = t.thread_id === activeThreadId;
    return (
      <div
        key={t.thread_id}
        className={cn(
          'group relative flex items-center gap-1.5 rounded-[6px] py-1.5 pr-1.5 text-[13px] transition-colors duration-100 cursor-pointer select-none',
          indent ? 'pl-7' : 'pl-2.5',
          isActive
            ? 'bg-[var(--bg-active)] text-[var(--text-primary)] font-medium'
            : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]',
        )}
        onClick={() => {
          onSelectThread(t);
          onCloseMobile();
        }}
      >
        <MessageSquare className="h-3.5 w-3.5 shrink-0 opacity-65" />
        <span className="min-w-0 flex-1 truncate">{t.title || '未命名会话'}</span>
        {t.archived && (
          <span className="shrink-0 rounded bg-[var(--bg-hover)] px-1 text-[10.5px] text-[var(--text-tertiary)]">
            归档
          </span>
        )}
        <span className="shrink-0 text-[11px] text-[var(--text-tertiary)] tabular-nums group-hover:hidden">
          {formatRelativeDate(t.updated_at)}
        </span>
        <div
          className="hidden shrink-0 group-hover:flex items-center"
          onClick={(e) => e.stopPropagation()}
        >
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                aria-label="会话操作"
                className="inline-flex h-6 w-6 items-center justify-center rounded-[5px] text-[var(--text-secondary)] hover:bg-[var(--bg-active)] hover:text-[var(--text-primary)] cursor-pointer"
              >
                <MoreHorizontal className="h-3.5 w-3.5" />
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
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
          <span className="rounded-[4px] bg-[var(--bg-hover)] px-1.5 py-0.5 text-[10.5px] font-medium text-[var(--text-tertiary)]">
            v2
          </span>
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
      <div className="px-2.5 pb-2">
        <button
          type="button"
          onClick={() => {
            onStartNewChat('ephemeral');
            onCloseMobile();
          }}
          className={cn(
            'flex w-full items-center gap-2 rounded-[6px] px-2.5 py-1.5 text-[13px] font-medium transition-colors duration-150 cursor-pointer',
            !activeThreadId && draftScope.scope === 'ephemeral'
              ? 'bg-[var(--bg-active)] text-[var(--text-primary)]'
              : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]',
          )}
        >
          <Sparkles className="h-3.5 w-3.5 text-[var(--accent)]" />
          <span>新建临时对话</span>
        </button>
      </div>

      {/* 导航滚动区 */}
      <div className="flex-1 overflow-y-auto px-2 pb-3 space-y-4">
        {/* 项目工作区 */}
        <div>
          <div className="flex items-center justify-between px-2 pb-1">
            <span className="text-[11.5px] font-medium text-[var(--text-tertiary)]">项目空间</span>
            <a
              href="/"
              className="inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 text-[11px] text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors"
              title="在新版业务表格上线前，可随时返回老版管理总表、排房、接送与餐食"
            >
              <span>老版业务</span>
              <ArrowUpRight className="h-3 w-3" />
            </a>
          </div>

          {projects.length === 0 ? (
            <div className="px-2.5 py-2 text-[12px] text-[var(--text-tertiary)]">暂无授权项目</div>
          ) : (
            <div className="space-y-0.5">
              {projects.map((proj) => {
                const isOpen = !!expandedProjects[proj.id];
                const pThreads = projectThreadMap.get(proj.id) || [];
                const isDraftingThis = !activeThreadId && draftScope.scope === 'project' && draftScope.projectId === proj.id;
                return (
                  <div key={proj.id}>
                    <div
                      className={cn(
                        'group flex items-center gap-1 rounded-[6px] px-1.5 py-1.5 text-[13px] transition-colors cursor-pointer select-none',
                        isDraftingThis
                          ? 'bg-[var(--bg-active)] text-[var(--text-primary)] font-medium'
                          : 'text-[var(--text-primary)] hover:bg-[var(--bg-hover)]',
                      )}
                      onClick={() => toggleProject(proj.id)}
                    >
                      <span className="inline-flex h-4 w-4 shrink-0 items-center justify-center text-[var(--text-tertiary)]">
                        {isOpen ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
                      </span>
                      <FolderKanban className="h-3.5 w-3.5 shrink-0 text-[var(--text-secondary)]" />
                      <span className="min-w-0 flex-1 truncate">{proj.title}</span>
                      <Tooltip content="在该项目下新建对话" side="right">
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
                        {pThreads.length === 0 ? (
                          <button
                            type="button"
                            onClick={() => {
                              onStartNewChat('project', proj.id);
                              onCloseMobile();
                            }}
                            className="flex w-full items-center gap-1.5 rounded-[6px] py-1 pl-7 pr-2 text-[12px] text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-secondary)] cursor-pointer"
                          >
                            <Plus className="h-3 w-3" />
                            <span>开始项目对话</span>
                          </button>
                        ) : (
                          pThreads.map((t) => renderThreadRow(t, true))
                        )}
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
      </div>

      {/* 底部账号与设置条 */}
      <div className="shrink-0 border-t border-[var(--border-hairline)] p-2 space-y-0.5">
        {session.is_admin && (
          <button
            type="button"
            onClick={() => {
              onOpenSettings();
              onCloseMobile();
            }}
            className="flex w-full items-center gap-2 rounded-[6px] px-2.5 py-1.5 text-[13px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
          >
            <Settings className="h-3.5 w-3.5" />
            <span>工作台设置</span>
          </button>
        )}

        <div className="flex items-center justify-between gap-1 px-1.5 pt-1">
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
              <DropdownMenuItem onSelect={() => { window.location.href = '/'; }}>
                <ArrowUpRight className="h-3.5 w-3.5 opacity-70" />
                <span>切换回老版工作台</span>
              </DropdownMenuItem>
              {!session.is_local && (
                <DropdownMenuItem danger onSelect={onLogout}>
                  <LogOut className="h-3.5 w-3.5" />
                  <span>退出登录</span>
                </DropdownMenuItem>
              )}
            </DropdownMenuContent>
          </DropdownMenu>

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
      {/* 桌面端常驻/可折叠侧栏 */}
      {!collapsed && <div className="hidden md:flex h-full">{innerContent}</div>}

      {/* 移动端抽屉侧栏 */}
      {mobileOpen && (
        <div className="fixed inset-0 z-40 flex md:hidden">
          <div
            className="animate-overlay-in fixed inset-0 bg-black/35"
            onClick={onCloseMobile}
          />
          <div className="relative z-10 flex h-full">{innerContent}</div>
        </div>
      )}
    </>
  );
}
