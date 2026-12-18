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
  BedDouble,
  Download,
  Eraser,
  GripVertical,
  Loader2,
  Lock,
  Plus,
  RefreshCw,
  SlidersHorizontal,
  Sparkles,
  Undo2,
  Unlock,
  X,
} from 'lucide-react';
import {
  exportLogisticsExcelUrl,
  getLogisticsBoard,
  logisticsRoomAction,
  type AuthSession,
  type GuestRecord,
  type HotelConfig,
  type LogisticsBoard,
  type RoomRecord,
} from '../lib/api';
import { cn } from '../lib/utils';
import {
  Badge,
  Button,
  Dialog,
  DialogContent,
  PillSearchInput,
  SegmentedPills,
  Tooltip,
  useToast,
} from './ui/primitives';

interface GuestPoolItem {
  guest: GuestRecord;
  prefMode: string;
  prefRoomType: string;
  partners: string[];
  hotelId: string;
  assignedRoomNo: string;
}

function DraggableGuestChip({
  dragId,
  guest,
  subText,
  prefBadge,
  onClickPref,
  onRemove,
  compact,
}: {
  dragId: string;
  guest: GuestRecord;
  subText?: string;
  prefBadge?: string;
  onClickPref?: () => void;
  onRemove?: () => void;
  compact?: boolean;
}) {
  const { attributes, listeners, setNodeRef, isDragging } = useDraggable({ id: dragId });
  const isFemale = guest.gender === '女';
  const isMale = guest.gender === '男';

  return (
    <div
      ref={setNodeRef}
      {...listeners}
      {...attributes}
      className={cn(
        'group flex items-center justify-between gap-2 rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] transition-all duration-150 select-none touch-none cursor-grab active:cursor-grabbing hover:border-[var(--border-default)]',
        compact ? 'px-2.5 py-1.5' : 'px-2.5 py-2',
        isDragging && 'opacity-35',
      )}
    >
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-1.5">
          <GripVertical className="h-3 w-3 shrink-0 text-[var(--text-tertiary)] opacity-50 group-hover:opacity-100" />
          <span
            className={cn(
              'h-1.5 w-1.5 shrink-0 rounded-full',
              isMale ? 'bg-sky-400' : isFemale ? 'bg-rose-400' : 'bg-[var(--text-tertiary)]',
            )}
          />
          <span className="truncate text-[13px] font-medium text-[var(--text-primary)]">{guest.name}</span>
          {guest.vip_level && <Badge tone="amber">VIP</Badge>}
        </div>
        {(subText || prefBadge) && (
          <div className="mt-1 flex flex-wrap items-center gap-1.5 pl-4 text-[11px] text-[var(--text-tertiary)]">
            {prefBadge && (
              <button
                type="button"
                onPointerDown={(e) => e.stopPropagation()}
                onClick={(e) => {
                  e.stopPropagation();
                  onClickPref?.();
                }}
                className="rounded bg-[var(--bg-hover)] px-1.5 py-0.5 text-[10.5px] font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-active)] hover:text-[var(--text-primary)] cursor-pointer"
              >
                {prefBadge}
              </button>
            )}
            {subText && <span className="truncate">{subText}</span>}
          </div>
        )}
      </div>

      {onRemove && (
        <button
          type="button"
          onPointerDown={(e) => e.stopPropagation()}
          onClick={(e) => {
            e.stopPropagation();
            onRemove();
          }}
          aria-label="移出房间"
          className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded text-[var(--text-tertiary)] opacity-0 group-hover:opacity-100 hover:bg-[var(--bg-hover)] hover:text-[var(--status-red)] transition-opacity cursor-pointer"
        >
          <X className="h-3 w-3" />
        </button>
      )}
    </div>
  );
}

function DroppableRoomCard({
  room,
  guestMap,
  prefs,
  canEdit,
  onToggleLock,
  onRemoveStay,
  onOpenPref,
}: {
  room: RoomRecord;
  guestMap: Map<string, GuestRecord>;
  prefs: LogisticsBoard['room_prefs'];
  canEdit: boolean;
  onToggleLock: () => void;
  onRemoveStay: (stayId: string, guestId: string) => void;
  onOpenPref: (guest: GuestRecord) => void;
}) {
  const { setNodeRef, isOver } = useDroppable({ id: `room::${room.room_id}` });
  const occupants = (room.slots || []).filter((s) => s.type === 'guest' && s.guest_id);
  const cap = Math.max(1, Number(room.capacity || 2) + Number(room.extra_cap || 0));
  const isFull = occupants.length >= cap;

  return (
    <div
      ref={setNodeRef}
      className={cn(
        'flex flex-col rounded-[10px] border bg-[var(--bg-elevated)] p-3 transition-all duration-150',
        isOver
          ? 'border-[var(--btn-primary-bg)] ring-2 ring-[var(--btn-primary-bg)]/20 bg-[var(--bg-hover)]'
          : 'border-[var(--border-hairline)] hover:border-[var(--border-default)]',
        room.locked && 'border-[var(--status-amber)]/35',
      )}
    >
      <div className="mb-2 flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-1.5">
          <BedDouble className="h-3.5 w-3.5 shrink-0 text-[var(--text-tertiary)]" />
          <span className="truncate text-[13px] font-semibold text-[var(--text-primary)] tabular-nums">
            {room.room_no || '未编号'}
          </span>
          <span className="text-[11px] text-[var(--text-tertiary)] truncate">{room.room_type || ''}</span>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <span
            className={cn(
              'rounded-full px-1.5 py-0.5 text-[11px] font-medium tabular-nums',
              isFull
                ? 'bg-[var(--status-green-soft)] text-[var(--status-green)]'
                : 'bg-[var(--bg-hover)] text-[var(--text-secondary)]',
            )}
          >
            {occupants.length}/{cap}
          </span>
          {canEdit && (
            <button
              type="button"
              onClick={onToggleLock}
              title={room.locked ? '解锁房间' : '锁定房间'}
              className={cn(
                'inline-flex h-6 w-6 items-center justify-center rounded-[5px] transition-colors cursor-pointer',
                room.locked
                  ? 'text-[var(--status-amber)] bg-[var(--status-amber-soft)]'
                  : 'text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]',
              )}
            >
              {room.locked ? <Lock className="h-3 w-3" /> : <Unlock className="h-3 w-3" />}
            </button>
          )}
        </div>
      </div>

      <div className="space-y-1.5 min-h-[44px]">
        {occupants.length === 0 ? (
          <div className="flex h-[44px] items-center justify-center rounded-[6px] border border-dashed border-[var(--border-hairline)] text-[11.5px] text-[var(--text-tertiary)]">
            {isOver ? '松手入住此房' : '空房 · 拖入人员'}
          </div>
        ) : (
          occupants.map((sl) => {
            const g = guestMap.get(String(sl.guest_id)) || {
              guest_id: String(sl.guest_id),
              name: sl.name || '未知',
            };
            const p = prefs?.[g.guest_id];
            const prefLbl = p
              ? [p.mode === 'solo' ? '单住' : p.mode === 'paired' ? '同住' : '', p.room_type_pref || '']
                  .filter(Boolean)
                  .join('·')
              : '';
            return (
              <DraggableGuestChip
                key={`${room.room_id}_${g.guest_id}`}
                dragId={`guest::${g.guest_id}::${room.room_id}`}
                guest={g}
                compact
                subText={g.dept || ''}
                prefBadge={prefLbl || undefined}
                onClickPref={canEdit ? () => onOpenPref(g) : undefined}
                onRemove={canEdit ? () => onRemoveStay(String(sl.stay_id || ''), g.guest_id) : undefined}
              />
            );
          })
        )}
      </div>
    </div>
  );
}

export function RoomsView({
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
  const [selectedHotelId, setSelectedHotelId] = React.useState('');
  const [poolSearch, setPoolSearch] = React.useState('');
  const [poolFilter, setPoolFilter] = React.useState<'unassigned' | 'all'>('unassigned');
  const [activeDragGuest, setActiveDragGuest] = React.useState<GuestRecord | null>(null);
  const [busyAction, setBusyAction] = React.useState('');

  // 偏好弹窗
  const [prefGuest, setPrefGuest] = React.useState<GuestRecord | null>(null);
  const [prefMode, setPrefMode] = React.useState<'default' | 'solo' | 'paired'>('default');
  const [prefRoomType, setPrefRoomType] = React.useState('');

  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 5 } }));
  const { setNodeRef: setPoolDropRef, isOver: isPoolOver } = useDroppable({ id: 'pool::unassign' });

  const canEdit = React.useMemo(() => {
    if (session.is_admin) return true;
    const acts = session.capabilities?.actions || [];
    return acts.some((a) => a.startsWith('rooms.') && !a.endsWith('.read')) || session.account?.permissions?.rooms === 'edit';
  }, [session]);

  const boardQuery = useQuery({
    queryKey: ['logistics-board', projectId],
    queryFn: () => getLogisticsBoard(projectId),
    staleTime: 15_000,
  });

  const board = boardQuery.data;

  const hotels = React.useMemo<HotelConfig[]>(() => {
    const raw = board?.hotels_config || [];
    if (raw.length > 0) return raw;
    const seen = new Map<string, HotelConfig>();
    for (const r of board?.rooms || []) {
      const id = String(r.hotel_id || r.hotel_name || 'default');
      if (!seen.has(id)) seen.set(id, { id, name: r.hotel_name || '主酒店' });
    }
    return Array.from(seen.values());
  }, [board]);

  React.useEffect(() => {
    if (hotels.length > 0 && !hotels.some((h) => String(h.id || h.hotel_id) === selectedHotelId)) {
      setSelectedHotelId(String(hotels[0].id || hotels[0].hotel_id || ''));
    }
  }, [hotels, selectedHotelId]);

  const activeHotel = React.useMemo(
    () => hotels.find((h) => String(h.id || h.hotel_id) === selectedHotelId) || hotels[0] || null,
    [hotels, selectedHotelId],
  );

  const guestMap = React.useMemo(() => {
    const map = new Map<string, GuestRecord>();
    for (const g of board?.guests || []) {
      if (g.guest_id && (!g.status || g.status === 'active') && g.attendance_status !== 'cancelled') {
        map.set(g.guest_id, g);
      }
    }
    return map;
  }, [board]);

  const assignedRoomByGuest = React.useMemo(() => {
    const map = new Map<string, string>();
    for (const r of board?.rooms || []) {
      for (const sl of r.slots || []) {
        if (sl.type === 'guest' && sl.guest_id) {
          map.set(sl.guest_id, r.room_no || r.room_id);
        }
      }
    }
    return map;
  }, [board]);

  const poolItems = React.useMemo<GuestPoolItem[]>(() => {
    const list: GuestPoolItem[] = [];
    const q = poolSearch.trim().toLowerCase();
    for (const g of guestMap.values()) {
      const roomNo = assignedRoomByGuest.get(g.guest_id) || '';
      if (poolFilter === 'unassigned' && roomNo) continue;
      if (q) {
        const hay = `${g.name} ${g.dept || ''} ${g.mobile || ''}`.toLowerCase();
        if (!hay.includes(q)) continue;
      }
      const pref = board?.room_prefs?.[g.guest_id];
      list.push({
        guest: g,
        prefMode: pref?.mode || 'default',
        prefRoomType: pref?.room_type_pref || '',
        partners: pref?.partner_names || [],
        hotelId: board?.hotel_assignments?.[g.guest_id] || '',
        assignedRoomNo: roomNo,
      });
    }
    return list;
  }, [guestMap, assignedRoomByGuest, poolFilter, poolSearch, board]);

  const hotelRooms = React.useMemo(() => {
    const all = board?.rooms || [];
    if (!activeHotel) return all;
    const hid = String(activeHotel.id || activeHotel.hotel_id || '');
    const hname = String(activeHotel.name || activeHotel.hotel_name || '');
    return all.filter((r) => String(r.hotel_id || '') === hid || (!r.hotel_id && String(r.hotel_name || '') === hname));
  }, [board, activeHotel]);

  const roomsByType = React.useMemo(() => {
    const groups = new Map<string, RoomRecord[]>();
    for (const r of hotelRooms) {
      const key = r.room_type || '标准房型';
      const arr = groups.get(key) || [];
      arr.push(r);
      groups.set(key, arr);
    }
    return Array.from(groups.entries());
  }, [hotelRooms]);

  // 实时上报排房上下文给右侧 AI 同屏助手
  React.useEffect(() => {
    if (!onUiContextChange || !board) return;
    const unassignedNames = Array.from(guestMap.values())
      .filter((g) => !assignedRoomByGuest.has(g.guest_id))
      .slice(0, 30)
      .map((g) => g.name);
    onUiContextChange(
      [
        `当前视图：住宿排房（${activeHotel?.name || '全部酒店'}）`,
        `本酒店房间数 ${hotelRooms.length}，全项目待排房 ${guestMap.size - assignedRoomByGuest.size} 人 / 总 ${guestMap.size} 人`,
        unassignedNames.length ? `待排房名单：${unassignedNames.join('、')}` : '全部在册人员均已排房',
      ].join('\n'),
    );
  }, [onUiContextChange, board, activeHotel, hotelRooms.length, guestMap, assignedRoomByGuest]);

  const runRoomAction = async (action: string, payload: Record<string, unknown>, okMsg: string) => {
    setBusyAction(action);
    try {
      await logisticsRoomAction(projectId, action, payload);
      toast(okMsg, 'success');
      qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
      qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
    } catch (err) {
      toast(err instanceof Error ? err.message : '操作失败', 'error');
    } finally {
      setBusyAction('');
    }
  };

  const handleDragStart = (ev: DragStartEvent) => {
    const id = String(ev.active.id || '');
    if (id.startsWith('guest::')) {
      const gid = id.split('::')[1];
      setActiveDragGuest(guestMap.get(gid) || null);
    }
  };

  const handleDragEnd = async (ev: DragEndEvent) => {
    setActiveDragGuest(null);
    if (!canEdit || !ev.over) return;
    const activeId = String(ev.active.id || '');
    const overId = String(ev.over.id || '');
    if (!activeId.startsWith('guest::')) return;
    const [, guestId, sourceRoomId] = activeId.split('::');
    if (!guestId) return;

    if (overId === 'pool::unassign' && sourceRoomId) {
      await runRoomAction('remove_guest_from_all', { guest_id: guestId }, '已移回待分池');
      return;
    }

    if (overId.startsWith('room::')) {
      const targetRoomId = overId.slice(6);
      if (targetRoomId === sourceRoomId) return;
      await runRoomAction(
        'place_guest_stay',
        { room_id: targetRoomId, guest_id: guestId, check_cap: true },
        '已更新房间分配',
      );
    }
  };

  const openPrefModal = (g: GuestRecord) => {
    const p = board?.room_prefs?.[g.guest_id];
    setPrefGuest(g);
    setPrefMode((p?.mode as 'default' | 'solo' | 'paired') || 'default');
    setPrefRoomType(p?.room_type_pref || '');
  };

  const savePref = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!prefGuest) return;
    await runRoomAction(
      'set_room_pref',
      {
        guest_id: prefGuest.guest_id,
        mode: prefMode,
        room_type_pref: prefRoomType,
      },
      `已更新「${prefGuest.name}」住宿偏好`,
    );
    setPrefGuest(null);
  };

  const hotelRoomTypeNames = React.useMemo(() => {
    const names = new Set<string>();
    for (const rt of activeHotel?.room_types || []) {
      if (rt.name) names.add(rt.name);
    }
    for (const r of hotelRooms) {
      if (r.room_type) names.add(r.room_type);
    }
    return Array.from(names);
  }, [activeHotel, hotelRooms]);

  if (boardQuery.isLoading) {
    return (
      <div className="flex flex-1 items-center justify-center gap-2 text-[13px] text-[var(--text-tertiary)]">
        <Loader2 className="h-4 w-4 animate-spin" />
        <span>正在加载住宿排房…</span>
      </div>
    );
  }

  return (
    <DndContext sensors={sensors} onDragStart={handleDragStart} onDragEnd={handleDragEnd}>
      <div className="animate-view-in flex min-h-0 flex-1 flex-col overflow-hidden bg-[var(--bg-canvas)]">
        {/* 顶栏 */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] px-4 py-2.5">
          <div className="flex flex-wrap items-center gap-2">
            {hotels.length > 0 && (
              <SegmentedPills
                value={String(activeHotel?.id || activeHotel?.hotel_id || '')}
                onChange={setSelectedHotelId}
                items={hotels.map((h) => ({
                  id: String(h.id || h.hotel_id || ''),
                  label: String(h.name || h.hotel_name || '酒店'),
                }))}
              />
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {canEdit && activeHotel && (
              <>
                <Button
                  size="sm"
                  variant="primary"
                  disabled={busyAction === 'rough_assign'}
                  onClick={() =>
                    runRoomAction(
                      'rough_assign',
                      { hotel_id: String(activeHotel.id || activeHotel.hotel_id || '') },
                      '已完成智能粗排',
                    )
                  }
                >
                  <Sparkles className="h-3.5 w-3.5" />
                  <span>粗排</span>
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={busyAction === 'undo'}
                  onClick={() => runRoomAction('undo', {}, '已撤回上一步排房')}
                >
                  <Undo2 className="h-3.5 w-3.5" />
                  <span>撤回</span>
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busyAction === 'clear_unlocked'}
                  onClick={() =>
                    runRoomAction(
                      'clear_unlocked',
                      { hotel_id: String(activeHotel.id || activeHotel.hotel_id || '') },
                      '已清空未锁房间',
                    )
                  }
                >
                  <Eraser className="h-3.5 w-3.5" />
                  <span>清未锁</span>
                </Button>
              </>
            )}

            <a
              href={exportLogisticsExcelUrl(projectId, 'rooms')}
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

        {/* 主体：左待分池 + 右酒店房态矩阵 */}
        <div className="flex min-h-0 flex-1 overflow-hidden">
          {/* 左侧待分池（兼退房放置区） */}
          <aside
            ref={setPoolDropRef}
            className={cn(
              'flex w-[260px] shrink-0 flex-col border-r border-[var(--border-hairline)] bg-[var(--bg-subtle)]/50 transition-colors',
              isPoolOver && 'bg-[var(--status-amber-soft)]/50',
            )}
          >
            <div className="space-y-2 border-b border-[var(--border-hairline)] p-3">
              <div className="flex items-center justify-between">
                <SegmentedPills
                  value={poolFilter}
                  onChange={setPoolFilter}
                  items={[
                    { id: 'unassigned', label: '待排', count: Math.max(0, guestMap.size - assignedRoomByGuest.size) },
                    { id: 'all', label: '全部', count: guestMap.size },
                  ]}
                />
              </div>
              <PillSearchInput value={poolSearch} onChange={setPoolSearch} placeholder="搜姓名 / 部门…" />
            </div>

            <div className="flex-1 overflow-y-auto p-2.5 space-y-1.5">
              {isPoolOver && (
                <div className="rounded-[8px] border border-dashed border-[var(--status-amber)] bg-[var(--status-amber-soft)] px-3 py-2 text-center text-[12px] text-[var(--status-amber)]">
                  松手移回待排池
                </div>
              )}
              {poolItems.length === 0 ? (
                <div className="py-12 text-center text-[12.5px] text-[var(--text-tertiary)]">
                  {poolFilter === 'unassigned' ? '已全部排房完成' : '无匹配人员'}
                </div>
              ) : (
                poolItems.map((it) => {
                  const prefLbl = [
                    it.prefMode === 'solo' ? '单住' : it.prefMode === 'paired' ? '同住' : '',
                    it.prefRoomType,
                  ]
                    .filter(Boolean)
                    .join('·');
                  return (
                    <DraggableGuestChip
                      key={it.guest.guest_id}
                      dragId={`guest::${it.guest.guest_id}::`}
                      guest={it.guest}
                      subText={[it.guest.dept, it.assignedRoomNo ? `已排 ${it.assignedRoomNo}` : ''].filter(Boolean).join(' · ')}
                      prefBadge={prefLbl || (canEdit ? '偏好' : undefined)}
                      onClickPref={canEdit ? () => openPrefModal(it.guest) : undefined}
                    />
                  );
                })
              )}
            </div>
          </aside>

          {/* 右侧房间矩阵 */}
          <div className="flex-1 overflow-y-auto p-4 space-y-6">
            {roomsByType.length === 0 ? (
              <div className="flex flex-col items-center justify-center py-24 text-center space-y-2">
                <BedDouble className="h-8 w-8 text-[var(--text-tertiary)] opacity-45" />
                <div className="text-[13.5px] text-[var(--text-secondary)]">当前酒店暂无房间库存</div>
                <a href="/" className="text-[12px] text-[var(--accent-text)] hover:underline">
                  前往老版配置酒店房型库存 ↗
                </a>
              </div>
            ) : (
              roomsByType.map(([typeName, rooms]) => (
                <section key={typeName} className="space-y-2.5">
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <h3 className="text-[13.5px] font-semibold text-[var(--text-primary)]">{typeName}</h3>
                      <span className="text-[12px] text-[var(--text-tertiary)] tabular-nums">{rooms.length} 间</span>
                    </div>
                    {canEdit && activeHotel && (
                      <div className="flex items-center gap-1">
                        <Tooltip content="按偏好紧凑整理同房型未锁房间" side="left">
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() =>
                              runRoomAction(
                                'repack_room_type',
                                {
                                  hotel_id: String(activeHotel.id || activeHotel.hotel_id || ''),
                                  room_type: typeName,
                                },
                                `已整理「${typeName}」`,
                              )
                            }
                          >
                            <SlidersHorizontal className="h-3 w-3" />
                            <span>整理</span>
                          </Button>
                        </Tooltip>
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() =>
                            runRoomAction(
                              'add_one_room',
                              {
                                hotel_id: String(activeHotel.id || activeHotel.hotel_id || ''),
                                hotel_name: String(activeHotel.name || activeHotel.hotel_name || ''),
                                room_type: typeName,
                              },
                              `已新增 1 间${typeName}`,
                            )
                          }
                        >
                          <Plus className="h-3 w-3" />
                          <span>加房</span>
                        </Button>
                      </div>
                    )}
                  </div>

                  <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                    {rooms.map((rm) => (
                      <DroppableRoomCard
                        key={rm.room_id}
                        room={rm}
                        guestMap={guestMap}
                        prefs={board?.room_prefs}
                        canEdit={canEdit}
                        onToggleLock={() =>
                          runRoomAction('toggle_lock', { room_id: rm.room_id }, rm.locked ? '已解锁房间' : '已锁定房间')
                        }
                        onRemoveStay={(stayId, guestId) =>
                          stayId
                            ? runRoomAction('remove_stay', { stay_id: stayId }, '已退回待分池')
                            : runRoomAction('remove_guest_from_all', { guest_id: guestId }, '已退回待分池')
                        }
                        onOpenPref={openPrefModal}
                      />
                    ))}
                  </div>
                </section>
              ))
            )}
          </div>
        </div>
      </div>

      {/* 拖拽浮层 */}
      <DragOverlay>
        {activeDragGuest && (
          <div className="rounded-[8px] border border-[var(--border-strong)] bg-[var(--bg-elevated)] px-3 py-2 text-[13px] font-medium text-[var(--text-primary)] shadow-[var(--shadow-popover)]">
            {activeDragGuest.name}
            {activeDragGuest.dept ? <span className="ml-2 text-[11.5px] text-[var(--text-tertiary)]">{activeDragGuest.dept}</span> : null}
          </div>
        )}
      </DragOverlay>

      {/* 住宿偏好弹窗 */}
      <Dialog open={Boolean(prefGuest)} onOpenChange={(open) => !open && setPrefGuest(null)}>
        <DialogContent title={`住宿偏好 · ${prefGuest?.name || ''}`} className="w-[min(90vw,420px)]">
          <form onSubmit={savePref} className="p-5 space-y-4">
            <div className="space-y-1.5">
              <div className="text-[12px] font-medium text-[var(--text-secondary)]">入住方式</div>
              <SegmentedPills
                value={prefMode}
                onChange={setPrefMode}
                items={[
                  { id: 'default', label: '默认拼房' },
                  { id: 'solo', label: '必须单住' },
                ]}
              />
            </div>
            <div className="space-y-1.5">
              <div className="text-[12px] font-medium text-[var(--text-secondary)]">房型偏好</div>
              <div className="flex flex-wrap gap-1.5">
                {['', ...hotelRoomTypeNames].map((rt) => (
                  <button
                    key={rt || '__none__'}
                    type="button"
                    onClick={() => setPrefRoomType(rt)}
                    className={cn(
                      'rounded-full border px-3 py-1 text-[12px] transition-colors cursor-pointer',
                      prefRoomType === rt
                        ? 'border-[var(--btn-primary-bg)] bg-[var(--btn-primary-bg)] text-[var(--btn-primary-text)] font-medium'
                        : 'border-[var(--border-default)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]',
                    )}
                  >
                    {rt || '不限'}
                  </button>
                ))}
              </div>
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="ghost" onClick={() => setPrefGuest(null)}>
                取消
              </Button>
              <Button type="submit" variant="primary">
                保存
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </DndContext>
  );
}
