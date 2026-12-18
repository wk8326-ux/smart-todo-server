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
  AlertTriangle,
  ArrowRightLeft,
  BedDouble,
  CalendarDays,
  Check,
  Download,
  Eraser,
  GanttChart,
  LayoutGrid,
  Loader2,
  Lock,
  Minus,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  RefreshCw,
  Settings2,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  Undo2,
  Unlock,
  UserPlus,
  X,
} from 'lucide-react';
import {
  callAppTool,
  exportLogisticsExcelUrl,
  getLogisticsBoard,
  logisticsRoomAction,
  type AuthSession,
  type GuestRecord,
  type HotelConfig,
  type LogisticsBoard,
  type RoomRecord,
  type RoomStayRecord,
} from '../lib/api';
import { cn } from '../lib/utils';
import {
  Button,
  Dialog,
  DialogContent,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  Input,
  PillSearchInput,
  SegmentedPills,
  Tooltip,
  useToast,
} from './ui/primitives';

const WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六'];

function shortMd(ymd?: string): string {
  if (!ymd || ymd.length < 10) return ymd || '';
  return `${ymd.slice(5, 7)}/${ymd.slice(8, 10)}`;
}

function getWeekdayCn(ymd: string): string {
  const dt = new Date(`${ymd}T00:00:00`);
  return Number.isNaN(dt.getTime()) ? '' : WEEKDAYS[dt.getDay()];
}

function getGuestPref(g: GuestRecord, board?: LogisticsBoard) {
  return g.room_pref || board?.room_prefs?.[g.guest_id] || null;
}

function getEffectiveHotels(board?: LogisticsBoard): Array<HotelConfig & { id: string; name: string }> {
  const raw = board?.hotels_config || board?.hotels || [];
  if (raw.length > 0) {
    return raw.map((h, i) => ({
      ...h,
      id: String(h.id || h.hotel_id || `h_${i}`),
      name: String(h.name || h.hotel_name || '主酒店'),
    }));
  }
  const map = new Map<string, HotelConfig & { id: string; name: string }>();
  for (const r of board?.rooms || []) {
    const id = String(r.hotel_id || r.hotel_name || 'default');
    if (!map.has(id)) {
      map.set(id, { id, name: String(r.hotel_name || '主酒店') });
    }
  }
  return Array.from(map.values());
}

/* ========== 高密度可拖拽人员条（支持待分池 & 房内紧凑单行） ========== */
function CompactGuestRow({
  dragId,
  guest,
  stay,
  windowInfo,
  pref,
  selectedDay,
  inRoom,
  canEdit,
  extraAction,
  onClickPref,
  onRemove,
}: {
  dragId: string;
  guest: GuestRecord;
  stay?: RoomStayRecord;
  windowInfo?: { check_in: string; check_out: string; nights?: number };
  pref?: { mode?: string; room_type_pref?: string; partner_names?: string[] } | null;
  selectedDay: string;
  inRoom?: boolean;
  canEdit: boolean;
  extraAction?: React.ReactNode;
  onClickPref?: () => void;
  onRemove?: () => void;
}) {
  const { attributes, listeners, setNodeRef, isDragging } = useDraggable({
    id: dragId,
    disabled: !canEdit,
  });

  const isMale = guest.gender === '男';
  const isFemale = guest.gender === '女';
  const isStaff = guest.is_staff === 1 || guest.is_staff === true;
  const isVip = Boolean(guest.vip_level);
  const isCheckedIn = Boolean(stay?.checked_in_days?.includes(selectedDay));
  const isLocked = Boolean(stay?.locked);

  const prefModeLbl = pref?.mode === 'solo' ? '单住' : pref?.mode === 'paired' ? '同住' : '';
  const prefText = [prefModeLbl, pref?.room_type_pref || ''].filter(Boolean).join('·');
  const dateRange = stay
    ? `${stay.check_in.slice(8, 10)}-${stay.check_out.slice(8, 10)}`
    : windowInfo
      ? `${shortMd(windowInfo.check_in)}-${shortMd(windowInfo.check_out)}`
      : '';

  if (inRoom) {
    // 房内超紧凑单行：一屏轻松容纳 25-30 间房
    return (
      <div
        ref={setNodeRef}
        {...listeners}
        {...attributes}
        className={cn(
          'group/occ flex items-center justify-between gap-1 rounded-[5px] border px-1.5 py-1 text-[12px] leading-tight transition-colors select-none touch-none',
          canEdit ? 'cursor-grab active:cursor-grabbing' : 'cursor-default',
          isCheckedIn
            ? 'border-emerald-500/35 bg-emerald-500/10'
            : isLocked
              ? 'border-amber-500/35 bg-amber-500/10'
              : 'border-[var(--border-hairline)] bg-[var(--bg-subtle)] hover:border-[var(--border-default)]',
          isDragging && 'opacity-30',
        )}
      >
        <div className="flex min-w-0 flex-1 items-center gap-1">
          <span
            className={cn(
              'h-2 w-2 shrink-0 rounded-full',
              isMale ? 'bg-sky-400' : isFemale ? 'bg-pink-400' : 'bg-zinc-500',
            )}
          />
          <span className="truncate font-medium text-[var(--text-primary)]">{guest.name}</span>
          {isVip && (
            <span className="shrink-0 rounded bg-amber-500/20 px-1 text-[10px] font-semibold text-amber-400">
              V
            </span>
          )}
          {isStaff && (
            <span className="shrink-0 rounded bg-indigo-500/20 px-1 text-[10px] text-indigo-300">工</span>
          )}
          {guest.dept && (
            <span className="min-w-0 truncate text-[10.5px] text-[var(--text-tertiary)]">{guest.dept}</span>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-1">
          {prefText && (
            <button
              type="button"
              onPointerDown={(e) => e.stopPropagation()}
              onClick={(e) => {
                e.stopPropagation();
                onClickPref?.();
              }}
              className={cn(
                'rounded px-1 text-[10px] font-medium cursor-pointer',
                pref?.mode === 'solo'
                  ? 'bg-amber-500/20 text-amber-300'
                  : pref?.mode === 'paired'
                    ? 'bg-violet-500/25 text-violet-300'
                    : 'bg-cyan-500/20 text-cyan-300',
              )}
              title={pref?.partner_names?.length ? `同住绑定：${pref.partner_names.join('、')}` : prefText}
            >
              {prefText}
            </button>
          )}
          {dateRange && (
            <span className="text-[10px] text-[var(--text-tertiary)] tabular-nums hidden xl:inline">{dateRange}</span>
          )}
          {isLocked && <Lock className="h-2.5 w-2.5 text-amber-400" />}
          {isCheckedIn && <Check className="h-2.5 w-2.5 text-emerald-400" />}
          {onRemove && (
            <button
              type="button"
              onPointerDown={(e) => e.stopPropagation()}
              onClick={(e) => {
                e.stopPropagation();
                onRemove();
              }}
              aria-label="移出"
              className="hidden group-hover/occ:inline-flex h-4 w-4 items-center justify-center rounded text-[var(--text-tertiary)] hover:bg-rose-500/20 hover:text-rose-400 cursor-pointer"
            >
              <X className="h-2.5 w-2.5" />
            </button>
          )}
        </div>
      </div>
    );
  }

  // 待分池超紧凑卡片（2 行，44px 高，一屏看 15+ 人）
  return (
    <div
      ref={setNodeRef}
      {...listeners}
      {...attributes}
      className={cn(
        'group rounded-[7px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-2 py-1.5 transition-colors select-none touch-none hover:border-[var(--border-default)]',
        canEdit ? 'cursor-grab active:cursor-grabbing' : 'cursor-default',
        isDragging && 'opacity-30',
      )}
    >
      <div className="flex items-center justify-between gap-1.5">
        <div className="flex min-w-0 flex-1 items-center gap-1.5">
          <span
            className={cn(
              'h-2 w-2 shrink-0 rounded-full',
              isMale ? 'bg-sky-400' : isFemale ? 'bg-pink-400' : 'bg-zinc-500',
            )}
          />
          <span className="truncate text-[12.5px] font-medium text-[var(--text-primary)]">{guest.name}</span>
          {isVip && (
            <span className="shrink-0 rounded bg-amber-500/20 px-1 text-[10px] font-semibold text-amber-400">
              VIP
            </span>
          )}
          {isStaff && (
            <span className="shrink-0 rounded bg-indigo-500/20 px-1 text-[10px] text-indigo-300">员</span>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {dateRange && <span className="text-[10.5px] text-[var(--text-tertiary)] tabular-nums">{dateRange}</span>}
          {extraAction}
        </div>
      </div>

      <div className="mt-1 flex items-center justify-between gap-1.5 pl-3.5 text-[11px]">
        <span className="min-w-0 truncate text-[var(--text-tertiary)]">{guest.dept || '未分组'}</span>
        {canEdit && (
          <button
            type="button"
            onPointerDown={(e) => e.stopPropagation()}
            onClick={(e) => {
              e.stopPropagation();
              onClickPref?.();
            }}
            className={cn(
              'shrink-0 rounded px-1.5 py-0.2 text-[10.5px] font-medium transition-colors cursor-pointer',
              prefText
                ? pref?.mode === 'solo'
                  ? 'bg-amber-500/20 text-amber-300 hover:bg-amber-500/30'
                  : pref?.mode === 'paired'
                    ? 'bg-violet-500/25 text-violet-300 hover:bg-violet-500/35'
                    : 'bg-cyan-500/20 text-cyan-300 hover:bg-cyan-500/30'
                : 'text-[var(--text-tertiary)] opacity-0 group-hover:opacity-100 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]',
            )}
          >
            {prefText || '偏好'}
          </button>
        )}
      </div>
    </div>
  );
}

/* ========== 高密度房间卡（零虚胖留白，语义彩边） ========== */
function HighDensityRoomCard({
  room,
  dayStays,
  guestMap,
  board,
  selectedDay,
  hasConflict,
  isClosedDay,
  canEdit,
  onPickGuest,
  onRenameRoom,
  onRoomOp,
  onRemoveStay,
  onOpenPref,
}: {
  room: RoomRecord;
  dayStays: RoomStayRecord[];
  guestMap: Map<string, GuestRecord>;
  board?: LogisticsBoard;
  selectedDay: string;
  hasConflict: boolean;
  isClosedDay: boolean;
  canEdit: boolean;
  onPickGuest: () => void;
  onRenameRoom: (nextNo: string) => void;
  onRoomOp: (op: string, extra?: Record<string, unknown>) => void;
  onRemoveStay: (stayId: string, guestId: string) => void;
  onOpenPref: (guest: GuestRecord) => void;
}) {
  const { setNodeRef, isOver } = useDroppable({
    id: `room::${room.room_id}`,
    disabled: !canEdit || isClosedDay,
  });

  const [editingNo, setEditingNo] = React.useState(false);
  const [noDraft, setNoDraft] = React.useState(room.room_no || '');

  const cap = Math.max(1, Number(room.capacity || 2) + Number(room.extra_cap || 0));
  const used = dayStays.length;
  const isOverCap = used > cap;
  const isFull = used === cap;
  const allCheckedIn = used > 0 && dayStays.every((s) => s.checked_in_days?.includes(selectedDay));

  const borderTone = isOver
    ? 'border-indigo-400 ring-2 ring-indigo-500/30 bg-indigo-500/10'
    : hasConflict || isOverCap
      ? 'border-rose-500/60 bg-rose-500/[0.04]'
      : room.locked
        ? 'border-amber-500/45 bg-amber-500/[0.03]'
        : allCheckedIn
          ? 'border-emerald-500/40 bg-emerald-500/[0.03]'
          : isFull
            ? 'border-emerald-500/25 bg-[var(--bg-elevated)]'
            : 'border-[var(--border-hairline)] bg-[var(--bg-elevated)] hover:border-[var(--border-default)]';

  return (
    <div
      ref={setNodeRef}
      className={cn(
        'group/rm flex flex-col rounded-[8px] border p-2 transition-all duration-150',
        borderTone,
      )}
    >
      {/* 紧凑房头（1行 22px） */}
      <div className="mb-1.5 flex items-center justify-between gap-1">
        <div className="flex min-w-0 items-center gap-1">
          {editingNo ? (
            <input
              autoFocus
              value={noDraft}
              onChange={(e) => setNoDraft(e.target.value)}
              onBlur={() => {
                setEditingNo(false);
                if (noDraft.trim() && noDraft.trim() !== (room.room_no || '')) {
                  onRenameRoom(noDraft.trim());
                }
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  setEditingNo(false);
                  if (noDraft.trim() && noDraft.trim() !== (room.room_no || '')) {
                    onRenameRoom(noDraft.trim());
                  }
                } else if (e.key === 'Escape') {
                  setNoDraft(room.room_no || '');
                  setEditingNo(false);
                }
              }}
              className="h-5 w-16 rounded border border-[var(--accent)] bg-[var(--bg-input)] px-1 text-[12px] font-semibold tabular-nums focus:outline-none"
            />
          ) : (
            <button
              type="button"
              disabled={!canEdit || isClosedDay}
              onClick={() => {
                setNoDraft(room.room_no || '');
                setEditingNo(true);
              }}
              title="点击修改房号"
              className="truncate text-[12.5px] font-semibold text-[var(--text-primary)] tabular-nums hover:underline cursor-pointer disabled:cursor-default"
            >
              {room.room_no || '未编号'}
            </button>
          )}
          {Number(room.extra_cap || 0) > 0 && (
            <span className="rounded bg-cyan-500/20 px-1 text-[10px] font-medium text-cyan-300 tabular-nums">
              +{room.extra_cap}床
            </span>
          )}
          {hasConflict && <AlertTriangle className="h-3 w-3 shrink-0 text-rose-400" />}
        </div>

        <div className="flex shrink-0 items-center gap-0.5">
          <span
            className={cn(
              'rounded px-1.5 py-0.2 text-[10.5px] font-semibold tabular-nums',
              isOverCap
                ? 'bg-rose-500/20 text-rose-400'
                : isFull
                  ? 'bg-emerald-500/20 text-emerald-400'
                  : used > 0
                    ? 'bg-sky-500/20 text-sky-300'
                    : 'bg-[var(--bg-hover)] text-[var(--text-tertiary)]',
            )}
          >
            {used}/{cap}
          </span>

          {canEdit && !isClosedDay && (
            <>
              <button
                type="button"
                onClick={onPickGuest}
                title="快速调入人员"
                className="inline-flex h-5 w-5 items-center justify-center rounded text-[var(--text-tertiary)] opacity-0 group-hover/rm:opacity-100 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
              >
                <UserPlus className="h-3 w-3" />
              </button>

              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <button
                    type="button"
                    title="房间操作"
                    className={cn(
                      'inline-flex h-5 w-5 items-center justify-center rounded transition-colors cursor-pointer',
                      room.locked
                        ? 'text-amber-400'
                        : 'text-[var(--text-tertiary)] opacity-60 group-hover/rm:opacity-100 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]',
                    )}
                  >
                    {room.locked ? <Lock className="h-3 w-3" /> : <Settings2 className="h-3 w-3" />}
                  </button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem onSelect={() => onRoomOp('toggle_lock')}>
                    {room.locked ? <Unlock className="h-3.5 w-3.5" /> : <Lock className="h-3.5 w-3.5" />}
                    <span>{room.locked ? '解锁房间' : '锁定房间'}</span>
                  </DropdownMenuItem>
                  {used > 0 && (
                    <DropdownMenuItem onSelect={() => onRoomOp('toggle_checkin', { day: selectedDay })}>
                      <Check className="h-3.5 w-3.5" />
                      <span>{allCheckedIn ? '取消今日实住' : '确认今日已入住'}</span>
                    </DropdownMenuItem>
                  )}
                  <DropdownMenuItem onSelect={() => onRoomOp('extra_bed')}>
                    <Plus className="h-3.5 w-3.5" />
                    <span>加床 (+1)</span>
                  </DropdownMenuItem>
                  {Number(room.extra_cap || 0) > 0 && (
                    <DropdownMenuItem onSelect={() => onRoomOp('reduce_bed')}>
                      <Minus className="h-3.5 w-3.5" />
                      <span>减床 (-1)</span>
                    </DropdownMenuItem>
                  )}
                  <DropdownMenuSeparator />
                  <DropdownMenuItem danger onSelect={() => onRoomOp('delete_room')}>
                    <Trash2 className="h-3.5 w-3.5" />
                    <span>删除此房</span>
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </>
          )}
        </div>
      </div>

      {/* 房内成员（紧凑零黑坑） */}
      <div className="space-y-1">
        {used === 0 ? (
          <button
            type="button"
            disabled={!canEdit || isClosedDay}
            onClick={onPickGuest}
            className={cn(
              'flex h-7 w-full items-center justify-center rounded-[5px] border border-dashed text-[11px] transition-colors',
              isOver
                ? 'border-indigo-400 text-indigo-300 bg-indigo-500/10'
                : 'border-[var(--border-hairline)] text-[var(--text-tertiary)] hover:border-[var(--border-default)] hover:text-[var(--text-secondary)]',
              canEdit && !isClosedDay ? 'cursor-pointer' : 'cursor-default',
            )}
          >
            {isOver ? '松手入住' : '空房 · 拖入或点击'}
          </button>
        ) : (
          dayStays.map((st) => {
            const g = guestMap.get(st.guest_id) || { guest_id: st.guest_id, name: '未知' };
            return (
              <CompactGuestRow
                key={st.stay_id || `${room.room_id}_${st.guest_id}`}
                dragId={`guest::${g.guest_id}::${room.room_id}`}
                guest={g}
                stay={st}
                pref={getGuestPref(g, board)}
                selectedDay={selectedDay}
                inRoom
                canEdit={canEdit && !isClosedDay}
                onClickPref={() => onOpenPref(g)}
                onRemove={() => onRemoveStay(String(st.stay_id || ''), g.guest_id)}
              />
            );
          })
        )}
      </div>
    </div>
  );
}

/* ========== 主组件：住宿排房完整专业版 ========== */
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
  const [selectedDay, setSelectedDay] = React.useState('');
  const [viewMode, setViewMode] = React.useState<'cards' | 'gantt'>('cards');
  const [poolCollapsed, setPoolCollapsed] = React.useState(false);
  const [poolScope, setPoolScope] = React.useState<'hotel' | 'unassigned' | 'other'>('hotel');
  const [poolSearch, setPoolSearch] = React.useState('');
  const [sexFilter, setSexFilter] = React.useState<'all' | '男' | '女'>('all');
  const [activeDragGuest, setActiveDragGuest] = React.useState<GuestRecord | null>(null);
  const [busyAction, setBusyAction] = React.useState('');

  // 弹窗：选人入房 / 偏好与绑定同住 / 酒店房型配置
  const [pickerRoom, setPickerRoom] = React.useState<RoomRecord | null>(null);
  const [pickerQuery, setPickerQuery] = React.useState('');
  const [prefGuest, setPrefGuest] = React.useState<GuestRecord | null>(null);
  const [prefMode, setPrefMode] = React.useState<'default' | 'solo' | 'paired'>('default');
  const [prefRoomType, setPrefRoomType] = React.useState('');
  const [prefPartnerId, setPrefPartnerId] = React.useState('');

  const [hotelModal, setHotelModal] = React.useState<{
    mode: 'add' | 'edit';
    id?: string;
    name: string;
    active_from: string;
    active_to: string;
    types: Array<{ id?: string; name: string; cap: number; count: number; unit_price: number }>;
  } | null>(null);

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
  const hotels = React.useMemo(() => getEffectiveHotels(board), [board]);

  React.useEffect(() => {
    if (hotels.length > 0 && !hotels.some((h) => h.id === selectedHotelId)) {
      setSelectedHotelId(hotels[0].id);
    }
  }, [hotels, selectedHotelId]);

  const activeHotel = React.useMemo(
    () => hotels.find((h) => h.id === selectedHotelId) || hotels[0] || null,
    [hotels, selectedHotelId],
  );

  const timelineDays = React.useMemo(() => {
    const raw = board?.timeline_days || [];
    if (raw.length > 0) return raw;
    const s = new Set<string>();
    for (const st of board?.room_stays || []) {
      if (st.check_in) s.add(st.check_in);
    }
    return s.size > 0 ? Array.from(s).sort() : [new Date().toISOString().slice(0, 10)];
  }, [board]);

  const closedSet = React.useMemo(() => {
    const globalClosed = board?.closed_days || [];
    const byHotel = activeHotel && board?.closed_days_by_hotel?.[activeHotel.id] ? board.closed_days_by_hotel[activeHotel.id] : [];
    return new Set([...globalClosed, ...byHotel]);
  }, [board, activeHotel]);

  React.useEffect(() => {
    if (!timelineDays.length) return;
    if (!selectedDay || !timelineDays.includes(selectedDay)) {
      const openDay = timelineDays.find((d) => !closedSet.has(d)) || timelineDays[0];
      setSelectedDay(openDay);
    }
  }, [timelineDays, selectedDay, closedSet]);

  const effectiveDay = selectedDay || timelineDays[0] || '';
  const isClosedDay = closedSet.has(effectiveDay);

  const activeGuests = React.useMemo(
    () => (board?.guests || []).filter((g) => g.guest_id && (!g.status || g.status === 'active') && g.attendance_status !== 'cancelled'),
    [board],
  );
  const guestMap = React.useMemo(() => new Map(activeGuests.map((g) => [g.guest_id, g])), [activeGuests]);

  const activeStays = React.useMemo(
    () => (board?.room_stays || []).filter((s) => s.status !== 'cancelled' && guestMap.has(s.guest_id)),
    [board, guestMap],
  );

  const staysByRoom = React.useMemo(() => {
    const map = new Map<string, RoomStayRecord[]>();
    for (const st of activeStays) {
      const arr = map.get(st.room_id) || [];
      arr.push(st);
      map.set(st.room_id, arr);
    }
    return map;
  }, [activeStays]);

  const hotelRooms = React.useMemo(() => {
    const all = board?.rooms || [];
    if (!activeHotel) return all;
    return all.filter((r) => (r.hotel_id ? r.hotel_id === activeHotel.id : (r.hotel_name || '主酒店') === activeHotel.name));
  }, [board, activeHotel]);

  const hotelRoomIds = React.useMemo(() => new Set(hotelRooms.map((r) => r.room_id)), [hotelRooms]);
  const tripWindows = board?.guest_trip_windows || {};
  const validHotelIds = React.useMemo(() => new Set(hotels.map((h) => h.id)), [hotels]);

  const getGuestHotelId = React.useCallback(
    (g: GuestRecord) => {
      const h = String(g.assigned_hotel_id || board?.hotel_assignments?.[g.guest_id] || '').trim();
      return h && validHotelIds.has(h) ? h : '';
    },
    [board, validHotelIds],
  );

  // 每日时间轴统计（完全按老版精确口径：每晚 已排 / 应住 / 冲突 / 封账）
  const dayStats = React.useMemo(() => {
    const out = new Map<string, { assigned: number; expected: number; conflictCount: number }>();
    const hotelAssignedGuests = activeHotel ? activeGuests.filter((g) => getGuestHotelId(g) === activeHotel.id) : [];
    const hasHotelScope = Boolean(activeHotel && (hotelAssignedGuests.length > 0 || activeStays.some((s) => hotelRoomIds.has(s.room_id))));

    for (const d of timelineDays) {
      const anyStayOnDay = new Set<string>();
      const assignedOnDay = new Set<string>();
      for (const st of activeStays) {
        if (!(st.check_in <= d && d < st.check_out)) continue;
        anyStayOnDay.add(st.guest_id);
        if (!hasHotelScope || hotelRoomIds.has(st.room_id)) {
          assignedOnDay.add(st.guest_id);
        }
      }
      const expectedSet = new Set(assignedOnDay);
      const baseList = hasHotelScope ? hotelAssignedGuests : activeGuests;
      for (const g of baseList) {
        if (anyStayOnDay.has(g.guest_id)) continue;
        if (hasHotelScope && g.assigned_hotel_from && d < g.assigned_hotel_from) continue;
        const w = tripWindows[g.guest_id];
        if (!w || (w.check_in <= d && d < w.check_out)) {
          expectedSet.add(g.guest_id);
        }
      }
      const conflictCount = (board?.stay_conflicts || []).filter(
        (c) => c.day === d && (!c.room_id || hotelRoomIds.has(c.room_id)),
      ).length;
      out.set(d, { assigned: assignedOnDay.size, expected: expectedSet.size, conflictCount });
    }
    return out;
  }, [timelineDays, activeHotel, activeGuests, activeStays, hotelRoomIds, tripWindows, getGuestHotelId, board]);

  // 三个待分池（本店当日待排 / 未分店 / 他店）
  const pools = React.useMemo(() => {
    const stayedDaySet = new Set<string>();
    for (const st of activeStays) {
      if (st.check_in <= effectiveDay && effectiveDay < st.check_out) stayedDaySet.add(st.guest_id);
    }
    const unassigned: GuestRecord[] = [];
    const hotelPending: GuestRecord[] = [];
    const other: GuestRecord[] = [];

    for (const g of activeGuests) {
      const gh = getGuestHotelId(g);
      if (!gh) {
        unassigned.push(g);
      } else if (activeHotel && gh === activeHotel.id) {
        if (g.assigned_hotel_from && effectiveDay < g.assigned_hotel_from) continue;
        const w = tripWindows[g.guest_id];
        const needs = !w || (w.check_in <= effectiveDay && effectiveDay < w.check_out);
        if (needs && !stayedDaySet.has(g.guest_id)) hotelPending.push(g);
      } else {
        other.push(g);
      }
    }
    return { hotel: hotelPending, unassigned, other };
  }, [activeGuests, activeStays, effectiveDay, activeHotel, tripWindows, getGuestHotelId]);

  const filteredPool = React.useMemo(() => {
    const base = pools[poolScope] || [];
    const q = poolSearch.trim().toLowerCase();
    return base.filter((g) => {
      if (sexFilter !== 'all' && g.gender !== sexFilter) return false;
      if (q && !`${g.name} ${g.dept || ''} ${g.mobile || ''}`.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [pools, poolScope, poolSearch, sexFilter]);

  const roomsByType = React.useMemo(() => {
    const map = new Map<string, RoomRecord[]>();
    for (const r of hotelRooms) {
      const key = r.room_type || '标准房型';
      const arr = map.get(key) || [];
      arr.push(r);
      map.set(key, arr);
    }
    return Array.from(map.entries());
  }, [hotelRooms]);

  const conflictRoomSet = React.useMemo(() => {
    const s = new Set<string>();
    for (const c of board?.stay_conflicts || []) {
      if (c.day === effectiveDay && c.room_id) s.add(c.room_id);
    }
    return s;
  }, [board, effectiveDay]);

  const capConflictByHotel = React.useMemo(
    () => new Map((board?.hotel_cap_conflicts || []).map((c) => [c.hotel_id, c])),
    [board],
  );

  // 上报实时排房上下文给右侧 AI 同屏助手
  React.useEffect(() => {
    if (!onUiContextChange || !board) return;
    const st = dayStats.get(effectiveDay);
    onUiContextChange(
      [
        `当前视图：住宿排房（${activeHotel?.name || '酒店'} · ${effectiveDay} 周${getWeekdayCn(effectiveDay)}）`,
        `当晚已排 ${st?.assigned ?? 0} / 应住 ${st?.expected ?? 0} 人${isClosedDay ? '（已封账）' : ''}`,
        `本店待排 ${pools.hotel.length} 人，未分店 ${pools.unassigned.length} 人`,
        pools.hotel.length > 0 ? `本店待排：${pools.hotel.slice(0, 25).map((g) => g.name).join('、')}` : '',
      ]
        .filter(Boolean)
        .join('\n'),
    );
  }, [onUiContextChange, board, activeHotel, effectiveDay, dayStats, isClosedDay, pools]);

  const runAction = async (action: string, payload: Record<string, unknown>, okMsg: string) => {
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
      setActiveDragGuest(guestMap.get(id.split('::')[1]) || null);
    }
  };

  const handleDragEnd = async (ev: DragEndEvent) => {
    setActiveDragGuest(null);
    if (!canEdit || isClosedDay || !ev.over) return;
    const activeId = String(ev.active.id || '');
    const overId = String(ev.over.id || '');
    if (!activeId.startsWith('guest::')) return;
    const [, guestId, sourceRoomId] = activeId.split('::');
    if (!guestId) return;

    if (overId === 'pool::unassign' && sourceRoomId) {
      await runAction('remove_guest_from_all', { guest_id: guestId }, '已退回待分池');
      return;
    }
    if (overId.startsWith('room::')) {
      const targetRoomId = overId.slice(6);
      if (targetRoomId === sourceRoomId) return;
      await runAction(
        'place_guest_stay',
        { room_id: targetRoomId, guest_id: guestId, from_day: effectiveDay, check_cap: true },
        '已更新房间分配',
      );
    }
  };

  const openPrefModal = (g: GuestRecord) => {
    const p = getGuestPref(g, board);
    setPrefGuest(g);
    setPrefMode((p?.mode as 'default' | 'solo' | 'paired') || 'default');
    setPrefRoomType(p?.room_type_pref || '');
    setPrefPartnerId(p?.partner_ids?.find((id) => id !== g.guest_id) || '');
  };

  const savePref = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!prefGuest) return;
    const payload: Record<string, unknown> =
      prefMode === 'paired' && prefPartnerId
        ? { guest_ids: [prefGuest.guest_id, prefPartnerId], mode: 'paired', room_type_pref: prefRoomType }
        : { guest_id: prefGuest.guest_id, mode: prefMode, room_type_pref: prefRoomType, unbind: prefMode !== 'paired' };
    await runAction('set_room_pref', payload, `已保存「${prefGuest.name}」住宿偏好`);
    setPrefGuest(null);
  };

  const openAddHotelModal = () => {
    setHotelModal({
      mode: 'add',
      name: '',
      active_from: '',
      active_to: '',
      types: [
        { name: '标间', cap: 2, count: 20, unit_price: 0 },
        { name: '大床', cap: 1, count: 10, unit_price: 0 },
      ],
    });
  };

  const openEditHotelModal = (h: HotelConfig & { id: string; name: string }) => {
    const rts = h.roomTypes || h.room_types || [];
    setHotelModal({
      mode: 'edit',
      id: h.id,
      name: h.name,
      active_from: h.active_from || '',
      active_to: h.active_to || '',
      types:
        rts.length > 0
          ? rts.map((t) => ({
              id: t.id,
              name: t.name,
              cap: Number(t.cap ?? t.capacity ?? 2),
              count: Number(t.count ?? 10),
              unit_price: Number(t.unit_price ?? 0),
            }))
          : [{ name: '标间', cap: 2, count: 10, unit_price: 0 }],
    });
  };

  const saveHotelModal = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!hotelModal || !hotelModal.name.trim()) return;
    try {
      await callAppTool('app_logistics_room_action', {
        task_id: projectId,
        action: 'save_hotel',
        payload: {
          hotel_id: hotelModal.mode === 'edit' ? hotelModal.id : '',
          name: hotelModal.name.trim(),
          active_from: hotelModal.active_from,
          active_to: hotelModal.active_to,
          room_types: hotelModal.types.map((t) => ({
            ...(t.id ? { id: t.id } : {}),
            name: t.name.trim() || '标间',
            capacity: Math.max(1, Number(t.cap) || 2),
            count: Math.max(1, Number(t.count) || 1),
            unit_price: Number(t.unit_price) || 0,
          })),
        },
      });
      toast(hotelModal.mode === 'add' ? '已新增酒店与房型' : '已更新酒店配置', 'success');
      setHotelModal(null);
      qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
      qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
    } catch (err) {
      toast(err instanceof Error ? err.message : '保存酒店配置失败', 'error');
    }
  };

  const hotelRoomTypeNames = React.useMemo(() => {
    const s = new Set<string>();
    for (const rt of activeHotel?.roomTypes || activeHotel?.room_types || []) {
      if (rt.name) s.add(rt.name);
    }
    for (const r of hotelRooms) {
      if (r.room_type) s.add(r.room_type);
    }
    return Array.from(s);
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
        {/* 第 1 行：酒店卡片切换 + 核心批量动作 */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] px-3 py-2">
          <div className="flex flex-wrap items-center gap-1.5">
            {hotels.map((h) => {
              const hRms = (board?.rooms || []).filter((r) => (r.hotel_id ? r.hotel_id === h.id : (r.hotel_name || '主酒店') === h.name));
              const hCap = hRms.reduce((s, r) => s + Number(r.capacity || 2) + Number(r.extra_cap || 0), 0);
              const hUsedGuests = hRms.reduce(
                (s, r) => s + (staysByRoom.get(r.room_id) || []).filter((st) => st.check_in <= effectiveDay && effectiveDay < st.check_out).length,
                0,
              );
              const hUsedRms = hRms.filter((r) =>
                (staysByRoom.get(r.room_id) || []).some((st) => st.check_in <= effectiveDay && effectiveDay < st.check_out),
              ).length;
              const cf = capConflictByHotel.get(h.id);
              const isAct = h.id === activeHotel?.id;

              return (
                <div
                  key={h.id}
                  className={cn(
                    'inline-flex items-center gap-2 rounded-[8px] border px-2.5 py-1 text-[12px] transition-all cursor-pointer select-none',
                    isAct
                      ? 'border-[var(--border-strong)] bg-[var(--bg-active)] text-[var(--text-primary)]'
                      : 'border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--text-secondary)] hover:border-[var(--border-default)]',
                    cf && 'border-rose-500/50',
                  )}
                  onClick={() => setSelectedHotelId(h.id)}
                >
                  <span className="font-semibold">{h.name}</span>
                  <span className="text-[11px] text-[var(--text-tertiary)] tabular-nums">
                    {hUsedGuests}/{hCap}人 · {hUsedRms}/{hRms.length}房
                  </span>
                  {cf && (
                    <span className="rounded bg-rose-500/20 px-1 text-[10.5px] font-medium text-rose-400 tabular-nums">
                      缺{cf.shortage}床
                    </span>
                  )}
                  {isAct && canEdit && session.is_admin && (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        openEditHotelModal(h);
                      }}
                      title="配置酒店与房型配额"
                      className="rounded p-0.5 text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                    >
                      <Settings2 className="h-3 w-3" />
                    </button>
                  )}
                </div>
              );
            })}
            {canEdit && session.is_admin && (
              <Tooltip content="添加新酒店与房型配额" side="bottom">
                <button
                  type="button"
                  onClick={openAddHotelModal}
                  className="inline-flex h-7 w-7 items-center justify-center rounded-[8px] border border-dashed border-[var(--border-default)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  <Plus className="h-3.5 w-3.5" />
                </button>
              </Tooltip>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {canEdit && activeHotel && (
              <>
                <Button
                  size="sm"
                  variant="primary"
                  disabled={isClosedDay || busyAction === 'rough_assign'}
                  onClick={() =>
                    runAction('rough_assign', { hotel_id: activeHotel.id, day: effectiveDay }, '已完成智能粗排')
                  }
                >
                  <Sparkles className="h-3.5 w-3.5" />
                  <span>粗排</span>
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={busyAction === 'undo'}
                  onClick={() => runAction('undo', {}, '已撤回上一步')}
                >
                  <Undo2 className="h-3.5 w-3.5" />
                  <span>撤回</span>
                </Button>

                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button size="sm" variant="ghost" disabled={isClosedDay}>
                      <Eraser className="h-3.5 w-3.5" />
                      <span>清空</span>
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    <DropdownMenuItem
                      onSelect={() =>
                        runAction('clear_unlocked', { hotel_id: activeHotel.id, day: effectiveDay }, '已清空本店当日未锁房')
                      }
                    >
                      清空本店 {shortMd(effectiveDay)} 未锁房
                    </DropdownMenuItem>
                    <DropdownMenuItem
                      onSelect={() =>
                        runAction('clear_unlocked', { hotel_id: activeHotel.id, scope: 'hotel_all' }, '已清空本店全期未锁房')
                      }
                    >
                      清空本店全期未锁房
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </>
            )}

            <a
              href={exportLogisticsExcelUrl(projectId, 'rooms')}
              className="inline-flex h-7 items-center gap-1 rounded-full border border-[var(--border-default)] bg-[var(--bg-elevated)] px-3 text-[12px] font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
            >
              <Download className="h-3.5 w-3.5" />
              <span>导出</span>
            </a>

            <Button size="sm" variant="ghost" onClick={() => boardQuery.refetch()} disabled={boardQuery.isFetching}>
              <RefreshCw className={cn('h-3.5 w-3.5', boardQuery.isFetching && 'animate-spin')} />
            </Button>
          </div>
        </div>

        {/* 第 2 行：完整按日时间轴 + 按日卡片/甘特双视图 + 本店封账 */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] bg-[var(--bg-subtle)]/60 px-3 py-1.5">
          <div className="flex min-w-0 flex-1 items-center gap-1 overflow-x-auto pb-0.5">
            <CalendarDays className="h-3.5 w-3.5 shrink-0 text-[var(--text-tertiary)] mr-1" />
            {timelineDays.map((d) => {
              const st = dayStats.get(d) || { assigned: 0, expected: 0, conflictCount: 0 };
              const isAct = d === effectiveDay;
              const isClosed = closedSet.has(d);
              const isDone = st.expected > 0 && st.assigned >= st.expected && st.conflictCount === 0;
              const hasPending = st.expected > st.assigned;
              const hasCf = st.conflictCount > 0 || st.assigned > st.expected;

              return (
                <button
                  key={d}
                  type="button"
                  onClick={() => setSelectedDay(d)}
                  className={cn(
                    'flex shrink-0 items-center gap-1.5 rounded-[7px] border px-2 py-1 text-[11.5px] transition-all cursor-pointer tabular-nums',
                    isAct
                      ? 'border-[var(--btn-primary-bg)] bg-[var(--btn-primary-bg)] text-[var(--btn-primary-text)] font-semibold'
                      : 'border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--text-secondary)] hover:border-[var(--border-default)] hover:text-[var(--text-primary)]',
                  )}
                >
                  <span
                    className={cn(
                      'h-1.5 w-1.5 rounded-full shrink-0',
                      hasCf
                        ? 'bg-rose-400'
                        : isDone
                          ? 'bg-emerald-400'
                          : hasPending
                            ? 'bg-amber-400'
                            : 'bg-zinc-500',
                    )}
                  />
                  <span>
                    {shortMd(d)}
                    <span className="ml-0.5 opacity-65 text-[10.5px]">周{getWeekdayCn(d)}</span>
                  </span>
                  <span className={cn('text-[10.5px]', isAct ? 'opacity-85' : 'text-[var(--text-tertiary)]')}>
                    {st.assigned}/{st.expected}
                  </span>
                  {isClosed && <Lock className="h-2.5 w-2.5 text-emerald-400" />}
                </button>
              );
            })}
          </div>

          <div className="flex shrink-0 items-center gap-1.5">
            <div className="inline-flex items-center gap-0.5 rounded-full bg-[var(--bg-elevated)] border border-[var(--border-hairline)] p-0.5">
              <button
                type="button"
                onClick={() => setViewMode('cards')}
                className={cn(
                  'inline-flex h-6 items-center gap-1 rounded-full px-2.5 text-[11.5px] cursor-pointer transition-colors',
                  viewMode === 'cards' ? 'bg-[var(--bg-active)] font-medium text-[var(--text-primary)]' : 'text-[var(--text-secondary)]',
                )}
              >
                <LayoutGrid className="h-3 w-3" />
                <span>日卡片</span>
              </button>
              <button
                type="button"
                onClick={() => setViewMode('gantt')}
                className={cn(
                  'inline-flex h-6 items-center gap-1 rounded-full px-2.5 text-[11.5px] cursor-pointer transition-colors',
                  viewMode === 'gantt' ? 'bg-[var(--bg-active)] font-medium text-[var(--text-primary)]' : 'text-[var(--text-secondary)]',
                )}
              >
                <GanttChart className="h-3 w-3" />
                <span>甘特</span>
              </button>
            </div>

            {canEdit && activeHotel && (
              <Button
                size="sm"
                variant="secondary"
                onClick={() =>
                  runAction(
                    isClosedDay ? 'reopen_day' : 'close_day',
                    { hotel_id: activeHotel.id, day: effectiveDay },
                    isClosedDay ? `已解锁 ${shortMd(effectiveDay)}` : `已封账锁定 ${shortMd(effectiveDay)}`,
                  )
                }
                className={isClosedDay ? 'border-emerald-500/40 text-emerald-400' : ''}
              >
                {isClosedDay ? <Unlock className="h-3 w-3" /> : <Lock className="h-3 w-3" />}
                <span>{isClosedDay ? '解锁重审' : '本店封账'}</span>
              </Button>
            )}
          </div>
        </div>

        {/* 主画布：左侧可折叠待分池 + 右侧高密度房间矩阵 / 甘特图 */}
        <div className="flex min-h-0 flex-1 overflow-hidden">
          {viewMode === 'cards' && !poolCollapsed && (
            <aside
              ref={setPoolDropRef}
              className={cn(
                'flex w-[248px] shrink-0 flex-col border-r border-[var(--border-hairline)] bg-[var(--bg-subtle)]/40 transition-colors',
                isPoolOver && 'bg-amber-500/10',
              )}
            >
              <div className="space-y-1.5 border-b border-[var(--border-hairline)] p-2">
                <div className="flex items-center justify-between gap-1">
                  <SegmentedPills
                    value={poolScope}
                    onChange={setPoolScope}
                    items={[
                      { id: 'hotel', label: '本店', count: pools.hotel.length },
                      { id: 'unassigned', label: '未分', count: pools.unassigned.length },
                      { id: 'other', label: '他店', count: pools.other.length },
                    ]}
                  />
                  <button
                    type="button"
                    onClick={() => setPoolCollapsed(true)}
                    title="收起待排池"
                    className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                  >
                    <PanelLeftClose className="h-3.5 w-3.5" />
                  </button>
                </div>

                <div className="flex items-center gap-1">
                  <PillSearchInput value={poolSearch} onChange={setPoolSearch} placeholder="搜姓名/部门…" className="flex-1" />
                  <div className="inline-flex rounded-full border border-[var(--border-hairline)] p-0.5 text-[11px]">
                    {(['all', '男', '女'] as const).map((sx) => (
                      <button
                        key={sx}
                        type="button"
                        onClick={() => setSexFilter(sx)}
                        className={cn(
                          'rounded-full px-1.5 py-0.5 cursor-pointer',
                          sexFilter === sx ? 'bg-[var(--bg-active)] font-medium text-[var(--text-primary)]' : 'text-[var(--text-tertiary)]',
                        )}
                      >
                        {sx === 'all' ? '全' : sx}
                      </button>
                    ))}
                  </div>
                </div>
              </div>

              <div className="flex-1 overflow-y-auto p-2 space-y-1">
                {isPoolOver && (
                  <div className="rounded-[6px] border border-dashed border-amber-400 bg-amber-500/15 py-1.5 text-center text-[11.5px] text-amber-300">
                    松手移回待分池
                  </div>
                )}
                {filteredPool.length === 0 ? (
                  <div className="py-10 text-center text-[12px] text-[var(--text-tertiary)]">
                    {poolScope === 'hotel' ? '当日待排已清零' : '无匹配人员'}
                  </div>
                ) : (
                  filteredPool.map((g) => (
                    <CompactGuestRow
                      key={g.guest_id}
                      dragId={`guest::${g.guest_id}::`}
                      guest={g}
                      windowInfo={tripWindows[g.guest_id]}
                      pref={getGuestPref(g, board)}
                      selectedDay={effectiveDay}
                      canEdit={canEdit && !isClosedDay}
                      onClickPref={() => openPrefModal(g)}
                      extraAction={
                        canEdit && activeHotel && poolScope !== 'hotel' ? (
                          <button
                            type="button"
                            onPointerDown={(e) => e.stopPropagation()}
                            onClick={(e) => {
                              e.stopPropagation();
                              runAction(
                                poolScope === 'unassigned' ? 'assign_guests_hotel' : 'transfer_guest_hotel',
                                poolScope === 'unassigned'
                                  ? { hotel_id: activeHotel.id, guest_ids: [g.guest_id] }
                                  : { guest_id: g.guest_id, hotel_id: activeHotel.id, from_day: effectiveDay },
                                `已调配「${g.name}」至 ${activeHotel.name}`,
                              );
                            }}
                            title={`调入 ${activeHotel.name}`}
                            className="inline-flex h-5 items-center gap-0.5 rounded bg-indigo-500/20 px-1.5 text-[10px] font-medium text-indigo-300 hover:bg-indigo-500/35 cursor-pointer"
                          >
                            <ArrowRightLeft className="h-2.5 w-2.5" />
                            <span>调入</span>
                          </button>
                        ) : undefined
                      }
                    />
                  ))
                )}
              </div>
            </aside>
          )}

          {/* 右侧主画布 */}
          <div className="relative flex-1 overflow-auto p-3">
            {viewMode === 'cards' && poolCollapsed && (
              <button
                type="button"
                onClick={() => setPoolCollapsed(false)}
                className="mb-2 inline-flex h-7 items-center gap-1.5 rounded-full border border-[var(--border-default)] bg-[var(--bg-elevated)] px-3 text-[12px] text-[var(--text-primary)] hover:bg-[var(--bg-hover)] cursor-pointer"
              >
                <PanelLeftOpen className="h-3.5 w-3.5" />
                <span>展开待排池 ({pools.hotel.length})</span>
              </button>
            )}

            {viewMode === 'cards' ? (
              roomsByType.length === 0 ? (
                <div className="flex flex-col items-center justify-center py-24 text-center space-y-2">
                  <BedDouble className="h-8 w-8 text-[var(--text-tertiary)] opacity-45" />
                  <div className="text-[13.5px] text-[var(--text-secondary)]">暂无酒店房型库存</div>
                  {canEdit && session.is_admin && (
                    <Button size="sm" variant="primary" onClick={openAddHotelModal}>
                      <Plus className="h-3.5 w-3.5" />
                      <span>添加酒店</span>
                    </Button>
                  )}
                </div>
              ) : (
                <div className="space-y-4">
                  {roomsByType.map(([typeName, rooms]) => {
                    const typeUsed = rooms.filter((r) =>
                      (staysByRoom.get(r.room_id) || []).some((st) => st.check_in <= effectiveDay && effectiveDay < st.check_out),
                    ).length;
                    return (
                      <section key={typeName} className="space-y-2">
                        <div className="flex items-center justify-between">
                          <div className="flex items-center gap-2">
                            <span className="h-2 w-2 rounded-full bg-indigo-400" />
                            <h3 className="text-[13px] font-semibold text-[var(--text-primary)]">{typeName}</h3>
                            <span className="text-[11.5px] text-[var(--text-tertiary)] tabular-nums">
                              已用 {typeUsed} / {rooms.length} 间
                            </span>
                          </div>
                          {canEdit && !isClosedDay && activeHotel && (
                            <div className="flex items-center gap-1">
                              <Button
                                size="sm"
                                variant="ghost"
                                onClick={() =>
                                  runAction(
                                    'repack_room_type',
                                    { hotel_id: activeHotel.id, room_type: typeName },
                                    `已整理「${typeName}」`,
                                  )
                                }
                              >
                                <SlidersHorizontal className="h-3 w-3" />
                                <span>整理</span>
                              </Button>
                              <Button
                                size="sm"
                                variant="ghost"
                                onClick={() =>
                                  runAction(
                                    'add_one_room',
                                    { hotel_id: activeHotel.id, hotel_name: activeHotel.name, room_type: typeName },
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

                        {/* 超高密度自适应网格：一屏轻松扫 25–30 间房，零大黑坑 */}
                        <div className="grid gap-2 [grid-template-columns:repeat(auto-fill,minmax(204px,1fr))]">
                          {rooms.map((rm) => {
                            const dayStays = (staysByRoom.get(rm.room_id) || []).filter(
                              (st) => st.check_in <= effectiveDay && effectiveDay < st.check_out,
                            );
                            return (
                              <HighDensityRoomCard
                                key={rm.room_id}
                                room={rm}
                                dayStays={dayStays}
                                guestMap={guestMap}
                                board={board}
                                selectedDay={effectiveDay}
                                hasConflict={conflictRoomSet.has(rm.room_id)}
                                isClosedDay={isClosedDay}
                                canEdit={canEdit}
                                onPickGuest={() => {
                                  setPickerRoom(rm);
                                  setPickerQuery('');
                                }}
                                onRenameRoom={(nextNo) =>
                                  runAction('rename_room', { room_id: rm.room_id, room_no: nextNo }, `已改房号为 ${nextNo}`)
                                }
                                onRoomOp={(op, extra) =>
                                  runAction(op, { room_id: rm.room_id, ...(extra || {}) }, '已更新房间状态')
                                }
                                onRemoveStay={(stayId, guestId) =>
                                  stayId
                                    ? runAction('remove_stay', { stay_id: stayId }, '已退回待分池')
                                    : runAction('remove_guest_from_all', { guest_id: guestId }, '已退回待分池')
                                }
                                onOpenPref={openPrefModal}
                              />
                            );
                          })}
                        </div>
                      </section>
                    );
                  })}
                </div>
              )
            ) : (
              /* 房态甘特图（全周期跨夜连住一览，点击日期跳回当日卡片） */
              <div className="overflow-auto rounded-[8px] border border-[var(--border-hairline)]">
                <table className="w-full border-separate border-spacing-0 text-[11.5px]">
                  <thead>
                    <tr>
                      <th className="sticky left-0 top-0 z-30 w-[124px] border-b border-r border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-2.5 py-2 text-left font-semibold">
                        房号 · 房型
                      </th>
                      {timelineDays.map((d) => (
                        <th
                          key={d}
                          onClick={() => {
                            setSelectedDay(d);
                            setViewMode('cards');
                          }}
                          className={cn(
                            'sticky top-0 z-20 min-w-[92px] border-b border-r border-[var(--border-hairline)] px-2 py-1.5 text-center font-medium tabular-nums cursor-pointer hover:bg-[var(--bg-hover)]',
                            d === effectiveDay ? 'bg-[var(--bg-active)] text-[var(--text-primary)]' : 'bg-[var(--bg-subtle)] text-[var(--text-secondary)]',
                          )}
                        >
                          <div>{shortMd(d)}</div>
                          <div className="text-[10px] opacity-65">周{getWeekdayCn(d)}</div>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {hotelRooms.map((rm) => {
                      const rStays = staysByRoom.get(rm.room_id) || [];
                      return (
                        <tr key={rm.room_id} className="hover:bg-[var(--bg-hover)]">
                          <td className="sticky left-0 z-10 border-b border-r border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-2.5 py-1.5 font-medium tabular-nums whitespace-nowrap">
                            <span>{rm.room_no || '—'}</span>
                            <span className="ml-1.5 text-[10.5px] text-[var(--text-tertiary)]">{rm.room_type}</span>
                          </td>
                          {timelineDays.map((d) => {
                            const hits = rStays.filter((st) => st.check_in <= d && d < st.check_out);
                            return (
                              <td
                                key={d}
                                onClick={() => {
                                  setSelectedDay(d);
                                  setViewMode('cards');
                                }}
                                className={cn(
                                  'border-b border-r border-[var(--border-hairline)] px-1 py-1 align-top cursor-pointer',
                                  d === effectiveDay && 'bg-[var(--bg-hover)]/50',
                                )}
                              >
                                <div className="flex flex-wrap gap-0.5">
                                  {hits.map((st) => {
                                    const g = guestMap.get(st.guest_id);
                                    const isM = g?.gender === '男';
                                    return (
                                      <span
                                        key={st.stay_id || st.guest_id}
                                        className={cn(
                                          'rounded px-1 py-0.2 text-[10.5px] font-medium truncate max-w-[82px]',
                                          isM ? 'bg-sky-500/20 text-sky-300' : 'bg-pink-500/20 text-pink-300',
                                        )}
                                      >
                                        {g?.name || '未知'}
                                      </span>
                                    );
                                  })}
                                </div>
                              </td>
                            );
                          })}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* 拖拽浮层 */}
      <DragOverlay>
        {activeDragGuest && (
          <div className="rounded-[7px] border border-indigo-400 bg-[var(--bg-elevated)] px-2.5 py-1.5 text-[12.5px] font-medium text-[var(--text-primary)] shadow-[var(--shadow-popover)]">
            {activeDragGuest.name}
            {activeDragGuest.dept ? <span className="ml-1.5 text-[11px] text-[var(--text-tertiary)]">{activeDragGuest.dept}</span> : null}
          </div>
        )}
      </DragOverlay>

      {/* 快速调入人员弹窗 */}
      <Dialog open={Boolean(pickerRoom)} onOpenChange={(open) => !open && setPickerRoom(null)}>
        <DialogContent title={`调入人员至 ${pickerRoom?.room_no || ''}`} className="w-[min(92vw,440px)]">
          <div className="p-4 space-y-3">
            <PillSearchInput value={pickerQuery} onChange={setPickerQuery} placeholder="搜索姓名 / 部门 / 手机号…" />
            <div className="max-h-72 overflow-y-auto divide-y divide-[var(--border-hairline)]">
              {activeGuests
                .filter((g) => {
                  const q = pickerQuery.trim().toLowerCase();
                  return !q || `${g.name} ${g.dept || ''} ${g.mobile || ''}`.toLowerCase().includes(q);
                })
                .slice(0, 60)
                .map((g) => (
                  <button
                    key={g.guest_id}
                    type="button"
                    onClick={() => {
                      if (!pickerRoom) return;
                      runAction(
                        'place_guest_stay',
                        { room_id: pickerRoom.room_id, guest_id: g.guest_id, from_day: effectiveDay, check_cap: true },
                        `已安排「${g.name}」入住 ${pickerRoom.room_no}`,
                      );
                      setPickerRoom(null);
                    }}
                    className="flex w-full items-center justify-between py-2 px-1.5 text-left text-[12.5px] hover:bg-[var(--bg-hover)] rounded cursor-pointer"
                  >
                    <span className="flex items-center gap-2">
                      <span className={cn('h-2 w-2 rounded-full', g.gender === '男' ? 'bg-sky-400' : 'bg-pink-400')} />
                      <span className="font-medium">{g.name}</span>
                      <span className="text-[11.5px] text-[var(--text-tertiary)]">{g.dept || ''}</span>
                    </span>
                    <span className="text-[11px] text-[var(--text-tertiary)] tabular-nums">
                      {tripWindows[g.guest_id]
                        ? `${shortMd(tripWindows[g.guest_id].check_in)}-${shortMd(tripWindows[g.guest_id].check_out)}`
                        : ''}
                    </span>
                  </button>
                ))}
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* 住宿偏好 + 绑定同住人弹窗 */}
      <Dialog open={Boolean(prefGuest)} onOpenChange={(open) => !open && setPrefGuest(null)}>
        <DialogContent title={`住宿偏好 · ${prefGuest?.name || ''}`} className="w-[min(92vw,440px)]">
          <form onSubmit={savePref} className="p-5 space-y-4">
            <div className="space-y-1.5">
              <div className="text-[12px] font-medium text-[var(--text-secondary)]">入住方式</div>
              <SegmentedPills
                value={prefMode}
                onChange={setPrefMode}
                items={[
                  { id: 'default', label: '默认拼房' },
                  { id: 'solo', label: '必须单住' },
                  { id: 'paired', label: '绑定同住' },
                ]}
              />
            </div>

            {prefMode === 'paired' && (
              <div className="space-y-1">
                <label className="text-[12px] font-medium text-[var(--text-secondary)]">选择同住人</label>
                <select
                  value={prefPartnerId}
                  onChange={(e) => setPrefPartnerId(e.target.value)}
                  className="h-8 w-full rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-input)] px-2 text-[13px] text-[var(--text-primary)]"
                >
                  <option value="">请选择同住嘉宾…</option>
                  {activeGuests
                    .filter((g) => g.guest_id !== prefGuest?.guest_id)
                    .map((g) => (
                      <option key={g.guest_id} value={g.guest_id}>
                        {g.name} {g.dept ? `(${g.dept})` : ''}
                      </option>
                    ))}
                </select>
              </div>
            )}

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

      {/* 新增 / 编辑酒店与房型配额弹窗 */}
      <Dialog open={Boolean(hotelModal)} onOpenChange={(open) => !open && setHotelModal(null)}>
        <DialogContent
          title={hotelModal?.mode === 'add' ? '添加酒店与房型配额' : '编辑酒店与房型配额'}
          className="w-[min(94vw,560px)]"
        >
          {hotelModal && (
            <form onSubmit={saveHotelModal} className="p-5 space-y-4">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div className="space-y-1">
                  <label className="text-[12px] text-[var(--text-secondary)]">酒店名称 *</label>
                  <Input
                    value={hotelModal.name}
                    onChange={(e) => setHotelModal({ ...hotelModal, name: e.target.value })}
                    placeholder="如：市区酒店"
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-[12px] text-[var(--text-secondary)]">启用首晚</label>
                  <Input
                    value={hotelModal.active_from}
                    onChange={(e) => setHotelModal({ ...hotelModal, active_from: e.target.value })}
                    placeholder="留空不限"
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-[12px] text-[var(--text-secondary)]">启用末晚</label>
                  <Input
                    value={hotelModal.active_to}
                    onChange={(e) => setHotelModal({ ...hotelModal, active_to: e.target.value })}
                    placeholder="留空不限"
                  />
                </div>
              </div>

              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-[12px] font-medium text-[var(--text-secondary)]">房型配额（名称 / 人数 / 房数 / 单价）</span>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() =>
                      setHotelModal({
                        ...hotelModal,
                        types: [...hotelModal.types, { name: '新房型', cap: 2, count: 5, unit_price: 0 }],
                      })
                    }
                  >
                    <Plus className="h-3 w-3" />
                    <span>加房型</span>
                  </Button>
                </div>
                <div className="space-y-1.5 max-h-52 overflow-y-auto">
                  {hotelModal.types.map((t, idx) => (
                    <div key={idx} className="grid grid-cols-[1.4fr_68px_72px_84px_28px] gap-1.5 items-center">
                      <Input
                        value={t.name}
                        onChange={(e) => {
                          const next = [...hotelModal.types];
                          next[idx] = { ...t, name: e.target.value };
                          setHotelModal({ ...hotelModal, types: next });
                        }}
                      />
                      <Input
                        type="number"
                        min={1}
                        max={6}
                        value={t.cap}
                        onChange={(e) => {
                          const next = [...hotelModal.types];
                          next[idx] = { ...t, cap: Number(e.target.value) || 1 };
                          setHotelModal({ ...hotelModal, types: next });
                        }}
                      />
                      <Input
                        type="number"
                        min={1}
                        max={200}
                        value={t.count}
                        onChange={(e) => {
                          const next = [...hotelModal.types];
                          next[idx] = { ...t, count: Number(e.target.value) || 1 };
                          setHotelModal({ ...hotelModal, types: next });
                        }}
                      />
                      <Input
                        type="number"
                        min={0}
                        step={10}
                        value={t.unit_price}
                        onChange={(e) => {
                          const next = [...hotelModal.types];
                          next[idx] = { ...t, unit_price: Number(e.target.value) || 0 };
                          setHotelModal({ ...hotelModal, types: next });
                        }}
                      />
                      <button
                        type="button"
                        onClick={() =>
                          setHotelModal({
                            ...hotelModal,
                            types: hotelModal.types.filter((_, i) => i !== idx),
                          })
                        }
                        className="inline-flex h-7 w-7 items-center justify-center rounded text-[var(--text-tertiary)] hover:text-rose-400 cursor-pointer"
                      >
                        <X className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  ))}
                </div>
              </div>

              <div className="flex justify-end gap-2 pt-2 border-t border-[var(--border-hairline)]">
                <Button variant="ghost" onClick={() => setHotelModal(null)}>
                  取消
                </Button>
                <Button type="submit" variant="primary">
                  保存配置
                </Button>
              </div>
            </form>
          )}
        </DialogContent>
      </Dialog>
    </DndContext>
  );
}
