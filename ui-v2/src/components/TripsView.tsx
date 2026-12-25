import * as React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Download, Loader2, Lock, LockOpen, RefreshCw, Upload, MoreHorizontal } from 'lucide-react';
import {
  exportLogisticsExcelUrl,
  getLogisticsBoard,
  refreshTripSchedules,
  updateTripCell,
  type AuthSession,
  type LogisticsBoard,
} from '../lib/api';
import { detectMultilegTimingIssue, parseTripLegs, type ParsedTripLeg, type RawTripLeg } from '../lib/tripLegs';
import { cn } from '../lib/utils';
import { ImportSheetDialog } from './ImportSheetDialog';
import { NotionDataGrid, type GridColumnMeta } from './ui/NotionDataGrid';
import { Badge, Button, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger, PillSearchInput, UnderlineTabs, useToast } from './ui/primitives';

interface TripRow {
  guest_id: string;
  name: string;
  dept: string;
  trip_date: string;
  transport_no: string;
  trip_time: string;
  route: string;
  transfer_status: string;
  remark: string;
  is_self_travel: boolean;
  is_missing: boolean;
  is_cross_day: boolean;
  legs: ParsedTripLeg[];
  has_multileg: boolean;
  needs_multileg_review: boolean;
  leg_conflict: string;
  leg_warn: string;
  is_locked: boolean;
}

function isSelfTravelText(raw: string): boolean {
  const s = raw.trim();
  return /^(自理|自驾|自行|本地|无需接送|不需接送|打车|地铁|高铁自理|自定)/.test(s);
}

function buildTripRows(board: LogisticsBoard | undefined, dir: 'arrival' | 'departure'): TripRow[] {
  if (!board) return [];
  const guests = Array.isArray(board.guests) ? board.guests : [];
  const trips = Array.isArray(board.trips) ? board.trips : [];
  const tripMap = new Map<string, typeof trips[number]>();
  for (const tr of trips) {
    if (!tr.guest_id) continue;
    if (dir === 'departure' && tr.direction === 'departure') tripMap.set(tr.guest_id, tr);
    if (dir === 'arrival' && tr.direction !== 'departure') tripMap.set(tr.guest_id, tr);
  }

  const assignedSet = new Set(
    dir === 'departure'
      ? board.transfer_assigned_gids?.departure || []
      : board.transfer_assigned_gids?.arrival || [],
  );

  const out: TripRow[] = [];
  for (const g of guests) {
    if (!g.guest_id || (g.status && g.status !== 'active') || g.attendance_status === 'cancelled') continue;
    const tr = tripMap.get(g.guest_id);
    const fallbackDate = dir === 'departure' ? g.dep_date : g.arr_date;
    const fallbackFlight = dir === 'departure' ? g.dep_flight : g.arr_flight;
    const fallbackTime = dir === 'departure' ? g.dep_time : g.arr_time;
    const fallbackRoute = dir === 'departure' ? g.dep_route : g.arr_route;
    const tripDate = String(tr?.trip_date || fallbackDate || '').trim();
    const transportNo = String(tr?.transport_no || fallbackFlight || '').trim();
    const tripTime = String(tr?.trip_time || fallbackTime || '').trim();
    const selfTravel = isSelfTravelText(transportNo) || isSelfTravelText(String(tr?.remark || ''));
    const missing = !selfTravel && (!tripDate || !transportNo);
    const routeStr = String(tr?.route || fallbackRoute || '').trim();
    const rawLegs = (tr as unknown as { legs?: RawTripLeg[] })?.legs;
    const { legs, hasMulti } = parseTripLegs({
      baseDate: tripDate,
      transportNo,
      tripTime,
      route: routeStr,
      direction: dir,
      rawLegs,
    });
    const crossDay = /\+1|次日|\+2/.test(tripTime) || legs.some((l) => l.dayOffset > 0);
    const revState = String((tr as unknown as { review_state?: string })?.review_state || '');
    out.push({
      guest_id: g.guest_id,
      name: String(g.name || '').trim(),
      dept: String(g.dept || g.department || '').trim(),
      trip_date: tripDate,
      transport_no: transportNo,
      trip_time: tripTime,
      route: routeStr,
      transfer_status: selfTravel ? '自理交通' : assignedSet.has(g.guest_id) ? '已排接送' : '待排接送',
      remark: String(tr?.remark || '').trim(),
      is_self_travel: selfTravel,
      is_missing: missing,
      is_cross_day: crossDay,
      legs,
      has_multileg: hasMulti,
      needs_multileg_review: hasMulti && revState !== 'confirmed',
      leg_conflict: (() => {
        const iss = hasMulti ? detectMultilegTimingIssue(legs) : { level: '', message: '' };
        return iss.level === 'conflict' ? iss.message : '';
      })(),
      leg_warn: (() => {
        const iss = hasMulti ? detectMultilegTimingIssue(legs) : { level: '', message: '' };
        return iss.level === 'warn' ? iss.message : '';
      })(),
      is_locked: revState === 'human_edited',
    });
  }
  return out;
}

export function TripsView({
  projectId,
  session,
  initialFilter,
  onUiContextChange,
}: {
  projectId: string;
  session: AuthSession;
  initialFilter?: 'all' | 'missing' | 'self' | 'multileg' | 'conflict' | 'warn' | 'locked';
  onUiContextChange?: (ctx: string) => void;
}) {
  const qc = useQueryClient();
  const { toast } = useToast();
  const [dir, setDir] = React.useState<'arrival' | 'departure'>('arrival');
  const [search, setSearch] = React.useState('');
  const [syncing, setSyncing] = React.useState(false);
  const [importOpen, setImportOpen] = React.useState(false);
  const [quickFilter, setQuickFilter] = React.useState<'all' | 'missing' | 'self' | 'multileg' | 'conflict' | 'warn' | 'locked'>(initialFilter || 'all');

  React.useEffect(() => {
    if (initialFilter) setQuickFilter(initialFilter);
  }, [initialFilter]);

  const canEdit = React.useMemo(() => {
    if (session.is_admin && !session.account?.allowed_hotels?.length) return true;
    const actions = session.capabilities?.actions || [];
    return actions.includes('master.update') || session.account?.permissions?.trips === 'edit';
  }, [session]);

  const boardQuery = useQuery({
    queryKey: ['logistics-board', projectId],
    queryFn: () => getLogisticsBoard(projectId),
    staleTime: 15_000,
  });

  const allRows = React.useMemo(() => buildTripRows(boardQuery.data, dir), [boardQuery.data, dir]);
  const missingCount = React.useMemo(() => allRows.filter((r) => r.is_missing).length, [allRows]);
  const selfCount = React.useMemo(() => allRows.filter((r) => r.is_self_travel).length, [allRows]);
  const multilegCount = React.useMemo(() => allRows.filter((r) => r.has_multileg).length, [allRows]);
  const conflictCount = React.useMemo(() => allRows.filter((r) => Boolean(r.leg_conflict)).length, [allRows]);
  const warnCount = React.useMemo(() => allRows.filter((r) => Boolean(r.leg_warn)).length, [allRows]);
  const lockedCount = React.useMemo(() => allRows.filter((r) => r.is_locked).length, [allRows]);
  const rows = React.useMemo(() => {
    if (quickFilter === 'missing') return allRows.filter((r) => r.is_missing);
    if (quickFilter === 'self') return allRows.filter((r) => r.is_self_travel);
    if (quickFilter === 'multileg') return allRows.filter((r) => r.has_multileg);
    if (quickFilter === 'conflict') return allRows.filter((r) => Boolean(r.leg_conflict));
    if (quickFilter === 'warn') return allRows.filter((r) => Boolean(r.leg_warn));
    if (quickFilter === 'locked') return allRows.filter((r) => r.is_locked);
    return allRows;
  }, [allRows, quickFilter]);

  const patchTripCache = React.useCallback(
    (guestId: string, patch: Record<string, string>): LogisticsBoard | undefined => {
      const boardKey = ['logistics-board', projectId];
      const prevBoard = qc.getQueryData<LogisticsBoard>(boardKey);
      if (!prevBoard) return undefined;
      const trips = [...(prevBoard.trips || [])];
      const idx = trips.findIndex((t) => t.guest_id === guestId && t.direction === dir);
      if (idx >= 0) {
        trips[idx] = { ...trips[idx], ...patch };
      } else {
        trips.push({ guest_id: guestId, direction: dir, ...patch });
      }
      qc.setQueryData<LogisticsBoard>(boardKey, { ...prevBoard, trips });
      return prevBoard;
    },
    [qc, projectId, dir],
  );

  const commitField = React.useCallback(
    async (row: TripRow, field: string, value: string) => {
      const boardKey = ['logistics-board', projectId];
      const prevBoard = patchTripCache(row.guest_id, { [field]: value });
      try {
        const res = await updateTripCell(projectId, {
          guest_id: row.guest_id,
          direction: dir,
          [field]: value,
        });
        if (res.needs_review && prevBoard) {
          qc.setQueryData(boardKey, prevBoard);
        }
        toast(res.needs_review ? '已提交协同审批' : '行程已更新', 'success');
        qc.invalidateQueries({ queryKey: boardKey });
        qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
      } catch (err) {
        if (prevBoard) qc.setQueryData(boardKey, prevBoard);
        toast(err instanceof Error ? err.message : '更新失败', 'error');
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [projectId, dir, patchTripCache],
  );

  const toggleLock = React.useCallback(
    async (row: TripRow) => {
      if (!canEdit) return;
      const nextState = row.is_locked ? 'confirmed' : 'human_edited';
      const boardKey = ['logistics-board', projectId];
      const prevBoard = patchTripCache(row.guest_id, { review_state: nextState });
      try {
        await updateTripCell(projectId, {
          guest_id: row.guest_id,
          direction: dir,
          review_state: nextState,
        });
        toast(row.is_locked ? `已解锁「${row.name}」，同步时将自动更新` : `已锁定「${row.name}」，同步时跳过覆盖`, 'success');
        qc.invalidateQueries({ queryKey: boardKey });
      } catch (err) {
        if (prevBoard) qc.setQueryData(boardKey, prevBoard);
        toast(err instanceof Error ? err.message : '操作失败', 'error');
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [projectId, dir, canEdit, patchTripCache],
  );

  const handleSync = async () => {
    setSyncing(true);
    try {
      const res = await refreshTripSchedules(projectId);
      if (res.workerError) {
        toast(`${res.summary}（部分查询异常：${res.workerError}）`, 'error');
      } else {
        toast(res.summary, 'success');
      }
      qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
      qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
    } catch (err) {
      toast(err instanceof Error ? err.message : '刷新时刻失败', 'error');
    } finally {
      setSyncing(false);
    }
  };

  const columns = React.useMemo<GridColumnMeta<TripRow>[]>(
    () => [
      {
        key: 'name',
        label: '姓名',
        width: 120,
        stickyLeft: true,
        getValue: (r) => r.name,
        renderCell: (r) => (
          <div className="group/name flex items-center gap-1.5 min-w-0">
            {r.is_locked && (
              <button
                type="button"
                disabled={!canEdit}
                onClick={(e) => {
                  e.stopPropagation();
                  void toggleLock(r);
                }}
                title={canEdit ? '已人工锁定（同步时跳过覆盖），点击解锁' : '已人工锁定（同步时跳过覆盖）'}
                className={cn(
                  'inline-flex h-4 w-4 shrink-0 items-center justify-center rounded text-amber-500/90 transition-colors',
                  canEdit ? 'hover:bg-amber-500/15 hover:text-amber-400 cursor-pointer' : 'cursor-default',
                )}
              >
                <Lock className="h-3 w-3" />
              </button>
            )}
            <span className="truncate">{r.name}</span>
            {!r.is_locked && canEdit && (
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  void toggleLock(r);
                }}
                title="锁定此行（防止同步覆盖）"
                className="ml-auto inline-flex h-4 w-4 shrink-0 items-center justify-center rounded text-[var(--text-tertiary)] opacity-0 transition-opacity group-hover/name:opacity-70 hover:!opacity-100 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
              >
                <LockOpen className="h-3 w-3" />
              </button>
            )}
          </div>
        ),
      },
      { key: 'dept', label: '部门', width: 132, getValue: (r) => r.dept },
      {
        key: 'trip_date',
        label: dir === 'departure' ? '返程日期' : '去程日期',
        width: 128,
        tabular: true,
        multiline: true,
        editable: true,
        getValue: (r) => (r.has_multileg ? r.legs.map((l) => l.date || r.trip_date).join(' / ') : r.trip_date),
        renderCell: (r) => {
          if (r.has_multileg) {
            return (
              <div className="flex flex-col gap-0.5 py-0.5 leading-tight">
                {r.legs.map((lg, idx) => (
                  <div
                    key={idx}
                    className={cn(
                      'flex items-center gap-1 text-[12px]',
                      lg.isPrimary ? 'font-medium text-[var(--text-primary)]' : 'text-[var(--text-tertiary)]',
                    )}
                  >
                    <span>{lg.date || '—'}</span>
                    {lg.dayOffset > 0 && (
                      <span className="rounded bg-amber-500/15 px-1 text-[10px] font-semibold text-amber-500">
                        +{lg.dayOffset}
                      </span>
                    )}
                  </div>
                ))}
              </div>
            );
          }
          const lg0 = r.legs[0];
          return (
            <span className="inline-flex items-center gap-1">
              <span>{lg0?.date || r.trip_date || '—'}</span>
              {lg0 && lg0.dayOffset > 0 && (
                <span className="rounded bg-amber-500/15 px-1 text-[10px] font-semibold text-amber-500">
                  +{lg0.dayOffset}
                </span>
              )}
            </span>
          );
        },
        onCommitEdit: (r, v) => commitField(r, 'trip_date', v),
      },
      {
        key: 'transport_no',
        label: '航班 / 车次',
        width: 132,
        tabular: true,
        multiline: true,
        editable: true,
        getValue: (r) => r.transport_no,
        renderCell: (r, v) => {
          if (r.has_multileg) {
            return (
              <div className="flex flex-col gap-0.5 py-0.5 leading-tight">
                {r.legs.map((lg, idx) => (
                  <div
                    key={idx}
                    className={cn(
                      'flex items-center gap-1 font-mono text-[12px]',
                      lg.isPrimary ? 'font-semibold text-[var(--text-primary)]' : 'text-[var(--text-tertiary)]',
                    )}
                  >
                    <span>{lg.code || '—'}</span>
                    {!lg.isPrimary && (
                      <span className="rounded bg-[var(--bg-hover)] px-1 font-sans text-[9.5px] text-[var(--text-tertiary)]">
                        转
                      </span>
                    )}
                  </div>
                ))}
              </div>
            );
          }
          return v ? (
            <span className="font-mono font-medium">{v}</span>
          ) : (
            <span className="text-[var(--status-amber)] text-[12px]">待补</span>
          );
        },
        onCommitEdit: (r, v) => commitField(r, 'transport_no', v),
      },
      {
        key: 'trip_time',
        label: '时刻',
        width: 136,
        tabular: true,
        multiline: true,
        editable: true,
        getValue: (r) => r.trip_time,
        renderCell: (r, v) => {
          if (r.has_multileg) {
            return (
              <div className="flex flex-col gap-0.5 py-0.5 leading-tight" title={r.leg_conflict || r.leg_warn || undefined}>
                {r.legs.map((lg, idx) => (
                  <div
                    key={idx}
                    className={cn(
                      'flex items-center gap-1 text-[12px]',
                      r.leg_conflict
                        ? 'font-medium text-[var(--status-red)]'
                        : r.leg_warn
                          ? 'font-medium text-[var(--status-amber)]'
                          : lg.isPrimary
                            ? 'font-medium text-[var(--text-primary)]'
                            : 'text-[var(--text-tertiary)]',
                    )}
                  >
                    <span>{lg.time || '—'}</span>
                    {idx === 0 && r.leg_conflict && (
                      <span className="rounded bg-rose-500/15 px-1 text-[9.5px] font-semibold text-rose-500">冲突</span>
                    )}
                    {idx === 0 && !r.leg_conflict && r.leg_warn && (
                      <span className="rounded bg-amber-500/15 px-1 text-[9.5px] font-semibold text-amber-500">提醒</span>
                    )}
                  </div>
                ))}
              </div>
            );
          }
          return <span>{v || '—'}</span>;
        },
        onCommitEdit: (r, v) => commitField(r, 'trip_time', v),
      },
      {
        key: 'route',
        label: '航段 / 站点',
        width: 205,
        multiline: true,
        editable: true,
        getValue: (r) => r.route,
        renderCell: (r, v) => {
          if (r.has_multileg) {
            return (
              <div className="flex flex-col gap-0.5 py-0.5 leading-tight">
                {r.legs.map((lg, idx) => (
                  <div
                    key={idx}
                    className={cn(
                      'truncate text-[12px]',
                      lg.isPrimary ? 'font-medium text-[var(--text-primary)]' : 'text-[var(--text-tertiary)]',
                    )}
                    title={lg.route}
                  >
                    {lg.route || '—'}
                  </div>
                ))}
              </div>
            );
          }
          return <span className="truncate">{v || '—'}</span>;
        },
        onCommitEdit: (r, v) => commitField(r, 'route', v),
      },
      {
        key: 'transfer_status',
        label: '接送状态',
        width: 100,
        getValue: (r) => r.transfer_status,
        renderCell: (_r, v) => <Badge tone={v === '已排接送' ? 'green' : 'neutral'}>{v}</Badge>,
      },
      {
        key: 'remark',
        label: '行程备注',
        width: 210,
        editable: true,
        getValue: (r) => r.remark,
        onCommitEdit: (r, v) => commitField(r, 'remark', v),
      },
    ],
    [dir, commitField, canEdit, toggleLock],
  );

  const handleGridVisibleChange = React.useCallback(
    ({ visibleRows, activeFilters }: { visibleRows: TripRow[]; activeFilters: string[] }) => {
      if (!onUiContextChange) return;
      const parts = [`当前页面：行程航班`, `方向：${dir === 'departure' ? '返程离港' : '去程抵达'}`];
      if (search.trim()) parts.push(`搜索词：「${search.trim()}」`);
      if (activeFilters.length > 0) parts.push(`列筛选：${activeFilters.join('；')}`);
      const names = visibleRows.slice(0, 35).map((r) => `${r.name}(${r.transport_no || '待补'})`);
      parts.push(
        `当前视图结果 ${visibleRows.length} 人${
          names.length > 0 ? `：${names.join('、')}${visibleRows.length > 35 ? ' 等' : ''}` : ''
        }`,
      );
      onUiContextChange(parts.join('\n'));
    },
    [onUiContextChange, dir, search],
  );

  return (
    <div className="animate-view-in flex min-h-0 flex-1 flex-col overflow-hidden bg-[var(--bg-canvas)]">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] px-4 py-2">
        <div className="flex flex-wrap items-center gap-3">
          {/* 视图切换：底线标签 */}
          <UnderlineTabs
            value={dir}
            onChange={setDir}
            items={[
              { id: 'arrival', label: '去程' },
              { id: 'departure', label: '返程' },
            ]}
          />

          <span className="h-4 w-px bg-[var(--border-hairline)]" />

          {/* 标签筛选：靠左侧 */}
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => setQuickFilter(quickFilter === 'missing' ? 'all' : 'missing')}
              className={cn(
                'inline-flex h-6 items-center gap-1 rounded-full border px-2.5 text-[11.5px] font-medium transition-colors cursor-pointer tabular-nums',
                quickFilter === 'missing'
                  ? 'border-[var(--status-amber)] bg-[var(--status-amber-soft)] text-[var(--status-amber)]'
                  : 'border-[var(--border-hairline)] bg-[var(--bg-subtle)] text-[var(--text-secondary)] hover:border-[var(--border-default)] hover:text-[var(--text-primary)]',
              )}
            >
              <span>缺失行程</span>
              <span>{missingCount}</span>
            </button>
            {selfCount > 0 && (
              <button
                type="button"
                onClick={() => setQuickFilter(quickFilter === 'self' ? 'all' : 'self')}
                className={cn(
                  'inline-flex h-6 items-center gap-1 rounded-full border px-2.5 text-[11.5px] font-medium transition-colors cursor-pointer tabular-nums',
                  quickFilter === 'self'
                    ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)]'
                    : 'border-[var(--border-hairline)] bg-[var(--bg-subtle)] text-[var(--text-secondary)] hover:border-[var(--border-default)] hover:text-[var(--text-primary)]',
                )}
              >
                <span>自理</span>
                <span>{selfCount}</span>
              </button>
            )}
            {multilegCount > 0 && (
              <button
                type="button"
                onClick={() => setQuickFilter(quickFilter === 'multileg' ? 'all' : 'multileg')}
                className={cn(
                  'inline-flex h-6 items-center gap-1 rounded-full border px-2.5 text-[11.5px] font-medium transition-colors cursor-pointer tabular-nums',
                  quickFilter === 'multileg'
                    ? 'border-sky-400 bg-sky-500/15 text-sky-500 dark:text-sky-300'
                    : 'border-[var(--border-hairline)] bg-[var(--bg-subtle)] text-[var(--text-secondary)] hover:border-[var(--border-default)] hover:text-[var(--text-primary)]',
                )}
              >
                <span>多航段</span>
                <span>{multilegCount}</span>
              </button>
            )}
            {conflictCount > 0 && (
              <button
                type="button"
                onClick={() => setQuickFilter(quickFilter === 'conflict' ? 'all' : 'conflict')}
                className={cn(
                  'inline-flex h-6 items-center gap-1 rounded-full border px-2.5 text-[11.5px] font-medium transition-colors cursor-pointer tabular-nums',
                  quickFilter === 'conflict'
                    ? 'border-rose-500 bg-rose-500/15 text-rose-500'
                    : 'border-rose-500/35 bg-rose-500/10 text-rose-500 hover:bg-rose-500/15',
                )}
              >
                <span>联程冲突</span>
                <span>{conflictCount}</span>
              </button>
            )}
            {warnCount > 0 && (
              <button
                type="button"
                onClick={() => setQuickFilter(quickFilter === 'warn' ? 'all' : 'warn')}
                className={cn(
                  'inline-flex h-6 items-center gap-1 rounded-full border px-2.5 text-[11.5px] font-medium transition-colors cursor-pointer tabular-nums',
                  quickFilter === 'warn'
                    ? 'border-amber-500 bg-amber-500/15 text-amber-500'
                    : 'border-amber-500/35 bg-amber-500/10 text-amber-500 hover:bg-amber-500/15',
                )}
              >
                <span>换乘提醒</span>
                <span>{warnCount}</span>
              </button>
            )}
            {lockedCount > 0 && (
              <button
                type="button"
                onClick={() => setQuickFilter(quickFilter === 'locked' ? 'all' : 'locked')}
                className={cn(
                  'inline-flex h-6 items-center gap-1 rounded-full border px-2.5 text-[11.5px] font-medium transition-colors cursor-pointer tabular-nums',
                  quickFilter === 'locked'
                    ? 'border-[var(--border-strong)] bg-[var(--bg-active)] text-[var(--text-primary)]'
                    : 'border-[var(--border-subtle)] bg-transparent text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]',
                )}
                title="查看已人工锁定（同步跳过覆盖）的行程"
              >
                <Lock className="h-3 w-3 text-amber-500/90" />
                <span>已锁定</span>
                <span>{lockedCount}</span>
              </button>
            )}
          </div>
        </div>

        {/* 右侧操作：搜索 + 同步 + ···（导入 / 导出） */}
        <div className="flex flex-wrap items-center gap-1.5">
          <PillSearchInput value={search} onChange={setSearch} placeholder="搜姓名 / 航班号…" className="w-[175px]" />

          {canEdit && (
            <Button size="sm" variant="secondary" onClick={handleSync} disabled={syncing} title="从航班 / 12306 服务拉取并校准时刻与航段">
              <RefreshCw className={cn('h-3.5 w-3.5', syncing && 'animate-spin')} />
              <span>刷新时刻</span>
            </Button>
          )}

          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button size="icon" variant="ghost" title="导入 / 导出">
                <MoreHorizontal className="h-4 w-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-[152px]">
              {canEdit && (
                <DropdownMenuItem onSelect={() => setImportOpen(true)}>
                  <Upload className="h-3.5 w-3.5 opacity-75" />
                  <span>导入</span>
                </DropdownMenuItem>
              )}
              <DropdownMenuItem onSelect={() => { window.location.href = exportLogisticsExcelUrl(projectId, 'trips'); }}>
                  <Download className="h-3.5 w-3.5 opacity-75" />
                  <span>导出</span>
                </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>

      {boardQuery.isLoading ? (
        <div className="flex flex-1 items-center justify-center gap-2 text-[13px] text-[var(--text-tertiary)]">
          <Loader2 className="h-4 w-4 animate-spin" />
          <span>正在加载行程航班…</span>
        </div>
      ) : (
        <NotionDataGrid
          data={rows}
          columns={columns}
          getRowId={(r) => `${dir}_${r.guest_id}`}
          globalSearch={search}
          canEdit={canEdit}
          onVisibleStateChange={handleGridVisibleChange}
          emptyText="暂无行程数据"
        />
      )}
      <ImportSheetDialog
        open={importOpen}
        onOpenChange={setImportOpen}
        projectId={projectId}
        module="trips"
        onImported={() => {
          qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
          qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
        }}
      />
    </div>
  );
}
