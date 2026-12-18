import * as React from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip as RechartsTooltip,
  XAxis,
  YAxis,
} from 'recharts';
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  Building2,
  Bus,
  Check,
  Loader2,
  Plane,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  SlidersHorizontal,
  Users,
  Utensils,
} from 'lucide-react';
import { getProjectDashboard, type DashboardData } from '../lib/api';
import { cn } from '../lib/utils';
import { Badge, Button, Popover, PopoverContent, PopoverTrigger, SegmentedPills } from './ui/primitives';

export type ProjectSubPage = 'dashboard' | 'master' | 'trips' | 'rooms' | 'transfers' | 'meals' | 'collab';

interface DashboardViewProps {
  projectId: string;
  onNavigatePage: (page: ProjectSubPage) => void;
  onUiContextChange?: (ctx: string) => void;
}

type WidgetId = 'kpi' | 'risks' | 'flights' | 'rooms' | 'transfers' | 'people';
type ChartKind = 'area' | 'bar' | 'line' | 'donut';

interface WidgetPref {
  id: WidgetId;
  label: string;
  enabled: boolean;
  span: 1 | 2;
  chart?: ChartKind;
}

const LAYOUT_KEY = 'zywoo_v2_dashboard_layout_v1';
const KPI_STYLE_KEY = 'zywoo_v2_dashboard_kpi_style';

const DEFAULT_LAYOUT: WidgetPref[] = [
  { id: 'kpi', label: '就绪总览', enabled: true, span: 2 },
  { id: 'risks', label: '风险雷达', enabled: true, span: 2 },
  { id: 'flights', label: '航班波峰', enabled: true, span: 1, chart: 'area' },
  { id: 'rooms', label: '住宿水位', enabled: true, span: 1, chart: 'donut' },
  { id: 'transfers', label: '接送运力', enabled: true, span: 1, chart: 'bar' },
  { id: 'people', label: '部门与餐食', enabled: true, span: 1, chart: 'bar' },
];

// 克制高级低饱和色板（适应纯黑与纸白双主题）
const TONE = {
  primary: 'var(--btn-primary-bg)',
  muted: '#71717a',
  sage: '#34d399',
  sageDeep: '#10b981',
  amber: '#f59e0b',
  rose: '#f43f5e',
  slate: '#52525b',
};

function loadLayout(): WidgetPref[] {
  try {
    const raw = localStorage.getItem(LAYOUT_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed) && parsed.length > 0) {
        const map = new Map(parsed.map((x: WidgetPref) => [x.id, x]));
        const merged: WidgetPref[] = [];
        for (const p of parsed as WidgetPref[]) {
          const def = DEFAULT_LAYOUT.find((d) => d.id === p.id);
          if (def) merged.push({ ...def, ...p });
        }
        for (const def of DEFAULT_LAYOUT) {
          if (!map.has(def.id)) merged.push(def);
        }
        return merged;
      }
    }
  } catch {
    // ignore
  }
  return DEFAULT_LAYOUT;
}

function shortDate(day: string): string {
  return day && day.length >= 10 ? day.slice(5).replace('-', '/') : day;
}

function KpiCard({
  label,
  value,
  unit,
  sub,
  pct,
  styleMode,
  accentColor,
  onClick,
}: {
  label: string;
  value: number;
  unit: string;
  sub: string;
  pct: number;
  styleMode: 'ring' | 'bar';
  accentColor: string;
  onClick?: () => void;
}) {
  const ratio = Math.max(0, Math.min(100, Number(pct) || 0));
  const r = 21;
  const circ = 2 * Math.PI * r;
  const dashOffset = circ * (1 - ratio / 100);

  return (
    <button
      type="button"
      onClick={onClick}
      disabled={!onClick}
      className={cn(
        'flex flex-col justify-between rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4 text-left transition-all duration-150 active:scale-[0.99]',
        onClick ? 'cursor-pointer hover:border-[var(--border-default)] hover:bg-[var(--bg-hover)]' : 'cursor-default',
      )}
    >
      <div className="flex items-start justify-between gap-3 w-full">
        <div className="min-w-0 flex-1">
          <div className="text-[12px] font-medium text-[var(--text-secondary)]">{label}</div>
          <div className="mt-1.5 flex items-baseline gap-1">
            <span className="text-[26px] font-semibold tracking-tight text-[var(--text-primary)] tabular-nums leading-none">
              {value}
            </span>
            <span className="text-[12px] text-[var(--text-tertiary)]">{unit}</span>
          </div>
        </div>

        {styleMode === 'ring' && (
          <div className="relative h-12 w-12 shrink-0">
            <svg viewBox="0 0 52 52" className="h-full w-full -rotate-90">
              <circle cx="26" cy="26" r={r} fill="none" stroke="var(--border-hairline)" strokeWidth="4" />
              <circle
                cx="26"
                cy="26"
                r={r}
                fill="none"
                stroke={accentColor}
                strokeWidth="4"
                strokeLinecap="round"
                strokeDasharray={circ.toFixed(1)}
                strokeDashoffset={dashOffset.toFixed(1)}
              />
            </svg>
            <span className="absolute inset-0 flex items-center justify-center text-[10.5px] font-semibold text-[var(--text-primary)] tabular-nums">
              {Math.round(ratio)}%
            </span>
          </div>
        )}
      </div>

      {styleMode === 'bar' && (
        <div className="mt-3 h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-hover)]">
          <div
            className="h-full rounded-full transition-all duration-300"
            style={{ width: `${Math.max(2, ratio)}%`, backgroundColor: accentColor }}
          />
        </div>
      )}

      <div className="mt-2.5 truncate text-[11.5px] text-[var(--text-tertiary)] tabular-nums w-full" title={sub}>
        {sub}
      </div>
    </button>
  );
}

function ChartTooltipBox({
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
      去程: dir === 'departure' ? 0 : arrMap.get(day) || 0,
      返程: dir === 'arrival' ? 0 : depMap.get(day) || 0,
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
      已排: val.assigned,
      待排: val.pending,
      冲突: val.conflict,
    }));
}

function buildRoomTimelineSeries(d: DashboardData) {
  return (d.room_timeline || []).map((t) => ({
    label: shortDate(t.date),
    已占: Number(t.occupied_beds || 0),
    空余: Number(t.available_beds || 0),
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
    { name: '入住中', value: checkedIn, color: TONE.sage },
    { name: '待入住', value: awaiting, color: '#a1a1aa' },
    { name: '空余床位', value: available, color: '#3f3f46' },
    { name: '预留', value: reserved, color: TONE.amber },
  ].filter((x) => x.value > 0);
}

export function DashboardView({
  projectId,
  onNavigatePage,
  onUiContextChange,
}: DashboardViewProps) {
  const [flightDir, setFlightDir] = React.useState<'all' | 'arrival' | 'departure'>('all');
  const [layout, setLayout] = React.useState<WidgetPref[]>(loadLayout);
  const [kpiStyle, setKpiStyle] = React.useState<'ring' | 'bar'>(() => {
    try {
      return localStorage.getItem(KPI_STYLE_KEY) === 'bar' ? 'bar' : 'ring';
    } catch {
      return 'ring';
    }
  });

  const saveLayout = React.useCallback((next: WidgetPref[]) => {
    setLayout(next);
    try {
      localStorage.setItem(LAYOUT_KEY, JSON.stringify(next));
    } catch {
      // ignore
    }
  }, []);

  const updateWidget = (id: WidgetId, patch: Partial<WidgetPref>) => {
    saveLayout(layout.map((w) => (w.id === id ? { ...w, ...patch } : w)));
  };

  const moveWidget = (id: WidgetId, dir: -1 | 1) => {
    const idx = layout.findIndex((w) => w.id === id);
    const target = idx + dir;
    if (idx < 0 || target < 0 || target >= layout.length) return;
    const next = [...layout];
    const [item] = next.splice(idx, 1);
    next.splice(target, 0, item);
    saveLayout(next);
  };

  const toggleKpiStyle = (next: 'ring' | 'bar') => {
    setKpiStyle(next);
    try {
      localStorage.setItem(KPI_STYLE_KEY, next);
    } catch {
      // ignore
    }
  };

  const query = useQuery({
    queryKey: ['project-dashboard', projectId],
    queryFn: () => getProjectDashboard(projectId),
    staleTime: 20_000,
  });

  React.useEffect(() => {
    if (!onUiContextChange || !query.data) return;
    const k = query.data.kpi;
    onUiContextChange(
      [
        `当前视图：态势总览（${query.data.project_title || projectId}）`,
        `在册 ${k.total_guests} 人（嘉宾 ${k.client_count} / 员工 ${k.staff_count} / VIP ${k.vip_count}）`,
        `行程齐备 ${k.roundtrip_ready_pct ?? k.trip_ready_pct}%（去缺 ${k.missing_trip_count}，返缺 ${k.missing_dep_trip_count ?? 0}）`,
        `分房 ${k.room_assigned_pct}%（已排 ${k.room_assigned_count}，待排 ${k.unassigned_room_count}）`,
        `接送 ${k.transfer_coverage_pct ?? 0}%，待审协同 ${k.pending_collab_count}，冲突 ${k.conflicts_count}`,
      ].join('\n'),
    );
  }, [onUiContextChange, query.data, projectId]);

  if (query.isLoading) {
    return (
      <div className="flex flex-1 items-center justify-center gap-2 text-[13px] text-[var(--text-tertiary)]">
        <Loader2 className="h-4 w-4 animate-spin" />
        <span>正在汇总态势…</span>
      </div>
    );
  }

  if (query.isError || !query.data) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center">
        <div className="text-[13.5px] text-[var(--status-red)]">
          {query.error instanceof Error ? query.error.message : '加载态势失败'}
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
  const roomBars = buildRoomTimelineSeries(d);
  const totalRoomBeds = roomDonut.reduce((acc, cur) => acc + cur.value, 0);
  const maxDept = Math.max(1, ...(d.demographics?.top_depts || []).map((x) => x.count));
  const tripPct = kpi.roundtrip_ready_pct ?? kpi.trip_ready_pct;
  const transferPct =
    kpi.transfer_coverage_pct ?? Math.round((kpi.transfer_assigned_count / Math.max(1, kpi.total_guests)) * 100);
  const totalInvRooms = (d.hotels || []).reduce((s, h) => s + Number(h.inventory_rooms || 0), 0);

  const renderWidget = (w: WidgetPref) => {
    if (w.id === 'kpi') {
      return (
        <div key={w.id} className="lg:col-span-2 space-y-2.5">
          <div className="flex items-center justify-between">
            <span className="text-[12.5px] font-medium text-[var(--text-secondary)]">就绪总览</span>
            <SegmentedPills
              value={kpiStyle}
              onChange={toggleKpiStyle}
              items={[
                { id: 'ring', label: '环形' },
                { id: 'bar', label: '进度' },
              ]}
            />
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <KpiCard
              label="在册人数"
              value={kpi.total_guests}
              unit="人"
              sub={`嘉宾 ${kpi.client_count} · 员工 ${kpi.staff_count} · VIP ${kpi.vip_count}`}
              pct={100}
              styleMode={kpiStyle}
              accentColor={TONE.primary}
              onClick={() => onNavigatePage('master')}
            />
            <KpiCard
              label="行程齐备"
              value={tripPct}
              unit="%"
              sub={`去缺 ${kpi.missing_trip_count} · 返缺 ${kpi.missing_dep_trip_count ?? 0}`}
              pct={tripPct}
              styleMode={kpiStyle}
              accentColor={tripPct >= 95 ? TONE.sage : TONE.amber}
              onClick={() => onNavigatePage('trips')}
            />
            <KpiCard
              label="住宿分房"
              value={kpi.room_assigned_pct}
              unit="%"
              sub={`${kpi.room_assigned_count}/${kpi.needs_room_count ?? kpi.total_guests} 人 · ${totalInvRooms} 房`}
              pct={kpi.room_assigned_pct}
              styleMode={kpiStyle}
              accentColor={kpi.room_assigned_pct >= 95 ? TONE.sage : TONE.primary}
              onClick={() => onNavigatePage('rooms')}
            />
            <KpiCard
              label="接送覆盖"
              value={transferPct}
              unit="%"
              sub={
                kpi.transfer_batch_count
                  ? `${kpi.transfer_assigned_batch_count ?? 0}/${kpi.transfer_batch_count} 批 · 待并 ${kpi.scatter_people_count ?? 0} 人`
                  : `已排 ${kpi.transfer_assigned_count} 人`
              }
              pct={transferPct}
              styleMode={kpiStyle}
              accentColor={transferPct >= 90 ? TONE.sage : TONE.muted}
              onClick={() => onNavigatePage('transfers')}
            />
          </div>
        </div>
      );
    }

    if (w.id === 'risks') {
      return (
        <section
          key={w.id}
          className={cn(
            'rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4',
            w.span === 2 && 'lg:col-span-2',
          )}
        >
          <div className="mb-3 flex items-center justify-between">
            <div className="flex items-center gap-1.5 text-[13px] font-semibold">
              <ShieldAlert className="h-4 w-4 text-[var(--text-secondary)]" />
              <span>风险雷达</span>
            </div>
            {(d.conflict_details || []).length > 0 && (
              <Badge tone="red">{(d.conflict_details || []).length} 告警</Badge>
            )}
          </div>
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
            {[
              { label: '待审协同', count: kpi.pending_collab_count, onClick: () => onNavigatePage('collab') },
              { label: '数据冲突', count: kpi.conflicts_count },
              { label: '缺手机号', count: kpi.missing_phone_count ?? 0, onClick: () => onNavigatePage('master') },
              { label: '多航段待核', count: kpi.multileg_review_count ?? 0, onClick: () => onNavigatePage('trips') },
            ].map((item) => (
              <button
                key={item.label}
                type="button"
                disabled={!item.onClick}
                onClick={item.onClick}
                className={cn(
                  'flex items-center justify-between rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-3.5 py-2.5 text-left transition-all duration-150 active:scale-[0.98]',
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
      );
    }

    if (w.id === 'flights') {
      const kind = w.chart || 'area';
      return (
        <section
          key={w.id}
          className={cn(
            'rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4',
            w.span === 2 && 'lg:col-span-2',
          )}
        >
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-[13px] font-semibold">
              <Plane className="h-3.5 w-3.5 text-[var(--text-secondary)]" />
              <span>航班波峰</span>
            </div>
            <div className="flex items-center gap-2">
              <SegmentedPills
                value={flightDir}
                onChange={setFlightDir}
                items={[
                  { id: 'all', label: '双向' },
                  { id: 'arrival', label: '去程' },
                  { id: 'departure', label: '返程' },
                ]}
              />
              <SegmentedPills
                value={kind}
                onChange={(c) => updateWidget('flights', { chart: c })}
                items={[
                  { id: 'area', label: '面积' },
                  { id: 'bar', label: '柱状' },
                  { id: 'line', label: '折线' },
                ]}
              />
            </div>
          </div>

          {flightData.length === 0 ? (
            <div className="flex h-[220px] items-center justify-center text-[12.5px] text-[var(--text-tertiary)]">
              暂无航班数据
            </div>
          ) : (
            <div className="h-[220px] w-full">
              <ResponsiveContainer width="100%" height="100%">
                {kind === 'bar' ? (
                  <BarChart data={flightData} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--border-hairline)" vertical={false} />
                    <XAxis dataKey="label" tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} />
                    <YAxis tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} allowDecimals={false} />
                    <RechartsTooltip content={<ChartTooltipBox unit="人次" />} />
                    {flightDir !== 'departure' && <Bar dataKey="去程" fill={TONE.primary} radius={[4, 4, 0, 0]} maxBarSize={26} />}
                    {flightDir !== 'arrival' && <Bar dataKey="返程" fill={TONE.muted} radius={[4, 4, 0, 0]} maxBarSize={26} />}
                  </BarChart>
                ) : kind === 'line' ? (
                  <LineChart data={flightData} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--border-hairline)" vertical={false} />
                    <XAxis dataKey="label" tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} />
                    <YAxis tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} allowDecimals={false} />
                    <RechartsTooltip content={<ChartTooltipBox unit="人次" />} />
                    {flightDir !== 'departure' && <Line type="monotone" dataKey="去程" stroke={TONE.primary} strokeWidth={2} dot={{ r: 3 }} />}
                    {flightDir !== 'arrival' && <Line type="monotone" dataKey="返程" stroke={TONE.muted} strokeWidth={2} strokeDasharray="4 4" dot={{ r: 3 }} />}
                  </LineChart>
                ) : (
                  <AreaChart data={flightData} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
                    <defs>
                      <linearGradient id="monoArr" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="5%" stopColor="#a1a1aa" stopOpacity={0.35} />
                        <stop offset="95%" stopColor="#a1a1aa" stopOpacity={0} />
                      </linearGradient>
                      <linearGradient id="monoDep" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="5%" stopColor={TONE.sage} stopOpacity={0.28} />
                        <stop offset="95%" stopColor={TONE.sage} stopOpacity={0} />
                      </linearGradient>
                    </defs>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--border-hairline)" vertical={false} />
                    <XAxis dataKey="label" tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} />
                    <YAxis tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} allowDecimals={false} />
                    <RechartsTooltip content={<ChartTooltipBox unit="人次" />} />
                    {flightDir !== 'departure' && <Area type="monotone" dataKey="去程" stroke={TONE.primary} strokeWidth={2} fill="url(#monoArr)" />}
                    {flightDir !== 'arrival' && <Area type="monotone" dataKey="返程" stroke={TONE.sage} strokeWidth={2} fill="url(#monoDep)" />}
                  </AreaChart>
                )}
              </ResponsiveContainer>
            </div>
          )}
        </section>
      );
    }

    if (w.id === 'rooms') {
      const kind = w.chart || 'donut';
      return (
        <section
          key={w.id}
          className={cn(
            'rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4',
            w.span === 2 && 'lg:col-span-2',
          )}
        >
          <div className="mb-3 flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-[13px] font-semibold">
              <Building2 className="h-3.5 w-3.5 text-[var(--text-secondary)]" />
              <span>住宿水位</span>
            </div>
            <div className="flex items-center gap-2">
              <SegmentedPills
                value={kind}
                onChange={(c) => updateWidget('rooms', { chart: c })}
                items={[
                  { id: 'donut', label: '结构' },
                  { id: 'bar', label: '逐晚' },
                ]}
              />
              <Button size="sm" variant="ghost" onClick={() => onNavigatePage('rooms')}>
                排房
              </Button>
            </div>
          </div>

          {kind === 'bar' ? (
            <div className="h-[210px] w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={roomBars} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="var(--border-hairline)" vertical={false} />
                  <XAxis dataKey="label" tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} />
                  <YAxis tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} allowDecimals={false} />
                  <RechartsTooltip content={<ChartTooltipBox unit="床" />} />
                  <Bar dataKey="已占" stackId="rm" fill={TONE.sage} maxBarSize={28} />
                  <Bar dataKey="空余" stackId="rm" fill="#3f3f46" radius={[4, 4, 0, 0]} maxBarSize={28} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-[152px_1fr] items-center">
              <div className="relative h-[152px] w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <PieChart>
                    <Pie data={roomDonut} dataKey="value" nameKey="name" innerRadius={44} outerRadius={66} paddingAngle={2} stroke="none">
                      {roomDonut.map((entry, idx) => (
                        <Cell key={idx} fill={entry.color} />
                      ))}
                    </Pie>
                    <RechartsTooltip content={<ChartTooltipBox unit="床晚" />} />
                  </PieChart>
                </ResponsiveContainer>
                <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">
                  <span className="text-[16px] font-semibold tabular-nums">{totalRoomBeds}</span>
                  <span className="text-[10.5px] text-[var(--text-tertiary)]">床晚</span>
                </div>
              </div>

              <div className="space-y-3">
                <div className="grid grid-cols-2 gap-1.5 text-[11.5px]">
                  {roomDonut.map((seg) => (
                    <div key={seg.name} className="flex items-center justify-between rounded-[6px] bg-[var(--bg-subtle)] px-2 py-1">
                      <span className="flex items-center gap-1.5 text-[var(--text-secondary)]">
                        <span className="h-2 w-2 rounded-full" style={{ backgroundColor: seg.color }} />
                        <span>{seg.name}</span>
                      </span>
                      <span className="font-medium tabular-nums">{seg.value}</span>
                    </div>
                  ))}
                </div>
                <div className="space-y-2 border-t border-[var(--border-hairline)] pt-2">
                  {(d.hotels || []).map((h) => {
                    const inv = Math.max(1, Number(h.inventory_rooms || h.rooms || 1));
                    const occ = Number(h.occupied_rooms ?? h.rooms ?? 0);
                    const pct = Math.min(100, Math.round((occ / inv) * 100));
                    return (
                      <div key={h.name} className="space-y-1">
                        <div className="flex items-center justify-between text-[12px]">
                          <span className="truncate font-medium">{h.name}</span>
                          <span className="shrink-0 text-[var(--text-secondary)] tabular-nums">
                            {h.guests}人 · {occ}/{inv}房
                          </span>
                        </div>
                        <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-hover)]">
                          <div className="h-full rounded-full bg-[var(--status-green)]" style={{ width: `${Math.max(4, pct)}%` }} />
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          )}
        </section>
      );
    }

    if (w.id === 'transfers') {
      const kind = w.chart || 'bar';
      return (
        <section
          key={w.id}
          className={cn(
            'rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4',
            w.span === 2 && 'lg:col-span-2',
          )}
        >
          <div className="mb-3 flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-[13px] font-semibold">
              <Bus className="h-3.5 w-3.5 text-[var(--text-secondary)]" />
              <span>接送运力</span>
            </div>
            <div className="flex items-center gap-2">
              <SegmentedPills
                value={kind}
                onChange={(c) => updateWidget('transfers', { chart: c })}
                items={[
                  { id: 'bar', label: '柱状' },
                  { id: 'area', label: '曲线' },
                ]}
              />
              <Button size="sm" variant="ghost" onClick={() => onNavigatePage('transfers')}>
                排车
              </Button>
            </div>
          </div>

          {transferData.length === 0 ? (
            <div className="flex h-[200px] items-center justify-center text-[12.5px] text-[var(--text-tertiary)]">
              暂无接送数据
            </div>
          ) : (
            <div className="h-[200px] w-full">
              <ResponsiveContainer width="100%" height="100%">
                {kind === 'area' ? (
                  <AreaChart data={transferData} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--border-hairline)" vertical={false} />
                    <XAxis dataKey="label" tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} />
                    <YAxis tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} allowDecimals={false} />
                    <RechartsTooltip content={<ChartTooltipBox unit="人次" />} />
                    <Area type="monotone" dataKey="已排" stroke={TONE.sage} fill={TONE.sage} fillOpacity={0.16} strokeWidth={2} />
                    <Area type="monotone" dataKey="待排" stroke={TONE.muted} fill={TONE.muted} fillOpacity={0.14} strokeWidth={2} />
                  </AreaChart>
                ) : (
                  <BarChart data={transferData} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--border-hairline)" vertical={false} />
                    <XAxis dataKey="label" tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} />
                    <YAxis tick={{ fill: 'var(--text-tertiary)', fontSize: 11 }} axisLine={false} tickLine={false} allowDecimals={false} />
                    <RechartsTooltip content={<ChartTooltipBox unit="人次" />} />
                    <Bar dataKey="已排" stackId="tf" fill={TONE.sage} maxBarSize={28} />
                    <Bar dataKey="待排" stackId="tf" fill="#52525b" maxBarSize={28} />
                    <Bar dataKey="冲突" stackId="tf" fill={TONE.rose} radius={[4, 4, 0, 0]} maxBarSize={28} />
                  </BarChart>
                )}
              </ResponsiveContainer>
            </div>
          )}
        </section>
      );
    }

    // people
    return (
      <section
        key={w.id}
        className={cn(
          'rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4 flex flex-col justify-between gap-4',
          w.span === 2 && 'lg:col-span-2',
        )}
      >
        <div>
          <div className="mb-3 flex items-center justify-between">
            <div className="flex items-center gap-1.5 text-[13px] font-semibold">
              <Users className="h-3.5 w-3.5 text-[var(--text-secondary)]" />
              <span>部门结构</span>
            </div>
            <div className="flex items-center gap-2.5 text-[11px] text-[var(--text-tertiary)]">
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-[var(--btn-primary-bg)]" />嘉宾
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-[#71717a]" />员工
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
                    <span className="truncate">{dept.name}</span>
                    <span className="shrink-0 text-[var(--text-secondary)] tabular-nums">{dept.count}</span>
                  </div>
                  <div className="flex h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-hover)]">
                    {clientW > 0 && <div className="h-full bg-[var(--btn-primary-bg)]/85" style={{ width: `${clientW}%` }} />}
                    {staffW > 0 && <div className="h-full bg-[#71717a]/70" style={{ width: `${staffW}%` }} />}
                  </div>
                </div>
              );
            })}
          </div>
        </div>

        <div className="border-t border-[var(--border-hairline)] pt-3">
          <div className="mb-2 flex items-center justify-between">
            <span className="inline-flex items-center gap-1.5 text-[12px] font-medium text-[var(--text-secondary)]">
              <Utensils className="h-3.5 w-3.5" />
              <span>忌口与餐食</span>
            </span>
            <Button size="sm" variant="ghost" onClick={() => onNavigatePage('meals')}>
              排桌
            </Button>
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
    );
  };

  return (
    <div className="animate-view-in flex-1 overflow-y-auto px-5 py-5">
      <div className="mx-auto max-w-[1140px] space-y-4">
        {/* 极简页头 */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h1 className="text-[18px] font-semibold tracking-tight text-[var(--text-primary)]">
            {d.project_title || '态势总览'}
          </h1>
          <div className="flex items-center gap-1.5">
            <Popover>
              <PopoverTrigger asChild>
                <Button size="sm" variant="secondary">
                  <SlidersHorizontal className="h-3.5 w-3.5" />
                  <span>布局</span>
                </Button>
              </PopoverTrigger>
              <PopoverContent align="end" className="w-[290px] p-3 space-y-2.5">
                <div className="flex items-center justify-between">
                  <span className="text-[12.5px] font-semibold">自定义大屏卡片</span>
                  <button
                    type="button"
                    onClick={() => saveLayout(DEFAULT_LAYOUT)}
                    className="inline-flex items-center gap-1 text-[11.5px] text-[var(--text-tertiary)] hover:text-[var(--text-primary)] cursor-pointer"
                  >
                    <RotateCcw className="h-3 w-3" />
                    <span>恢复</span>
                  </button>
                </div>
                <div className="space-y-1">
                  {layout.map((w, idx) => (
                    <div
                      key={w.id}
                      className="flex items-center justify-between gap-2 rounded-[6px] px-2 py-1.5 hover:bg-[var(--bg-hover)] text-[12.5px]"
                    >
                      <button
                        type="button"
                        onClick={() => updateWidget(w.id, { enabled: !w.enabled })}
                        className="flex items-center gap-2 min-w-0 flex-1 text-left cursor-pointer"
                      >
                        <span
                          className={cn(
                            'flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-[3px] border',
                            w.enabled
                              ? 'border-[var(--btn-primary-bg)] bg-[var(--btn-primary-bg)] text-[var(--btn-primary-text)]'
                              : 'border-[var(--border-strong)]',
                          )}
                        >
                          {w.enabled && <Check className="h-2.5 w-2.5 stroke-[3]" />}
                        </span>
                        <span className="truncate">{w.label}</span>
                      </button>
                      <div className="flex items-center gap-1 shrink-0">
                        {w.id !== 'kpi' && (
                          <button
                            type="button"
                            onClick={() => updateWidget(w.id, { span: w.span === 2 ? 1 : 2 })}
                            className="rounded px-1.5 py-0.5 text-[11px] text-[var(--text-secondary)] hover:bg-[var(--bg-active)] cursor-pointer"
                          >
                            {w.span === 2 ? '全宽' : '半宽'}
                          </button>
                        )}
                        <button
                          type="button"
                          disabled={idx === 0}
                          onClick={() => moveWidget(w.id, -1)}
                          className="p-0.5 text-[var(--text-tertiary)] hover:text-[var(--text-primary)] disabled:opacity-30 cursor-pointer"
                        >
                          <ArrowUp className="h-3 w-3" />
                        </button>
                        <button
                          type="button"
                          disabled={idx === layout.length - 1}
                          onClick={() => moveWidget(w.id, 1)}
                          className="p-0.5 text-[var(--text-tertiary)] hover:text-[var(--text-primary)] disabled:opacity-30 cursor-pointer"
                        >
                          <ArrowDown className="h-3 w-3" />
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              </PopoverContent>
            </Popover>

            <Button size="sm" variant="ghost" onClick={() => query.refetch()} disabled={query.isFetching}>
              <RefreshCw className={cn('h-3.5 w-3.5', query.isFetching && 'animate-spin')} />
            </Button>
          </div>
        </div>

        {d.warning && (
          <div className="flex items-center gap-2 rounded-[8px] bg-[var(--status-amber-soft)] px-3.5 py-2.5 text-[12.5px] text-[var(--status-amber)]">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>{d.warning}</span>
          </div>
        )}

        <div className="grid gap-4 lg:grid-cols-2">
          {layout.filter((w) => w.enabled).map(renderWidget)}
        </div>
      </div>
    </div>
  );
}
