import * as React from 'react';
import { useQuery } from '@tanstack/react-query';
import { Download, Loader2, RefreshCw, Trash2 } from 'lucide-react';
import {
  cleanupUploads,
  downloadTraceUrl,
  getAiUsage,
  getAuditLogs,
  getServerMetrics,
} from '../../lib/api';
import { Badge, Button, useToast } from '../ui/primitives';

function formatUptime(sec?: number): string {
  const s = Math.max(0, Number(sec || 0));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d}天 ${h}小时`;
  if (h > 0) return `${h}小时 ${m}分`;
  return `${m}分钟`;
}

function formatAuditTs(ts?: number): string {
  if (!ts) return '-';
  try {
    const d = new Date(Number(ts) * 1000);
    const pad = (n: number) => String(n).padStart(2, '0');
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  } catch {
    return '-';
  }
}

const AI_ACCESS_LABELS: Record<string, string> = {
  none: '关闭',
  read: '只读问答',
  propose: '问答+草案',
};

export function OpsAuditSettingsTab() {
  const { toast } = useToast();
  const [cleaning, setCleaning] = React.useState(false);

  const metricsQuery = useQuery({
    queryKey: ['server-metrics'],
    queryFn: getServerMetrics,
    staleTime: 10_000,
  });
  const auditQuery = useQuery({
    queryKey: ['server-audit'],
    queryFn: () => getAuditLogs(40),
    staleTime: 10_000,
  });
  const usageQuery = useQuery({
    queryKey: ['server-ai-usage'],
    queryFn: getAiUsage,
    staleTime: 10_000,
  });

  const loading = metricsQuery.isFetching || auditQuery.isFetching || usageQuery.isFetching;

  const handleRefresh = () => {
    metricsQuery.refetch();
    auditQuery.refetch();
    usageQuery.refetch();
  };

  const handleCleanup = async () => {
    setCleaning(true);
    try {
      const res = await cleanupUploads();
      toast(res.message || `已清理临时上传文件（释放 ${Number(res.freed_mb || 0).toFixed(1)} MB）`, 'success');
      metricsQuery.refetch();
    } catch (err) {
      toast(err instanceof Error ? err.message : '清理失败', 'error');
    } finally {
      setCleaning(false);
    }
  };

  const m = metricsQuery.data;
  const usage = usageQuery.data;
  const events = auditQuery.data?.events || [];

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-[13px] font-semibold text-[var(--text-primary)]">
          服务端运行状态与最近操作审计
        </span>
        <div className="flex items-center gap-1.5">
          <Button size="sm" variant="secondary" disabled={cleaning} onClick={handleCleanup}>
            {cleaning ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Trash2 className="h-3.5 w-3.5" />}
            <span>清理临时上传</span>
          </Button>
          <a
            href={downloadTraceUrl({})}
            className="inline-flex h-7 items-center gap-1.5 rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-elevated)] px-2.5 text-[12px] font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
          >
            <Download className="h-3.5 w-3.5" />
            <span>导出 Trace</span>
          </a>
          <Button size="sm" variant="secondary" disabled={loading} onClick={handleRefresh}>
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span>刷新</span>
          </Button>
        </div>
      </div>

      {/* KPI 四格 */}
      {m ? (
        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
          <div className="rounded-[8px] border border-[var(--border-default)] bg-[var(--bg-subtle)] p-3">
            <div className="text-[11px] text-[var(--text-tertiary)]">当前版本 / 运行时长</div>
            <div className="mt-1 text-[15px] font-semibold text-[var(--text-primary)] tabular-nums">
              {m.version || '-'}
            </div>
            <div className="mt-0.5 text-[11px] text-[var(--text-secondary)]">已运行 {formatUptime(m.uptime_sec)}</div>
          </div>
          <div className="rounded-[8px] border border-[var(--border-default)] bg-[var(--bg-subtle)] p-3">
            <div className="text-[11px] text-[var(--text-tertiary)]">活跃并发连接</div>
            <div className="mt-1 text-[15px] font-semibold text-[var(--text-primary)] tabular-nums">
              {Number(m.active_requests || 0)} / {Number(m.max_requests || 24)}
            </div>
            <div className="mt-0.5 text-[11px] text-[var(--text-secondary)]">满载自动 503 保护</div>
          </div>
          <div className="rounded-[8px] border border-[var(--border-default)] bg-[var(--bg-subtle)] p-3">
            <div className="text-[11px] text-[var(--text-tertiary)]">磁盘剩余 / 上传占用</div>
            <div className="mt-1 text-[15px] font-semibold text-[var(--text-primary)] tabular-nums">
              {(Number(m.disk_free_mb || 0) / 1024).toFixed(1)} GB
            </div>
            <div className="mt-0.5 text-[11px] text-[var(--text-secondary)]">
              附件已用 {Number(m.uploads_mb || 0).toFixed(1)} MB
            </div>
          </div>
          <div className="rounded-[8px] border border-[var(--border-default)] bg-[var(--bg-subtle)] p-3">
            <div className="text-[11px] text-[var(--text-tertiary)]">今日 AI Token</div>
            <div className="mt-1 text-[15px] font-semibold text-[var(--text-primary)] tabular-nums">
              {Number(usage?.totals?.today_tokens ?? m.ai_today_tokens ?? 0).toLocaleString()}
            </div>
            <div className="mt-0.5 text-[11px] text-[var(--text-secondary)] tabular-nums">
              今日 {Number(usage?.totals?.today_calls ?? m.ai_today_calls ?? 0)} 次 · 缓存{' '}
              {Number(usage?.totals?.today_cached || 0).toLocaleString()}
            </div>
          </div>
        </div>
      ) : (
        <div className="py-6 text-center text-[12.5px] text-[var(--text-tertiary)]">
          {loading ? '正在加载服务端指标…' : '暂无指标数据，点击右上角刷新'}
        </div>
      )}

      {/* 按账号 AI Token 用量 */}
      {usage && (
        <div className="space-y-2">
          <div className="text-[12.5px] font-semibold text-[var(--text-primary)] tabular-nums">
            按账号 AI Token 用量监控（近 7 天 {Number(usage.totals?.week_tokens || 0).toLocaleString()} · 累计{' '}
            {Number(usage.totals?.total_tokens || 0).toLocaleString()} tok）
          </div>
          {(usage.by_account || []).length > 0 ? (
            <div className="overflow-x-auto rounded-[8px] border border-[var(--border-default)]">
              <table className="w-full border-collapse text-left text-[12px]">
                <thead className="bg-[var(--bg-subtle)] text-[11px] text-[var(--text-tertiary)]">
                  <tr className="border-b border-[var(--border-hairline)]">
                    <th className="px-3 py-2 font-medium">账号</th>
                    <th className="px-3 py-2 font-medium">AI 权限</th>
                    <th className="px-3 py-2 font-medium text-right">今日</th>
                    <th className="px-3 py-2 font-medium text-right">近 7 天</th>
                    <th className="px-3 py-2 font-medium text-right">累计</th>
                    <th className="px-3 py-2 font-medium text-right">关注阈值</th>
                    <th className="px-3 py-2 font-medium text-right">日硬上限</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-hairline)]">
                  {(usage.by_account || []).map((u) => (
                    <tr key={u.account_id} className="hover:bg-[var(--bg-hover)]/50">
                      <td className="px-3 py-2">
                        <span className="font-medium text-[var(--text-primary)]">{u.display_name || u.username}</span>{' '}
                        <span className="font-mono text-[11px] text-[var(--text-tertiary)]">@{u.username}</span>
                      </td>
                      <td className="px-3 py-2 text-[var(--text-secondary)]">
                        {AI_ACCESS_LABELS[u.ai_access || 'read'] || u.ai_access || '只读问答'}
                      </td>
                      <td className="px-3 py-2 text-right tabular-nums">
                        {Number(u.today_tokens || 0).toLocaleString()}
                        {u.today_calls ? (
                          <span className="text-[11px] text-[var(--text-tertiary)]"> ({u.today_calls}次)</span>
                        ) : null}
                      </td>
                      <td className="px-3 py-2 text-right tabular-nums">
                        {Number(u.week_tokens || 0).toLocaleString()}
                      </td>
                      <td className="px-3 py-2 text-right tabular-nums">
                        {Number(u.total_tokens || 0).toLocaleString()}
                      </td>
                      <td className="px-3 py-2 text-right tabular-nums">
                        {Number((u as unknown as Record<string, number>).daily_token_warn || 0) > 0 ? (
                          <span className={Number(u.today_tokens || 0) >= Number((u as unknown as Record<string, number>).daily_token_warn || 0) ? 'font-semibold text-[var(--status-amber)]' : ''}>
                            {Number((u as unknown as Record<string, number>).daily_token_warn || 0).toLocaleString()}
                          </span>
                        ) : (
                          <span className="text-[var(--text-tertiary)]">—</span>
                        )}
                      </td>
                      <td className="px-3 py-2 text-right tabular-nums">
                        {Number(u.daily_token_limit) > 0 ? Number(u.daily_token_limit).toLocaleString() : '关闭'}
                        {u.limit_exceeded && <Badge tone="red" className="ml-1">已达</Badge>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="text-[12px] text-[var(--text-tertiary)]">暂无 AI 用量记录</div>
          )}
        </div>
      )}

      {/* 最近操作审计日志 */}
      <div className="space-y-2">
        <div className="text-[12.5px] font-semibold text-[var(--text-primary)]">
          最近操作审计（{events.length} 条）
        </div>
        {events.length > 0 ? (
          <div className="max-h-[260px] overflow-auto rounded-[8px] border border-[var(--border-default)]">
            <table className="w-full border-collapse text-left text-[12px]">
              <thead className="sticky top-0 bg-[var(--bg-subtle)] text-[11px] text-[var(--text-tertiary)]">
                <tr className="border-b border-[var(--border-hairline)]">
                  <th className="px-3 py-2 font-medium">时间</th>
                  <th className="px-3 py-2 font-medium">操作人</th>
                  <th className="px-3 py-2 font-medium">动作</th>
                  <th className="px-3 py-2 font-medium">状态</th>
                  <th className="px-3 py-2 font-medium text-right">耗时</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-hairline)]">
                {events.map((ev, idx) => (
                  <tr key={`${ev.ts || idx}-${idx}`} className="hover:bg-[var(--bg-hover)]/50">
                    <td className="px-3 py-1.5 font-mono text-[11px] text-[var(--text-tertiary)] tabular-nums">
                      {formatAuditTs(ev.ts)}
                    </td>
                    <td className="px-3 py-1.5 text-[var(--text-primary)]">{ev.actor_name || ev.actor_id || '-'}</td>
                    <td className="px-3 py-1.5 font-mono text-[11.5px] text-[var(--text-secondary)]">
                      {ev.action || '-'}
                    </td>
                    <td className="px-3 py-1.5">
                      <Badge tone={ev.status === 'ok' ? 'green' : ev.status === 'denied' ? 'amber' : 'red'}>
                        {ev.status || 'ok'}
                      </Badge>
                    </td>
                    <td className="px-3 py-1.5 text-right font-mono text-[11px] text-[var(--text-tertiary)] tabular-nums">
                      {Number(ev.duration_ms || 0)}ms
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="py-4 text-center text-[12px] text-[var(--text-tertiary)]">
            {loading ? '正在读取审计日志…' : '暂无审计记录'}
          </div>
        )}
      </div>
    </div>
  );
}
