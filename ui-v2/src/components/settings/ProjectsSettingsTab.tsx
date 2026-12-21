import * as React from 'react';
import {
  Archive,
  Check,
  Download,
  FileSpreadsheet,
  FolderPlus,
  Loader2,
  RotateCcw,
  Settings2,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import {
  createProjectTask,
  deleteTask,
  downloadProjectZipUrl,
  setTaskStatus,
  updateProjectMeta,
  uploadProjectFile,
  type ProjectItem,
} from '../../lib/api';
import { Badge, Button, Input, useToast } from '../ui/primitives';

interface ProjectsSettingsTabProps {
  tasks: ProjectItem[];
  isServerMode: boolean;
  onMutated: () => void;
}

function isDedicatedProject(t: ProjectItem): boolean {
  const mode = t.task_mode || t.mode || '';
  return mode === 'dedicated' || mode === 'project';
}

export function ProjectsSettingsTab({ tasks, isServerMode, onMutated }: ProjectsSettingsTabProps) {
  const { toast } = useToast();

  const activeProjects = React.useMemo(
    () => tasks.filter((t) => isDedicatedProject(t) && t.status !== 'done'),
    [tasks],
  );
  const archivedProjects = React.useMemo(
    () => tasks.filter((t) => isDedicatedProject(t) && t.status === 'done'),
    [tasks],
  );

  // 新建项目表单
  const [creating, setCreating] = React.useState(false);
  const [newTitle, setNewTitle] = React.useState('');
  const [newStart, setNewStart] = React.useState('');
  const [newDue, setNewDue] = React.useState('');
  const [newSessionLabel, setNewSessionLabel] = React.useState('');
  const [submittingNew, setSubmittingNew] = React.useState(false);

  // 编辑项目配置表单
  const [editingProj, setEditingProj] = React.useState<ProjectItem | null>(null);
  const [editTitle, setEditTitle] = React.useState('');
  const [editStart, setEditStart] = React.useState('');
  const [editDue, setEditDue] = React.useState('');
  const [editSessionLabel, setEditSessionLabel] = React.useState('');
  const [editWorkspaceDir, setEditWorkspaceDir] = React.useState('');
  const [editAllowAgentNewExtra, setEditAllowAgentNewExtra] = React.useState(false);
  const [savingEdit, setSavingEdit] = React.useState(false);
  const [uploadingKind, setUploadingKind] = React.useState<'' | 'master' | 'table'>('');
  const [confirmDeleteId, setConfirmDeleteId] = React.useState('');
  const [busyId, setBusyId] = React.useState('');

  const masterInputRef = React.useRef<HTMLInputElement>(null);
  const tableInputRef = React.useRef<HTMLInputElement>(null);

  const openEdit = (pr: ProjectItem) => {
    setCreating(false);
    setConfirmDeleteId('');
    setEditingProj(pr);
    setEditTitle(pr.title || '');
    setEditStart((pr.start_at || '').slice(0, 10));
    setEditDue((pr.due_at || '').slice(0, 10));
    setEditSessionLabel(pr.session_label || '');
    setEditWorkspaceDir(pr.workspace_dir || '');
    setEditAllowAgentNewExtra(Boolean(pr.allow_agent_new_extra_cols));
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newTitle.trim()) {
      toast('请填写项目名称', 'error');
      return;
    }
    setSubmittingNew(true);
    try {
      await createProjectTask({
        title: newTitle.trim(),
        start_at: newStart,
        due_at: newDue,
        workspace_dir: '',
        playbook_id: '',
        auto_rename_enabled: false,
        rename_template: '{部门}{时间}',
        rename_field_regex: '',
        session_label: newSessionLabel.trim(),
        force_dedicated: true,
      });
      toast('长期项目已创建', 'success');
      setCreating(false);
      setNewTitle('');
      setNewStart('');
      setNewDue('');
      setNewSessionLabel('');
      onMutated();
    } catch (err) {
      toast(err instanceof Error ? err.message : '创建失败', 'error');
    } finally {
      setSubmittingNew(false);
    }
  };

  const handleSaveEdit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editingProj) return;
    if (!editTitle.trim()) {
      toast('项目名称不能为空', 'error');
      return;
    }
    setSavingEdit(true);
    try {
      await updateProjectMeta({
        task_id: editingProj.id,
        title: editTitle.trim(),
        start_at: editStart,
        due_at: editDue,
        workspace_dir: isServerMode ? '' : editWorkspaceDir.trim(),
        linked_tables: editingProj.linked_tables || [],
        playbook_id: editingProj.playbook_id || '',
        auto_rename_enabled: Boolean(editingProj.auto_rename_enabled),
        rename_template: editingProj.rename_template || '{部门}{时间}',
        rename_field_regex: editingProj.rename_field_regex || '',
        session_label: editSessionLabel.trim(),
        stage_columns: editingProj.stage_columns,
        allow_agent_new_extra_cols: editAllowAgentNewExtra,
      });
      toast('项目配置已保存', 'success');
      setEditingProj(null);
      onMutated();
    } catch (err) {
      toast(err instanceof Error ? err.message : '保存配置失败', 'error');
    } finally {
      setSavingEdit(false);
    }
  };

  const handleUpload = async (kind: 'master' | 'table', file?: File) => {
    if (!editingProj || !file) return;
    setUploadingKind(kind);
    try {
      const params: Record<string, string> = { task_id: editingProj.id };
      if (kind === 'table') params.role = 'reference';
      const res = await uploadProjectFile(file, kind, params);
      const uploadedTable = res.table as { id?: string; name?: string; path?: string; note?: string; role?: string } | undefined;
      const resLinked = (res as unknown as { linked_tables?: unknown[]; task?: { linked_tables?: unknown[]; master_file?: string } }).linked_tables
        || (res as unknown as { task?: { linked_tables?: unknown[] } }).task?.linked_tables;
      const uploadedPath = String(res.path || uploadedTable?.path || '');
      setEditingProj((prev) => {
        if (!prev) return prev;
        if (kind === 'master') {
          return {
            ...prev,
            master_file: uploadedPath || prev.master_file,
            ...(Array.isArray(resLinked) ? { linked_tables: resLinked as typeof prev.linked_tables } : {}),
          };
        }
        if (Array.isArray(resLinked)) {
          return { ...prev, linked_tables: resLinked as typeof prev.linked_tables };
        }
        const curLinked = Array.isArray(prev.linked_tables) ? [...prev.linked_tables] : [];
        if (uploadedPath) {
          const exists = curLinked.some((x) => (typeof x === 'string' ? x : x?.path) === uploadedPath);
          if (!exists) {
            curLinked.push({
              ...(uploadedTable || {}),
              name: uploadedTable?.name || file.name,
              path: uploadedPath,
              note: uploadedTable?.note || '',
              role: uploadedTable?.role || 'reference',
            } as typeof curLinked[number]);
          }
        }
        return { ...prev, linked_tables: curLinked };
      });
      toast(kind === 'master' ? '总表文件已上传' : '参考表已上传', 'success');
      onMutated();
    } catch (err) {
      toast(err instanceof Error ? err.message : '上传失败', 'error');
    } finally {
      setUploadingKind('');
      if (masterInputRef.current) masterInputRef.current.value = '';
      if (tableInputRef.current) tableInputRef.current.value = '';
    }
  };

  const handleArchive = async (id: string) => {
    setBusyId(id);
    try {
      await setTaskStatus(id, 'done');
      toast('已归档（可在下方已归档项目恢复）', 'success');
      if (editingProj?.id === id) setEditingProj(null);
      onMutated();
    } catch (err) {
      toast(err instanceof Error ? err.message : '归档失败', 'error');
    } finally {
      setBusyId('');
    }
  };

  const handleRestore = async (id: string) => {
    setBusyId(id);
    try {
      await setTaskStatus(id, 'todo');
      toast('已恢复为进行中', 'success');
      onMutated();
    } catch (err) {
      toast(err instanceof Error ? err.message : '恢复失败', 'error');
    } finally {
      setBusyId('');
    }
  };

  const handleDelete = async (id: string) => {
    setBusyId(id);
    try {
      await deleteTask(id);
      toast('已删除项目', 'success');
      setConfirmDeleteId('');
      if (editingProj?.id === id) setEditingProj(null);
      onMutated();
    } catch (err) {
      toast(err instanceof Error ? err.message : '删除失败', 'error');
    } finally {
      setBusyId('');
    }
  };

  return (
    <div className="space-y-5">
      {/* 顶部标题与新建按钮 */}
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="text-[13px] font-semibold text-[var(--text-primary)]">
            活跃项目（{activeProjects.length}）
          </div>
          <div className="mt-0.5 text-[11.5px] text-[var(--text-tertiary)]">
            新建项目、起止周期、主表/参考表上传与归档统一在此管理。
          </div>
        </div>
        {!creating && (
          <Button
            size="sm"
            variant="primary"
            onClick={() => {
              setEditingProj(null);
              setCreating(true);
            }}
          >
            <FolderPlus className="h-3.5 w-3.5" />
            <span>新建项目</span>
          </Button>
        )}
      </div>

      {/* 新建项目内联卡片 */}
      {creating && (
        <form
          onSubmit={handleCreate}
          className="rounded-[8px] border border-[var(--border-default)] bg-[var(--bg-subtle)] p-4 space-y-3"
        >
          <div className="flex items-center justify-between">
            <span className="text-[12.5px] font-semibold text-[var(--text-primary)]">新建长期项目</span>
            <button
              type="button"
              onClick={() => setCreating(false)}
              className="text-[var(--text-tertiary)] hover:text-[var(--text-primary)] cursor-pointer"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="space-y-1 sm:col-span-2">
              <span className="text-[11.5px] text-[var(--text-secondary)]">项目名称 *</span>
              <Input
                value={newTitle}
                onChange={(e) => setNewTitle(e.target.value)}
                placeholder="如：2026 华北区域学术峰会"
                autoFocus
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11.5px] text-[var(--text-secondary)]">开始日期</span>
              <Input type="date" value={newStart} onChange={(e) => setNewStart(e.target.value)} />
            </label>
            <label className="space-y-1">
              <span className="text-[11.5px] text-[var(--text-secondary)]">结束日期</span>
              <Input type="date" value={newDue} onChange={(e) => setNewDue(e.target.value)} />
            </label>
            <label className="space-y-1 sm:col-span-2">
              <span className="text-[11.5px] text-[var(--text-secondary)]">会话标签（选填）</span>
              <Input
                value={newSessionLabel}
                onChange={(e) => setNewSessionLabel(e.target.value)}
                placeholder="可选，用于区分派发会话标识"
              />
            </label>
          </div>
          <div className="flex items-center justify-end gap-2 pt-1">
            <Button size="sm" variant="ghost" onClick={() => setCreating(false)}>
              取消
            </Button>
            <Button size="sm" variant="primary" type="submit" disabled={submittingNew || !newTitle.trim()}>
              {submittingNew ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
              <span>创建项目</span>
            </Button>
          </div>
        </form>
      )}

      {/* 编辑项目配置卡片 */}
      {editingProj && (
        <form
          onSubmit={handleSaveEdit}
          className="rounded-[8px] border border-[var(--border-default)] bg-[var(--bg-subtle)] p-4 space-y-3"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-[12.5px] font-semibold text-[var(--text-primary)] truncate">
              项目配置 · {editingProj.title}
            </span>
            <button
              type="button"
              onClick={() => setEditingProj(null)}
              className="text-[var(--text-tertiary)] hover:text-[var(--text-primary)] cursor-pointer"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="space-y-1 sm:col-span-2">
              <span className="text-[11.5px] text-[var(--text-secondary)]">项目名称 *</span>
              <Input value={editTitle} onChange={(e) => setEditTitle(e.target.value)} />
            </label>
            <label className="space-y-1">
              <span className="text-[11.5px] text-[var(--text-secondary)]">开始日期</span>
              <Input type="date" value={editStart} onChange={(e) => setEditStart(e.target.value)} />
            </label>
            <label className="space-y-1">
              <span className="text-[11.5px] text-[var(--text-secondary)]">结束日期</span>
              <Input type="date" value={editDue} onChange={(e) => setEditDue(e.target.value)} />
            </label>
            <label className="space-y-1 sm:col-span-2">
              <span className="text-[11.5px] text-[var(--text-secondary)]">会话标签</span>
              <Input value={editSessionLabel} onChange={(e) => setEditSessionLabel(e.target.value)} />
            </label>
            <div className="flex items-center justify-between gap-3 rounded-[7px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3 py-2.5 sm:col-span-2">
              <div className="min-w-0">
                <div className="text-[12px] font-medium text-[var(--text-primary)]">允许 AI 自动新增扩展列</div>
                <div className="mt-0.5 text-[11px] text-[var(--text-tertiary)]">
                  默认关闭以锁定总表表头；关闭时 AI 仅可写入已有扩展列与标准 6 个出票列，无法擅自建新列
                </div>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={editAllowAgentNewExtra}
                onClick={() => setEditAllowAgentNewExtra((v) => !v)}
                className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors cursor-pointer ${
                  editAllowAgentNewExtra ? 'bg-[var(--accent)]' : 'bg-[var(--border-strong)]'
                }`}
              >
                <span
                  className={`inline-block h-3.5 w-3.5 rounded-full bg-white shadow transition-transform ${
                    editAllowAgentNewExtra ? 'translate-x-4.5' : 'translate-x-0.5'
                  }`}
                />
              </button>
            </div>
            {!isServerMode && (
              <label className="space-y-1 sm:col-span-2">
                <span className="text-[11.5px] text-[var(--text-secondary)]">本地工作目录</span>
                <Input
                  value={editWorkspaceDir}
                  onChange={(e) => setEditWorkspaceDir(e.target.value)}
                  className="font-mono text-[12px]"
                />
              </label>
            )}
          </div>

          {/* 项目文件快捷操作 */}
          <div className="rounded-[6px] border border-[var(--border-hairline)] bg-[var(--bg-base)] p-3 space-y-2">
            <div className="text-[11.5px] font-medium text-[var(--text-secondary)]">项目文件与导出</div>
            <div className="flex flex-wrap items-center gap-2">
              <input
                ref={masterInputRef}
                type="file"
                accept=".xlsx,.xls,.csv"
                className="hidden"
                onChange={(e) => handleUpload('master', e.target.files?.[0])}
              />
              <input
                ref={tableInputRef}
                type="file"
                accept=".xlsx,.xls,.csv"
                className="hidden"
                onChange={(e) => handleUpload('table', e.target.files?.[0])}
              />
              <Button
                size="sm"
                variant="secondary"
                disabled={uploadingKind !== ''}
                onClick={() => masterInputRef.current?.click()}
              >
                {uploadingKind === 'master' ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Upload className="h-3.5 w-3.5" />
                )}
                <span>上传/替换总表</span>
              </Button>
              <Button
                size="sm"
                variant="secondary"
                disabled={uploadingKind !== ''}
                onClick={() => tableInputRef.current?.click()}
              >
                {uploadingKind === 'table' ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <FileSpreadsheet className="h-3.5 w-3.5" />
                )}
                <span>上传参考表</span>
              </Button>
              <a
                href={downloadProjectZipUrl(editingProj.id)}
                className="inline-flex h-7 items-center gap-1.5 rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-elevated)] px-2.5 text-[12px] font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
              >
                <Download className="h-3.5 w-3.5" />
                <span>下载项目 ZIP</span>
              </a>
            </div>
            {editingProj.master_file && (
              <div className="text-[11px] text-[var(--text-tertiary)] font-mono truncate">
                当前总表：{editingProj.master_file}
              </div>
            )}
          </div>

          <div className="flex items-center justify-between gap-2 pt-1">
            <div>
              {confirmDeleteId === editingProj.id ? (
                <div className="flex items-center gap-1.5">
                  <Button
                    size="sm"
                    variant="danger"
                    disabled={busyId === editingProj.id}
                    onClick={() => handleDelete(editingProj.id)}
                  >
                    确认永久删除
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => setConfirmDeleteId('')}>
                    取消
                  </Button>
                </div>
              ) : (
                <Button
                  size="sm"
                  variant="ghost"
                  className="text-[var(--status-red)] hover:text-[var(--status-red)]"
                  onClick={() => setConfirmDeleteId(editingProj.id)}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  <span>删除项目</span>
                </Button>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="ghost" onClick={() => setEditingProj(null)}>
                取消
              </Button>
              <Button size="sm" variant="primary" type="submit" disabled={savingEdit}>
                {savingEdit ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
                <span>保存配置</span>
              </Button>
            </div>
          </div>
        </form>
      )}

      {/* 活跃项目列表 */}
      {activeProjects.length === 0 ? (
        <div className="rounded-[8px] border border-dashed border-[var(--border-default)] py-6 text-center text-[12.5px] text-[var(--text-tertiary)]">
          暂无活跃项目，点击右上角「新建项目」开始。
        </div>
      ) : (
        <div className="divide-y divide-[var(--border-hairline)] rounded-[8px] border border-[var(--border-default)]">
          {activeProjects.map((pr) => (
            <div key={pr.id} className="flex items-center justify-between gap-3 px-3.5 py-2.5">
              <div className="min-w-0">
                <div className="truncate text-[13px] font-medium text-[var(--text-primary)]">{pr.title}</div>
                <div className="mt-0.5 text-[11.5px] text-[var(--text-tertiary)] tabular-nums">
                  {pr.start_at || pr.due_at
                    ? `${(pr.start_at || '').slice(0, 10)} ~ ${(pr.due_at || '').slice(0, 10)}`
                    : '未设周期'}
                </div>
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                <Button size="sm" variant="secondary" onClick={() => openEdit(pr)}>
                  <Settings2 className="h-3.5 w-3.5" />
                  <span>配置</span>
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busyId === pr.id}
                  onClick={() => handleArchive(pr.id)}
                >
                  <Archive className="h-3.5 w-3.5" />
                  <span>归档</span>
                </Button>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* 已归档项目列表 */}
      <div className="pt-2 border-t border-[var(--border-default)] space-y-2.5">
        <div className="text-[13px] font-semibold text-[var(--text-primary)]">
          已归档项目（{archivedProjects.length}）
        </div>
        {archivedProjects.length === 0 ? (
          <div className="text-[12px] text-[var(--text-tertiary)]">暂无已归档项目。</div>
        ) : (
          <div className="divide-y divide-[var(--border-hairline)] rounded-[8px] border border-[var(--border-default)] opacity-85">
            {archivedProjects.map((pr) => (
              <div key={pr.id} className="flex items-center justify-between gap-3 px-3.5 py-2.5">
                <div className="min-w-0 flex items-center gap-2">
                  <span className="truncate text-[13px] text-[var(--text-secondary)]">{pr.title}</span>
                  <Badge tone="neutral">已归档</Badge>
                </div>
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={busyId === pr.id}
                  onClick={() => handleRestore(pr.id)}
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  <span>恢复</span>
                </Button>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
