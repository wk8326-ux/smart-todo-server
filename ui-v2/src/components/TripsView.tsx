import * as React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Download, Loader2, RefreshCw, Search, X } from 'lucide-react';
import {
  exportLogisticsExcelUrl,
  getLogisticsBoard,
  syncTripsFromMaster,
  updateTripCell,
  type AuthSession,
  type LogisticsBoard,
} from '../lib/api';
import { cn } from '../lib/utils';
import { NotionDataGrid, type GridColumnMeta } from './ui/NotionDataGrid';
import { Badge, Button, useToast } from './ui/primitives';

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
    out.push({
      guest_id: g.guest_id,
      name: String(g.name || '').trim(),
      dept: String(g.dept || g.department || '').trim(),
      trip_date: String(tr?.trip_date || fallbackDate || '').trim(),
      transport_no: String(tr?.transport_no || fallbackFlight || '').trim(),
      trip_time: String(tr?.trip_time || fallbackTime || '').trim(),
      route: String(tr?.route || fallbackRoute || '').trim(),
      transfer_status: assignedSet.has(g.guest_id) ? '已排接送' : '待排接送',
      remark: String(tr?.remark || '').trim(),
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

  const rows = React.useMemo(() => buildTripRows(boardQuery.data, dir), [boardQuery.data, dir]);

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
        `当前屏幕可见 ${visibleRows.length} 人${
          names.length > 0 ? `：${names.join('、')}${visibleRows.length > 35 ? ' 等' : ''}` : ''
        }`,
      );
      onUiContextChange(parts.join('\n'));
    },
    [onUiContextChange, dir, search],
  );

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden bg-[var(--bg-canvas)]">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] px-4 py-2.5">
        <div className="inline-flex rounded-[7px] bg-[var(--bg-subtle)] p-0.5 border border-[var(--border-hairline)]">
          {[
            { id: 'arrival' as const, label: '去程抵达' },
            { id: 'departure' as const, label: '返程离港' },
          ].map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setDir(item.id)}
              className={cn(
                'rounded-[5px] px-3 py-1 text-[12.5px] transition-colors cursor-pointer',
                dir === item.id
                  ? 'bg-[var(--bg-elevated)] font-medium text-[var(--text-primary)] shadow-[var(--shadow-sm)]'
                  : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]',
              )}
            >
              {item.label}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-tertiary)]" />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜姓名 / 航班号…"
              className="h-7 w-[170px] rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-input)] pl-7 pr-6 text-[12.5px] text-[var(--text-primary)] placeholder:text-[var(--text-tertiary)] focus:outline-none focus:border-[var(--accent)]"
            />
            {search && (
              <button
                type="button"
                onClick={() => setSearch('')}
                className="absolute right-1.5 top-1/2 -translate-y-1/2 text-[var(--text-tertiary)] hover:text-[var(--text-primary)] cursor-pointer"
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </div>

          {canEdit && (
            <Button size="sm" variant="secondary" onClick={handleSync} disabled={syncing}>
              <RefreshCw className={cn('h-3.5 w-3.5', syncing && 'animate-spin')} />
              <span>从总表同步</span>
            </Button>
          )}

          <a
            href={exportLogisticsExcelUrl(projectId, 'trips')}
            className="inline-flex h-7 items-center gap-1 rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-elevated)] px-2.5 text-[12.5px] font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
          >
            <Download className="h-3.5 w-3.5" />
            <span>导出行程</span>
          </a>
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
    </div>
  );
}
