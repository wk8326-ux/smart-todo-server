import * as React from 'react';
import { Check, ChevronDown, ChevronRight, ExternalLink, Loader2, RotateCcw, X } from 'lucide-react';
import {
  previewBusinessPlan,
  reviewBusinessPlan,
  rollbackBusinessPlan,
  type BusinessPlanPreview,
  type ChatToolCallCard,
} from '../lib/api';
import { cn } from '../lib/utils';
import { Badge, Button, useToast } from './ui/primitives';

const PRIMARY_KINDS = new Set([
  'master_upsert',
  'master_remove',
  'change_request',
  'room_pref_updated',
  'business_plan',
]);

export function splitChatToolCards(toolCalls: ChatToolCallCard[]): {
  primaryCards: ChatToolCallCard[];
  foldedTools: ChatToolCallCard[];
} {
  const primaryCards: ChatToolCallCard[] = [];
  const foldedTools: ChatToolCallCard[] = [];
  for (const tc of toolCalls || []) {
    if (tc?.kind && PRIMARY_KINDS.has(tc.kind)) {
      primaryCards.push(tc);
    } else {
      foldedTools.push(tc);
    }
  }
  return { primaryCards, foldedTools };
}

interface ChatPlanCardsProps {
  cards: ChatToolCallCard[];
  projectId: string;
  threadId: string;
  resolvedPlanStatuses?: Record<string, string>;
  onOpenCollab?: (projectId: string) => void;
  onProjectDataMutated?: (projectId: string) => void;
  onMessagesChanged?: (threadId: string) => void;
}

interface PlanPreviewState {
  open: boolean;
  loading: boolean;
  data: BusinessPlanPreview | null;
  error: string;
}

export function ChatPlanCards({
  cards,
  projectId,
  threadId,
  resolvedPlanStatuses,
  onOpenCollab,
  onProjectDataMutated,
  onMessagesChanged,
}: ChatPlanCardsProps) {
  const { toast } = useToast();
  const [decisions, setDecisions] = React.useState<Record<string, string>>({});
  const [submitting, setSubmitting] = React.useState<Record<string, string>>({});
  const [previews, setPreviews] = React.useState<Record<string, PlanPreviewState>>({});

  if (cards.length === 0) return null;

  const togglePreview = async (planId: string, pid: string) => {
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
      const res = await previewBusinessPlan(pid, planId);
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

  const handleReview = async (planId: string, pid: string, decision: 'approve' | 'reject') => {
    if (submitting[planId] || decisions[planId]) return;
    setSubmitting((prev) => ({ ...prev, [planId]: decision }));
    try {
      await reviewBusinessPlan({
        project_id: pid,
        plan_id: planId,
        decision,
        thread_id: threadId,
      });
      setDecisions((prev) => ({ ...prev, [planId]: decision === 'approve' ? 'applied' : 'rejected' }));
      toast(decision === 'approve' ? '已确认执行并落库' : '已驳回该变更计划', 'success');
      onProjectDataMutated?.(pid);
      if (threadId) onMessagesChanged?.(threadId);
    } catch (err) {
      const msg = err instanceof Error ? err.message : '提交审核失败';
      if (/已执行|已应用|已处理|已审批|already|applied|not pending/i.test(msg)) {
        setDecisions((prev) => ({ ...prev, [planId]: 'applied' }));
        toast('该变更计划已执行并落库', 'success');
        onProjectDataMutated?.(pid);
        if (threadId) onMessagesChanged?.(threadId);
      } else {
        // 容错回查：若后端实际已落库但响应超时/断开，自动核验并收敛状态
        try {
          const check = await previewBusinessPlan(pid, planId);
          const remoteSt = String((check.preview as unknown as Record<string, unknown>)?.status || '');
          if (['applied', 'executed', 'approved', 'rejected', 'rolled_back'].includes(remoteSt)) {
            setDecisions((prev) => ({ ...prev, [planId]: remoteSt }));
            toast(remoteSt === 'rejected' ? '该变更计划已驳回' : '该变更计划已执行并落库', 'success');
            onProjectDataMutated?.(pid);
            if (threadId) onMessagesChanged?.(threadId);
            return;
          }
        } catch {
          // ignore fallback error
        }
        toast(msg, 'error');
      }
    } finally {
      setSubmitting((prev) => {
        const next = { ...prev };
        delete next[planId];
        return next;
      });
    }
  };

  const handleRollback = async (planId: string, pid: string) => {
    if (submitting[planId]) return;
    setSubmitting((prev) => ({ ...prev, [planId]: 'rollback' }));
    try {
      const res = await rollbackBusinessPlan({
        project_id: pid,
        plan_id: planId,
        thread_id: threadId,
      });
      setDecisions((prev) => ({ ...prev, [planId]: 'rolled_back' }));
      const rs = res.rollback_summary || {};
      const skipMsg =
        (rs.skipped_dirty_count || 0) > 0 ? `（跳过被他人修改 ${rs.skipped_dirty_count} 人）` : '';
      toast(`已撤销回滚 ${rs.restored_count || 0} 人${skipMsg}`, 'success');
      onProjectDataMutated?.(pid);
      if (threadId) onMessagesChanged?.(threadId);
    } catch (err) {
      toast(err instanceof Error ? err.message : '撤销失败', 'error');
    } finally {
      setSubmitting((prev) => {
        const next = { ...prev };
        delete next[planId];
        return next;
      });
    }
  };

  return (
    <div className="mt-2.5 space-y-2">
      {cards.map((tc, idx) => {
        const pid = tc.project_id || projectId;

        if (tc.kind === 'master_upsert') {
          const autoHint =
            Array.isArray(tc.autofilled_fields) && tc.autofilled_fields.length > 0
              ? ` · 已自动补齐：${tc.autofilled_fields.join('、')}`
              : '';
          return (
            <div
              key={`mu-${idx}`}
              className="flex flex-wrap items-center justify-between gap-2 rounded-[8px] border border-[var(--border-default)] bg-[var(--bg-subtle)] px-3 py-2 text-[12.5px]"
            >
              <div className="flex items-center gap-2 min-w-0">
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--status-green)]" />
                <span className="text-[var(--text-secondary)]">
                  已{tc.created ? '新增至' : '更新'}汇总表：
                  <strong className="text-[var(--text-primary)]">{tc.target_entity || ''}</strong>
                  {autoHint}
                </span>
              </div>
              {pid && onOpenCollab && (
                <Button size="sm" variant="ghost" onClick={() => onOpenCollab(pid)}>
                  <span>查看协同流</span>
                  <ExternalLink className="h-3 w-3" />
                </Button>
              )}
            </div>
          );
        }

        if (tc.kind === 'master_remove') {
          return (
            <div
              key={`mr-${idx}`}
              className="flex flex-wrap items-center justify-between gap-2 rounded-[8px] border border-[var(--border-default)] bg-[var(--bg-subtle)] px-3 py-2 text-[12.5px]"
            >
              <div className="flex items-center gap-2 min-w-0">
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--status-amber)]" />
                <span className="text-[var(--text-secondary)]">
                  已从汇总表移出：<strong className="text-[var(--text-primary)]">{tc.target_entity || ''}</strong> ·
                  已释放未封账保障并知会下游
                </span>
              </div>
              {pid && onOpenCollab && (
                <Button size="sm" variant="ghost" onClick={() => onOpenCollab(pid)}>
                  <span>查看协同流</span>
                  <ExternalLink className="h-3 w-3" />
                </Button>
              )}
            </div>
          );
        }

        if (tc.kind === 'change_request') {
          const crLbl =
            tc.impact_level === 'NOTIFY' ? '变更知会' : tc.impact_level === 'L0' ? '留档记录' : '协同建议';
          const sumText = Array.isArray(tc.summary) ? tc.summary.join('；') : String(tc.summary || '');
          return (
            <div
              key={`cr-${idx}`}
              className="flex flex-wrap items-center justify-between gap-2 rounded-[8px] border border-[var(--border-default)] bg-[var(--bg-subtle)] px-3 py-2 text-[12.5px]"
            >
              <div className="flex items-center gap-2 min-w-0">
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--accent)]" />
                <span className="text-[var(--text-secondary)]">
                  已发布{crLbl}：<strong className="text-[var(--text-primary)]">{tc.target_entity || ''}</strong>
                  {sumText ? ` · ${sumText}` : ''}
                </span>
              </div>
              {pid && onOpenCollab && (
                <Button size="sm" variant="ghost" onClick={() => onOpenCollab(pid)}>
                  <span>查看协同流</span>
                  <ExternalLink className="h-3 w-3" />
                </Button>
              )}
            </div>
          );
        }

        if (tc.kind === 'room_pref_updated') {
          return (
            <div
              key={`rp-${idx}`}
              className="flex items-center gap-2 rounded-[8px] border border-[var(--border-default)] bg-[var(--bg-subtle)] px-3 py-2 text-[12.5px] text-[var(--text-secondary)]"
            >
              <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--status-green)]" />
              <span>
                已更新住宿偏好：<strong className="text-[var(--text-primary)]">{tc.updated_count || 0} 项</strong>
              </span>
            </div>
          );
        }

        if (tc.kind === 'business_plan') {
          const planId = tc.plan_id || '';
          const st = decisions[planId] || resolvedPlanStatuses?.[planId] || tc.status || 'pending';
          const isPending = st === 'pending' || st === 'needs_review';
          const isApplied = st === 'applied' || st === 'executed' || st === 'approved';
          const isRolledBack = st === 'rolled_back';
          const isRejected = st === 'rejected';
          const reasons = Array.isArray(tc.summary)
            ? tc.summary.filter(Boolean).join('；')
            : String(tc.summary || '');
          const cntText = tc.row_count ? `（涉及 ${tc.row_count} 人）` : '';
          const stLabel = isRolledBack
            ? '已撤销回滚'
            : isApplied
              ? '已执行落库'
              : isRejected
                ? '已驳回'
                : '待人工确认';
          const stTone = isRolledBack
            ? 'neutral'
            : isApplied
              ? 'green'
              : isRejected
                ? 'red'
                : 'amber';
          const prevState = previews[planId];
          const subDec = submitting[planId] || '';
          const isSub = Boolean(subDec);
          const canRollback =
            isApplied && (!tc.plan_kind || tc.plan_kind === 'master_upsert') && Boolean(planId && pid);

          return (
            <div
              key={`bp-${planId || idx}`}
              className={cn(
                'rounded-[10px] border p-3 space-y-2.5 bg-[var(--bg-elevated)]',
                isPending
                  ? 'border-[var(--status-amber)]/45'
                  : isApplied
                    ? 'border-[var(--status-green)]/35'
                    : 'border-[var(--border-default)]',
              )}
            >
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone={stTone}>{stLabel}</Badge>
                <span className="text-[13px] font-semibold text-[var(--text-primary)]">
                  批量变更计划{cntText}
                </span>
                {planId && (
                  <code className="rounded bg-[var(--bg-subtle)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--text-tertiary)]">
                    {planId}
                  </code>
                )}
              </div>

              {reasons && (
                <div className="text-[12.5px] leading-relaxed text-[var(--text-secondary)]">{reasons}</div>
              )}

              <div className="flex flex-wrap items-center gap-1.5">
                {planId && pid && (
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => togglePreview(planId, pid)}
                  >
                    {prevState?.open ? (
                      <ChevronDown className="h-3.5 w-3.5" />
                    ) : (
                      <ChevronRight className="h-3.5 w-3.5" />
                    )}
                    <span>{prevState?.open ? '收起明细' : '查看明细'}</span>
                  </Button>
                )}

                {isPending && planId && pid && (
                  <>
                    <Button
                      size="sm"
                      variant="primary"
                      disabled={isSub}
                      onClick={() => handleReview(planId, pid, 'approve')}
                    >
                      {subDec === 'approve' ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Check className="h-3.5 w-3.5" />
                      )}
                      <span>{subDec === 'approve' ? '执行中…' : '确认执行'}</span>
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={isSub}
                      onClick={() => handleReview(planId, pid, 'reject')}
                    >
                      <X className="h-3.5 w-3.5" />
                      <span>{subDec === 'reject' ? '处理中…' : '驳回'}</span>
                    </Button>
                  </>
                )}

                {canRollback && (
                  <Button
                    size="sm"
                    variant="danger"
                    disabled={isSub}
                    onClick={() => handleRollback(planId, pid)}
                  >
                    {subDec === 'rollback' ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <RotateCcw className="h-3.5 w-3.5" />
                    )}
                    <span>{subDec === 'rollback' ? '撤销中…' : '撤销本次更新'}</span>
                  </Button>
                )}
              </div>

              {prevState?.open && (
                <div className="rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)] p-2.5 space-y-2 text-[12px]">
                  {prevState.loading ? (
                    <div className="flex items-center gap-1.5 text-[var(--text-tertiary)]">
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      <span>正在加载变更明细…</span>
                    </div>
                  ) : prevState.error ? (
                    <div className="text-[var(--status-red)]">{prevState.error}</div>
                  ) : (
                    <>
                      <div className="flex flex-wrap items-center gap-3 text-[11.5px] text-[var(--text-secondary)]">
                        <span>
                          共 <strong className="text-[var(--text-primary)]">{Number(prevState.data?.total || 0)}</strong> 人
                        </span>
                        {(prevState.data?.overwrite_count || 0) > 0 ? (
                          <span className="font-medium text-[var(--status-amber)]">
                            覆盖已有非空字段：{prevState.data?.overwrite_count} 人
                          </span>
                        ) : (
                          <span>无覆盖冲突</span>
                        )}
                      </div>
                      <div className="max-h-[220px] space-y-1.5 overflow-y-auto">
                        {(prevState.data?.items || []).slice(0, 20).map((it, i) => (
                          <div
                            key={`${it.name || i}-${i}`}
                            className="flex flex-wrap items-baseline gap-1.5 rounded-[6px] bg-[var(--bg-base)] px-2.5 py-1.5"
                          >
                            <span className="font-medium text-[var(--text-primary)]">
                              {it.name || ''}
                              {it.is_new && (
                                <Badge tone="green" className="ml-1">
                                  新增
                                </Badge>
                              )}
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
                                  {ch.field}: {ch.before ? `${String(ch.before)} → ` : ''}
                                  {String(ch.after ?? '')}
                                </span>
                              ))}
                            </div>
                          </div>
                        ))}
                      </div>
                      {prevState.data?.truncated && (
                        <div className="text-[11px] text-[var(--text-tertiary)]">仅展示前 20 条明细</div>
                      )}
                    </>
                  )}
                </div>
              )}
            </div>
          );
        }

        return null;
      })}
    </div>
  );
}
