import * as React from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip as RechartsTooltip,
  XAxis,
  YAxis,
} from 'recharts';
import {
  AlertTriangle,
  Building2,
  Bus,
  Plane,
  RefreshCw,
  ShieldAlert,
  Users,
  Utensils,
  Loader2,
} from 'lucide-react';
import { getProjectDashboard, type DashboardData } from '../lib/api';
import { cn } from '../lib/utils';
import { Badge, Button } from './ui/primitives';

export type ProjectSubPage = 'dashboard' | 'master' | 'trips' | 'collab';

interface DashboardViewProps {
  projectId: string;
  onNavigatePage: (page: ProjectSubPage) => void;
  onUiContextChange?: (ctx: string) => void;
}

const CHART_COLORS = {
  blue: '#3b82f6',
  violet: '#8b5cf6',
  emerald: '#10b981',
  amber: '#f59e0b',
  rose: '#f43f5e',
  slate: '#64748b',
};

function shortDate(day: string): string {
  return day && day.length >= 10 ? day.slice(5).replace('-', '/') : day;
}

function RingKpiCard({
  label,
  value,
  unit,
  sub,
  pct,
  color,
  onClick,
}: {
  label: string;
  value: number;
  unit: string;
  sub: string;
  pct: number;
  color: string;
  onClick?: () => void;
}) {
  const ratio = Math.max(0, Math.min(100, Number(pct) || 0));
  const r = 22;
  const circ = 2 * Math.PI * r;
  const dashOffset = circ * (1 - ratio / 100);

  return (
    <button
      type="button"
      onClick={onClick}
      disabled={!onClick}
      className={cn(
        'flex items-center justify-between gap-3 rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4 text-left transition-colors',
        onClick ? 'cursor-pointer hover:border-[var(--border-default)] hover:bg-[var(--bg-hover)]' : 'cursor-default',
      )}
    >
      <div className="min-w-0 flex-1">
        <div className="text-[12px] font-medium text-[var(--text-secondary)]">{label}</div>
        <div className="mt-1.5 flex items-baseline gap-1">
          <span className="text-[26px] font-semibold tracking-tight text-[var(--text-primary)] tabular-nums leading-none">
            {value}
          </span>
          <span className="text-[12.5px] font-medium text-[var(--text-tertiary)]">{unit}</span>
        </div>
        <div className="mt-2 truncate text-[11.5px] text-[var(--text-tertiary)] tabular-nums" title={sub}>
          {sub}
        </div>
      </div>

      <div className="relative h-14 w-14 shrink-0">
        <svg viewBox="0 0 56 56" className="h-full w-full -rotate-90">
          <circle
            cx="28"
            cy="28"
            r={r}
            fill="none"
            stroke="var(--border-default)"
            strokeWidth="4.5"
          />
          <circle
            cx="28"
            cy="28"
            r={r}
            fill="none"
            stroke={color}
            strokeWidth="4.5"
            strokeLinecap="round"
            strokeDasharray={circ.toFixed(1)}
            strokeDashoffset={dashOffset.toFixed(1)}
          />
        </svg>
        <span className="absolute inset-0 flex items-center justify-center text-[11px] font-semibold text-[var(--text-primary)] tabular-nums">
          {Math.round(ratio)}%
        </span>
      </div>
    </button>
  );
}

function CustomTooltip({
  active,
  payload,
  label,
  unit = '人次',
}: {
  active?: boolean;
  payload?: Array<{ name?: string; value?: number; color?: string }>;
  label?: string;
  unit?: string;
}) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-[8px] border border-[var(--border-default)] bg-[var(--bg-elevated)] px-3 py-2 text-[12px] shadow-[var(--shadow-popover)]">
      {label && <div className="mb-1 font-medium text-[var(--text-primary)] tabular-nums">{label}</div>}
      <div className="space-y-0.5">
        {payload.map((entry, idx) => (
          <div key={idx} className="flex items-center justify-between gap-4 tabular-nums">
            <span className="flex items-center gap-1.5 text-[var(--text-secondary)]">
              <span className="h-2 w-2 rounded-full" style={{ backgroundColor: entry.color }} />
              <span>{entry.name}</span>
            </span>
            <span className="font-semibold text-[var(--text-primary)]">
              {entry.value} {unit}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

function buildFlightSeries(d: DashboardData, dir: 'all' | 'arrival' | 'departure') {
  const arrMap = new Map<string, number>();
  const depMap = new Map<string, number>();
  const daySet = new Set<string>();

  for (const p of d.arrival_peaks || []) {
    const day = String(p.date || '').trim();
    if (!day) continue;
    daySet.add(day);
    arrMap.set(day, (arrMap.get(day) || 0) + Number(p.count || 0));
  }
  for (const p of d.departure_peaks || []) {
    const day = String(p.date || '').trim();
    if (!day) continue;
    daySet.add(day);
    depMap.set(day, (depMap.get(day) || 0) + Number(p.count || 0));
  }

  return Array.from(daySet)
    .sort()
    .map((day) => ({
      day,
      label: shortDate(day),
      去程抵达: dir === 'departure' ? 0 : arrMap.get(day) || 0,
      返程离港: dir === 'arrival' ? 0 : depMap.get(day) || 0,
    }));
}

function buildTransferSeries(d: DashboardData) {
  const map = new Map<string, { assigned: number; pending: number; conflict: number }>();
  for (const p of d.transfer_scatter_points || []) {
    const day = String(p.date || '').trim();
    if (!day) continue;
    const cur = map.get(day) || { assigned: 0, pending: 0, conflict: 0 };
    const cnt = Number(p.count || 0);
    if (p.status === 'conflict') cur.conflict += cnt;
    else if (p.assigned) cur.assigned += cnt;
    else cur.pending += cnt;
    map.set(day, cur);
  }
  return Array.from(map.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([day, val]) => ({
      day,
      label: shortDate(day),
      已安排: val.assigned,
      待派车: val.pending,
      冲突超载: val.conflict,
    }));
}

function buildRoomDonut(d: DashboardData) {
  const timeline = d.room_timeline || [];
  let checkedIn = 0;
  let awaiting = 0;
  let available = 0;
  let reserved = 0;
  for (const t of timeline) {
    checkedIn += Number(t.checked_in_beds || 0);
    awaiting += Number(t.awaiting_beds || 0);
    available += Number(t.available_beds || 0);
    reserved += Number(t.reserved_beds || 0);
  }
  return [
    { name: '已分入住中', value: checkedIn, color: CHART_COLORS.emerald },
    { name: '已分待入住', value: awaiting, color: CHART_COLORS.blue },
    { name: '空余可调', value: available, color: CHART_COLORS.slate },
    { name: '预留床位', value: reserved, color: CHART_COLORS.amber },
  ].filter((x) => x.value > 0);
}

export function DashboardView({
  projectId,
  onNavigatePage,
  onUiContextChange,
}: DashboardViewProps) {
  const [flightDir, setFlightDir] = React.useState<'all' | 'arrival' | 'departure'>('all');

  const query = useQuery({
    queryKey: ['project-dashboard', projectId],
    queryFn: () => getProjectDashboard(projectId),
    staleTime: 20_000,
  });

  // 实时上报当前态势大屏摘要给右侧 AI 同屏助手
  React.useEffect(() => {
    if (!onUiContextChange || !query.data) return;
    const k = query.data.kpi;
    onUiContextChange(
      [
        `当前页面：态势总览（${query.data.project_title || projectId}）`,
        `总人数 ${k.total_guests}（嘉宾 ${k.client_count} / 员工 ${k.staff_count} / VIP ${k.vip_count}）`,
        `行程齐备 ${k.roundtrip_ready_pct ?? k.trip_ready_pct}%（去缺 ${k.missing_trip_count}，返缺 ${k.missing_dep_trip_count ?? 0}）`,
        `住宿排房 ${k.room_assigned_pct}%（已排 ${k.room_assigned_count}，待排 ${k.unassigned_room_count}）`,
        `接送覆盖 ${k.transfer_coverage_pct ?? 0}%，待审协同 ${k.pending_collab_count}，规则冲突 ${k.conflicts_count}`,
      ].join('\n'),
    );
  }, [onUiContextChange, query.data, projectId]);

  if (query.isLoading) {
    return (
      <div className="flex flex-1 items-center justify-center gap-2 text-[13px] text-[var(--text-tertiary)]">
        <Loader2 className="h-4 w-4 animate-spin" />
        <span>正在汇总项目态势大屏…</span>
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
  const flightData = buildFlightSeries(d, flightDir);
  const transferData = buildTransferSeries(d);
  const roomDonut = buildRoomDonut(d);
  const totalRoomBeds = roomDonut.reduce((acc, cur) => acc + cur.value, 0);
  const maxDept = Math.max(1, ...(d.demographics?.top_depts || []).map((x) => x.count));
  const tripPct = kpi.roundtrip_ready_pct ?? kpi.trip_ready_pct;
  const transferPct = kpi.transfer_coverage_pct ?? Math.round((kpi.transfer_assigned_count / Math.max(1, kpi.total_guests)) * 100);
  const totalInvRooms = (d.hotels || []).reduce((s, h) => s + Number(h.inventory_rooms || 0), 0);

  return (
    <div className="flex-1 overflow-y-auto px-5 py-5">
      <div className="mx-auto max-w-[1140px] space-y-5">
        {/* 页头 */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-[20px] font-semibold tracking-tight text-[var(--text-primary)]">
              {d.project_title || '态势总览'}
            </h1>
            <p className="mt-0.5 text-[12.5px] text-[var(--text-secondary)]">
              全局就绪度、航班波峰、住宿水位、接送运力与风险待办实时大屏
            </p>
          </div>
          <Button size="sm" variant="secondary" onClick={() => query.refetch()} disabled={query.isFetching}>
            <RefreshCw className={cn('h-3.5 w-3.5', query.isFetching && 'animate-spin')} />
            <span>刷新数据</span>
          </Button>
        </div>

        {d.warning && (
          <div className="flex items-center gap-2 rounded-[8px] bg-[var(--status-amber-soft)] px-3.5 py-2.5 text-[12.5px] text-[var(--status-amber)]">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>{d.warning}</span>
          </div>
        )}

        {/* 第一行：4 大环形进度 KPI 卡 */}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
          <RingKpiCard
            label="有效总人数"
            value={kpi.total_guests}
            unit="人"
            sub={`嘉宾 ${kpi.client_count} · 员工 ${kpi.staff_count} · VIP ${kpi.vip_count}`}
            pct={100}
            color={CHART_COLORS.blue}
            onClick={() => onNavigatePage('master')}
          />
          <RingKpiCard
            label="航班齐备率"
            value={tripPct}
            unit="%"
            sub={`去缺 ${kpi.missing_trip_count} · 返缺 ${kpi.missing_dep_trip_count ?? 0}`}
            pct={tripPct}
            color={tripPct >= 95 ? CHART_COLORS.emerald : CHART_COLORS.amber}
            onClick={() => onNavigatePage('trips')}
          />
          <RingKpiCard
            label="住宿分房率"
            value={kpi.room_assigned_pct}
            unit="%"
            sub={`${kpi.room_assigned_count}/${kpi.needs_room_count ?? kpi.total_guests} 人 · ${(d.hotels || []).length} 酒店 / ${totalInvRooms} 房`}
            pct={kpi.room_assigned_pct}
            color={kpi.room_assigned_pct >= 95 ? CHART_COLORS.emerald : CHART_COLORS.violet}
          />
          <RingKpiCard
            label="接送机覆盖率"
            value={transferPct}
            unit="%"
            sub={
              kpi.transfer_batch_count
                ? `${kpi.transfer_assigned_batch_count ?? 0}/${kpi.transfer_batch_count} 批 · 待并 ${kpi.scatter_people_count ?? 0} 人`
                : `已覆盖 ${kpi.transfer_assigned_count} 人`
            }
            pct={transferPct}
            color={transferPct >= 90 ? CHART_COLORS.emerald : CHART_COLORS.blue}
          />
        </div>

        {/* 第二行：风险与待办雷达 */}
        <section className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4">
          <div className="mb-3 flex items-center justify-between">
            <div className="flex items-center gap-1.5 text-[13.5px] font-semibold">
              <ShieldAlert className="h-4 w-4 text-[var(--status-amber)]" />
              <span>风险与待办雷达</span>
            </div>
            {(d.conflict_details || []).length > 0 && (
              <Badge tone="red">{(d.conflict_details || []).length} 项告警</Badge>
            )}
          </div>
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
            {[
              { label: '跨模块待审批', count: kpi.pending_collab_count, onClick: () => onNavigatePage('collab') },
              { label: '数据冲突告警', count: kpi.conflicts_count },
              { label: '缺少手机号', count: kpi.missing_phone_count ?? 0, onClick: () => onNavigatePage('master') },
              { label: '多航段待核对', count: kpi.multileg_review_count ?? 0, onClick: () => onNavigatePage('trips') },
            ].map((item) => (
              <button
                key={item.label}
                type="button"
                disabled={!item.onClick}
                onClick={item.onClick}
                className={cn(
                  'flex items-center justify-between rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-3.5 py-2.5 text-left transition-colors',
                  item.onClick ? 'cursor-pointer hover:border-[var(--border-default)] hover:bg-[var(--bg-hover)]' : 'cursor-default',
                )}
              >
                <span className="text-[12.5px] text-[var(--text-secondary)]">{item.label}</span>
                <span
                  className={cn(
                    'text-[18px] font-semibold tabular-nums',
                    item.count > 0 ? 'text-[var(--status-amber)]' : 'text-[var(--text-tertiary)]',
                  )}
                >
                  {item.count}
                </span>
              </button>
            ))}
          </div>
          {(d.conflict_details || []).length > 0 && (
            <div className="mt-3 space-y-1 border-t border-[var(--border-hairline)] pt-2.5">
              {(d.conflict_details || []).slice(0, 4).map((c, i) => (
                <div key={i} className="flex items-start gap-2 text-[12px] text-[var(--status-red)]">
                  <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--status-red)]" />
                  <span>{c.desc}</span>
                </div>
              ))}
            </div>
          )}
        </section>

        {/* 第三行：航班波峰曲线 + 住宿水位结构 */}
        <div className="grid gap-4 lg:grid-cols-2">
          {/* 航班波峰面积图 */}
          <section className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                <Plane className="h-4 w-4 text-[var(--accent)]" />
                <span>航班波峰曲线</span>
              </div>
              <div className="inline-flex rounded-[6px] bg-[var(--bg-subtle)] p-0.5 border border-[var(--border-hairline)] text-[11.5px]">
                {[
                  { id: 'all' as const, label: '去返程' },
                  { id: 'arrival' as const, label: '去程' },
                  { id: 'departure' as const, label: '返程' },
                ].map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => setFlightDir(opt.id)}
                    className={cn(
                      'rounded-[4px] px-2 py-0.5 transition-colors cursor-pointer',
                      flightDir === opt.id
                        ? 'bg-[var(--bg-elevated)] font-medium text-[var(--text-primary)] shadow-sm'
                        : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]',
                    )}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>

            {flightData.length === 0 ? (
              <div className="flex h-[220px] items-center justify-center text-[12.5px] text-[var(--text-tertiary)]">
                暂无航班日期分布数据
              </div>
            ) : (
              <div className="h-[220px] w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart data={flightData} margin={{ top: 8, right: 12, left: -16, bottom: 0 }}>
                    <defs>
                      <linearGradient id="gradArr" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="5%" stopColor={CHART_COLORS.blue} stopOpacity={0.32} />
                        <stop offset="95%" stopColor={CHART_COLORS.blue} stopOpacity={0} />
                      </linearGradient>
                      <linearGradient id="gradDep" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="5%" stopColor={CHART_COLORS.violet} stopOpacity={0.32} />
                        <stop offset="95%" stopColor={CHART_COLORS.violet} stopOpacity={0} />
                      </linearGradient>
                    </defs>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--border-hairline)" vertical={false} />
                    <XAxis dataKey="label" tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} />
                    <YAxis tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} allowDecimals={false} />
                    <RechartsTooltip content={<CustomTooltip unit="人次" />} />
                    {flightDir !== 'departure' && (
                      <Area
                        type="monotone"
                        dataKey="去程抵达"
                        stroke={CHART_COLORS.blue}
                        strokeWidth={2}
                        fill="url(#gradArr)"
                      />
                    )}
                    {flightDir !== 'arrival' && (
                      <Area
                        type="monotone"
                        dataKey="返程离港"
                        stroke={CHART_COLORS.violet}
                        strokeWidth={2}
                        fill="url(#gradDep)"
                      />
                    )}
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            )}
          </section>

          {/* 住宿水位结构 Donut + 酒店水位条 */}
          <section className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4">
            <div className="mb-3 flex items-center justify-between">
              <div className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                <Building2 className="h-4 w-4 text-[var(--status-green)]" />
                <span>住宿水位结构</span>
              </div>
              <a href="/" className="text-[12px] text-[var(--accent-text)] hover:underline">
                前往老版排房 ↗
              </a>
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-[160px_1fr] items-center">
              {roomDonut.length === 0 ? (
                <div className="flex h-[150px] items-center justify-center text-[12px] text-[var(--text-tertiary)]">
                  暂无床位数据
                </div>
              ) : (
                <div className="relative h-[156px] w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <PieChart>
                      <Pie
                        data={roomDonut}
                        dataKey="value"
                        nameKey="name"
                        innerRadius={44}
                        outerRadius={68}
                        paddingAngle={2}
                        stroke="none"
                      >
                        {roomDonut.map((entry, idx) => (
                          <Cell key={idx} fill={entry.color} />
                        ))}
                      </Pie>
                      <RechartsTooltip content={<CustomTooltip unit="床晚" />} />
                    </PieChart>
                  </ResponsiveContainer>
                  <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">
                    <span className="text-[16px] font-semibold tabular-nums text-[var(--text-primary)]">
                      {totalRoomBeds}
                    </span>
                    <span className="text-[10.5px] text-[var(--text-tertiary)]">总床晚</span>
                  </div>
                </div>
              )}

              <div className="space-y-3">
                {/* 图例 */}
                <div className="grid grid-cols-2 gap-1.5 text-[11.5px]">
                  {roomDonut.map((seg) => (
                    <div key={seg.name} className="flex items-center justify-between rounded bg-[var(--bg-subtle)] px-2 py-1">
                      <span className="flex items-center gap-1.5 text-[var(--text-secondary)]">
                        <span className="h-2 w-2 rounded-full" style={{ backgroundColor: seg.color }} />
                        <span>{seg.name}</span>
                      </span>
                      <span className="font-medium tabular-nums text-[var(--text-primary)]">{seg.value}</span>
                    </div>
                  ))}
                </div>

                {/* 酒店库存条 */}
                <div className="space-y-2 border-t border-[var(--border-hairline)] pt-2">
                  {(d.hotels || []).map((h) => {
                    const inv = Math.max(1, Number(h.inventory_rooms || h.rooms || 1));
                    const occ = Number(h.occupied_rooms ?? h.rooms ?? 0);
                    const pct = Math.min(100, Math.round((occ / inv) * 100));
                    return (
                      <div key={h.name} className="space-y-1">
                        <div className="flex items-center justify-between text-[12px]">
                          <span className="truncate font-medium text-[var(--text-primary)]">{h.name}</span>
                          <span className="shrink-0 text-[var(--text-secondary)] tabular-nums">
                            {h.guests} 人 · {occ}/{inv} 房
                          </span>
                        </div>
                        <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-hover)]">
                          <div
                            className="h-full rounded-full bg-[var(--status-green)]"
                            style={{ width: `${Math.max(4, pct)}%` }}
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          </section>
        </div>

        {/* 第四行：接送机运力分布 + 部门与饮食忌口 */}
        <div className="grid gap-4 lg:grid-cols-2">
          {/* 接送机运力分布堆叠柱图 */}
          <section className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4">
            <div className="mb-3 flex items-center justify-between">
              <div className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                <Bus className="h-4 w-4 text-[var(--status-green)]" />
                <span>接送机运力分布</span>
              </div>
              <div className="flex items-center gap-2.5 text-[11px] text-[var(--text-tertiary)]">
                <span className="inline-flex items-center gap-1">
                  <span className="h-2 w-2 rounded-full bg-[#10b981]" />已排
                </span>
                <span className="inline-flex items-center gap-1">
                  <span className="h-2 w-2 rounded-full bg-[#8b5cf6]" />待排
                </span>
                <span className="inline-flex items-center gap-1">
                  <span className="h-2 w-2 rounded-full bg-[#f43f5e]" />冲突
                </span>
              </div>
            </div>

            {transferData.length === 0 ? (
              <div className="flex h-[210px] items-center justify-center text-[12.5px] text-[var(--text-tertiary)]">
                暂无接送机排班数据
              </div>
            ) : (
              <div className="h-[210px] w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={transferData} margin={{ top: 8, right: 12, left: -16, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--border-hairline)" vertical={false} />
                    <XAxis dataKey="label" tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} />
                    <YAxis tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} allowDecimals={false} />
                    <RechartsTooltip content={<CustomTooltip unit="人次" />} />
                    <Bar dataKey="已安排" stackId="tf" fill={CHART_COLORS.emerald} radius={[0, 0, 0, 0]} maxBarSize={32} />
                    <Bar dataKey="待派车" stackId="tf" fill={CHART_COLORS.violet} radius={[0, 0, 0, 0]} maxBarSize={32} />
                    <Bar dataKey="冲突超载" stackId="tf" fill={CHART_COLORS.rose} radius={[4, 4, 0, 0]} maxBarSize={32} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            )}
          </section>

          {/* 部门 Top 8 双色堆叠 + 饮食忌口 */}
          <section className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4 flex flex-col justify-between gap-4">
            <div>
              <div className="mb-3 flex items-center justify-between">
                <div className="flex items-center gap-1.5 text-[13.5px] font-semibold">
                  <Users className="h-4 w-4 text-[var(--accent)]" />
                  <span>部门结构 Top 8</span>
                </div>
                <div className="flex items-center gap-2.5 text-[11px] text-[var(--text-tertiary)]">
                  <span className="inline-flex items-center gap-1">
                    <span className="h-2 w-2 rounded-full bg-[#3b82f6]" />嘉宾
                  </span>
                  <span className="inline-flex items-center gap-1">
                    <span className="h-2 w-2 rounded-full bg-[#8b5cf6]" />员工
                  </span>
                </div>
              </div>

              <div className="space-y-2">
                {(d.demographics?.top_depts || []).slice(0, 8).map((dept) => {
                  const staff = Number(dept.staff || 0);
                  const clients = Number(dept.clients ?? Math.max(0, dept.count - staff));
                  const clientW = Math.round((clients / maxDept) * 100);
                  const staffW = Math.round((staff / maxDept) * 100);
                  return (
                    <div key={dept.name} className="space-y-1">
                      <div className="flex items-center justify-between text-[12px]">
                        <span className="truncate text-[var(--text-primary)]">{dept.name}</span>
                        <span className="shrink-0 text-[var(--text-secondary)] tabular-nums">
                          {dept.count} 人
                        </span>
                      </div>
                      <div className="flex h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-hover)]">
                        {clientW > 0 && (
                          <div className="h-full bg-[#3b82f6]" style={{ width: `${clientW}%` }} />
                        )}
                        {staffW > 0 && (
                          <div className="h-full bg-[#8b5cf6]" style={{ width: `${staffW}%` }} />
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>

            {/* 饮食忌口标签 */}
            <div className="border-t border-[var(--border-hairline)] pt-3">
              <div className="mb-2 flex items-center justify-between">
                <span className="inline-flex items-center gap-1.5 text-[12.5px] font-medium text-[var(--text-secondary)]">
                  <Utensils className="h-3.5 w-3.5" />
                  <span>饮食忌口与餐食</span>
                </span>
                <span className="text-[11.5px] text-[var(--text-tertiary)] tabular-nums">
                  待排桌 {kpi.meal_pending_count ?? Math.max(0, kpi.total_guests - kpi.meal_assigned_count)} 人
                </span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {(d.diet_breakdown || []).length > 0 ? (
                  (d.diet_breakdown || []).map((item) => (
                    <Badge key={item.label} tone="neutral">
                      {item.label} · {item.count}
                    </Badge>
                  ))
                ) : (d.diet_summary || []).length > 0 ? (
                  (d.diet_summary || []).map((item) => (
                    <Badge key={item.note} tone="neutral">
                      {item.note} · {item.count}
                    </Badge>
                  ))
                ) : (
                  <span className="text-[12px] text-[var(--text-tertiary)]">暂无特殊忌口</span>
                )}
              </div>
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
