import * as React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Download, Loader2, RefreshCw, Upload, MoreHorizontal } from 'lucide-react';
import {
  exportLogisticsExcelUrl,
  getLogisticsBoard,
  syncTripsFromMaster,
  updateTripCell,
  type AuthSession,
  type LogisticsBoard,
} from '../lib/api';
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
    const crossDay = /\+1|次日|\+2/.test(tripTime);
    out.push({
      guest_id: g.guest_id,
      name: String(g.name || '').trim(),
      dept: String(g.dept || g.department || '').trim(),
      trip_date: tripDate,
      transport_no: transportNo,
      trip_time: tripTime,
      route: String(tr?.route || fallbackRoute || '').trim(),
      transfer_status: selfTravel ? '自理交通' : assignedSet.has(g.guest_id) ? '已排接送' : '待排接送',
      remark: String(tr?.remark || '').trim(),
      is_self_travel: selfTravel,
      is_missing: missing,
      is_cross_day: crossDay,
    });
  }
  return out;
}

export function TripsView({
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
  const [dir, setDir] = React.useState<'arrival' | 'departure'>('arrival');
  const [search, setSearch] = React.useState('');
  const [syncing, setSyncing] = React.useState(false);
  const [importOpen, setImportOpen] = React.useState(false);
  const [quickFilter, setQuickFilter] = React.useState<'all' | 'missing' | 'self'>('all');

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
  const rows = React.useMemo(() => {
    if (quickFilter === 'missing') return allRows.filter((r) => r.is_missing);
    if (quickFilter === 'self') return allRows.filter((r) => r.is_self_travel);
    return allRows;
  }, [allRows, quickFilter]);

  const commitField = React.useCallback(
    async (row: TripRow, field: string, value: string) => {
      try {
        const res = await updateTripCell(projectId, {
          guest_id: row.guest_id,
          direction: dir,
          [field]: value,
        });
        toast(res.needs_review ? '已提交协同审批' : '行程已更新', 'success');
        qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
        qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
      } catch (err) {
        toast(err instanceof Error ? err.message : '更新失败', 'error');
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [projectId, dir],
  );

  const handleSync = async () => {
    setSyncing(true);
    try {
      await syncTripsFromMaster(projectId);
      toast('已从总表同步最新行程', 'success');
      qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
    } catch (err) {
      toast(err instanceof Error ? err.message : '同步失败', 'error');
    } finally {
      setSyncing(false);
    }
  };

  const columns = React.useMemo<GridColumnMeta<TripRow>[]>(
    () => [
      { key: 'name', label: '姓名', width: 110, stickyLeft: true, getValue: (r) => r.name },
      { key: 'dept', label: '部门', width: 132, getValue: (r) => r.dept },
      {
        key: 'trip_date',
        label: dir === 'departure' ? '返程日期' : '去程日期',
        width: 118,
        tabular: true,
        editable: true,
        getValue: (r) => r.trip_date,
        onCommitEdit: (r, v) => commitField(r, 'trip_date', v),
      },
      {
        key: 'transport_no',
        label: '航班 / 车次',
        width: 126,
        tabular: true,
        editable: true,
        getValue: (r) => r.transport_no,
        renderCell: (_r, v) =>
          v ? (
            <span className="font-mono font-medium">{v}</span>
          ) : (
            <span className="text-[var(--status-amber)] text-[12px]">待补</span>
          ),
        onCommitEdit: (r, v) => commitField(r, 'transport_no', v),
      },
      {
        key: 'trip_time',
        label: '时刻',
        width: 136,
        tabular: true,
        editable: true,
        getValue: (r) => r.trip_time,
        onCommitEdit: (r, v) => commitField(r, 'trip_time', v),
      },
      {
        key: 'route',
        label: '航段 / 站点',
        width: 190,
        editable: true,
        getValue: (r) => r.route,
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
    [dir, commitField],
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
          </div>
        </div>

        {/* 右侧操作：搜索 + 同步 + ···（导入 / 导出） */}
        <div className="flex flex-wrap items-center gap-1.5">
          <PillSearchInput value={search} onChange={setSearch} placeholder="搜姓名 / 航班号…" className="w-[175px]" />

          {canEdit && (
            <Button size="sm" variant="secondary" onClick={handleSync} disabled={syncing} title="同步航班/车次实时信息">
              <RefreshCw className={cn('h-3.5 w-3.5', syncing && 'animate-spin')} />
              <span>同步</span>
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
