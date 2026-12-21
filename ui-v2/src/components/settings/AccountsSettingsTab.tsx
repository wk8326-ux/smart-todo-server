import * as React from 'react';
import { useQuery } from '@tanstack/react-query';
import { Check, Eye, Loader2, Pencil, Plus, Trash2, X } from 'lucide-react';
import {
  getAiUsage,
  previewLanAccount,
  saveLanAccess,
  type LanAccountRecord,
  type ProjectItem,
} from '../../lib/api';
import { cn } from '../../lib/utils';
import { Badge, Button, Input, useToast } from '../ui/primitives';

interface AccountsSettingsTabProps {
  accounts: LanAccountRecord[];
  projects: ProjectItem[];
  projectHotels: Record<string, Array<{ id: string; name: string }>>;
  isServerMode: boolean;
  onSaved: () => void;
}

const PERM_ROWS: Array<{ key: string; label: string; opts: Array<[string, string]> }> = [
  { key: 'master', label: '汇总表维护（最高业务权限）', opts: [['none', '隐藏'], ['read', '只读'], ['edit', '增删改查']] },
  { key: 'overview', label: '总览与对话（含下载总表）', opts: [['none', '隐藏'], ['read', '只读']] },
  { key: 'trips', label: '航班信息', opts: [['none', '隐藏'], ['read', '只读'], ['edit', '可编辑']] },
  { key: 'rooms', label: '住宿分房', opts: [['none', '隐藏'], ['read', '只读'], ['edit', '可编辑']] },
  { key: 'transfers', label: '接送机', opts: [['none', '隐藏'], ['read', '只读'], ['edit', '可编辑']] },
  { key: 'meals', label: '用餐排桌', opts: [['none', '隐藏'], ['read', '只读'], ['edit', '可编辑']] },
];

const ACTION_PERM_ROWS: Array<[string, string]> = [
  ['master.read', '查看总表'],
  ['master.create', '新增人员'],
  ['master.update', '修改总表'],
  ['master.remove', '移出人员'],
  ['master.approve', '审批总表变更'],
  ['rooms.read', '查看住宿'],
  ['rooms.assign', '日常分酒店与房间'],
  ['rooms.move', '调整已有住宿'],
  ['rooms.inventory', '维护库存'],
  ['rooms.checkin', '登记入住'],
  ['rooms.exception', '审核夫妻/家属同住'],
  ['rooms.close', '封账'],
  ['rooms.reopen', '解锁封账'],
  ['trips.read', '查看行程'],
  ['transfers.read', '查看接送'],
  ['transfers.edit', '接送安排'],
  ['meals.read', '查看餐食'],
  ['meals.edit', '餐食安排'],
  ['changes.propose', '提出总表变更'],
  ['collaboration.complete', '完成协同跟进'],
  ['exports.download', '导出'],
];

const PERM_TXT: Record<string, string> = { none: '隐藏', read: '只读', edit: '可编辑' };
const AI_TXT: Record<string, string> = { none: '关闭', read: '只读问答', propose: '问答+草案' };

function emptyDraft(): LanAccountRecord {
  return {
    id: '',
    role: 'member',
    username: '',
    display_name: '',
    password: '',
    enabled: true,
    system_only: false,
    allowed_projects: [],
    allowed_hotels: [],
    permissions: { master: 'none', overview: 'read', trips: 'none', rooms: 'none', transfers: 'none', meals: 'none' },
    action_permissions: {},
    ai_access: 'read',
    daily_token_warn: 0,
    daily_token_limit: 200000,
  };
}

export function AccountsSettingsTab({
  accounts,
  projects,
  projectHotels,
  isServerMode,
  onSaved,
}: AccountsSettingsTabProps) {
  const { toast } = useToast();
  const [draft, setDraft] = React.useState<LanAccountRecord | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [busyId, setBusyId] = React.useState('');

  const usageQuery = useQuery({
    queryKey: ['server-ai-usage'],
    queryFn: getAiUsage,
    staleTime: 20_000,
  });

  const projectMap = React.useMemo(
    () => Object.fromEntries(projects.map((p) => [p.id, p.title])),
    [projects],
  );

  const draftHotels = React.useMemo(() => {
    if (!draft) return [];
    const seen = new Set<string>();
    const out: Array<{ id: string; name: string; proj: string }> = [];
    for (const pid of draft.allowed_projects || []) {
      const hList = projectHotels[pid] || [];
      for (const h of hList) {
        if (h.id && !seen.has(h.id)) {
          seen.add(h.id);
          out.push({ id: h.id, name: h.name, proj: projectMap[pid] || '' });
        }
      }
    }
    return out;
  }, [draft, projectHotels, projectMap]);

  const startEdit = (acc: LanAccountRecord) => {
    setDraft({
      ...acc,
      password: '',
      enabled: acc.enabled !== false,
      system_only: Boolean(acc.system_only),
      allowed_projects: [...(acc.allowed_projects || [])],
      allowed_hotels: [...(acc.allowed_hotels || [])],
      permissions: { ...(acc.permissions || {}) },
      action_permissions: { ...(acc.action_permissions || {}) },
      ai_access: acc.ai_access || 'read',
      daily_token_warn: Number(acc.daily_token_warn || 0),
      daily_token_limit: Number(acc.daily_token_limit ?? 200000),
    });
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!draft) return;
    const uname = String(draft.username || '').trim();
    if (!uname) {
      toast('用户名不能为空', 'error');
      return;
    }
    if (!draft.id && !String(draft.password || '')) {
      toast('新建账号必须设置登录密码', 'error');
      return;
    }
    const list = accounts.map((a) => ({ ...a }));
    const idx = draft.id ? list.findIndex((a) => a.id === draft.id) : -1;
    const nextItem: LanAccountRecord = {
      id: draft.id || '',
      role: draft.role || 'member',
      username: uname,
      display_name: String(draft.display_name || uname).trim(),
      password: String(draft.password || ''),
      enabled: draft.enabled !== false,
      allowed_projects: draft.allowed_projects || [],
      permissions: draft.permissions || {},
      action_permissions: draft.action_permissions || {},
      system_only: Boolean(draft.system_only),
      allowed_hotels: draft.allowed_hotels || [],
      ai_access: draft.role === 'admin' ? 'propose' : draft.ai_access || 'read',
      daily_token_warn: Math.max(0, Number(draft.daily_token_warn || 0) || 0),
      daily_token_limit: Math.max(0, Math.floor(Number(draft.daily_token_limit ?? 200000) || 0)),
    };
    if (idx >= 0) list[idx] = nextItem;
    else list.push(nextItem);

    setSaving(true);
    try {
      await saveLanAccess(list);
      toast(`账号「${nextItem.display_name}」已保存`, 'success');
      setDraft(null);
      onSaved();
    } catch (err) {
      toast(err instanceof Error ? err.message : '保存账号失败', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (aid: string) => {
    setBusyId(aid);
    try {
      const list = accounts.filter((a) => a.id !== aid);
      await saveLanAccess(list);
      if (draft?.id === aid) setDraft(null);
      toast('已删除该账号', 'success');
      onSaved();
    } catch (err) {
      toast(err instanceof Error ? err.message : '删除账号失败', 'error');
    } finally {
      setBusyId('');
    }
  };

  const handlePreview = async (aid: string) => {
    setBusyId(aid);
    try {
      const res = await previewLanAccount(aid);
      if (!res.ok) {
        toast(res.error || '切换预览失败', 'error');
        return;
      }
      window.location.href = import.meta.env.BASE_URL;
    } catch (err) {
      toast(err instanceof Error ? err.message : '切换预览失败', 'error');
    } finally {
      setBusyId('');
    }
  };

  const toggleProject = (pid: string) => {
    if (!draft) return;
    const cur = new Set(draft.allowed_projects || []);
    if (cur.has(pid)) cur.delete(pid);
    else cur.add(pid);
    setDraft({ ...draft, allowed_projects: Array.from(cur) });
  };

  const toggleHotel = (hid: string) => {
    if (!draft) return;
    const cur = new Set(draft.allowed_hotels || []);
    if (cur.has(hid)) cur.delete(hid);
    else cur.add(hid);
    setDraft({ ...draft, allowed_hotels: Array.from(cur) });
  };

  const setActionPerm = (key: string, val: 'inherit' | 'allow' | 'deny') => {
    if (!draft) return;
    const next = { ...(draft.action_permissions || {}) };
    if (val === 'inherit') delete next[key];
    else next[key] = val === 'allow';
    setDraft({ ...draft, action_permissions: next });
  };

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[13px] font-semibold text-[var(--text-primary)]">
          账号及权限配置（{accounts.length}）
        </span>
        {!draft && (
          <Button size="sm" variant="primary" onClick={() => setDraft(emptyDraft())}>
            <Plus className="h-3.5 w-3.5" />
            <span>新增账号</span>
          </Button>
        )}
      </div>

      {/* 新增 / 编辑账号表单 */}
      {draft && (
        <form
          onSubmit={handleSave}
          className="rounded-[8px] border border-[var(--border-default)] bg-[var(--bg-subtle)] p-4 space-y-4"
        >
          <div className="flex items-center justify-between">
            <span className="text-[12.5px] font-semibold text-[var(--text-primary)]">
              {draft.id ? `编辑账号 · ${draft.display_name || draft.username}` : '新增账号'}
            </span>
            <button
              type="button"
              onClick={() => setDraft(null)}
              className="text-[var(--text-tertiary)] hover:text-[var(--text-primary)] cursor-pointer"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="space-y-1">
              <span className="text-[11.5px] text-[var(--text-secondary)]">用户名（登录用）*</span>
              <Input
                value={draft.username || ''}
                onChange={(e) => setDraft({ ...draft, username: e.target.value })}
                placeholder="如：hotel_a"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11.5px] text-[var(--text-secondary)]">显示名称</span>
              <Input
                value={draft.display_name || ''}
                onChange={(e) => setDraft({ ...draft, display_name: e.target.value })}
                placeholder="如：国际大酒店负责人"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11.5px] text-[var(--text-secondary)]">
                登录密码{draft.id ? '（留空则不修改）' : '（必填）'}
              </span>
              <Input
                type="password"
                autoComplete="new-password"
                value={draft.password || ''}
                onChange={(e) => setDraft({ ...draft, password: e.target.value })}
                placeholder={draft.id ? '不修改请留空' : '设置登录密码'}
              />
            </label>
            <div className="flex items-end justify-between rounded-[6px] border border-[var(--border-hairline)] bg-[var(--bg-base)] px-3 py-2">
              <span className="text-[12px] text-[var(--text-secondary)]">账号状态</span>
              <Button
                size="sm"
                variant={draft.enabled !== false ? 'secondary' : 'danger'}
                onClick={() => setDraft({ ...draft, enabled: draft.enabled === false })}
              >
                {draft.enabled !== false ? '启用中' : '已停用'}
              </Button>
            </div>
          </div>

          {/* 角色切换 */}
          <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-[var(--border-hairline)]">
            <span className="text-[12px] font-medium text-[var(--text-secondary)]">账号角色</span>
            <div className="inline-flex rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-base)] p-0.5">
              {(
                [
                  ['member', '协作者'],
                  ['admin', '管理员'],
                ] as const
              ).map(([val, lbl]) => (
                <button
                  key={val}
                  type="button"
                  onClick={() => setDraft({ ...draft, role: val })}
                  className={cn(
                    'rounded-[5px] px-2.5 py-1 text-[12px] font-medium transition-colors cursor-pointer',
                    (draft.role || 'member') === val
                      ? 'bg-[var(--bg-active)] text-[var(--text-primary)]'
                      : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]',
                  )}
                >
                  {lbl}
                </button>
              ))}
            </div>
          </div>

          {draft.role === 'admin' && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-[6px] bg-[var(--bg-base)] px-3 py-2 text-[11.5px] text-[var(--text-secondary)]">
              <span>系统管理与业务授权可分离。保留旧管理员兼容权限，或切换为仅系统管理。</span>
              <Button
                size="sm"
                variant="secondary"
                onClick={() => setDraft({ ...draft, system_only: !draft.system_only })}
              >
                {draft.system_only ? '仅系统管理（业务按下列授权）' : '兼容：系统及全部业务权限'}
              </Button>
            </div>
          )}

          {(draft.role !== 'admin' || draft.system_only) && (
            <div className="space-y-3.5 pt-1">
              {/* 可见长期项目 */}
              <div className="space-y-1.5">
                <div className="text-[11.5px] font-medium text-[var(--text-secondary)]">
                  可见长期项目（仅勾选的项目对 TA 可见）
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {projects.length > 0 ? (
                    projects.map((p) => {
                      const checked = (draft.allowed_projects || []).includes(p.id);
                      return (
                        <button
                          key={p.id}
                          type="button"
                          onClick={() => toggleProject(p.id)}
                          className={cn(
                            'inline-flex items-center gap-1 rounded-[6px] border px-2.5 py-1 text-[12px] transition-colors cursor-pointer',
                            checked
                              ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)] font-medium'
                              : 'border-[var(--border-default)] bg-[var(--bg-base)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]',
                          )}
                        >
                          <span>{checked ? '✓' : '+'}</span>
                          <span>{p.title}</span>
                        </button>
                      );
                    })
                  ) : (
                    <span className="text-[11.5px] text-[var(--text-tertiary)]">暂无活跃长期项目</span>
                  )}
                </div>
              </div>

              {/* 板块权限 */}
              <div className="space-y-1.5">
                <div className="text-[11.5px] font-medium text-[var(--text-secondary)]">
                  板块权限（设为「可编辑」即自动作为该项目对应模块的协同跟进负责人）
                </div>
                <div className="divide-y divide-[var(--border-hairline)] rounded-[6px] border border-[var(--border-hairline)] bg-[var(--bg-base)]">
                  {PERM_ROWS.map((row) => {
                    const cur = (draft.permissions && draft.permissions[row.key]) || 'none';
                    return (
                      <div key={row.key} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
                        <span className="text-[12px] text-[var(--text-primary)]">{row.label}</span>
                        <div className="inline-flex rounded-[5px] border border-[var(--border-default)] p-0.5">
                          {row.opts.map(([val, lbl]) => (
                            <button
                              key={val}
                              type="button"
                              onClick={() =>
                                setDraft({
                                  ...draft,
                                  permissions: { ...(draft.permissions || {}), [row.key]: val },
                                })
                              }
                              className={cn(
                                'rounded-[4px] px-2 py-0.5 text-[11.5px] transition-colors cursor-pointer',
                                cur === val
                                  ? 'bg-[var(--bg-active)] font-medium text-[var(--text-primary)]'
                                  : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]',
                              )}
                            >
                              {lbl}
                            </button>
                          ))}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>

              {/* 细分动作授权折叠 */}
              <details className="rounded-[6px] border border-[var(--border-hairline)] bg-[var(--bg-base)] px-3 py-2">
                <summary className="cursor-pointer text-[12px] font-medium text-[var(--text-secondary)]">
                  细分动作授权（界面与 Agent 共用）
                </summary>
                <div className="mt-2 space-y-1.5">
                  <div className="text-[11px] text-[var(--text-tertiary)]">
                    默认继承板块角色；高危动作单独审核，允许不代表可以绕过容量、日期或数据范围。
                  </div>
                  <div className="divide-y divide-[var(--border-hairline)] max-h-[220px] overflow-y-auto">
                    {ACTION_PERM_ROWS.map(([key, label]) => {
                      const raw = (draft.action_permissions || {})[key];
                      const cur = raw === true ? 'allow' : raw === false ? 'deny' : 'inherit';
                      return (
                        <div key={key} className="flex items-center justify-between gap-2 py-1.5">
                          <span className="text-[11.5px] text-[var(--text-primary)]">{label}</span>
                          <div className="inline-flex rounded-[5px] border border-[var(--border-default)] p-0.5">
                            {(
                              [
                                ['inherit', '继承'],
                                ['allow', '允许'],
                                ['deny', '禁止'],
                              ] as const
                            ).map(([v, l]) => (
                              <button
                                key={v}
                                type="button"
                                onClick={() => setActionPerm(key, v)}
                                className={cn(
                                  'rounded-[4px] px-2 py-0.5 text-[11px] cursor-pointer',
                                  cur === v
                                    ? 'bg-[var(--bg-active)] font-medium text-[var(--text-primary)]'
                                    : 'text-[var(--text-tertiary)] hover:text-[var(--text-primary)]',
                                )}
                              >
                                {l}
                              </button>
                            ))}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              </details>

              {/* 分房酒店可见性 */}
              {(draft.permissions?.rooms || 'none') !== 'none' && (
                <div className="space-y-1.5">
                  <div className="text-[11.5px] font-medium text-[var(--text-secondary)]">
                    分房酒店可见性（不勾选 = 全部酒店可见）
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {draftHotels.length > 0 ? (
                      draftHotels.map((h) => {
                        const checked = (draft.allowed_hotels || []).includes(h.id);
                        return (
                          <button
                            key={h.id}
                            type="button"
                            onClick={() => toggleHotel(h.id)}
                            className={cn(
                              'inline-flex items-center gap-1 rounded-[6px] border px-2.5 py-1 text-[12px] cursor-pointer',
                              checked
                                ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)] font-medium'
                                : 'border-[var(--border-default)] bg-[var(--bg-base)] text-[var(--text-secondary)]',
                            )}
                          >
                            <span>{checked ? '✓' : '+'}</span>
                            <span>{h.name}</span>
                          </button>
                        );
                      })
                    ) : (
                      <span className="text-[11.5px] text-[var(--text-tertiary)]">
                        所选项目尚未配置酒店（留空即默认全部酒店可见）
                      </span>
                    )}
                  </div>
                </div>
              )}

              {/* AI 助手权限 */}
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[12px] font-medium text-[var(--text-secondary)]">AI 助手权限</span>
                <div className="inline-flex rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-base)] p-0.5">
                  {(
                    [
                      ['none', '关闭'],
                      ['read', '只读问答'],
                      ['propose', '执行授权业务'],
                    ] as const
                  ).map(([val, lbl]) => (
                    <button
                      key={val}
                      type="button"
                      onClick={() => setDraft({ ...draft, ai_access: val })}
                      className={cn(
                        'rounded-[5px] px-2.5 py-1 text-[11.5px] cursor-pointer',
                        (draft.ai_access || 'read') === val
                          ? 'bg-[var(--bg-active)] font-medium text-[var(--text-primary)]'
                          : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]',
                      )}
                    >
                      {lbl}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          )}

          {/* 日 Token 阈值与硬上限 */}
          <div className="grid grid-cols-1 gap-3 pt-2 border-t border-[var(--border-hairline)] sm:grid-cols-2">
            <label className="space-y-1">
              <span className="text-[11.5px] text-[var(--text-secondary)]">日 Token 关注阈值（0 = 仅统计）</span>
              <Input
                type="number"
                min={0}
                step={1000}
                value={draft.daily_token_warn || ''}
                onChange={(e) => setDraft({ ...draft, daily_token_warn: Number(e.target.value) || 0 })}
                placeholder="0（如 50000）"
                className="font-mono tabular-nums"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11.5px] text-[var(--text-secondary)]">日 Token 硬上限（0 = 关闭）</span>
              <Input
                type="number"
                min={0}
                step={1000}
                value={draft.daily_token_limit ?? 200000}
                onChange={(e) => setDraft({ ...draft, daily_token_limit: Number(e.target.value) || 0 })}
                className="font-mono tabular-nums"
              />
            </label>
          </div>

          <div className="flex items-center justify-end gap-2 pt-1">
            <Button size="sm" variant="ghost" onClick={() => setDraft(null)}>
              取消
            </Button>
            <Button size="sm" variant="primary" type="submit" disabled={saving}>
              {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
              <span>保存账号</span>
            </Button>
          </div>
        </form>
      )}

      {/* 账号卡片列表 */}
      {accounts.length === 0 ? (
        <div className="rounded-[8px] border border-dashed border-[var(--border-default)] py-6 text-center text-[12.5px] text-[var(--text-tertiary)]">
          尚未创建账号，点击右上角「新增账号」开始配置。
        </div>
      ) : (
        <div className="space-y-2">
          {accounts.map((a) => {
            const projNames = (a.allowed_projects || []).map((pid) => projectMap[pid] || pid);
            const hotelIds = a.allowed_hotels || [];
            const p = a.permissions || {};
            const permSummary = ['master', 'overview', 'trips', 'rooms', 'transfers', 'meals']
              .filter((k) => p[k] && p[k] !== 'none')
              .map((k) => {
                const nm: Record<string, string> = {
                  master: '总表',
                  overview: '总览',
                  trips: '航班',
                  rooms: '分房',
                  transfers: '接送机',
                  meals: '用餐',
                };
                return `${nm[k]}:${PERM_TXT[p[k]] || p[k]}`;
              });
            const aiLbl = a.role === 'admin' ? '全权（问答+草案）' : AI_TXT[a.ai_access || 'read'] || '只读问答';
            const usageRow = (usageQuery.data?.by_account || []).find((u) => u.account_id === a.id);
            const warnLim = Number(a.daily_token_warn || 0);
            const todayTok = Number(usageRow?.today_tokens || 0);
            const totalTok = Number(usageRow?.total_tokens || 0);
            const isWarn = warnLim > 0 && todayTok >= warnLim;

            return (
              <div
                key={a.id || a.username}
                className={cn(
                  'flex flex-col gap-2 rounded-[8px] border border-[var(--border-default)] bg-[var(--bg-base)] p-3 sm:flex-row sm:items-start sm:justify-between',
                  a.enabled === false && 'opacity-60',
                )}
              >
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[13px] font-semibold text-[var(--text-primary)]">
                      {a.display_name || a.username}
                    </span>
                    <span className="font-mono text-[11.5px] text-[var(--text-tertiary)]">@{a.username}</span>
                    {a.role === 'admin' && <Badge tone="green">管理员</Badge>}
                    {a.enabled === false && <Badge tone="neutral">已停用</Badge>}
                    {isWarn && <Badge tone="amber">今日用量已达关注值</Badge>}
                  </div>
                  <div className="text-[11.5px] text-[var(--text-secondary)]">
                    项目：{a.role === 'admin' ? '全部项目（管理员）' : projNames.length ? projNames.join('、') : '未分配'}
                  </div>
                  <div className="text-[11.5px] text-[var(--text-secondary)]">
                    权限：
                    {a.role === 'admin' && !a.system_only
                      ? '全部板块及账号管理'
                      : permSummary.length
                        ? permSummary.join(' · ')
                        : '全部隐藏'}
                    {a.role !== 'admin' && hotelIds.length > 0 ? ` · 限定 ${hotelIds.length} 家酒店` : ''}
                  </div>
                  <div className="text-[11px] text-[var(--text-tertiary)] tabular-nums">
                    AI：{aiLbl} · 今日 {todayTok.toLocaleString()} tok
                    {warnLim > 0 ? ` / 关注 ${warnLim.toLocaleString()}` : ''} · 累计 {totalTok.toLocaleString()} tok ·
                    日硬上限 {Number(a.daily_token_limit ?? 200000) > 0 ? Number(a.daily_token_limit ?? 200000).toLocaleString() : '关闭'}
                  </div>
                </div>

                <div className="flex shrink-0 items-center gap-1">
                  {a.role !== 'admin' && a.enabled !== false && (
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busyId === a.id}
                      onClick={() => handlePreview(a.id)}
                      title="直接预览此账号看到的受限界面"
                    >
                      <Eye className="h-3.5 w-3.5" />
                      <span>预览</span>
                    </Button>
                  )}
                  <Button size="sm" variant="ghost" onClick={() => startEdit(a)}>
                    <Pencil className="h-3.5 w-3.5" />
                    <span>编辑</span>
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="text-[var(--status-red)] hover:text-[var(--status-red)]"
                    disabled={busyId === a.id}
                    onClick={() => handleDelete(a.id)}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                    <span>删除</span>
                  </Button>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
