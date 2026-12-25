import * as React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Ban,
  Check,
  CheckCheck,
  ChevronDown,
  ChevronRight,
  GitPullRequest,
  Loader2,
  Plus,
  RotateCcw,
  X,
} from 'lucide-react';
import {
  adminApproveAllCollab,
  createCollabRequest,
  decideCollabRequest,
  followupBusinessPlan,
  forceCloseBusinessPlan,
  listCollabRequests,
  previewBusinessPlan,
  reviewBusinessPlan,
  rollbackBusinessPlan,
  type AuthSession,
  type BusinessPlanPreview,
  type CollabRequestItem,
} from '../lib/api';
import { cn, formatShortTime } from '../lib/utils';
import { Badge, Button, Dialog, DialogContent, Input, UnderlineTabs, useToast } from './ui/primitives';

const MOD_LABELS: Record<string, string> = {
  master: '汇总表',
  trips: '行程',
  transfers: '接送',
  rooms: '住宿',
  meals: '餐食',
};

function fmtCollabTime(val?: number | string): string {
  if (!val) return '';
  if (typeof val === 'number') {
    const ms = val > 1e12 ? val : val * 1000;
    return formatShortTime(new Date(ms).toISOString());
  }
  return formatShortTime(val);
}

const COLLAB_SEEN_MAP_KEY = 'zywoo_v2_collab_seen_map';

const FIELD_LABELS_ZH: Record<string, string> = {
  name: '姓名',
  dept: '部门',
  gender: '性别',
  mobile: '手机号',
  id_card: '身份证号',
  is_staff: '工作人员',
  self_travel: '行程自理',
  source_note: '来源备注',
  diet_note: '饮食备注',
  attendance_status: '参会状态',
  role: '角色/职务',
  note: '备注',
  assigned_hotel_id: '分配酒店',
  arr_date: '去程日期',
  arr_flight: '去程航班/车次',
  arr_time: '去程时刻',
  arr_route: '去程航线',
  dep_date: '返程日期',
  dep_flight: '返程航班/车次',
  dep_time: '返程时刻',
  dep_route: '返程航线',
  room_pref_mode: '住宿偏好',
  room_type_pref: '房型偏好',
  room_no: '房号',
  room_type: '房型',
};

function labelForField(field?: string, fieldLabel?: string): string {
  if (fieldLabel && fieldLabel.trim()) return fieldLabel.trim();
  const k = String(field || '').trim();
  return FIELD_LABELS_ZH[k] || k;
}

function formatDiffVal(val: unknown, isBefore: boolean): string {
  if (val === null || val === undefined || val === '') {
    return isBefore ? '（空）' : '（已清空）';
  }
  if (typeof val === 'boolean') return val ? '是' : '否';
  if (Array.isArray(val)) {
    if (val.length === 0) return isBefore ? '（空）' : '（已清空）';
    return val.map((x) => formatDiffVal(x, isBefore)).join('；');
  }
  if (typeof val === 'object') {
    const o = val as Record<string, unknown>;
    const parts = [
      o.hotel ? String(o.hotel) : '',
      o.room ? String(o.room) : '',
      o.check_in || o.check_out ? `${String(o.check_in || '')}~${String(o.check_out || '')}` : '',
    ].filter(Boolean);
    return parts.length > 0 ? parts.join(' ') : JSON.stringify(val);
  }
  return String(val);
}

function markCollabProjectSeen(projectId: string, latestTs: number) {
  if (!projectId) return;
  try {
    const raw = localStorage.getItem(COLLAB_SEEN_MAP_KEY);
    const map: Record<string, number> = raw ? JSON.parse(raw) : {};
    const prev = Number(map[projectId] || 0);
    const next = Math.max(prev, latestTs || 0, Math.floor(Date.now() / 1000));
    if (next !== prev) {
      map[projectId] = next;
      localStorage.setItem(COLLAB_SEEN_MAP_KEY, JSON.stringify(map));
      window.dispatchEvent(new Event('zywoo-collab-seen'));
    }
  } catch {
    /* ignore */
  }
}

export function CollabView({
  projectId,
  session,
  onUiContextChange,
}: {
  projectId: string;
  session: AuthSession;
  onUiContextChange?: (ctx: string) => void;
}) {
  const qc = useQueryClient();
  const { toast } = useToast();
  const [tab, setTab] = React.useState<'todo' | 'done'>('todo');
  const [createOpen, setCreateOpen] = React.useState(false);
  const [targetEntity, setTargetEntity] = React.useState('');
  const [summary, setSummary] = React.useState('');
  const [selectedMods, setSelectedMods] = React.useState<string[]>(['trips', 'transfers', 'rooms', 'meals']);
  const [busyId, setBusyId] = React.useState('');
  const [approvingAll, setApprovingAll] = React.useState(false);
  const [previews, setPreviews] = React.useState<
    Record<string, { open: boolean; loading: boolean; data: BusinessPlanPreview | null; error: string }>
  >({});

  const togglePreview = async (planId: string) => {
    const cur = previews[planId];
    if (cur?.open) {
      setPreviews((prev) => ({ ...prev, [planId]: { ...cur, open: false } }));
      return;
    }
    if (cur?.data) {
      setPreviews((prev) => ({ ...prev, [planId]: { ...cur, open: true } }));
      return;
    }
    setPreviews((prev) => ({
      ...prev,
      [planId]: { open: true, loading: true, data: null, error: '' },
    }));
    try {
      const res = await previewBusinessPlan(projectId, planId);
      if (res.error) {
        setPreviews((prev) => ({
          ...prev,
          [planId]: { open: true, loading: false, data: null, error: res.error || '加载明细失败' },
        }));
      } else {
        setPreviews((prev) => ({
          ...prev,
          [planId]: { open: true, loading: false, data: res.preview || null, error: '' },
        }));
      }
    } catch (err) {
      setPreviews((prev) => ({
        ...prev,
        [planId]: {
          open: true,
          loading: false,
          data: null,
          error: err instanceof Error ? err.message : '网络异常',
        },
      }));
    }
  };

  const handleRollbackPlan = async (planId: string) => {
    setBusyId(planId);
    try {
      const res = await rollbackBusinessPlan({ project_id: projectId, plan_id: planId });
      const rs = res.rollback_summary || {};
      const skipMsg = (rs.skipped_dirty_count || 0) > 0 ? `（跳过被他人修改 ${rs.skipped_dirty_count} 人）` : '';
      toast(`已撤销回滚 ${rs.restored_count || 0} 人${skipMsg}`, 'success');
      refreshAll();
    } catch (err) {
      toast(err instanceof Error ? err.message : '回滚失败', 'error');
    } finally {
      setBusyId('');
    }
  };

  const handleForceClose = async (planId: string) => {
    setBusyId(planId);
    try {
      await forceCloseBusinessPlan({ project_id: projectId, plan_id: planId });
      toast('已强制关闭该变更计划', 'success');
      refreshAll();
    } catch (err) {
      toast(err instanceof Error ? err.message : '强制关闭失败', 'error');
    } finally {
      setBusyId('');
    }
  };
  const [creating, setCreating] = React.useState(false);

  const reqQuery = useQuery({
    queryKey: ['collab-requests', projectId],
    queryFn: () => listCollabRequests(projectId),
    staleTime: 12_000,
  });

  React.useEffect(() => {
    const list = reqQuery.data?.requests || [];
    const maxTs = list.reduce((acc, r) => Math.max(acc, Number(r.created_at || 0)), 0);
    markCollabProjectSeen(projectId, maxTs);
  }, [projectId, reqQuery.data]);

  const hasPendingFollowup = (r: CollabRequestItem): boolean => {
    if (r.status !== 'applied') return false;
    const fups = r.followups;
    if (fups && Object.keys(fups).length > 0) {
      return Object.values(fups).some((st) => st !== 'completed' && st !== 'acknowledged');
    }
    const apps = r.approvals;
    if (Array.isArray(apps) && apps.length > 0) {
      return apps.some((a) => a.status !== 'approved' && a.status !== 'completed' && a.status !== 'acknowledged');
    }
    return false;
  };

  const allReqs = React.useMemo(() => reqQuery.data?.requests || [], [reqQuery.data]);
  const todoReqs = React.useMemo(
    () => allReqs.filter((r) => r.status === 'pending' || hasPendingFollowup(r)),
    [allReqs],
  );
  const doneReqs = React.useMemo(
    () => allReqs.filter((r) => r.status !== 'pending' && !hasPendingFollowup(r)),
    [allReqs],
  );
  const visible = tab === 'todo' ? todoReqs : doneReqs;

  React.useEffect(() => {
    if (!onUiContextChange) return;
    const items = visible.slice(0, 12).map((r) => `${r.target_entity || r.title || '协同'}[${r.status}]`);
    onUiContextChange(
      `当前页面：协同变更流（${tab === 'todo' ? '待处理' : '已完结'}）\n待处理 ${todoReqs.length} 条，已完结 ${doneReqs.length} 条${
        items.length ? `\n当前列表：${items.join('；')}` : ''
      }`,
    );
  }, [onUiContextChange, tab, todoReqs.length, doneReqs.length, visible]);

  const refreshAll = () => {
    qc.invalidateQueries({ queryKey: ['collab-requests', projectId] });
    qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
    qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
  };

  const patchRequests = (
    updater: (list: CollabRequestItem[]) => CollabRequestItem[],
  ): { requests?: CollabRequestItem[] } | undefined => {
    const key = ['collab-requests', projectId];
    const prev = qc.getQueryData<{ requests?: CollabRequestItem[] }>(key);
    if (!prev) return undefined;
    qc.setQueryData(key, { ...prev, requests: updater(prev.requests || []) });
    return prev;
  };

  const handleReviewPlan = async (planId: string, decision: 'approve' | 'reject') => {
    setBusyId(planId);
    const key = ['collab-requests', projectId];
    const nextStatus = decision === 'approve' ? 'applied' : 'rejected';
    const prev = patchRequests((list) =>
      list.map((r) => (r.plan_id === planId || r.req_id === planId ? { ...r, status: nextStatus } : r)),
    );
    try {
      await reviewBusinessPlan({ project_id: projectId, plan_id: planId, decision });
      toast(decision === 'approve' ? '已审批通过并落库' : '已驳回变更计划', 'success');
      refreshAll();
    } catch (err) {
      if (prev) qc.setQueryData(key, prev);
      toast(err instanceof Error ? err.message : '操作失败', 'error');
    } finally {
      setBusyId('');
    }
  };

  const handleFollowup = async (planId: string, mod: string) => {
    setBusyId(`${planId}_${mod}`);
    const key = ['collab-requests', projectId];
    const prev = patchRequests((list) =>
      list.map((r) => {
        if (r.plan_id !== planId && r.req_id !== planId) return r;
        return {
          ...r,
          followups: { ...(r.followups || {}), [mod]: 'completed' },
          approvals: Array.isArray(r.approvals)
            ? r.approvals.map((a) => (a.module === mod ? { ...a, status: 'completed' } : a))
            : r.approvals,
        };
      }),
    );
    try {
      await followupBusinessPlan({ project_id: projectId, plan_id: planId, module: mod, state: 'completed' });
      toast(`已确认「${MOD_LABELS[mod] || mod}」完成跟进`, 'success');
      refreshAll();
    } catch (err) {
      if (prev) qc.setQueryData(key, prev);
      toast(err instanceof Error ? err.message : '跟进失败', 'error');
    } finally {
      setBusyId('');
    }
  };

  const handleDecideCr = async (reqId: string, mod: string, decision: 'approved' | 'rejected') => {
    setBusyId(`${reqId}_${mod}`);
    const key = ['collab-requests', projectId];
    const prev = patchRequests((list) =>
      list.map((r) => {
        if (r.req_id !== reqId) return r;
        const nextApprovals = Array.isArray(r.approvals)
          ? r.approvals.map((a) => (a.module === mod ? { ...a, status: decision } : a))
          : r.approvals;
        return {
          ...r,
          status: decision === 'rejected' ? 'rejected' : r.status,
          approvals: nextApprovals,
        };
      }),
    );
    try {
      await decideCollabRequest({ req_id: reqId, module: mod, decision });
      toast(decision === 'approved' ? '已确认通过' : '已驳回', 'success');
      refreshAll();
    } catch (err) {
      if (prev) qc.setQueryData(key, prev);
      toast(err instanceof Error ? err.message : '审批失败', 'error');
    } finally {
      setBusyId('');
    }
  };

  const handleApproveAll = async () => {
    setApprovingAll(true);
    try {
      const res = await adminApproveAllCollab(projectId);
      toast(
        `一键审核完成：计划 ${res.approved_plans} 条、跟进 ${res.closed_followups} 项、提醒 ${res.closed_requests} 条`,
        'success',
      );
      refreshAll();
    } catch (err) {
      toast(err instanceof Error ? err.message : '一键审核失败', 'error');
    } finally {
      setApprovingAll(false);
    }
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!targetEntity.trim() || !summary.trim()) {
      toast('请填写对象与变更内容', 'error');
      return;
    }
    setCreating(true);
    try {
      await createCollabRequest({
        project_id: projectId,
        target_entity: targetEntity.trim(),
        summary: summary.trim(),
        affected_modules: selectedMods.length ? selectedMods : ['trips'],
      });
      toast('已发起协同提醒', 'success');
      setCreateOpen(false);
      setTargetEntity('');
      setSummary('');
      refreshAll();
    } catch (err) {
      toast(err instanceof Error ? err.message : '发起失败', 'error');
    } finally {
      setCreating(false);
    }
  };

  const renderCard = (item: CollabRequestItem) => {
    const isPlan = item.impact_level === 'PLAN' || Boolean(item.plan_id) || String(item.id || '').startsWith('plan_');
    const cid = String(item.plan_id || item.req_id || item.id || '');
    const title = item.target_entity || item.title || '协同事项';

    const statusBadge =
      item.status === 'pending'
        ? { label: '待审批', tone: 'amber' as const }
        : item.status === 'needs_followup' || hasPendingFollowup(item)
          ? { label: '待跟进', tone: 'amber' as const }
          : item.status === 'rolled_back'
            ? { label: '已回滚', tone: 'neutral' as const }
            : item.status === 'rejected'
              ? { label: '已驳回', tone: 'red' as const }
              : { label: '已完结', tone: 'green' as const };

    return (
      <div
        key={cid}
        className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4 space-y-3"
      >
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <Badge tone={statusBadge.tone}>{statusBadge.label}</Badge>
            <h3 className="text-[14px] font-semibold text-[var(--text-primary)]">{title}</h3>
            {!isPlan && <Badge tone="neutral">纯文本提醒 · 需手动录入</Badge>}
          </div>
          <span className="text-[11.5px] text-[var(--text-tertiary)] tabular-nums">
            {item.proposer_name ? `${item.proposer_name} · ` : ''}
            {fmtCollabTime(item.created_at)}
          </span>
        </div>

        {item.summary && (
          <p className="line-clamp-2 text-[12.5px] leading-relaxed text-[var(--text-secondary)] break-words" title={item.summary}>
            {item.summary}
          </p>
        )}

        {/* 结构化 PLAN 审批 / 预览 / 回滚 / 强制关闭 */}
        {isPlan && (
          <div className="space-y-2 pt-1">
            <div className="flex flex-wrap items-center gap-2">
              {cid && (
                <Button size="sm" variant="secondary" onClick={() => togglePreview(cid)}>
                  {previews[cid]?.open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
                  <span>{previews[cid]?.open ? '收起明细' : '查看明细'}</span>
                </Button>
              )}

              {item.status === 'pending' && (item.can_review ?? session.is_admin) && (
                <>
                  <Button
                    size="sm"
                    variant="primary"
                    disabled={busyId === cid || item.can_execute === false}
                    onClick={() => handleReviewPlan(cid, 'approve')}
                  >
                    <Check className="h-3.5 w-3.5" />
                    <span>通过并落库</span>
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busyId === cid}
                    onClick={() => handleReviewPlan(cid, 'reject')}
                  >
                    <X className="h-3.5 w-3.5" />
                    <span>驳回</span>
                  </Button>
                </>
              )}

              {(item.can_rollback ?? (session.is_admin && item.status === 'applied')) && (
                <Button
                  size="sm"
                  variant="danger"
                  disabled={busyId === cid}
                  onClick={() => handleRollbackPlan(cid)}
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  <span>撤销回滚</span>
                </Button>
              )}

              {session.is_admin && hasPendingFollowup(item) && (
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busyId === cid}
                  onClick={() => handleForceClose(cid)}
                >
                  <Ban className="h-3.5 w-3.5" />
                  <span>强制关闭</span>
                </Button>
              )}
            </div>

            {previews[cid]?.open && (
              <div className="rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)] p-2.5 space-y-2 text-[12px]">
                {previews[cid].loading ? (
                  <div className="flex items-center gap-1.5 text-[var(--text-tertiary)]">
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    <span>正在加载变更明细…</span>
                  </div>
                ) : previews[cid].error ? (
                  <div className="text-[var(--status-red)]">{previews[cid].error}</div>
                ) : (
                  <>
                    <div className="flex flex-wrap items-center gap-3 text-[11.5px] text-[var(--text-secondary)]">
                      <span>
                        共 <strong className="text-[var(--text-primary)]">{Number(previews[cid].data?.total || 0)}</strong> 人
                      </span>
                      {(previews[cid].data?.overwrite_count || 0) > 0 ? (
                        <span className="font-medium text-[var(--status-amber)]">
                          覆盖已有非空字段：{previews[cid].data?.overwrite_count} 人
                        </span>
                      ) : (
                        <span>无覆盖冲突</span>
                      )}
                    </div>
                    <div className="max-h-[220px] space-y-1.5 overflow-y-auto">
                      {(previews[cid].data?.items || []).slice(0, 20).map((it, i) => (
                        <div
                          key={`${it.name || i}-${i}`}
                          className="flex flex-wrap items-baseline gap-1.5 rounded-[6px] bg-[var(--bg-base)] px-2.5 py-1.5"
                        >
                          <span className="font-medium text-[var(--text-primary)]">
                            {it.name || ''}
                            {it.is_new && <Badge tone="green" className="ml-1">新增</Badge>}
                          </span>
                          <div className="flex flex-wrap gap-1">
                            {(it.changes || []).map((ch, ci) => (
                              <span
                                key={`${ch.field}-${ci}`}
                                className={cn(
                                  'rounded px-1.5 py-0.5 text-[11px]',
                                  ch.is_overwrite
                                    ? 'bg-[var(--status-amber-soft)] text-[var(--status-amber)]'
                                    : 'bg-[var(--bg-subtle)] text-[var(--text-secondary)]',
                                )}
                              >
                                <span className="font-medium opacity-85">{labelForField(ch.field, ch.field_label)}</span>
                                <span>：</span>
                                <span className="opacity-75">{formatDiffVal(ch.before, true)}</span>
                                <span className="mx-0.5 opacity-60">→</span>
                                <span className="font-medium">{formatDiffVal(ch.after, false)}</span>
                              </span>
                            ))}
                          </div>
                        </div>
                      ))}
                    </div>
                  </>
                )}
              </div>
            )}
          </div>
        )}

        {/* PLAN 下游板块跟进状态 */}
        {isPlan && item.followups && Object.keys(item.followups).length > 0 && (
          <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-[var(--border-hairline)]">
            <span className="text-[11.5px] text-[var(--text-tertiary)]">下游跟进：</span>
            {Object.entries(item.followups).map(([mod, st]) => {
              const done = st === 'completed' || st === 'acknowledged';
              return (
                <button
                  key={mod}
                  type="button"
                  disabled={done || busyId === `${cid}_${mod}`}
                  onClick={() => handleFollowup(cid, mod)}
                  className={cn(
                    'inline-flex items-center gap-1 rounded-[5px] border px-2 py-0.5 text-[11.5px] transition-colors',
                    done
                      ? 'border-transparent bg-[var(--status-green-soft)] text-[var(--status-green)] cursor-default'
                      : 'border-[var(--border-default)] bg-[var(--bg-subtle)] text-[var(--text-primary)] hover:bg-[var(--bg-hover)] cursor-pointer',
                  )}
                >
                  {done && <Check className="h-3 w-3" />}
                  <span>{MOD_LABELS[mod] || mod}</span>
                  {!done && <span className="text-[10.5px] text-[var(--text-tertiary)]">点我确认</span>}
                </button>
              );
            })}
          </div>
        )}

        {/* 纯文本协同单模块审批节点 */}
        {!isPlan && item.approvals && item.approvals.length > 0 && (
          <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-[var(--border-hairline)]">
            <span className="text-[11.5px] text-[var(--text-tertiary)]">涉及模块：</span>
            {item.approvals.map((ap) => {
              const done = ap.status === 'approved' || ap.status === 'acknowledged' || ap.status === 'completed';
              return (
                <div
                  key={ap.module}
                  className={cn(
                    'inline-flex items-center gap-1.5 rounded-[6px] border px-2 py-0.5 text-[12px]',
                    done
                      ? 'border-transparent bg-[var(--status-green-soft)] text-[var(--status-green)]'
                      : 'border-[var(--border-default)] bg-[var(--bg-subtle)] text-[var(--text-primary)]',
                  )}
                >
                  {done && <Check className="h-3 w-3" />}
                  <span>{MOD_LABELS[ap.module] || ap.module}</span>
                  {!done && (
                    <button
                      type="button"
                      disabled={busyId === `${cid}_${ap.module}`}
                      onClick={() => handleDecideCr(cid, ap.module, 'approved')}
                      className="rounded bg-[var(--accent)] px-1.5 py-0.5 text-[10.5px] font-medium text-white hover:bg-[var(--accent-hover)] cursor-pointer"
                    >
                      确认
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="animate-view-in flex min-h-0 flex-1 flex-col overflow-hidden bg-[var(--bg-canvas)]">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] px-4 py-2">
        <UnderlineTabs
          value={tab}
          onChange={setTab}
          items={[
            { id: 'todo', label: '待处理', count: todoReqs.length },
            { id: 'done', label: '已完结', count: doneReqs.length },
          ]}
        />

        <div className="flex items-center gap-1.5">
          {session.is_admin && todoReqs.length > 0 && (
            <Button size="sm" variant="secondary" disabled={approvingAll} onClick={handleApproveAll}>
              {approvingAll ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <CheckCheck className="h-3.5 w-3.5" />}
              <span>全审</span>
            </Button>
          )}
          <Button size="sm" variant="primary" onClick={() => setCreateOpen(true)}>
            <Plus className="h-3.5 w-3.5" />
            <span>发起</span>
          </Button>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto px-4 py-5">
        <div className="mx-auto max-w-[820px] space-y-3">
          {reqQuery.isLoading ? (
            <div className="flex items-center justify-center py-20 gap-2 text-[13px] text-[var(--text-tertiary)]">
              <Loader2 className="h-4 w-4 animate-spin" />
              <span>正在加载协同变更流…</span>
            </div>
          ) : visible.length === 0 ? (
            <div className="flex flex-col items-center justify-center py-20 text-center">
              <GitPullRequest className="h-8 w-8 text-[var(--text-tertiary)] opacity-50 mb-2" />
              <div className="text-[13.5px] text-[var(--text-secondary)]">
                {tab === 'todo' ? '当前没有待处理的协同变更' : '暂无已完结的历史记录'}
              </div>
            </div>
          ) : (
            visible.map(renderCard)
          )}
        </div>
      </div>

      {/* 发起协同弹窗 */}
      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent title="发起协同提醒" className="w-[min(92vw,480px)]">
          <form onSubmit={handleCreate} className="p-5 space-y-4">
            <div className="space-y-1">
              <label className="block text-[12px] font-medium text-[var(--text-secondary)]">涉及人员 / 对象 *</label>
              <Input
                autoFocus
                value={targetEntity}
                onChange={(e) => setTargetEntity(e.target.value)}
                placeholder="例如：张三（去程改签）"
              />
            </div>
            <div className="space-y-1">
              <label className="block text-[12px] font-medium text-[var(--text-secondary)]">变更内容说明 *</label>
              <textarea
                value={summary}
                onChange={(e) => setSummary(e.target.value)}
                rows={4}
                placeholder="详细说明变动信息与需要下游配合的事项…"
                className="w-full rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-input)] p-2.5 text-[13px] text-[var(--text-primary)] placeholder:text-[var(--text-tertiary)] focus:outline-none focus:border-[var(--accent)]"
              />
            </div>
            <div className="space-y-1.5">
              <label className="block text-[12px] font-medium text-[var(--text-secondary)]">通知板块</label>
              <div className="flex flex-wrap gap-1.5">
                {Object.entries(MOD_LABELS).map(([k, lbl]) => {
                  const on = selectedMods.includes(k);
                  return (
                    <button
                      key={k}
                      type="button"
                      onClick={() =>
                        setSelectedMods((prev) => (prev.includes(k) ? prev.filter((x) => x !== k) : [...prev, k]))
                      }
                      className={cn(
                        'rounded-[6px] border px-2.5 py-1 text-[12px] cursor-pointer transition-colors',
                        on
                          ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent-text)] font-medium'
                          : 'border-[var(--border-default)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]',
                      )}
                    >
                      {lbl}
                    </button>
                  );
                })}
              </div>
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="ghost" onClick={() => setCreateOpen(false)}>
                取消
              </Button>
              <Button type="submit" variant="primary" disabled={creating}>
                {creating ? '提交中…' : '提交协同'}
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
