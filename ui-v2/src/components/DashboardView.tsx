import * as React from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  AlertTriangle,
  Building2,
  GitPullRequest,
  Loader2,
  Plane,
  RefreshCw,
  Users,
  Utensils,
} from 'lucide-react';
import { getProjectDashboard } from '../lib/api';
import { cn } from '../lib/utils';
import { Badge, Button } from './ui/primitives';

export type ProjectSubPage = 'dashboard' | 'master' | 'trips' | 'collab';

interface DashboardViewProps {
  projectId: string;
  onNavigatePage: (page: ProjectSubPage) => void;
}

function MetricCard({
  label,
  value,
  sub,
  tone = 'neutral',
  onClick,
}: {
  label: string;
  value: string | number;
  sub?: string;
  tone?: 'neutral' | 'green' | 'amber' | 'red';
  onClick?: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={!onClick}
      className={cn(
        'flex flex-col items-start rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4 text-left transition-colors',
        onClick ? 'cursor-pointer hover:border-[var(--border-default)] hover:bg-[var(--bg-subtle)]' : 'cursor-default',
      )}
    >
      <span className="text-[12px] font-medium text-[var(--text-secondary)]">{label}</span>
      <span
        className={cn(
          'mt-1.5 text-[24px] font-semibold tracking-tight tabular-nums leading-none',
          tone === 'green' && 'text-[var(--status-green)]',
          tone === 'amber' && 'text-[var(--status-amber)]',
          tone === 'red' && 'text-[var(--status-red)]',
          tone === 'neutral' && 'text-[var(--text-primary)]',
        )}
      >
        {value}
      </span>
      {sub && <span className="mt-2 text-[11.5px] text-[var(--text-tertiary)] tabular-nums">{sub}</span>}
    </button>
  );
}

export function DashboardView({ projectId, onNavigatePage }: DashboardViewProps) {
  const query = useQuery({
    queryKey: ['project-dashboard', projectId],
    queryFn: () => getProjectDashboard(projectId),
    staleTime: 20_000,
  });

  if (query.isLoading) {
    return (
      <div className="flex flex-1 items-center justify-center gap-2 text-[13px] text-[var(--text-tertiary)]">
        <Loader2 className="h-4 w-4 animate-spin" />
        <span>正在汇总项目态势…</span>
      </div>
    );
  }

  if (query.isError || !query.data) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center">
        <div className="text-[13.5px] text-[var(--status-red)]">
          {query.error instanceof Error ? query.error.message : '加载项目态势失败'}
        </div>
        <Button size="sm" onClick={() => query.refetch()}>
          重试
        </Button>
      </div>
    );
  }

  const d = query.data;
  const kpi = d.kpi;
  const maxDept = Math.max(1, ...(d.demographics?.top_depts || []).map((x) => x.count));

  return (
    <div className="flex-1 overflow-y-auto px-5 py-6">
      <div className="mx-auto max-w-[1040px] space-y-6">
        {/* 页头 */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-[20px] font-semibold tracking-tight text-[var(--text-primary)]">
              {d.project_title || '态势总览'}
            </h1>
            <p className="mt-0.5 text-[12.5px] text-[var(--text-secondary)]">
              人员结构、行程齐备度、酒店库存与待处理协同实时汇总
            </p>
          </div>
          <Button size="sm" variant="secondary" onClick={() => query.refetch()} disabled={query.isFetching}>
            <RefreshCw className={cn('h-3.5 w-3.5', query.isFetching && 'animate-spin')} />
            <span>刷新</span>
          </Button>
        </div>

        {d.warning && (
          <div className="flex items-center gap-2 rounded-[8px] bg-[var(--status-amber-soft)] px-3.5 py-2.5 text-[12.5px] text-[var(--status-amber)]">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>{d.warning}</span>
          </div>
        )}

        {/* 核心 KPI 指标条 */}
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
          <MetricCard
            label="在册总人数"
            value={kpi.total_guests}
            sub={`嘉宾 ${kpi.client_count} · 员工 ${kpi.staff_count}`}
            onClick={() => onNavigatePage('master')}
          />
          <MetricCard
            label="重点 / VIP"
            value={kpi.vip_count}
            sub="已识别重点嘉宾"
            onClick={() => onNavigatePage('master')}
          />
          <MetricCard
            label="行程齐备"
            value={`${kpi.trip_ready_pct}%`}
            sub={`已录 ${kpi.trip_ready_count} · 缺 ${kpi.missing_trip_count}`}
            tone={kpi.missing_trip_count > 0 ? 'amber' : 'green'}
            onClick={() => onNavigatePage('trips')}
          />
          <MetricCard
            label="住宿已排房"
            value={`${kpi.room_assigned_pct}%`}
            sub={`已排 ${kpi.room_assigned_count} · 待排 ${kpi.unassigned_room_count}`}
            tone={kpi.unassigned_room_count > 0 ? 'amber' : 'green'}
          />
          <MetricCard
            label="待审协同"
            value={kpi.pending_collab_count}
            sub="点击进入协同收件箱"
            tone={kpi.pending_collab_count > 0 ? 'amber' : 'neutral'}
            onClick={() => onNavigatePage('collab')}
          />
          <MetricCard
            label="规则冲突"
            value={kpi.conflicts_count}
            sub={kpi.conflicts_count > 0 ? '建议及时核查处理' : '当前无红色冲突'}
            tone={kpi.conflicts_count > 0 ? 'red' : 'green'}
          />
        </div>

        {/* 双栏主分析区 */}
        <div className="grid gap-4 lg:grid-cols-2">
          {/* 部门人数分布 */}
          <section className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4">
            <div className="mb-3 flex items-center justify-between">
              <div className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                <Users className="h-4 w-4 text-[var(--text-secondary)]" />
                <span>部门人数分布</span>
              </div>
              <span className="text-[12px] text-[var(--text-tertiary)] tabular-nums">
                {(d.demographics?.top_depts || []).length} 个部门
              </span>
            </div>
            {(d.demographics?.top_depts || []).length === 0 ? (
              <div className="py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">暂无部门数据</div>
            ) : (
              <div className="space-y-2.5">
                {(d.demographics?.top_depts || []).slice(0, 10).map((dept) => {
                  const widthPct = Math.max(4, Math.round((dept.count / maxDept) * 100));
                  return (
                    <div key={dept.name} className="space-y-1">
                      <div className="flex items-center justify-between text-[12.5px]">
                        <span className="truncate text-[var(--text-primary)]">{dept.name}</span>
                        <span className="shrink-0 text-[var(--text-secondary)] tabular-nums">{dept.count} 人</span>
                      </div>
                      <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-hover)]">
                        <div
                          className="h-full rounded-full bg-[var(--accent)]/80"
                          style={{ width: `${widthPct}%` }}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          {/* 酒店住宿概况 */}
          <section className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4">
            <div className="mb-3 flex items-center justify-between">
              <div className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                <Building2 className="h-4 w-4 text-[var(--text-secondary)]" />
                <span>酒店分配与占用</span>
              </div>
              <a
                href="/"
                className="text-[12px] text-[var(--accent-text)] hover:underline"
                title="阶段 3 排房迁移前，可在老版排房工作台操作"
              >
                前往老版排房 ↗
              </a>
            </div>
            {(d.hotels || []).length === 0 ? (
              <div className="py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">暂未配置酒店</div>
            ) : (
              <div className="divide-y divide-[var(--border-hairline)]">
                {(d.hotels || []).map((h) => (
                  <div key={h.name} className="flex items-center justify-between gap-3 py-2.5 first:pt-0 last:pb-0">
                    <div className="min-w-0">
                      <div className="truncate text-[13px] font-medium text-[var(--text-primary)]">{h.name}</div>
                      <div className="mt-0.5 text-[11.5px] text-[var(--text-tertiary)] tabular-nums">
                        划拨 {h.guests} 人 · 已排 {h.assigned_people ?? 0} 人 · 待排 {h.pending_people ?? 0} 人
                      </div>
                    </div>
                    <div className="shrink-0 text-right">
                      <Badge tone={h.pending_people ? 'amber' : 'green'}>
                        {h.occupied_rooms ?? h.rooms}/{h.inventory_rooms ?? h.rooms} 间
                      </Badge>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>

          {/* 热门抵达航班集群 */}
          <section className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4">
            <div className="mb-3 flex items-center justify-between">
              <div className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                <Plane className="h-4 w-4 text-[var(--text-secondary)]" />
                <span>集中抵达班次</span>
              </div>
              <button
                type="button"
                onClick={() => onNavigatePage('trips')}
                className="text-[12px] text-[var(--accent-text)] hover:underline cursor-pointer"
              >
                查看全部行程
              </button>
            </div>
            {(d.flight_groups || []).length === 0 ? (
              <div className="py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">暂无去程班次记录</div>
            ) : (
              <div className="divide-y divide-[var(--border-hairline)]">
                {(d.flight_groups || []).slice(0, 8).map((fg) => (
                  <div key={`${fg.date}-${fg.code}`} className="flex items-center justify-between gap-2 py-2 first:pt-0 last:pb-0">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2 text-[13px]">
                        <span className="font-mono font-semibold text-[var(--text-primary)]">{fg.code}</span>
                        <span className="text-[12px] text-[var(--text-tertiary)] tabular-nums">
                          {fg.date} {fg.time}
                        </span>
                      </div>
                      {fg.guests && fg.guests.length > 0 && (
                        <div className="mt-0.5 truncate text-[11.5px] text-[var(--text-tertiary)]">
                          {fg.guests.slice(0, 6).join('、')}
                          {fg.count > 6 ? ` 等 ${fg.count} 人` : ''}
                        </div>
                      )}
                    </div>
                    <Badge tone="blue">{fg.count} 人</Badge>
                  </div>
                ))}
              </div>
            )}
          </section>

          {/* 饮食忌口与协同提醒 */}
          <section className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4">
            <div className="mb-3 flex items-center justify-between">
              <div className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                <Utensils className="h-4 w-4 text-[var(--text-secondary)]" />
                <span>饮食忌口与特别备注</span>
              </div>
              <span className="text-[12px] text-[var(--text-tertiary)] tabular-nums">
                共 {kpi.diet_special_count} 人
              </span>
            </div>
            {(d.diet_summary || []).length === 0 ? (
              <div className="py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">暂无特殊忌口记录</div>
            ) : (
              <div className="divide-y divide-[var(--border-hairline)]">
                {(d.diet_summary || []).slice(0, 8).map((di) => (
                  <div key={di.note} className="flex items-center justify-between gap-3 py-2 first:pt-0 last:pb-0">
                    <div className="min-w-0">
                      <div className="text-[13px] font-medium text-[var(--text-primary)]">{di.note}</div>
                      {di.guests && di.guests.length > 0 && (
                        <div className="truncate text-[11.5px] text-[var(--text-tertiary)]">
                          {di.guests.join('、')}
                        </div>
                      )}
                    </div>
                    <Badge tone="neutral">{di.count} 人</Badge>
                  </div>
                ))}
              </div>
            )}
            {kpi.pending_collab_count > 0 && (
              <div className="mt-4 pt-3 border-t border-[var(--border-hairline)] flex items-center justify-between">
                <span className="inline-flex items-center gap-1.5 text-[12.5px] text-[var(--status-amber)]">
                  <GitPullRequest className="h-3.5 w-3.5" />
                  <span>当前有 {kpi.pending_collab_count} 条待审批协同</span>
                </span>
                <Button size="sm" variant="secondary" onClick={() => onNavigatePage('collab')}>
                  去处理
                </Button>
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}
