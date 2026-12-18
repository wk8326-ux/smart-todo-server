import * as React from 'react';
import {
  DndContext,
  DragOverlay,
  PointerSensor,
  useDraggable,
  useDroppable,
  useSensor,
  useSensors,
  type DragEndEvent,
  type DragStartEvent,
} from '@dnd-kit/core';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Download,
  Eraser,
  GripVertical,
  Loader2,
  Lock,
  Plus,
  RefreshCw,
  Sparkles,
  Star,
  Trash2,
  Unlock,
  Utensils,
  X,
} from 'lucide-react';
import {
  exportLogisticsExcelUrl,
  getLogisticsBoard,
  logisticsMealAction,
  type AuthSession,
  type GuestRecord,
  type MealTableRecord,
} from '../lib/api';
import { cn } from '../lib/utils';
import {
  Badge,
  Button,
  NotionSelect,
  PillSearchInput,
  SegmentedPills,
  useToast,
} from './ui/primitives';

const MEAL_SLOTS = ['早餐', '午餐', '晚餐'];

function MealGuestChip({
  dragId,
  guest,
  onRemove,
  compact,
}: {
  dragId: string;
  guest: GuestRecord;
  onRemove?: () => void;
  compact?: boolean;
}) {
  const { attributes, listeners, setNodeRef, isDragging } = useDraggable({ id: dragId });
  const diet = String(guest.diet || guest.dietary || '').trim();
  return (
    <div
      ref={setNodeRef}
      {...listeners}
      {...attributes}
      className={cn(
        'group flex items-center justify-between gap-1.5 rounded-[7px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] transition-all select-none touch-none cursor-grab active:cursor-grabbing hover:border-[var(--border-default)]',
        compact ? 'px-2 py-1' : 'px-2.5 py-1.5',
        isDragging && 'opacity-35',
      )}
    >
      <div className="min-w-0 flex-1 flex items-center gap-1.5">
        <GripVertical className="h-3 w-3 shrink-0 text-[var(--text-tertiary)] opacity-50" />
        <span className="truncate text-[12.5px] font-medium text-[var(--text-primary)]">{guest.name}</span>
        {guest.dept && <span className="truncate text-[11px] text-[var(--text-tertiary)]">{guest.dept}</span>}
        {diet && <Badge tone="amber">{diet}</Badge>}
      </div>
      {onRemove && (
        <button
          type="button"
          onPointerDown={(e) => e.stopPropagation()}
          onClick={(e) => {
            e.stopPropagation();
            onRemove();
          }}
          className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded text-[var(--text-tertiary)] opacity-0 group-hover:opacity-100 hover:text-[var(--status-red)] cursor-pointer"
        >
          <X className="h-3 w-3" />
        </button>
      )}
    </div>
  );
}

function DroppableMealTable({
  table,
  guestMap,
  canEdit,
  onToggleMain,
  onToggleLock,
  onDelete,
  onRemoveGuest,
}: {
  table: MealTableRecord;
  guestMap: Map<string, GuestRecord>;
  canEdit: boolean;
  onToggleMain: () => void;
  onToggleLock: () => void;
  onDelete: () => void;
  onRemoveGuest: (guestId: string) => void;
}) {
  const { setNodeRef, isOver } = useDroppable({ id: `table::${table.meal_id}` });
  const seated = (table.slots || []).filter((s) => s.guest_id || s.ext_id);
  const cap = Number(table.capacity || 10);

  return (
    <div
      ref={setNodeRef}
      className={cn(
        'flex flex-col rounded-[12px] border bg-[var(--bg-elevated)] p-3.5 transition-all duration-150',
        isOver
          ? 'border-[var(--btn-primary-bg)] ring-2 ring-[var(--btn-primary-bg)]/20 bg-[var(--bg-hover)]'
          : 'border-[var(--border-hairline)] hover:border-[var(--border-default)]',
        table.is_main && 'border-[var(--status-amber)]/45',
      )}
    >
      <div className="mb-2.5 flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 min-w-0">
          <Utensils className="h-3.5 w-3.5 shrink-0 text-[var(--text-tertiary)]" />
          <span className="truncate text-[13.5px] font-semibold">{table.table_no || '桌位'}</span>
          {table.is_main && <Badge tone="amber">主桌</Badge>}
        </div>

        <div className="flex items-center gap-1 shrink-0">
          <span className="rounded-full bg-[var(--bg-hover)] px-2 py-0.5 text-[11px] font-medium tabular-nums text-[var(--text-secondary)]">
            {seated.length}/{cap}
          </span>
          {canEdit && (
            <>
              <button
                type="button"
                onClick={onToggleMain}
                title={table.is_main ? '取消主桌' : '设为主桌'}
                className={cn(
                  'inline-flex h-6 w-6 items-center justify-center rounded-[5px] cursor-pointer',
                  table.is_main
                    ? 'text-[var(--status-amber)] bg-[var(--status-amber-soft)]'
                    : 'text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)]',
                )}
              >
                <Star className="h-3 w-3" />
              </button>
              <button
                type="button"
                onClick={onToggleLock}
                title={table.locked ? '解锁桌位' : '锁定桌位'}
                className={cn(
                  'inline-flex h-6 w-6 items-center justify-center rounded-[5px] cursor-pointer',
                  table.locked
                    ? 'text-[var(--status-amber)] bg-[var(--status-amber-soft)]'
                    : 'text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)]',
                )}
              >
                {table.locked ? <Lock className="h-3 w-3" /> : <Unlock className="h-3 w-3" />}
              </button>
              <button
                type="button"
                onClick={onDelete}
                title="删除此桌"
                className="inline-flex h-6 w-6 items-center justify-center rounded-[5px] text-[var(--text-tertiary)] hover:bg-[var(--status-red-soft)] hover:text-[var(--status-red)] cursor-pointer"
              >
                <Trash2 className="h-3 w-3" />
              </button>
            </>
          )}
        </div>
      </div>

      <div className="space-y-1.5 min-h-[60px]">
        {seated.length === 0 ? (
          <div className="flex h-[60px] items-center justify-center rounded-[6px] border border-dashed border-[var(--border-hairline)] text-[11.5px] text-[var(--text-tertiary)]">
            {isOver ? '松手安排入座' : '空桌 · 拖入嘉宾'}
          </div>
        ) : (
          seated.map((sl, idx) => {
            const gid = String(sl.guest_id || sl.ext_id || `ext_${idx}`);
            const g: GuestRecord = guestMap.get(gid) || {
              guest_id: gid,
              name: sl.name || '嘉宾',
              dept: sl.dept || '',
              diet: sl.diet || '',
            };
            return (
              <MealGuestChip
                key={`${table.meal_id}_${gid}`}
                dragId={`mguest::${gid}::${table.meal_id}`}
                guest={g}
                compact
                onRemove={canEdit && sl.guest_id ? () => onRemoveGuest(String(sl.guest_id)) : undefined}
              />
            );
          })
        )}
      </div>
    </div>
  );
}

export function MealsView({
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
  const [selectedDate, setSelectedDate] = React.useState('');
  const [selectedSlot, setSelectedSlot] = React.useState('晚餐');
  const [poolSearch, setPoolSearch] = React.useState('');
  const [activeGuest, setActiveGuest] = React.useState<GuestRecord | null>(null);
  const [busy, setBusy] = React.useState('');

  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 5 } }));
  const { setNodeRef: setPoolRef, isOver: isPoolOver } = useDroppable({ id: 'mpool::unassign' });

  const canEdit = React.useMemo(() => {
    if (session.is_admin) return true;
    const acts = session.capabilities?.actions || [];
    return acts.includes('meals.edit') || session.account?.permissions?.meals === 'edit';
  }, [session]);

  const boardQuery = useQuery({
    queryKey: ['logistics-board', projectId],
    queryFn: () => getLogisticsBoard(projectId),
    staleTime: 15_000,
  });

  const board = boardQuery.data;

  const dates = React.useMemo(() => {
    const s = new Set<string>();
    for (const m of board?.meals || []) {
      if (m.meal_date) s.add(m.meal_date);
    }
    for (const d of Object.keys(board?.meal_calendar || {})) {
      if (d) s.add(d);
    }
    for (const tr of board?.trips || []) {
      if (tr.trip_date) s.add(tr.trip_date);
    }
    return Array.from(s).sort();
  }, [board]);

  React.useEffect(() => {
    if (!selectedDate && dates.length > 0) setSelectedDate(dates[0]);
  }, [dates, selectedDate]);

  const guestMap = React.useMemo(() => {
    const map = new Map<string, GuestRecord>();
    for (const g of board?.guests || []) {
      if (g.guest_id && (!g.status || g.status === 'active') && g.attendance_status !== 'cancelled') {
        map.set(g.guest_id, g);
      }
    }
    return map;
  }, [board]);

  const slotTables = React.useMemo(() => {
    return (board?.meals || []).filter(
      (m) => (!selectedDate || !m.meal_date || m.meal_date === selectedDate) && (!m.meal_slot || m.meal_slot === selectedSlot),
    );
  }, [board, selectedDate, selectedSlot]);

  const seatedGuestIds = React.useMemo(() => {
    const s = new Set<string>();
    for (const t of slotTables) {
      for (const sl of t.slots || []) {
        if (sl.guest_id) s.add(sl.guest_id);
      }
    }
    return s;
  }, [slotTables]);

  const unseatedGuests = React.useMemo(() => {
    const q = poolSearch.trim().toLowerCase();
    return Array.from(guestMap.values()).filter((g) => {
      if (seatedGuestIds.has(g.guest_id)) return false;
      if (!q) return true;
      return `${g.name} ${g.dept || ''} ${g.diet || ''}`.toLowerCase().includes(q);
    });
  }, [guestMap, seatedGuestIds, poolSearch]);

  React.useEffect(() => {
    if (!onUiContextChange || !board) return;
    onUiContextChange(
      [
        `当前视图：餐食排桌（${selectedDate || '默认日期'} · ${selectedSlot}）`,
        `当前餐次共 ${slotTables.length} 桌，已入座 ${seatedGuestIds.size} 人，待排 ${unseatedGuests.length} 人`,
      ].join('\n'),
    );
  }, [onUiContextChange, board, selectedDate, selectedSlot, slotTables.length, seatedGuestIds.size, unseatedGuests.length]);

  const runAction = async (action: string, payload: Record<string, unknown>, okMsg: string) => {
    setBusy(action);
    try {
      await logisticsMealAction(projectId, action, payload);
      toast(okMsg, 'success');
      qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
      qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
    } catch (err) {
      toast(err instanceof Error ? err.message : '操作失败', 'error');
    } finally {
      setBusy('');
    }
  };

  const handleDragStart = (ev: DragStartEvent) => {
    const id = String(ev.active.id || '');
    if (id.startsWith('mguest::')) {
      const gid = id.split('::')[1];
      setActiveGuest(guestMap.get(gid) || null);
    }
  };

  const handleDragEnd = async (ev: DragEndEvent) => {
    setActiveGuest(null);
    if (!canEdit || !ev.over) return;
    const activeId = String(ev.active.id || '');
    const overId = String(ev.over.id || '');
    if (!activeId.startsWith('mguest::')) return;
    const [, guestId, sourceTableId] = activeId.split('::');
    if (!guestId) return;

    if (overId === 'mpool::unassign' && sourceTableId) {
      await runAction(
        'move_guest',
        { guest_ids: [guestId], meal_date: selectedDate, meal_slot: selectedSlot, target_meal_id: '' },
        '已移回待排池',
      );
      return;
    }

    if (overId.startsWith('table::')) {
      const targetMealId = overId.slice(7);
      if (targetMealId === sourceTableId) return;
      await runAction(
        'move_guest',
        { guest_ids: [guestId], meal_date: selectedDate, meal_slot: selectedSlot, target_meal_id: targetMealId },
        '已更新桌位安排',
      );
    }
  };

  if (boardQuery.isLoading) {
    return (
      <div className="flex flex-1 items-center justify-center gap-2 text-[13px] text-[var(--text-tertiary)]">
        <Loader2 className="h-4 w-4 animate-spin" />
        <span>正在加载餐食排桌…</span>
      </div>
    );
  }

  return (
    <DndContext sensors={sensors} onDragStart={handleDragStart} onDragEnd={handleDragEnd}>
      <div className="animate-view-in flex min-h-0 flex-1 flex-col overflow-hidden bg-[var(--bg-canvas)]">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] px-4 py-2.5">
          <div className="flex flex-wrap items-center gap-2">
            {dates.length > 0 && (
              <NotionSelect
                size="sm"
                value={selectedDate}
                onValueChange={setSelectedDate}
                options={dates.map((d) => ({ value: d, label: d }))}
                className="w-[126px]"
              />
            )}
            <SegmentedPills
              value={selectedSlot}
              onChange={setSelectedSlot}
              items={MEAL_SLOTS.map((s) => ({ id: s, label: s }))}
            />
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {canEdit && (
              <>
                <Button
                  size="sm"
                  variant="primary"
                  disabled={busy === 'auto_assign'}
                  onClick={() =>
                    runAction(
                      'auto_assign',
                      { meal_date: selectedDate, meal_slot: selectedSlot, config: { std_cap: 10 } },
                      '已完成自动排桌',
                    )
                  }
                >
                  <Sparkles className="h-3.5 w-3.5" />
                  <span>排桌</span>
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() =>
                    runAction(
                      'add_table',
                      { meal_date: selectedDate, meal_slot: selectedSlot, capacity: 10, is_main: false },
                      '已新增 1 桌',
                    )
                  }
                >
                  <Plus className="h-3.5 w-3.5" />
                  <span>加桌</span>
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() =>
                    runAction('clean_empty_tables', { meal_date: selectedDate, meal_slot: selectedSlot }, '已清理空桌')
                  }
                >
                  <Eraser className="h-3.5 w-3.5" />
                  <span>清闲桌</span>
                </Button>
              </>
            )}

            <a
              href={exportLogisticsExcelUrl(projectId, 'meals')}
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

        <div className="flex min-h-0 flex-1 overflow-hidden">
          <aside
            ref={setPoolRef}
            className={cn(
              'flex w-[252px] shrink-0 flex-col border-r border-[var(--border-hairline)] bg-[var(--bg-subtle)]/50 transition-colors',
              isPoolOver && 'bg-[var(--status-amber-soft)]/50',
            )}
          >
            <div className="space-y-2 border-b border-[var(--border-hairline)] p-3">
              <div className="flex items-center justify-between text-[12px] font-medium text-[var(--text-secondary)]">
                <span>待排桌人员</span>
                <span className="tabular-nums text-[var(--text-tertiary)]">{unseatedGuests.length}</span>
              </div>
              <PillSearchInput value={poolSearch} onChange={setPoolSearch} placeholder="搜姓名 / 忌口…" />
            </div>

            <div className="flex-1 overflow-y-auto p-2.5 space-y-1.5">
              {unseatedGuests.length === 0 ? (
                <div className="py-12 text-center text-[12.5px] text-[var(--text-tertiary)]">已全部入座</div>
              ) : (
                unseatedGuests.map((g) => (
                  <MealGuestChip key={g.guest_id} dragId={`mguest::${g.guest_id}::`} guest={g} />
                ))
              )}
            </div>
          </aside>

          <div className="flex-1 overflow-y-auto p-4">
            {slotTables.length === 0 ? (
              <div className="flex flex-col items-center justify-center py-24 text-center space-y-2">
                <Utensils className="h-8 w-8 text-[var(--text-tertiary)] opacity-45" />
                <div className="text-[13.5px] text-[var(--text-secondary)]">当前餐次尚未建桌</div>
                {canEdit && (
                  <Button
                    size="sm"
                    variant="primary"
                    onClick={() =>
                      runAction(
                        'auto_assign',
                        { meal_date: selectedDate, meal_slot: selectedSlot, config: { std_cap: 10 } },
                        '已自动建桌并排座',
                      )
                    }
                  >
                    <Sparkles className="h-3.5 w-3.5" />
                    <span>一键排桌</span>
                  </Button>
                )}
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {slotTables.map((t) => (
                  <DroppableMealTable
                    key={t.meal_id}
                    table={t}
                    guestMap={guestMap}
                    canEdit={canEdit}
                    onToggleMain={() =>
                      runAction('update_table', { meal_id: t.meal_id, is_main: !t.is_main }, '已更新主桌标记')
                    }
                    onToggleLock={() =>
                      runAction('update_table', { meal_id: t.meal_id, locked: !t.locked }, t.locked ? '已解锁桌位' : '已锁定桌位')
                    }
                    onDelete={() => runAction('delete_table', { meal_id: t.meal_id }, '已删除桌位')}
                    onRemoveGuest={(gid) =>
                      runAction(
                        'move_guest',
                        { guest_ids: [gid], meal_date: selectedDate, meal_slot: selectedSlot, target_meal_id: '' },
                        '已移回待排池',
                      )
                    }
                  />
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      <DragOverlay>
        {activeGuest && (
          <div className="rounded-[8px] border border-[var(--border-strong)] bg-[var(--bg-elevated)] px-3 py-1.5 text-[13px] font-medium shadow-[var(--shadow-popover)]">
            {activeGuest.name}
          </div>
        )}
      </DragOverlay>
    </DndContext>
  );
}
