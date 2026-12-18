import * as React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Bus,
  Check,
  Copy,
  Download,
  Loader2,
  Plus,
  RefreshCw,
  Trash2,
} from 'lucide-react';
import {
  exportLogisticsExcelUrl,
  getLogisticsBoard,
  logisticsTransferAction,
  type AuthSession,
  type GuestRecord,
  type LogisticsBoard,
} from '../lib/api';
import { cn, copyToClipboard } from '../lib/utils';
import {
  Badge,
  Button,
  Dialog,
  DialogContent,
  Input,
  PillSearchInput,
  SegmentedPills,
  useToast,
} from './ui/primitives';

interface TransferBlock {
  blockId: string;
  date: string;
  direction: 'arrival' | 'departure';
  code: string;
  time: string;
  station: string;
  guests: GuestRecord[];
  plan?: NonNullable<LogisticsBoard['transfer_plans']>[string];
}

function buildTransferBlocks(board: LogisticsBoard | undefined, dir: 'arrival' | 'departure'): TransferBlock[] {
  if (!board) return [];
  const guestMap = new Map<string, GuestRecord>();
  for (const g of board.guests || []) {
    if (g.guest_id && (!g.status || g.status === 'active') && g.attendance_status !== 'cancelled') {
      guestMap.set(g.guest_id, g);
    }
  }

  const tripByGuest = new Map<string, LogisticsBoard['trips'][number]>();
  for (const tr of board.trips || []) {
    if (!tr.guest_id) continue;
    if (dir === 'departure' && tr.direction === 'departure') tripByGuest.set(tr.guest_id, tr);
    if (dir === 'arrival' && tr.direction !== 'departure') tripByGuest.set(tr.guest_id, tr);
  }

  const grouped = new Map<string, TransferBlock>();
  for (const g of guestMap.values()) {
    const tr = tripByGuest.get(g.guest_id);
    const date = String(tr?.trip_date || (dir === 'departure' ? g.dep_date : g.arr_date) || '待定日期').trim();
    const code = String(tr?.transport_no || (dir === 'departure' ? g.dep_flight : g.arr_flight) || '').trim().toUpperCase();
    if (!code) continue;
    const time = String(tr?.trip_time || (dir === 'departure' ? g.dep_time : g.arr_time) || '').trim();
    const station = String(tr?.terminal || tr?.route || (dir === 'departure' ? g.dep_route : g.arr_route) || '').trim();
    const blockId = `${date}|${dir}|${station || '默认'}|${code}`;
    // 兼容按 (date, dir, code) 匹配已保存的 transfer_plans
    let matchedPlan = board.transfer_plans?.[blockId];
    if (!matchedPlan && board.transfer_plans) {
      for (const [k, v] of Object.entries(board.transfer_plans)) {
        const parts = k.split('|');
        if (parts.length >= 4 && parts[0] === date && parts[1] === dir && parts[3] === code) {
          matchedPlan = v;
          break;
        }
      }
    }
    const existing = grouped.get(blockId);
    if (existing) {
      existing.guests.push(g);
    } else {
      grouped.set(blockId, {
        blockId,
        date,
        direction: dir,
        code,
        time,
        station,
        guests: [g],
        plan: matchedPlan,
      });
    }
  }

  return Array.from(grouped.values()).sort((a, b) =>
    `${a.date}_${a.time}_${a.code}`.localeCompare(`${b.date}_${b.time}_${b.code}`),
  );
}

export function TransfersView({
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
  const [editingBlock, setEditingBlock] = React.useState<TransferBlock | null>(null);
  const [fleetOpen, setFleetOpen] = React.useState(false);

  // 派车编辑草稿
  const [planMode, setPlanMode] = React.useState<'bus' | 'car' | 'self' | 'host'>('bus');
  const [planBusIds, setPlanBusIds] = React.useState<string[]>([]);
  const [planDepartTime, setPlanDepartTime] = React.useState('');
  const [planLeader, setPlanLeader] = React.useState('');
  const [planNote, setPlanNote] = React.useState('');
  const [saving, setSaving] = React.useState(false);

  // 新增车辆表单
  const [vehName, setVehName] = React.useState('');
  const [vehSeats, setVehSeats] = React.useState('45');
  const [vehDriver, setVehDriver] = React.useState('');
  const [vehPhone, setVehPhone] = React.useState('');

  const canEdit = React.useMemo(() => {
    if (session.is_admin) return true;
    const acts = session.capabilities?.actions || [];
    return acts.includes('transfers.edit') || session.account?.permissions?.transfers === 'edit';
  }, [session]);

  const boardQuery = useQuery({
    queryKey: ['logistics-board', projectId],
    queryFn: () => getLogisticsBoard(projectId),
    staleTime: 15_000,
  });

  const board = boardQuery.data;
  const fleet = board?.transfer_fleet || [];
  const fleetMap = React.useMemo(() => new Map(fleet.map((v) => [v.id, v])), [fleet]);

  const allBlocks = React.useMemo(() => buildTransferBlocks(board, dir), [board, dir]);
  const visibleBlocks = React.useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return allBlocks;
    return allBlocks.filter(
      (b) =>
        b.code.toLowerCase().includes(q) ||
        b.date.includes(q) ||
        b.guests.some((g) => g.name.toLowerCase().includes(q)),
    );
  }, [allBlocks, search]);

  React.useEffect(() => {
    if (!onUiContextChange || !board) return;
    const assigned = visibleBlocks.filter((b) => Boolean(b.plan)).length;
    onUiContextChange(
      [
        `当前视图：接送排车（${dir === 'departure' ? '送机/送站' : '接机/接站'}）`,
        `波次共 ${visibleBlocks.length} 批（已安排 ${assigned} 批，待安排 ${visibleBlocks.length - assigned} 批）`,
        `车队车辆 ${fleet.length} 台`,
      ].join('\n'),
    );
  }, [onUiContextChange, board, dir, visibleBlocks, fleet.length]);

  const openPlanEditor = (b: TransferBlock) => {
    setEditingBlock(b);
    setPlanMode((b.plan?.mode as 'bus' | 'car' | 'self' | 'host') || 'bus');
    setPlanBusIds(b.plan?.bus_ids || []);
    setPlanDepartTime(b.plan?.depart_time || '');
    setPlanLeader(b.plan?.leader || '');
    setPlanNote(b.plan?.note || '');
  };

  const handleSavePlan = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editingBlock) return;
    setSaving(true);
    try {
      await logisticsTransferAction(projectId, 'save_block_plan', {
        block_id: editingBlock.blockId,
        mode: planMode,
        bus_ids: planBusIds,
        depart_time: planDepartTime.trim(),
        leader: planLeader.trim(),
        note: planNote.trim(),
      });
      toast('已保存接送安排', 'success');
      setEditingBlock(null);
      qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
      qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
    } catch (err) {
      toast(err instanceof Error ? err.message : '保存失败', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleAddVehicle = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!vehName.trim()) return;
    try {
      await logisticsTransferAction(projectId, 'add_vehicle', {
        name: vehName.trim(),
        seats: Number(vehSeats || 45),
        driver: vehDriver.trim(),
        phone: vehPhone.trim(),
      });
      toast('已添加车辆', 'success');
      setVehName('');
      setVehDriver('');
      setVehPhone('');
      qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
    } catch (err) {
      toast(err instanceof Error ? err.message : '添加失败', 'error');
    }
  };

  const handleDeleteVehicle = async (id: string) => {
    try {
      await logisticsTransferAction(projectId, 'delete_vehicle', { id });
      toast('已删除车辆', 'success');
      qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
    } catch (err) {
      toast(err instanceof Error ? err.message : '删除失败', 'error');
    }
  };

  const handleCopyWechat = async () => {
    const lines = [`【${dir === 'departure' ? '送机/送站' : '接机/接站'}派车单】`];
    for (const b of visibleBlocks) {
      const busNames = (b.plan?.bus_ids || []).map((id) => fleetMap.get(id)?.name || id).join('、');
      const modeLbl =
        b.plan?.mode === 'car'
          ? '专车'
          : b.plan?.mode === 'self'
            ? '自行前往'
            : b.plan?.mode === 'host'
              ? '邀请人对接'
              : busNames || '待排车';
      lines.push(
        `\n${b.date} ${b.time || ''} · ${b.code}（${b.guests.length}人）｜${modeLbl}${
          b.plan?.leader ? ` · 带队：${b.plan.leader}` : ''
        }\n名单：${b.guests.map((g) => g.name).join('、')}`,
      );
    }
    const ok = await copyToClipboard(lines.join('\n'));
    if (ok) toast('已复制微信派车单文本', 'success');
  };

  if (boardQuery.isLoading) {
    return (
      <div className="flex flex-1 items-center justify-center gap-2 text-[13px] text-[var(--text-tertiary)]">
        <Loader2 className="h-4 w-4 animate-spin" />
        <span>正在加载接送排车…</span>
      </div>
    );
  }

  return (
    <div className="animate-view-in flex min-h-0 flex-1 flex-col overflow-hidden bg-[var(--bg-canvas)]">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] px-4 py-2.5">
        <SegmentedPills
          value={dir}
          onChange={setDir}
          items={[
            { id: 'arrival', label: '接机 / 接站' },
            { id: 'departure', label: '送机 / 送站' },
          ]}
        />

        <div className="flex flex-wrap items-center gap-1.5">
          <PillSearchInput value={search} onChange={setSearch} placeholder="搜航班 / 姓名…" className="w-[165px]" />

          <Button size="sm" variant="secondary" onClick={() => setFleetOpen(true)}>
            <Bus className="h-3.5 w-3.5" />
            <span>车队 ({fleet.length})</span>
          </Button>

          <Button size="sm" variant="secondary" onClick={handleCopyWechat}>
            <Copy className="h-3.5 w-3.5" />
            <span>派车单</span>
          </Button>

          <a
            href={exportLogisticsExcelUrl(projectId, 'transfers')}
            className="inline-flex h-7 items-center gap-1 rounded-full border border-[var(--border-default)] bg-[var(--bg-elevated)] px-3 text-[12.5px] font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
          >
            <Download className="h-3.5 w-3.5" />
            <span>导出</span>
          </a>

          <Button size="sm" variant="ghost" onClick={() => boardQuery.refetch()} disabled={boardQuery.isFetching}>
            <RefreshCw className={cn('h-3.5 w-3.5', boardQuery.isFetching && 'animate-spin')} />
          </Button>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-4">
        <div className="mx-auto max-w-[1040px] space-y-3">
          {visibleBlocks.length === 0 ? (
            <div className="py-24 text-center text-[13px] text-[var(--text-tertiary)]">暂无匹配航班波次</div>
          ) : (
            visibleBlocks.map((b) => {
              const busNames = (b.plan?.bus_ids || []).map((id) => fleetMap.get(id)?.name || id);
              const planned = Boolean(b.plan && (busNames.length > 0 || b.plan.mode !== 'bus' || b.plan.leader));
              return (
                <div
                  key={b.blockId}
                  className="rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4 transition-colors hover:border-[var(--border-default)]"
                >
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-[14px] font-semibold text-[var(--text-primary)]">{b.code}</span>
                        <span className="text-[12.5px] text-[var(--text-secondary)] tabular-nums">
                          {b.date} {b.time}
                        </span>
                        {b.station && <span className="text-[12px] text-[var(--text-tertiary)]">{b.station}</span>}
                        <Badge tone="neutral">{b.guests.length} 人</Badge>
                        <Badge tone={planned ? 'green' : 'amber'}>
                          {planned
                            ? b.plan?.mode === 'car'
                              ? '专车'
                              : b.plan?.mode === 'self'
                                ? '自行'
                                : b.plan?.mode === 'host'
                                  ? '邀请人'
                                  : busNames.join(' · ') || '已安排'
                            : '待排车'}
                        </Badge>
                      </div>
                      {(b.plan?.depart_time || b.plan?.leader || b.plan?.note) && (
                        <div className="text-[12px] text-[var(--text-secondary)] tabular-nums">
                          {[
                            b.plan?.depart_time ? `发车 ${b.plan.depart_time}` : '',
                            b.plan?.leader ? `带队 ${b.plan.leader}` : '',
                            b.plan?.note || '',
                          ]
                            .filter(Boolean)
                            .join(' · ')}
                        </div>
                      )}
                    </div>

                    {canEdit && (
                      <Button size="sm" variant={planned ? 'secondary' : 'primary'} onClick={() => openPlanEditor(b)}>
                        {planned ? '调整' : '排车'}
                      </Button>
                    )}
                  </div>

                  <div className="mt-3 flex flex-wrap gap-1.5 border-t border-[var(--border-hairline)] pt-2.5">
                    {b.guests.map((g) => (
                      <span
                        key={g.guest_id}
                        className="rounded-[6px] bg-[var(--bg-subtle)] border border-[var(--border-hairline)] px-2 py-0.5 text-[12px] text-[var(--text-primary)]"
                      >
                        {g.name}
                        {g.dept ? <span className="ml-1 text-[11px] text-[var(--text-tertiary)]">{g.dept}</span> : null}
                      </span>
                    ))}
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>

      {/* 批次排车弹窗 */}
      <Dialog open={Boolean(editingBlock)} onOpenChange={(open) => !open && setEditingBlock(null)}>
        <DialogContent
          title={`排车 · ${editingBlock?.code || ''} (${editingBlock?.guests.length || 0}人)`}
          className="w-[min(92vw,480px)]"
        >
          <form onSubmit={handleSavePlan} className="p-5 space-y-4">
            <div className="space-y-1.5">
              <div className="text-[12px] font-medium text-[var(--text-secondary)]">接送方式</div>
              <SegmentedPills
                value={planMode}
                onChange={setPlanMode}
                items={[
                  { id: 'bus', label: '大巴' },
                  { id: 'car', label: '专车' },
                  { id: 'self', label: '自行' },
                  { id: 'host', label: '邀请人' },
                ]}
              />
            </div>

            {planMode === 'bus' && (
              <div className="space-y-1.5">
                <div className="text-[12px] font-medium text-[var(--text-secondary)]">指派车辆</div>
                {fleet.length === 0 ? (
                  <div className="text-[12px] text-[var(--text-tertiary)]">暂无车辆，请先点右上角「车队」添加</div>
                ) : (
                  <div className="flex flex-wrap gap-1.5">
                    {fleet.map((v) => {
                      const on = planBusIds.includes(v.id);
                      return (
                        <button
                          key={v.id}
                          type="button"
                          onClick={() =>
                            setPlanBusIds((prev) => (prev.includes(v.id) ? prev.filter((x) => x !== v.id) : [...prev, v.id]))
                          }
                          className={cn(
                            'inline-flex items-center gap-1 rounded-full border px-3 py-1 text-[12px] cursor-pointer transition-colors',
                            on
                              ? 'border-[var(--btn-primary-bg)] bg-[var(--btn-primary-bg)] text-[var(--btn-primary-text)] font-medium'
                              : 'border-[var(--border-default)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]',
                          )}
                        >
                          {on && <Check className="h-3 w-3" />}
                          <span>
                            {v.name} ({v.seats || 45}座)
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            )}

            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1">
                <label className="text-[12px] text-[var(--text-secondary)]">发车时间</label>
                <Input value={planDepartTime} onChange={(e) => setPlanDepartTime(e.target.value)} placeholder="如 12:00" />
              </div>
              <div className="space-y-1">
                <label className="text-[12px] text-[var(--text-secondary)]">带队 / 联络人</label>
                <Input value={planLeader} onChange={(e) => setPlanLeader(e.target.value)} placeholder="选填" />
              </div>
            </div>

            <div className="space-y-1">
              <label className="text-[12px] text-[var(--text-secondary)]">备注</label>
              <Input value={planNote} onChange={(e) => setPlanNote(e.target.value)} placeholder="集合点或特别提示" />
            </div>

            <div className="flex justify-end gap-2 pt-2">
              <Button variant="ghost" onClick={() => setEditingBlock(null)}>
                取消
              </Button>
              <Button type="submit" variant="primary" disabled={saving}>
                {saving ? '保存中…' : '保存'}
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>

      {/* 车队管理弹窗 */}
      <Dialog open={fleetOpen} onOpenChange={setFleetOpen}>
        <DialogContent title="车队管理" className="w-[min(92vw,520px)]">
          <div className="p-5 space-y-4">
            <div className="max-h-56 overflow-y-auto divide-y divide-[var(--border-hairline)]">
              {fleet.length === 0 ? (
                <div className="py-6 text-center text-[12.5px] text-[var(--text-tertiary)]">尚未添加车辆</div>
              ) : (
                fleet.map((v) => (
                  <div key={v.id} className="flex items-center justify-between py-2.5 text-[13px]">
                    <div>
                      <span className="font-medium">{v.name}</span>
                      <span className="ml-2 text-[12px] text-[var(--text-tertiary)] tabular-nums">
                        {v.seats || 45}座 {v.driver ? `· ${v.driver}` : ''} {v.phone || ''}
                      </span>
                    </div>
                    {canEdit && (
                      <button
                        type="button"
                        onClick={() => handleDeleteVehicle(v.id)}
                        className="p-1 text-[var(--text-tertiary)] hover:text-[var(--status-red)] cursor-pointer"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </div>
                ))
              )}
            </div>

            {canEdit && (
              <form onSubmit={handleAddVehicle} className="border-t border-[var(--border-hairline)] pt-4 space-y-3">
                <div className="text-[12px] font-medium text-[var(--text-secondary)]">新增车辆</div>
                <div className="grid grid-cols-2 gap-2.5">
                  <Input value={vehName} onChange={(e) => setVehName(e.target.value)} placeholder="车辆名，如 1号大巴 *" />
                  <Input type="number" value={vehSeats} onChange={(e) => setVehSeats(e.target.value)} placeholder="座位数" />
                  <Input value={vehDriver} onChange={(e) => setVehDriver(e.target.value)} placeholder="司机姓名" />
                  <Input value={vehPhone} onChange={(e) => setVehPhone(e.target.value)} placeholder="联系电话" />
                </div>
                <div className="flex justify-end">
                  <Button type="submit" size="sm" variant="primary" disabled={!vehName.trim()}>
                    <Plus className="h-3.5 w-3.5" />
                    <span>添加</span>
                  </Button>
                </div>
              </form>
            )}
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
