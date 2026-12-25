import * as React from 'react';
import { useQueryClient } from '@tanstack/react-query';
import {
  Bell,
  Calendar,
  Check,
  Copy,
  Link2,
  Loader2,
  Menu,
  PanelLeftOpen,
  Pin,
  Plus,
  StickyNote,
  Trash2,
  X,
} from 'lucide-react';
import {
  callAppTool,
  createProjectTask,
  deleteTask,
  setTaskStatus,
  type AppSnapshot,
  type ProjectItem,
} from '../lib/api';
import { cn, copyToClipboard } from '../lib/utils';
import { Badge, Button, Input, PillSearchInput, SegmentedPills, Tooltip, useToast } from './ui/primitives';

interface TodoItem extends ProjectItem {
  pinned?: boolean;
  links?: string[];
  tags?: string[];
}

interface TodoViewProps {
  tasks: ProjectItem[];
  sidebarCollapsed: boolean;
  onExpandSidebar: () => void;
  onOpenMobileSidebar: () => void;
  onMutated: () => void;
}

function isTodoRecord(t: ProjectItem): boolean {
  const mode = String(t.task_mode || t.mode || '').toLowerCase();
  if (mode === 'dedicated' || mode === 'project' || mode === 'quick') return false;
  return mode === 'personal' || mode === 'todo' || mode === 'note';
}

function getItemType(t: TodoItem): 'todo' | 'note' | 'link' {
  const it = String(t.item_type || '').toLowerCase();
  if (it === 'note' || it === 'link' || it === 'todo') return it;
  return Array.isArray(t.links) && t.links.length > 0 ? 'link' : 'todo';
}

export function TodoView({
  tasks,
  sidebarCollapsed,
  onExpandSidebar,
  onOpenMobileSidebar,
  onMutated,
}: TodoViewProps) {
  const qc = useQueryClient();
  const { toast } = useToast();

  const patchSnapshotTasks = React.useCallback(
    (updater: (list: ProjectItem[]) => ProjectItem[]): AppSnapshot | undefined => {
      const prev = qc.getQueryData<AppSnapshot>(['app-snapshot']);
      if (!prev) return undefined;
      qc.setQueryData<AppSnapshot>(['app-snapshot'], {
        ...prev,
        tasks: updater(prev.tasks || []),
      });
      return prev;
    },
    [qc],
  );

  const [tab, setTab] = React.useState<'active' | 'done'>('active');
  const [filter, setFilter] = React.useState<'all' | 'todo' | 'note' | 'remind'>('all');
  const [search, setSearch] = React.useState('');

  // 快速新建
  const [newText, setNewText] = React.useState('');
  const [newType, setNewType] = React.useState<'todo' | 'note'>('todo');
  const [newDue, setNewDue] = React.useState('');
  const [newRemind, setNewRemind] = React.useState('');
  const [creating, setCreating] = React.useState(false);

  // 展开编辑
  const [editingId, setEditingId] = React.useState('');
  const [editTitle, setEditTitle] = React.useState('');
  const [editBody, setEditBody] = React.useState('');
  const [editType, setEditType] = React.useState<'todo' | 'note' | 'link'>('todo');
  const [editDue, setEditDue] = React.useState('');
  const [editRemind, setEditRemind] = React.useState('');
  const [savingEdit, setSavingEdit] = React.useState(false);
  const [busyId, setBusyId] = React.useState('');

  const allTodos = React.useMemo(
    () => (tasks as TodoItem[]).filter(isTodoRecord),
    [tasks],
  );

  const activeCount = React.useMemo(
    () => allTodos.filter((t) => t.status !== 'done').length,
    [allTodos],
  );
  const doneCount = React.useMemo(
    () => allTodos.filter((t) => t.status === 'done').length,
    [allTodos],
  );

  const visibleItems = React.useMemo(() => {
    const kw = search.trim().toLowerCase();
    return allTodos
      .filter((t) => (tab === 'done' ? t.status === 'done' : t.status !== 'done'))
      .filter((t) => {
        if (filter === 'todo') return getItemType(t) === 'todo';
        if (filter === 'note') return getItemType(t) === 'note';
        if (filter === 'remind') return Boolean(t.remind_at);
        return true;
      })
      .filter((t) => {
        if (!kw) return true;
        const hay = `${t.title || ''}\n${t.body || ''}\n${(t.tags || []).join(' ')}\n${(t.links || []).join(' ')}`.toLowerCase();
        return hay.includes(kw);
      })
      .sort((a, b) => {
        if (Boolean(a.pinned) !== Boolean(b.pinned)) return a.pinned ? -1 : 1;
        return String(b.updated_at || b.created_at || '').localeCompare(String(a.updated_at || a.created_at || ''));
      });
  }, [allTodos, tab, filter, search]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    const raw = newText.trim();
    if (!raw || creating) return;
    const lines = raw.split(/\r?\n/);
    const title = lines[0].trim();
    const body = lines.slice(1).join('\n').trim();
    if (!title) return;
    setCreating(true);
    try {
      await createProjectTask({
        title,
        body,
        item_type: newType,
        due_at: newDue,
        remind_at: newRemind,
      });
      setNewText('');
      setNewDue('');
      setNewRemind('');
      toast('已记下', 'success');
      onMutated();
    } catch (err) {
      toast(err instanceof Error ? err.message : '记下失败', 'error');
    } finally {
      setCreating(false);
    }
  };

  const openEdit = (t: TodoItem) => {
    setEditingId(t.id);
    setEditTitle(t.title || '');
    setEditBody(t.body || '');
    setEditType(getItemType(t));
    setEditDue((t.due_at || '').slice(0, 10));
    setEditRemind(t.remind_at || '');
  };

  const handleSaveEdit = async (t: TodoItem) => {
    if (!editTitle.trim()) {
      toast('标题不能为空', 'error');
      return;
    }
    setSavingEdit(true);
    const nextPatch = {
      title: editTitle.trim(),
      body: editBody,
      item_type: editType,
      due_at: editDue,
      remind_at: editRemind,
    };
    const prevSnap = patchSnapshotTasks((list) =>
      list.map((item) => (item.id === t.id ? { ...item, ...nextPatch } : item)),
    );
    setEditingId('');
    try {
      await callAppTool('app_update_task_meta', {
        task_id: t.id,
        ...nextPatch,
      });
      toast('已保存修改', 'success');
      onMutated();
    } catch (err) {
      if (prevSnap) qc.setQueryData(['app-snapshot'], prevSnap);
      setEditingId(t.id);
      toast(err instanceof Error ? err.message : '保存失败', 'error');
    } finally {
      setSavingEdit(false);
    }
  };

  const handleToggleDone = async (t: TodoItem) => {
    setBusyId(t.id);
    const nextStatus = t.status === 'done' ? 'todo' : 'done';
    const prevSnap = patchSnapshotTasks((list) =>
      list.map((item) => (item.id === t.id ? { ...item, status: nextStatus } : item)),
    );
    try {
      await setTaskStatus(t.id, nextStatus);
      onMutated();
    } catch (err) {
      if (prevSnap) qc.setQueryData(['app-snapshot'], prevSnap);
      toast(err instanceof Error ? err.message : '操作失败', 'error');
    } finally {
      setBusyId('');
    }
  };

  const handleTogglePin = async (t: TodoItem) => {
    setBusyId(t.id);
    const nextPinned = !t.pinned;
    const prevSnap = patchSnapshotTasks((list) =>
      list.map((item) => (item.id === t.id ? ({ ...item, pinned: nextPinned } as ProjectItem) : item)),
    );
    try {
      await callAppTool('app_update_task_meta', { task_id: t.id, pinned: nextPinned });
      onMutated();
    } catch (err) {
      if (prevSnap) qc.setQueryData(['app-snapshot'], prevSnap);
      toast(err instanceof Error ? err.message : '置顶失败', 'error');
    } finally {
      setBusyId('');
    }
  };

  const handleDelete = async (t: TodoItem) => {
    setBusyId(t.id);
    const prevSnap = patchSnapshotTasks((list) => list.filter((item) => item.id !== t.id));
    if (editingId === t.id) setEditingId('');
    try {
      await deleteTask(t.id);
      toast('已删除', 'success');
      onMutated();
    } catch (err) {
      if (prevSnap) qc.setQueryData(['app-snapshot'], prevSnap);
      toast(err instanceof Error ? err.message : '删除失败', 'error');
    } finally {
      setBusyId('');
    }
  };

  const handleCopy = async (t: TodoItem) => {
    const parts = [t.title || '', t.body || '', ...(t.links || [])].filter(Boolean);
    const ok = await copyToClipboard(parts.join('\n'));
    if (ok) toast('已复制全文', 'success');
  };

  return (
    <div className="animate-view-in flex min-h-0 flex-1 flex-col overflow-hidden bg-[var(--bg-canvas)]">
      {/* 顶栏 */}
      <header className="flex h-11 shrink-0 items-center justify-between border-b border-[var(--border-hairline)] px-3 md:px-4">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onOpenMobileSidebar}
            aria-label="打开菜单"
            className="inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] md:hidden cursor-pointer"
          >
            <Menu className="h-4 w-4" />
          </button>
          {sidebarCollapsed && (
            <Tooltip content="展开侧边栏" side="bottom">
              <button
                type="button"
                onClick={onExpandSidebar}
                aria-label="展开侧边栏"
                className="hidden md:inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
              >
                <PanelLeftOpen className="h-4 w-4" />
              </button>
            </Tooltip>
          )}
          <StickyNote className="h-4 w-4 text-[var(--text-secondary)]" />
          <span className="text-[14px] font-semibold text-[var(--text-primary)]">载物随笔</span>
          <Badge tone="neutral">{activeCount} 条进行中</Badge>
        </div>

        <div className="flex items-center gap-2">
          <PillSearchInput value={search} onChange={setSearch} placeholder="搜随笔 / 链接…" className="w-[170px]" />
          <SegmentedPills
            value={tab}
            onChange={(v) => setTab(v as 'active' | 'done')}
            items={[
              { id: 'active', label: `进行中 (${activeCount})` },
              { id: 'done', label: `已归档 (${doneCount})` },
            ]}
          />
        </div>
      </header>

      <div className="flex-1 overflow-y-auto px-4 py-5">
        <div className="mx-auto max-w-[780px] space-y-4">
          {/* 快速记一条 */}
          <form
            onSubmit={handleCreate}
            className="rounded-[12px] border border-[var(--border-default)] bg-[var(--bg-elevated)] p-3 space-y-2.5"
          >
            <textarea
              rows={2}
              value={newText}
              onChange={(e) => setNewText(e.target.value)}
              onKeyDown={(e) => {
                if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
                  e.preventDefault();
                  handleCreate(e);
                }
              }}
              placeholder="随时记下一条待办、想法或链接…（第一行为标题，Ctrl+Enter 快速保存）"
              className="w-full resize-none bg-transparent text-[13.5px] leading-relaxed text-[var(--text-primary)] placeholder:text-[var(--text-tertiary)] focus:outline-none"
            />
            <div className="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-[var(--border-hairline)]">
              <div className="flex flex-wrap items-center gap-2">
                <SegmentedPills
                  value={newType}
                  onChange={(v) => setNewType(v as 'todo' | 'note')}
                  items={[
                    { id: 'todo', label: '待办' },
                    { id: 'note', label: '记事' },
                  ]}
                />
                <label className="inline-flex items-center gap-1 text-[11.5px] text-[var(--text-tertiary)]">
                  <Calendar className="h-3.5 w-3.5" />
                  <input
                    type="date"
                    value={newDue}
                    onChange={(e) => setNewDue(e.target.value)}
                    className="rounded border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-1.5 py-0.5 text-[11.5px] text-[var(--text-secondary)]"
                  />
                </label>
                <label className="inline-flex items-center gap-1 text-[11.5px] text-[var(--text-tertiary)]">
                  <Bell className="h-3.5 w-3.5" />
                  <input
                    type="datetime-local"
                    value={newRemind}
                    onChange={(e) => setNewRemind(e.target.value)}
                    className="rounded border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-1.5 py-0.5 text-[11.5px] text-[var(--text-secondary)]"
                  />
                </label>
              </div>
              <Button size="sm" variant="primary" type="submit" disabled={creating || !newText.trim()}>
                {creating ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plus className="h-3.5 w-3.5" />}
                <span>记下</span>
              </Button>
            </div>
          </form>

          {/* 类型筛选条 */}
          <div className="flex items-center gap-1.5">
            {(
              [
                ['all', '全部'],
                ['todo', '待办'],
                ['note', '记事'],
                ['remind', '含提醒'],
              ] as const
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => setFilter(k)}
                className={cn(
                  'rounded-full border px-2.5 py-0.5 text-[12px] transition-colors cursor-pointer',
                  filter === k
                    ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)] font-medium'
                    : 'border-[var(--border-hairline)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]',
                )}
              >
                {lbl}
              </button>
            ))}
          </div>

          {/* 随笔卡片列表 */}
          {visibleItems.length === 0 ? (
            <div className="py-20 text-center text-[13px] text-[var(--text-tertiary)]">
              {search.trim() ? '没有匹配的随笔记录' : tab === 'done' ? '暂无已归档记录' : '这里还是空的，记下第一条想法吧'}
            </div>
          ) : (
            <div className="space-y-2">
              {visibleItems.map((t) => {
                const isDone = t.status === 'done';
                const itype = getItemType(t);
                const isEditing = editingId === t.id;

                if (isEditing) {
                  return (
                    <div
                      key={t.id}
                      className="rounded-[10px] border border-[var(--accent)]/50 bg-[var(--bg-elevated)] p-3.5 space-y-2.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <SegmentedPills
                          value={editType}
                          onChange={(v) => setEditType(v as 'todo' | 'note' | 'link')}
                          items={[
                            { id: 'todo', label: '待办' },
                            { id: 'note', label: '记事' },
                          ]}
                        />
                        <button
                          type="button"
                          onClick={() => setEditingId('')}
                          className="text-[var(--text-tertiary)] hover:text-[var(--text-primary)] cursor-pointer"
                        >
                          <X className="h-4 w-4" />
                        </button>
                      </div>
                      <Input
                        value={editTitle}
                        onChange={(e) => setEditTitle(e.target.value)}
                        placeholder="标题"
                      />
                      <textarea
                        rows={4}
                        value={editBody}
                        onChange={(e) => setEditBody(e.target.value)}
                        placeholder="详细内容…"
                        className="w-full rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-base)] px-3 py-2 text-[13px] text-[var(--text-primary)] focus:outline-none"
                      />
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <label className="inline-flex items-center gap-1 text-[11.5px] text-[var(--text-secondary)]">
                            <span>截止</span>
                            <Input
                              type="date"
                              value={editDue}
                              onChange={(e) => setEditDue(e.target.value)}
                              className="h-7 w-[140px]"
                            />
                          </label>
                          <label className="inline-flex items-center gap-1 text-[11.5px] text-[var(--text-secondary)]">
                            <span>提醒</span>
                            <Input
                              type="datetime-local"
                              value={editRemind}
                              onChange={(e) => setEditRemind(e.target.value)}
                              className="h-7 w-[185px]"
                            />
                          </label>
                        </div>
                        <div className="flex items-center gap-1.5">
                          <Button size="sm" variant="ghost" onClick={() => setEditingId('')}>
                            取消
                          </Button>
                          <Button size="sm" variant="primary" disabled={savingEdit} onClick={() => handleSaveEdit(t)}>
                            {savingEdit ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
                            <span>保存</span>
                          </Button>
                        </div>
                      </div>
                    </div>
                  );
                }

                return (
                  <div
                    key={t.id}
                    className={cn(
                      'group flex items-start gap-2.5 rounded-[10px] border bg-[var(--bg-elevated)] px-3.5 py-2.5 transition-colors hover:border-[var(--border-default)]',
                      t.pinned ? 'border-[var(--accent)]/40' : 'border-[var(--border-hairline)]',
                      isDone && 'opacity-65',
                    )}
                  >
                    <button
                      type="button"
                      disabled={busyId === t.id}
                      onClick={() => handleToggleDone(t)}
                      aria-label={isDone ? '标为未完成' : '标为已完成'}
                      className={cn(
                        'mt-0.5 flex h-4.5 w-4.5 shrink-0 items-center justify-center rounded-[5px] border transition-colors cursor-pointer',
                        isDone
                          ? 'border-[var(--status-green)] bg-[var(--status-green)] text-white'
                          : 'border-[var(--border-default)] hover:border-[var(--accent)]',
                      )}
                    >
                      {isDone && <Check className="h-3 w-3" />}
                    </button>

                    <div
                      className="min-w-0 flex-1 cursor-pointer space-y-1"
                      onClick={() => openEdit(t)}
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        {t.pinned && <Pin className="h-3 w-3 text-[var(--accent)]" />}
                        <span
                          className={cn(
                            'text-[13.5px] font-medium text-[var(--text-primary)]',
                            isDone && 'line-through text-[var(--text-tertiary)]',
                          )}
                        >
                          {t.title}
                        </span>
                        {itype !== 'todo' && (
                          <Badge tone="neutral">{itype === 'note' ? '记事' : '链接'}</Badge>
                        )}
                        {t.due_at && (
                          <Badge tone="amber">截止 {String(t.due_at).slice(0, 10)}</Badge>
                        )}
                        {t.remind_at && (
                          <Badge tone="blue">提醒 {String(t.remind_at).replace('T', ' ').slice(0, 16)}</Badge>
                        )}
                      </div>
                      {t.body && (
                        <div className="line-clamp-2 text-[12.5px] leading-relaxed text-[var(--text-secondary)] whitespace-pre-wrap">
                          {t.body}
                        </div>
                      )}
                      {Array.isArray(t.links) && t.links.length > 0 && (
                        <div className="flex flex-wrap gap-1.5 pt-0.5">
                          {t.links.map((u) => (
                            <a
                              key={u}
                              href={u}
                              target="_blank"
                              rel="noopener noreferrer"
                              onClick={(e) => e.stopPropagation()}
                              className="inline-flex items-center gap-1 rounded bg-[var(--bg-subtle)] px-2 py-0.5 text-[11px] text-[var(--accent)] hover:underline max-w-[260px] truncate"
                            >
                              <Link2 className="h-3 w-3 shrink-0" />
                              <span className="truncate">{u}</span>
                            </a>
                          ))}
                        </div>
                      )}
                    </div>

                    <div className="flex shrink-0 items-center gap-0.5 opacity-0 group-hover:opacity-100 transition-opacity">
                      <Tooltip content={t.pinned ? '取消置顶' : '置顶'} side="top">
                        <button
                          type="button"
                          onClick={() => handleTogglePin(t)}
                          className={cn(
                            'inline-flex h-6 w-6 items-center justify-center rounded hover:bg-[var(--bg-hover)] cursor-pointer',
                            t.pinned ? 'text-[var(--accent)]' : 'text-[var(--text-tertiary)]',
                          )}
                        >
                          <Pin className="h-3.5 w-3.5" />
                        </button>
                      </Tooltip>
                      <Tooltip content="复制全文" side="top">
                        <button
                          type="button"
                          onClick={() => handleCopy(t)}
                          className="inline-flex h-6 w-6 items-center justify-center rounded text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                        >
                          <Copy className="h-3.5 w-3.5" />
                        </button>
                      </Tooltip>
                      <Tooltip content="删除" side="top">
                        <button
                          type="button"
                          disabled={busyId === t.id}
                          onClick={() => handleDelete(t)}
                          className="inline-flex h-6 w-6 items-center justify-center rounded text-[var(--text-tertiary)] hover:bg-[var(--status-red-soft)] hover:text-[var(--status-red)] cursor-pointer"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </Tooltip>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
