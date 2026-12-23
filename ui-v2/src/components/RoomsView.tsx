import * as React from 'react';
import {
  DndContext,
  DragOverlay,
  PointerSensor,
  pointerWithin,
  rectIntersection,
  useDraggable,
  useDroppable,
  useSensor,
  useSensors,
  type CollisionDetection,
  type DragEndEvent,
  type DragStartEvent,
} from '@dnd-kit/core';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useVirtualizer } from '@tanstack/react-virtual';
import { Command } from 'cmdk';
import { Group, Panel, useDefaultLayout, type PanelImperativeHandle } from 'react-resizable-panels';
import {
  AlertTriangle,
  ArrowRightLeft,
  ArrowUpDown,
  BedDouble,
  Calculator,
  CalendarDays,
  Check,
  Crown,
  Download,
  Eraser,
  Filter,
  GanttChart,
  LayoutGrid,
  Link2,
  Loader2,
  Lock,
  Minus,
  MoreHorizontal,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Settings2,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  Undo2,
  Unlock,
  UserCheck,
  UserPlus,
  X,
} from 'lucide-react';
import {
  callAppTool,
  exportLogisticsExcelUrl,
  getLogisticsBoard,
  logisticsRoomAction,
  type RoomActionName,
  type AuthSession,
  type GuestRecord,
  type HotelConfig,
  type LogisticsBoard,
  type RoomRecord,
  type RoomStayRecord,
  type StayConflictRecord,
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
  Popover,
  PopoverContent,
  PopoverTrigger,
  ResizeSeparator,
  SegmentedPills,
  Tooltip,
  UnderlineTabs,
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

function addDaysYmd(ymd: string, delta: number): string {
  if (!ymd || ymd.length < 10) return ymd;
  const dt = new Date(`${ymd}T00:00:00`);
  if (Number.isNaN(dt.getTime())) return ymd;
  dt.setDate(dt.getDate() + delta);
  const y = dt.getFullYear();
  const m = String(dt.getMonth() + 1).padStart(2, '0');
  const d = String(dt.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function rtPrefMatches(pref: string, actual: string): boolean {
  const p = String(pref || '').trim();
  const a = String(actual || '').trim();
  if (!p || !a) return true;
  if (a.includes(p) || p.includes(a)) return true;
  if (p === '标间' && (a.includes('双床') || a.includes('标准'))) return true;
  if (p === '大床' && (a.includes('大床') || a.includes('单间'))) return true;
  if (p === '套房' && a.includes('套')) return true;
  return false;
}

/** 工作人员图形图标（与老版一致：实心人像剪影，非丑陋文字块） */
function StaffIcon() {
  return (
    <span
      title="工作人员"
      className="inline-flex h-3.5 w-3.5 shrink-0 items-center justify-center text-amber-400"
    >
      <svg viewBox="0 0 24 24" width="12" height="12" fill="currentColor" aria-hidden="true">
        <circle cx="12" cy="7.5" r="4.3" />
        <path d="M4 20.5c0-3.9 3.6-6.5 8-6.5s8 2.6 8 6.5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1z" />
      </svg>
    </span>
  );
}

interface ResolvedPref {
  mode: 'default' | 'solo' | 'paired';
  roomTypePref: string;
  groupId: string;
  teammates: GuestRecord[];
}

const ROOM_SORT_MODE_KEY = 'zywoo_v2_room_sort_mode';

function extractRoomNoNum(roomNo?: string): number | null {
  const m = String(roomNo || '').match(/\d+/);
  return m ? Number.parseInt(m[0], 10) : null;
}

function compareByRoomNo(a: RoomRecord, b: RoomRecord): number {
  const na = extractRoomNoNum(a.room_no);
  const nb = extractRoomNoNum(b.room_no);
  if (na !== null && nb !== null && na !== nb) return na - nb;
  if (na !== null && nb === null) return -1;
  if (na === null && nb !== null) return 1;
  const cmpText = String(a.room_no || '').localeCompare(String(b.room_no || ''), 'zh-CN', { numeric: true });
  if (cmpText !== 0) return cmpText;
  return String(a.room_id || '').localeCompare(String(b.room_id || ''));
}

function resolveGuestPref(g: GuestRecord, groupMembersMap: Map<string, GuestRecord[]>): ResolvedPref {
  const modeRaw = String(g.room_pref_mode || g.room_pref?.mode || '').trim();
  const roomTypePref = String(g.room_type_pref || g.room_pref?.room_type_pref || '').trim();
  const groupId = String(g.room_group_id || g.room_pref?.group_id || '').trim();
  const teammates = groupId
    ? (groupMembersMap.get(groupId) || []).filter((x) => x.guest_id !== g.guest_id)
    : [];
  const mode: 'default' | 'solo' | 'paired' =
    modeRaw === 'solo' ? 'solo' : modeRaw === 'paired' || teammates.length > 0 ? 'paired' : 'default';
  return { mode, roomTypePref, groupId, teammates };
}

function PrefPill({
  pref,
  actualRoomType,
  canEdit,
  onClick,
  showEmptyHover,
}: {
  pref: ResolvedPref;
  actualRoomType?: string;
  canEdit: boolean;
  onClick?: () => void;
  showEmptyHover?: boolean;
}) {
  const mismatch = Boolean(actualRoomType && pref.roomTypePref && !rtPrefMatches(pref.roomTypePref, actualRoomType));

  let iconNode: React.ReactNode = null;
  let text = '';
  let cls = '';
  let tip = '点击设置住宿偏好';

  if (pref.mode === 'solo') {
    iconNode = <Lock className="h-2.5 w-2.5 shrink-0" />;
    text = pref.roomTypePref ? `单住·${pref.roomTypePref}` : '单住';
    cls = mismatch
      ? 'bg-rose-500/25 text-rose-700 dark:text-rose-300 border-rose-500/50'
      : 'bg-amber-500/20 text-amber-700 dark:text-amber-300 border-amber-500/35';
    tip = `必须单住${pref.roomTypePref ? ` · 偏好${pref.roomTypePref}` : ''}${mismatch ? '（当前房型不符！）' : ''}`;
  } else if (pref.mode === 'paired') {
    iconNode = <Link2 className="h-2.5 w-2.5 shrink-0" />;
    text = pref.roomTypePref ? `同住·${pref.roomTypePref}` : '同住';
    cls = mismatch
      ? 'bg-rose-500/25 text-rose-700 dark:text-rose-300 border-rose-500/50'
      : 'bg-violet-500/25 text-violet-700 dark:text-violet-300 border-violet-500/40';
    tip = `绑定同住：${pref.teammates.map((t) => t.name).join('、') || '已分组'}${pref.roomTypePref ? ` · 偏好${pref.roomTypePref}` : ''}${mismatch ? '（当前房型不符！）' : ''}`;
  } else if (pref.roomTypePref) {
    text = pref.roomTypePref;
    cls = mismatch
      ? 'bg-rose-500/25 text-rose-700 dark:text-rose-300 border-rose-500/50'
      : 'bg-cyan-500/20 text-cyan-700 dark:text-cyan-300 border-cyan-500/35';
    tip = `偏好房型：${pref.roomTypePref}${mismatch ? '（当前房型不符！）' : ''}`;
  }

  if (!text) {
    if (!showEmptyHover || !canEdit) return null;
    return (
      <button
        type="button"
        onPointerDown={(e) => e.stopPropagation()}
        onClick={(e) => {
          e.stopPropagation();
          onClick?.();
        }}
        className="shrink-0 rounded px-1 text-[10px] text-[var(--text-tertiary)] opacity-0 group-hover:opacity-100 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
      >
        偏好
      </button>
    );
  }

  return (
    <button
      type="button"
      disabled={!canEdit}
      onPointerDown={(e) => e.stopPropagation()}
      onClick={(e) => {
        e.stopPropagation();
        onClick?.();
      }}
      title={tip}
      className={cn(
        'inline-flex shrink-0 items-center gap-0.5 rounded border px-1 py-0 text-[10px] font-medium leading-[15px] whitespace-nowrap transition-opacity',
        cls,
        canEdit ? 'cursor-pointer hover:opacity-85' : 'cursor-default',
      )}
    >
      {iconNode}
      <span>{text}</span>
    </button>
  );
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
    if (!map.has(id)) map.set(id, { id, name: String(r.hotel_name || '主酒店') });
  }
  return Array.from(map.values());
}

/* ========== 高密度可拖拽人员条（房内 & 待分池双态，全部图形化图标 + 偏好彩标） ========== */
const roomsCollisionDetection: CollisionDetection = (args) => {
  const pointerHits = pointerWithin(args);
  if (pointerHits.length > 0) return pointerHits;
  return rectIntersection(args);
};

const CompactGuestRow = React.memo(function CompactGuestRow({
  dragId,
  guest,
  stay,
  windowInfo,
  pref,
  actualRoomType,
  selectedDay,
  inRoom,
  isSearchHit,
  isPending,
  canEdit,
  extraAction,
  onClickRow,
  onClickPref,
  onToggleCheckin,
  onRemove,
}: {
  dragId: string;
  guest: GuestRecord;
  stay?: RoomStayRecord;
  windowInfo?: { check_in: string; check_out: string; nights?: number };
  pref: ResolvedPref;
  actualRoomType?: string;
  selectedDay: string;
  inRoom?: boolean;
  isSearchHit?: boolean;
  isPending?: boolean;
  canEdit: boolean;
  extraAction?: React.ReactNode;
  onClickRow?: () => void;
  onClickPref?: () => void;
  onToggleCheckin?: () => void;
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
  const isContinuing = Boolean(stay && stay.check_in < selectedDay);

  const dateRange = stay
    ? `${stay.check_in.slice(8, 10)}-${stay.check_out.slice(8, 10)}`
    : windowInfo
      ? `${shortMd(windowInfo.check_in)}-${shortMd(windowInfo.check_out)}`
      : '';

  if (inRoom) {
    return (
      <div
        ref={setNodeRef}
        {...listeners}
        {...attributes}
        onClick={(e) => {
          e.stopPropagation();
          onClickRow?.();
        }}
        title={`${guest.name} · ${guest.dept || '未分组'}${stay ? ` · ${shortMd(stay.check_in)}–${shortMd(stay.check_out)}` : ''}（点击调整入住日期/拆段换房，拖拽可换房）`}
        className={cn(
          'group/occ flex items-center justify-between gap-1 rounded-[5px] border px-1.5 py-1 text-[12px] leading-tight transition-colors select-none touch-none',
          canEdit ? 'cursor-grab active:cursor-grabbing' : 'cursor-pointer',
          isSearchHit
            ? 'border-amber-400 bg-amber-500/20 ring-1 ring-amber-400/50'
            : isMale
              ? 'border-sky-500/45 bg-sky-500/[0.09] hover:border-sky-500/70'
              : isFemale
                ? 'border-pink-500/45 bg-pink-500/[0.09] hover:border-pink-500/70'
                : 'border-[var(--border-hairline)] bg-[var(--bg-subtle)] hover:border-[var(--border-default)]',
          isCheckedIn && !isSearchHit && 'ring-1 ring-emerald-500/40',
          isPending && 'opacity-75 ring-1 ring-indigo-400/50',
          isDragging && 'opacity-30',
        )}
      >
          <div className="flex min-w-0 flex-1 items-center gap-1">
            {(() => {
              const nextDayStr = selectedDay ? addDaysYmd(selectedDay, 1) : '';
              const isArr = Boolean(stay && stay.check_in === selectedDay);
              const isDep = Boolean(stay && nextDayStr && stay.check_out === nextDayStr);
              if (stay && (isArr || isDep) && onToggleCheckin) {
                return (
                  <button
                    type="button"
                    disabled={!canEdit}
                    onPointerDown={(e) => e.stopPropagation()}
                    onClick={(e) => {
                      e.stopPropagation();
                      onToggleCheckin();
                    }}
                    title={
                      isArr
                        ? isCheckedIn
                          ? '已确认入住（点击取消）'
                          : '今日到达 · 点击确认入住'
                        : isCheckedIn
                          ? '已确认退房（点击取消）'
                          : '明日退房 · 点击确认明日退房'
                    }
                    className={cn(
                      'inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full text-[9.5px] font-bold transition-colors cursor-pointer disabled:cursor-default',
                      isCheckedIn
                        ? 'bg-emerald-500 text-white'
                        : isArr
                          ? 'border border-sky-500/70 bg-sky-500/15 text-sky-700 dark:text-sky-300 hover:bg-sky-500/30'
                          : 'border border-amber-500/70 bg-amber-500/15 text-amber-700 dark:text-amber-300 hover:bg-amber-500/30',
                    )}
                  >
                    {isCheckedIn ? <Check className="h-2.5 w-2.5" /> : isArr ? '到' : '退'}
                  </button>
                );
              }
              if (stay) {
                return (
                  <span
                    title="续住中（无需重复确认）"
                    className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full border border-[var(--border-default)] opacity-55"
                  />
                );
              }
              return null;
            })()}

            {isStaff && <StaffIcon />}
            {isVip && (
              <span title={`VIP：${guest.vip_level}`} className="inline-flex shrink-0 text-amber-400">
                <Crown className="h-3 w-3" />
              </span>
            )}
            <span className="truncate font-medium text-[var(--text-primary)]">{guest.name}</span>
            {(pref.mode !== 'default' || pref.roomTypePref) && (
              <button
                type="button"
                onPointerDown={(e) => e.stopPropagation()}
                onClick={(e) => {
                  e.stopPropagation();
                  onClickPref?.();
                }}
                title={`${pref.mode === 'solo' ? '单住独享' : pref.mode === 'paired' ? `同住：${pref.teammates.map((t) => t.name).join('、') || '已配对'}` : ''}${pref.roomTypePref ? ` · 偏好${pref.roomTypePref}` : ''}`}
                className={cn(
                  'shrink-0 rounded px-1 py-0 text-[9.5px] font-medium leading-4 cursor-pointer',
                  pref.mode === 'solo'
                    ? 'bg-amber-500/20 text-amber-700 dark:text-amber-300'
                    : pref.mode === 'paired'
                      ? 'bg-violet-500/20 text-violet-700 dark:text-violet-300'
                      : 'bg-cyan-500/20 text-cyan-700 dark:text-cyan-300',
                )}
              >
                {pref.mode === 'solo' ? '单' : pref.mode === 'paired' ? '同' : pref.roomTypePref?.slice(0, 1) || '偏'}
              </button>
            )}
          </div>

          <div className="flex shrink-0 items-center gap-0.5">
            {isContinuing && (
              <span title="前晚续住" className="text-[9.5px] text-sky-500 dark:text-sky-400">
                续
              </span>
            )}
            {isPending && <Loader2 className="h-3 w-3 shrink-0 animate-spin text-indigo-400" aria-label="同步中" />}
            {isLocked && <Lock className="h-2.5 w-2.5 text-amber-500 dark:text-amber-400" />}
            {isCheckedIn && <Check className="h-2.5 w-2.5 text-emerald-700 dark:text-emerald-400" />}
            {onRemove && (
              <button
                type="button"
                onPointerDown={(e) => e.stopPropagation()}
                onClick={(e) => {
                  e.stopPropagation();
                  onRemove();
                }}
                aria-label="移出房间"
                className="inline-flex h-4 w-4 items-center justify-center rounded text-[var(--text-tertiary)] opacity-45 group-hover/occ:opacity-100 hover:bg-rose-500/20 hover:text-rose-500 cursor-pointer"
              >
                <X className="h-2.5 w-2.5" />
              </button>
            )}
          </div>
      </div>
    );
  }

  // 待分池超紧凑卡片
  return (
    <div
      ref={setNodeRef}
      {...listeners}
      {...attributes}
      className={cn(
        'group rounded-[7px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-2 py-1.5 transition-colors select-none touch-none hover:border-[var(--border-default)]',
        canEdit ? 'cursor-grab active:cursor-grabbing' : 'cursor-default',
        isPending && 'opacity-75 ring-1 ring-indigo-400/50',
        isDragging && 'opacity-30',
      )}
    >
      <div className="flex items-center justify-between gap-1.5">
        <div className="flex min-w-0 flex-1 items-center gap-1">
          <span
            className={cn(
              'h-2 w-2 shrink-0 rounded-full',
              isMale ? 'bg-sky-400' : isFemale ? 'bg-pink-400' : 'bg-zinc-500',
            )}
          />
          {isStaff && <StaffIcon />}
          {isVip && (
            <span title={`VIP：${guest.vip_level}`} className="inline-flex shrink-0 text-amber-400">
              <Crown className="h-3 w-3" />
            </span>
          )}
          <span className="truncate text-[12.5px] font-medium text-[var(--text-primary)]">{guest.name}</span>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {isPending && <Loader2 className="h-3 w-3 shrink-0 animate-spin text-indigo-400" aria-label="同步中" />}
          {dateRange && <span className="text-[10.5px] text-[var(--text-tertiary)] tabular-nums">{dateRange}</span>}
          {extraAction}
        </div>
      </div>

      <div className="mt-1 flex items-center justify-between gap-1.5 pl-3 text-[11px]">
        <span className="min-w-0 truncate text-[var(--text-tertiary)]">{guest.dept || '未分组'}</span>
        <PrefPill pref={pref} canEdit={canEdit} onClick={onClickPref} showEmptyHover />
      </div>
    </div>
  );
}, (prev, next) => (
  prev.dragId === next.dragId &&
  prev.guest === next.guest &&
  prev.stay === next.stay &&
  prev.windowInfo === next.windowInfo &&
  prev.pref.mode === next.pref.mode &&
  prev.pref.roomTypePref === next.pref.roomTypePref &&
  prev.pref.groupId === next.pref.groupId &&
  prev.pref.teammates.length === next.pref.teammates.length &&
  prev.actualRoomType === next.actualRoomType &&
  prev.selectedDay === next.selectedDay &&
  prev.inRoom === next.inRoom &&
  prev.isSearchHit === next.isSearchHit &&
  prev.isPending === next.isPending &&
  prev.canEdit === next.canEdit
));

/* ========== 高密度房间卡 ========== */
const HighDensityRoomCard = React.memo(function HighDensityRoomCard({
  room,
  dayStays,
  guestMap,
  groupMembersMap,
  selectedDay,
  conflict,
  mixedApprovalNote,
  selected,
  onToggleSelect,
  matchedGuestIds,
  pendingGuestIds,
  isClosedDay,
  canEdit,
  onPickGuest,
  onRenameRoom,
  onRoomOp,
  onRemoveStay,
  onOpenStayModal,
  onOpenPref,
  onToggleStayCheckin,
  onOpenConflict,
}: {
  room: RoomRecord;
  dayStays: RoomStayRecord[];
  guestMap: Map<string, GuestRecord>;
  groupMembersMap: Map<string, GuestRecord[]>;
  selectedDay: string;
  conflict?: StayConflictRecord;
  mixedApprovalNote?: string;
  selected?: boolean;
  onToggleSelect?: () => void;
  matchedGuestIds: Set<string>;
  pendingGuestIds?: Set<string>;
  isClosedDay: boolean;
  canEdit: boolean;
  onPickGuest: () => void;
  onRenameRoom: (nextNo: string) => void;
  onRoomOp: (op: RoomActionName, extra?: Record<string, unknown>) => void;
  onRemoveStay: (stayId: string, guestId: string) => void;
  onOpenStayModal: (stay: RoomStayRecord) => void;
  onOpenPref: (guest: GuestRecord) => void;
  onToggleStayCheckin: (stayId: string) => void;
  onOpenConflict: (c: StayConflictRecord) => void;
}) {
  const { setNodeRef, isOver } = useDroppable({
    id: `room::${room.room_id}`,
    disabled: !canEdit || isClosedDay,
  });

  const [editingNo, setEditingNo] = React.useState(false);
  const [noDraft, setNoDraft] = React.useState(room.room_no || '');

  const placeholders = (room.slots || []).filter((s) => s.type === 'placeholder');
  const cap = Math.max(1, Number(room.capacity || 2) + Number(room.extra_cap || 0));
  const used = dayStays.length + placeholders.length;
  const isOverCap = used > cap;
  const hasSoloGuest = dayStays.some((st) => (guestMap.get(st.guest_id)?.room_pref_mode || '') === 'solo');
  const isFull = used === cap || (hasSoloGuest && used > 0);
  const allCheckedIn = dayStays.length > 0 && dayStays.every((s) => s.checked_in_days?.includes(selectedDay));
  const hasSearchHit = dayStays.some((s) => matchedGuestIds.has(s.guest_id));

  const borderTone = isOver
    ? 'border-indigo-400 ring-2 ring-indigo-500/30 bg-indigo-500/10'
    : selected
      ? 'border-[var(--accent)] ring-2 ring-[var(--accent)]/35 bg-[var(--accent-soft)]/25'
    : conflict || isOverCap
      ? 'border-rose-500/65 bg-rose-500/[0.04]'
      : hasSearchHit
        ? 'border-amber-400/75 ring-1 ring-amber-400/30 bg-[var(--bg-elevated)]'
        : room.locked
          ? 'border-amber-500/45 bg-amber-500/[0.03]'
          : allCheckedIn
            ? 'border-emerald-500/40 bg-emerald-500/[0.03]'
            : isFull
              ? 'border-emerald-500/25 bg-[var(--bg-elevated)]'
              : 'border-[var(--border-hairline)] bg-[var(--bg-elevated)] hover:border-[var(--border-default)]';

  return (
    <div ref={setNodeRef} className={cn('group/rm flex flex-col rounded-[8px] border p-1.5 transition-all duration-150', borderTone)}>
      {/* 房头 */}
      <div className="mb-1.5 flex items-center justify-between gap-1">
        <div className="flex min-w-0 items-center gap-1">
          {canEdit && onToggleSelect && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                onToggleSelect();
              }}
              title={selected ? '取消选中此房' : '选中此房以批量操作'}
              className={cn(
                'inline-flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-[3px] border transition-all cursor-pointer',
                selected
                  ? 'border-[var(--accent)] bg-[var(--accent)] text-white'
                  : 'border-[var(--border-default)] opacity-0 group-hover/rm:opacity-100 hover:border-[var(--accent)]',
              )}
            >
              {selected && <Check className="h-2.5 w-2.5" />}
            </button>
          )}
          {editingNo ? (
            <input
              autoFocus
              value={noDraft}
              onChange={(e) => setNoDraft(e.target.value)}
              onBlur={() => {
                setEditingNo(false);
                if (noDraft.trim() && noDraft.trim() !== (room.room_no || '')) onRenameRoom(noDraft.trim());
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  setEditingNo(false);
                  if (noDraft.trim() && noDraft.trim() !== (room.room_no || '')) onRenameRoom(noDraft.trim());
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
            <span className="rounded bg-cyan-500/20 px-1 text-[10px] font-medium text-cyan-700 dark:text-cyan-300 tabular-nums">
              +{room.extra_cap}床
            </span>
          )}
          {conflict && (
            <button
              type="button"
              onClick={() => onOpenConflict(conflict)}
              title={`${conflict.desc}（点击解决冲突）`}
              className="inline-flex items-center text-rose-400 hover:text-rose-700 dark:text-rose-300 cursor-pointer"
            >
              <AlertTriangle className="h-3.5 w-3.5" />
            </button>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-0.5">
          <span
            className={cn(
              'rounded px-1.5 py-0.2 text-[10.5px] font-semibold tabular-nums',
              isOverCap
                ? 'bg-rose-500/20 text-rose-600 dark:text-rose-400'
                : hasSoloGuest && used < cap
                  ? 'bg-amber-500/20 text-amber-700 dark:text-amber-300'
                  : isFull
                    ? 'bg-emerald-500/20 text-emerald-700 dark:text-emerald-400'
                    : used > 0
                      ? 'bg-sky-500/20 text-sky-700 dark:text-sky-300'
                      : 'bg-[var(--bg-hover)] text-[var(--text-tertiary)]',
            )}
          >
            {hasSoloGuest && used < cap ? '单住' : `${used}/${cap}`}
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
                    title="房间操作（锁房/占位/加减床/实住/删房）"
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
                    <span>{room.locked ? '解锁房间' : '锁定房间（粗排跳过）'}</span>
                  </DropdownMenuItem>
                  {dayStays.length > 0 && (
                    <DropdownMenuItem onSelect={() => onRoomOp('toggle_checkin', { day: selectedDay })}>
                      <Check className="h-3.5 w-3.5" />
                      <span>{allCheckedIn ? '取消今日实住' : '确认今日已入住'}</span>
                    </DropdownMenuItem>
                  )}
                  <DropdownMenuItem onSelect={() => onRoomOp('add_placeholder', { label: '单住占位' })}>
                    <UserCheck className="h-3.5 w-3.5" />
                    <span>设为单住占位</span>
                  </DropdownMenuItem>
                  <DropdownMenuItem onSelect={() => onRoomOp('extra_bed')}>
                    <Plus className="h-3.5 w-3.5" />
                    <span>增加床位 (+1)</span>
                  </DropdownMenuItem>
                  {Number(room.extra_cap || 0) > 0 && (
                    <DropdownMenuItem onSelect={() => onRoomOp('reduce_bed')}>
                      <Minus className="h-3.5 w-3.5" />
                      <span>减少床位 (-1)</span>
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

      {/* 房内成员 + 单住占位 */}
      <div className="space-y-1">
        {used === 0 ? (
          <button
            type="button"
            disabled={!canEdit || isClosedDay}
            onClick={onPickGuest}
            className={cn(
              'flex h-7 w-full items-center justify-center rounded-[5px] border border-dashed text-[11px] transition-colors',
              isOver
                ? 'border-indigo-400 text-indigo-700 dark:text-indigo-300 bg-indigo-500/10'
                : 'border-[var(--border-hairline)] text-[var(--text-tertiary)] hover:border-[var(--border-default)] hover:text-[var(--text-secondary)]',
              canEdit && !isClosedDay ? 'cursor-pointer' : 'cursor-default',
            )}
          >
            {isOver ? '松手入住' : '空房 · 拖入或点击'}
          </button>
        ) : (
          <>
            {dayStays.map((st) => {
              const g = guestMap.get(st.guest_id) || { guest_id: st.guest_id, name: '未知' };
              return (
                <CompactGuestRow
                  key={st.stay_id || `${room.room_id}_${st.guest_id}`}
                  dragId={`guest::${g.guest_id}::${room.room_id}`}
                  guest={g}
                  stay={st}
                  pref={resolveGuestPref(g, groupMembersMap)}
                  actualRoomType={room.room_type}
                  selectedDay={selectedDay}
                  inRoom
                  isSearchHit={matchedGuestIds.has(g.guest_id)}
                  isPending={Boolean(pendingGuestIds?.has(g.guest_id))}
                  canEdit={canEdit && !isClosedDay}
                  onClickRow={() => onOpenStayModal(st)}
                  onClickPref={() => onOpenPref(g)}
                  onToggleCheckin={() => onToggleStayCheckin(String(st.stay_id || ''))}
                  onRemove={() => onRemoveStay(String(st.stay_id || ''), g.guest_id)}
                />
              );
            })}
            {placeholders.map((_ph, idx) => (
              <div
                key={`ph_${idx}`}
                className="flex items-center justify-between rounded-[5px] border border-dashed border-amber-500/40 bg-amber-500/10 px-2 py-1 text-[11px] text-amber-700 dark:text-amber-300"
              >
                <span>预留占位</span>
                {canEdit && !isClosedDay && (
                  <button
                    type="button"
                    onClick={() => onRoomOp('remove_slot', { placeholder_index: idx })}
                    className="hover:text-rose-700 dark:text-rose-300 cursor-pointer"
                  >
                    <X className="h-3 w-3" />
                  </button>
                )}
              </div>
            ))}
            {(() => {
              const emptySlots = Math.max(0, cap - used);
              if (emptySlots <= 0) return null;
              const soloStay = dayStays.find((st) => (guestMap.get(st.guest_id)?.room_pref_mode || '') === 'solo');
              const soloGuest = soloStay ? guestMap.get(soloStay.guest_id) : null;
              return Array.from({ length: emptySlots }).map((_, eIdx) =>
                soloGuest ? (
                  <div
                    key={`solo_${eIdx}`}
                    className="flex items-center justify-center rounded-[5px] border border-dashed border-amber-500/40 bg-amber-500/10 px-2 py-1 text-[10.5px] text-amber-700 dark:text-amber-300"
                  >
                    {eIdx === 0 ? `🔒 ${soloGuest.name} 单住独享` : '🔒 不可拼房'}
                  </div>
                ) : (
                  <button
                    key={`empty_${eIdx}`}
                    type="button"
                    disabled={!canEdit || isClosedDay}
                    onClick={onPickGuest}
                    className="flex h-6 w-full items-center justify-center rounded-[5px] border border-dashed border-[var(--border-hairline)] text-[10.5px] text-[var(--text-tertiary)] hover:border-[var(--border-default)] hover:text-[var(--text-secondary)] cursor-pointer disabled:cursor-default"
                  >
                    空床
                  </button>
                ),
              );
            })()}
          </>
        )}
        {conflict && (
          <button
            type="button"
            onClick={() => onOpenConflict(conflict)}
            className="flex w-full items-center justify-center gap-1 rounded-[5px] border border-rose-500/45 bg-rose-500/15 px-2 py-1 text-[11px] font-medium text-rose-700 dark:text-rose-300 hover:bg-rose-500/25 cursor-pointer"
          >
            <AlertTriangle className="h-3 w-3 shrink-0" />
            <span>
              {conflict.kind === 'mixed_gender'
                ? '混住'
                : conflict.kind === 'paired_mismatch'
                  ? '同住错配'
                  : conflict.kind === 'paired_split'
                    ? '同住拆散'
                    : conflict.kind === 'trip_mismatch'
                  ? '行程外'
                  : conflict.kind === 'hotel_mismatch'
                    ? '跨店'
                    : conflict.kind === 'double_booked'
                      ? '重排'
                      : '撞床'}{' '}
              · 点击解决
            </span>
          </button>
        )}
        {!conflict && mixedApprovalNote && (
          <div
            title={mixedApprovalNote}
            className="flex items-center justify-center gap-1 rounded-[5px] border border-emerald-500/35 bg-emerald-500/10 px-2 py-0.5 text-[10.5px] font-medium text-emerald-700 dark:text-emerald-400"
          >
            <Check className="h-2.5 w-2.5 shrink-0" />
            <span className="truncate">{mixedApprovalNote}</span>
          </div>
        )}
      </div>
    </div>
  );
}, (prev, next) => (
  prev.room === next.room &&
  prev.dayStays === next.dayStays &&
  prev.guestMap === next.guestMap &&
  prev.groupMembersMap === next.groupMembersMap &&
  prev.selectedDay === next.selectedDay &&
  prev.conflict === next.conflict &&
  prev.mixedApprovalNote === next.mixedApprovalNote &&
  prev.selected === next.selected &&
  prev.matchedGuestIds === next.matchedGuestIds &&
  prev.pendingGuestIds === next.pendingGuestIds &&
  prev.isClosedDay === next.isClosedDay &&
  prev.canEdit === next.canEdit
));

/* ========== 真·酒店 PMS 交互式房态甘特时间轴（跨房拖拽 + 左右边缘拖拉改日期 + 池拖入某房某天） ========== */
const GANTT_DAY_W = 104;
const GANTT_LANE_H = 26;

const GanttDropCell = React.memo(function GanttDropCell({
  roomId,
  day,
  isSelectedDay,
  isClosed,
  onClick,
}: {
  roomId: string;
  day: string;
  isSelectedDay: boolean;
  isClosed: boolean;
  onClick: () => void;
}) {
  const { setNodeRef, isOver } = useDroppable({
    id: `gantt::${roomId}::${day}`,
    disabled: isClosed,
  });
  return (
    <div
      ref={setNodeRef}
      onClick={onClick}
      style={{ width: GANTT_DAY_W }}
      className={cn(
        'h-full shrink-0 border-r border-[var(--border-hairline)] transition-colors cursor-pointer',
        isOver
          ? 'bg-indigo-500/25 ring-1 ring-inset ring-indigo-400'
          : isSelectedDay
            ? 'bg-[var(--bg-hover)]/55'
            : isClosed
              ? 'bg-emerald-500/[0.04]'
              : 'hover:bg-[var(--bg-hover)]/35',
      )}
    />
  );
});

const GanttStayBar = React.memo(function GanttStayBar({
  stay,
  room,
  guest,
  pref,
  laneIdx,
  timelineDays,
  canEdit,
  isClosedAny,
  isSearchHit,
  onClickStay,
  onResizeStay,
}: {
  stay: RoomStayRecord;
  room: RoomRecord;
  guest: GuestRecord;
  pref: ResolvedPref;
  laneIdx: number;
  timelineDays: string[];
  canEdit: boolean;
  isClosedAny: boolean;
  isSearchHit: boolean;
  onClickStay: () => void;
  onResizeStay: (stay: RoomStayRecord, nextCheckIn: string, nextCheckOut: string) => void;
}) {
  const [resizePreview, setResizePreview] = React.useState<{
    edge: 'left' | 'right';
    checkIn: string;
    checkOut: string;
  } | null>(null);

  const { attributes, listeners, setNodeRef, isDragging } = useDraggable({
    id: `guest::${stay.guest_id}::${room.room_id}`,
    disabled: !canEdit || isClosedAny || Boolean(resizePreview),
  });

  const effIn = resizePreview ? resizePreview.checkIn : stay.check_in;
  const effOut = resizePreview ? resizePreview.checkOut : stay.check_out;

  const firstDay = timelineDays[0] || effIn;
  const lastDay = timelineDays[timelineDays.length - 1] || effIn;
  const maxDayExclusive = addDaysYmd(lastDay, 1);

  const startIdx = Math.max(
    0,
    timelineDays.findIndex((d) => d >= effIn),
  );
  // 计算在时间轴可见范围内的晚数
  let spanDays = 0;
  for (let i = startIdx; i < timelineDays.length; i += 1) {
    if (timelineDays[i] >= effIn && timelineDays[i] < effOut) spanDays += 1;
  }
  if (spanDays <= 0) return null;

  const leftPx = startIdx * GANTT_DAY_W + 3;
  const widthPx = Math.max(44, spanDays * GANTT_DAY_W - 6);
  const topPx = 4 + laneIdx * (GANTT_LANE_H + 3);

  const isMale = guest.gender === '男';
  const isStaff = guest.is_staff === 1 || guest.is_staff === true;
  const mismatch = Boolean(pref.roomTypePref && !rtPrefMatches(pref.roomTypePref, room.room_type || ''));

  const startEdgeResize = (edge: 'left' | 'right', ev: React.PointerEvent) => {
    if (!canEdit || isClosedAny) return;
    ev.stopPropagation();
    ev.preventDefault();
    const originX = ev.clientX;
    let latestIn = stay.check_in;
    let latestOut = stay.check_out;

    const onMove = (me: PointerEvent) => {
      const delta = Math.round((me.clientX - originX) / GANTT_DAY_W);
      if (edge === 'left') {
        const candidate = addDaysYmd(stay.check_in, delta);
        if (candidate < stay.check_out && candidate >= firstDay) {
          latestIn = candidate;
          setResizePreview({ edge, checkIn: candidate, checkOut: stay.check_out });
        }
      } else {
        const candidate = addDaysYmd(stay.check_out, delta);
        if (candidate > stay.check_in && candidate <= maxDayExclusive) {
          latestOut = candidate;
          setResizePreview({ edge, checkIn: stay.check_in, checkOut: candidate });
        }
      }
    };

    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      setResizePreview(null);
      if (latestIn !== stay.check_in || latestOut !== stay.check_out) {
        onResizeStay(stay, latestIn, latestOut);
      }
    };

    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
  };

  return (
    <div
      ref={setNodeRef}
      {...attributes}
      {...listeners}
      onClick={(e) => {
        e.stopPropagation();
        if (!resizePreview) onClickStay();
      }}
      style={{ left: leftPx, width: widthPx, top: topPx, height: GANTT_LANE_H }}
      title={`${guest.name}${guest.dept ? ` · ${guest.dept}` : ''} (${shortMd(effIn)}–${shortMd(effOut)}) · 拖动换房，拖左右边缘改日期，点击拆段`}
      className={cn(
        'group/bar absolute z-10 flex items-center gap-1 rounded-[5px] border px-2 text-[11px] font-medium select-none transition-shadow',
        isStaff
          ? 'border-amber-500/45 bg-amber-500/20 text-amber-900 dark:text-amber-200'
          : isMale
            ? 'border-sky-500/45 bg-sky-500/20 text-sky-900 dark:text-sky-200'
            : 'border-pink-500/45 bg-pink-500/20 text-pink-900 dark:text-pink-200',
        mismatch && 'ring-1 ring-rose-500/80',
        isSearchHit && 'ring-2 ring-amber-400',
        isDragging && 'opacity-35',
        resizePreview && 'z-30 shadow-lg ring-2 ring-indigo-400',
        canEdit && !isClosedAny ? 'cursor-grab active:cursor-grabbing hover:brightness-110' : 'cursor-pointer',
      )}
    >
      {/* 左侧调入住日手柄 */}
      {canEdit && !isClosedAny && (
        <div
          onPointerDown={(e) => startEdgeResize('left', e)}
          onClick={(e) => e.stopPropagation()}
          title="拖动调整入住日期"
          className="absolute inset-y-0 left-0 w-2 cursor-ew-resize rounded-l-[5px] hover:bg-white/25"
        />
      )}

      {isStaff && <StaffIcon />}
      <span className="truncate font-semibold">{guest.name}</span>
      {pref.mode === 'solo' && (
        <span className="shrink-0 rounded bg-amber-500/25 px-1 text-[9.5px] text-amber-900 dark:text-amber-200">单</span>
      )}
      {pref.mode === 'paired' && (
        <span className="shrink-0 rounded bg-violet-500/25 px-1 text-[9.5px] text-violet-900 dark:text-violet-200">合</span>
      )}
      {mismatch && (
        <span className="shrink-0 rounded bg-rose-500/25 px-1 text-[9.5px] text-rose-900 dark:text-rose-200">偏{pref.roomTypePref}</span>
      )}
      {guest.dept && widthPx >= 150 && (
        <span className="ml-auto truncate text-[10px] opacity-70">{guest.dept}</span>
      )}

      {/* 右侧调退房日手柄 */}
      {canEdit && !isClosedAny && (
        <div
          onPointerDown={(e) => startEdgeResize('right', e)}
          onClick={(e) => e.stopPropagation()}
          title="拖动调整退房日期"
          className="absolute inset-y-0 right-0 w-2 cursor-ew-resize rounded-r-[5px] hover:bg-white/25"
        />
      )}

      {/* 拖拉改期实时预览浮标 */}
      {resizePreview && (
        <div className="pointer-events-none absolute -top-6 left-1/2 -translate-x-1/2 whitespace-nowrap rounded bg-[#18181b] px-2 py-0.5 text-[10.5px] font-medium text-white shadow-md border border-white/15 tabular-nums">
          {shortMd(effIn)} → {shortMd(effOut)} · {spanDays}晚
        </div>
      )}
    </div>
  );
});

function InteractiveGanttBoard({
  rooms,
  timelineDays,
  effectiveDay,
  closedSet,
  dayStats,
  staysByRoom,
  guestMap,
  groupMembersMap,
  matchedGuestIds,
  canEdit,
  onSelectDayCards,
  onOpenStayModal,
  onResizeStay,
}: {
  rooms: RoomRecord[];
  timelineDays: string[];
  effectiveDay: string;
  closedSet: Set<string>;
  dayStats: Map<string, { assigned: number; expected: number; conflictCount: number }>;
  staysByRoom: Map<string, RoomStayRecord[]>;
  guestMap: Map<string, GuestRecord>;
  groupMembersMap: Map<string, GuestRecord[]>;
  matchedGuestIds: Set<string>;
  canEdit: boolean;
  onSelectDayCards: (day: string) => void;
  onOpenStayModal: (stay: RoomStayRecord) => void;
  onResizeStay: (stay: RoomStayRecord, nextCheckIn: string, nextCheckOut: string) => void;
}) {
  const totalTimelineW = timelineDays.length * GANTT_DAY_W;

  return (
    <div className="overflow-auto rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-canvas)]">
      <div style={{ minWidth: 152 + totalTimelineW }}>
        {/* 顶部粘滞日期表头 */}
        <div className="sticky top-0 z-30 flex border-b border-[var(--border-hairline)] bg-[var(--bg-subtle)]">
          <div className="sticky left-0 z-40 flex w-[152px] shrink-0 items-center justify-between border-r border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-3 py-2 text-[11.5px] font-semibold">
            <span>房号 · 房型</span>
            <span className="text-[10px] font-normal text-[var(--text-tertiary)]">{rooms.length}间</span>
          </div>
          <div className="flex">
            {timelineDays.map((d) => {
              const st = dayStats.get(d);
              const isClosed = closedSet.has(d);
              const isSel = d === effectiveDay;
              return (
                <button
                  key={d}
                  type="button"
                  onClick={() => onSelectDayCards(d)}
                  style={{ width: GANTT_DAY_W }}
                  className={cn(
                    'flex shrink-0 flex-col items-center justify-center border-r border-[var(--border-hairline)] py-1.5 text-[11px] transition-colors cursor-pointer',
                    isSel ? 'bg-[var(--bg-active)] text-[var(--text-primary)]' : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]',
                  )}
                >
                  <div className="flex items-center gap-1 font-semibold tabular-nums">
                    <span>{shortMd(d)}</span>
                    <span className="text-[10px] font-normal opacity-65">周{getWeekdayCn(d)}</span>
                    {isClosed && <Lock className="h-2.5 w-2.5 text-emerald-700 dark:text-emerald-400" />}
                  </div>
                  <div className="text-[10px] opacity-70 tabular-nums">
                    {st ? `${st.assigned}/${st.expected}` : '0/0'}
                  </div>
                </button>
              );
            })}
          </div>
        </div>

        {/* 房间泳道行 */}
        <div className="divide-y divide-[var(--border-hairline)]">
          {rooms.map((rm) => {
            const rawStays = (staysByRoom.get(rm.room_id) || [])
              .filter((s) => s.check_in && s.check_out && s.check_in < s.check_out)
              .sort((a, b) => a.check_in.localeCompare(b.check_in));

            // 贪心分配泳道避免多人同房条重叠
            const laneEnds: string[] = [];
            const laidOut = rawStays.map((st) => {
              let laneIdx = laneEnds.findIndex((endDay) => endDay <= st.check_in);
              if (laneIdx === -1) {
                laneIdx = laneEnds.length;
                laneEnds.push(st.check_out);
              } else {
                laneEnds[laneIdx] = st.check_out;
              }
              return { stay: st, laneIdx };
            });

            const laneCount = Math.max(1, laneEnds.length);
            const rowHeight = Math.max(36, 8 + laneCount * (GANTT_LANE_H + 3));
            const cap = Math.max(1, Number(rm.capacity || 2) + Number(rm.extra_cap || 0));

            return (
              <div key={rm.room_id} className="flex" style={{ height: rowHeight }}>
                {/* 左侧固定房号列 */}
                <div className="sticky left-0 z-20 flex w-[152px] shrink-0 items-center justify-between gap-1 border-r border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-2.5">
                  <div className="min-w-0">
                    <div className="flex items-center gap-1">
                      <span className="truncate text-[12px] font-semibold tabular-nums">{rm.room_no || '—'}</span>
                      {rm.locked && <Lock className="h-2.5 w-2.5 shrink-0 text-amber-400" />}
                    </div>
                    <div className="truncate text-[10px] text-[var(--text-tertiary)]">
                      {rm.room_type} · {cap}床
                    </div>
                  </div>
                </div>

                {/* 右侧按日背景格 + 悬浮入住条 */}
                <div className="relative flex" style={{ width: totalTimelineW }}>
                  {timelineDays.map((d) => (
                    <GanttDropCell
                      key={d}
                      roomId={rm.room_id}
                      day={d}
                      isSelectedDay={d === effectiveDay}
                      isClosed={closedSet.has(d)}
                      onClick={() => onSelectDayCards(d)}
                    />
                  ))}

                  {laidOut.map(({ stay, laneIdx }) => {
                    const g = guestMap.get(stay.guest_id) || { guest_id: stay.guest_id, name: '未知' };
                    const isClosedAny = timelineDays.some(
                      (d) => d >= stay.check_in && d < stay.check_out && closedSet.has(d),
                    );
                    return (
                      <GanttStayBar
                        key={stay.stay_id || `${rm.room_id}_${stay.guest_id}`}
                        stay={stay}
                        room={rm}
                        guest={g}
                        pref={resolveGuestPref(g, groupMembersMap)}
                        laneIdx={laneIdx}
                        timelineDays={timelineDays}
                        canEdit={canEdit}
                        isClosedAny={isClosedAny}
                        isSearchHit={matchedGuestIds.has(stay.guest_id)}
                        onClickStay={() => onOpenStayModal(stay)}
                        onResizeStay={onResizeStay}
                      />
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

/* ========== 主组件：100% 零遗漏高密度排房工作台 ========== */
export function RoomsView({
  projectId,
  session,
  initialFocusFilter,
  onUiContextChange,
}: {
  projectId: string;
  session: AuthSession;
  initialFocusFilter?: 'all' | 'conflict';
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
  // 完整 3 维筛选：性别 / 身份（客户 vs 工作人员）/ 部门多选
  const [sexFilter, setSexFilter] = React.useState<'all' | '男' | '女'>('all');
  const [roleFilter, setRoleFilter] = React.useState<'all' | 'client' | 'staff'>('all');
  const [deptFilters, setDeptFilters] = React.useState<string[]>([]);
  // 房间聚焦快筛
  const [focusFilter, setFocusFilter] = React.useState<'all' | 'conflict' | 'arriving' | 'departing' | 'empty' | 'unconfirmed' | 'never_used'>(initialFocusFilter || 'all');
  React.useEffect(() => {
    if (initialFocusFilter) setFocusFilter(initialFocusFilter);
  }, [initialFocusFilter]);
  const [hideEmptyToday, setHideEmptyToday] = React.useState(false);
  const [roomSortMode, setRoomSortMode] = React.useState<'room_no' | 'checkin'>(() => {
    try {
      return localStorage.getItem(ROOM_SORT_MODE_KEY) === 'checkin' ? 'checkin' : 'room_no';
    } catch {
      return 'room_no';
    }
  });
  const updateRoomSortMode = React.useCallback((next: 'room_no' | 'checkin') => {
    setRoomSortMode(next);
    try {
      localStorage.setItem(ROOM_SORT_MODE_KEY, next);
    } catch {
      /* ignore */
    }
  }, []);
  const [confirmCleanUnused, setConfirmCleanUnused] = React.useState(false);
  const [confirmClearAll, setConfirmClearAll] = React.useState(false);
  const [rearrOpen, setRearrOpen] = React.useState(false);
  const [rearrHotelScope, setRearrHotelScope] = React.useState<'hotel' | 'all'>('hotel');
  const [rearrTimeScope, setRearrTimeScope] = React.useState<'day' | 'all'>('day');

  const [activeDragGuest, setActiveDragGuest] = React.useState<GuestRecord | null>(null);
  const [busyAction, setBusyAction] = React.useState('');
  const pendingCountsRef = React.useRef<Map<string, number>>(new Map());
  const [pendingGuestIds, setPendingGuestIds] = React.useState<Set<string>>(() => new Set());

  const markGuestPending = React.useCallback((gid: string, delta: 1 | -1) => {
    if (!gid) return;
    const prev = pendingCountsRef.current.get(gid) || 0;
    const next = Math.max(0, prev + delta);
    if (next === 0) pendingCountsRef.current.delete(gid);
    else pendingCountsRef.current.set(gid, next);
    setPendingGuestIds(new Set(pendingCountsRef.current.keys()));
  }, []);

  // 五大实战弹窗
  const [pickerRoom, setPickerRoom] = React.useState<RoomRecord | null>(null);
  const [pickerQuery, setPickerQuery] = React.useState('');

  const [prefGuest, setPrefGuest] = React.useState<GuestRecord | null>(null);
  const [prefMode, setPrefMode] = React.useState<'default' | 'solo' | 'paired'>('default');
  const [prefRoomType, setPrefRoomType] = React.useState('');
  const [prefPartnerIds, setPrefPartnerIds] = React.useState<string[]>([]);
  const [prefPartnerSearch, setPrefPartnerSearch] = React.useState('');

  const [stayModal, setStayModal] = React.useState<{
    stay: RoomStayRecord;
    checkIn: string;
    checkOut: string;
    splitDay: string;
    splitRoomId: string;
  } | null>(null);

  const [conflictModal, setConflictModal] = React.useState<{
    conflict: StayConflictRecord;
    mixedNote: string;
  } | null>(null);

  const [selectedRoomIds, setSelectedRoomIds] = React.useState<string[]>([]);
  const [feeModal, setFeeModal] = React.useState<{
    mode: 'room_nights' | 'closed_nights' | 'booked';
    discount: number;
  } | null>(null);

  const [hotelModal, setHotelModal] = React.useState<{
    mode: 'add' | 'edit';
    id?: string;
    name: string;
    active_from: string;
    active_to: string;
    types: Array<{ id?: string; name: string; cap: number; count: number; unit_price: number }>;
  } | null>(null);

  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 3 } }));
  const { setNodeRef: setPoolDropRef, isOver: isPoolOver } = useDroppable({ id: 'pool::unassign' });
  const poolPanelRef = React.useRef<PanelImperativeHandle | null>(null);
  const poolScrollRef = React.useRef<HTMLDivElement | null>(null);
  const roomsSplitStorage = useDefaultLayout({
    id: 'zywoo_v2_rooms_split',
    panelIds: ['rooms-pool', 'rooms-canvas'],
  });

  const isHotelRestricted = Boolean(session.account?.allowed_hotels?.length);
  const roomPerms = React.useMemo(() => {
    if (session.is_admin) {
      return {
        canAssign: true,
        canMove: true,
        canInventory: true,
        canCheckin: true,
        canClose: true,
        canReopen: true,
        canException: true,
      };
    }
    const acts = new Set(session.capabilities?.actions || []);
    const legacyEdit = acts.size === 0 && session.account?.permissions?.rooms === 'edit';
    return {
      canAssign: acts.has('rooms.assign') || legacyEdit,
      canMove: acts.has('rooms.move') || legacyEdit,
      canInventory: acts.has('rooms.inventory') || legacyEdit,
      canCheckin: acts.has('rooms.checkin') || legacyEdit,
      canClose: acts.has('rooms.close') || legacyEdit,
      canReopen: acts.has('rooms.reopen') || legacyEdit,
      canException: acts.has('rooms.exception') || legacyEdit,
    };
  }, [session]);
  const { canAssign, canMove, canInventory, canCheckin, canClose, canReopen, canException } = roomPerms;
  const canEdit = canAssign || canMove || canInventory || canCheckin || canClose || canReopen || canException;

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
    for (const st of board?.room_stays || []) if (st.check_in) s.add(st.check_in);
    return s.size > 0 ? Array.from(s).sort() : [new Date().toISOString().slice(0, 10)];
  }, [board]);

  const closedSet = React.useMemo(() => {
    const g = board?.closed_days || [];
    const byH = activeHotel && board?.closed_days_by_hotel?.[activeHotel.id] ? board.closed_days_by_hotel[activeHotel.id] : [];
    return new Set([...g, ...byH]);
  }, [board, activeHotel]);

  React.useEffect(() => {
    if (!timelineDays.length) return;
    if (!selectedDay || !timelineDays.includes(selectedDay)) {
      setSelectedDay(timelineDays.find((d) => !closedSet.has(d)) || timelineDays[0]);
    }
  }, [timelineDays, selectedDay, closedSet]);

  const effectiveDay = selectedDay || timelineDays[0] || '';
  const nextDayStr = addDaysYmd(effectiveDay, 1);
  const isClosedDay = closedSet.has(effectiveDay);

  const activeGuests = React.useMemo(
    () => (board?.guests || []).filter((g) => g.guest_id && (!g.status || g.status === 'active') && g.attendance_status !== 'cancelled'),
    [board],
  );
  const guestMap = React.useMemo(() => new Map(activeGuests.map((g) => [g.guest_id, g])), [activeGuests]);

  // 真实同住绑定分组映射（基于后端 guest.room_group_id！）
  const groupMembersMap = React.useMemo(() => {
    const map = new Map<string, GuestRecord[]>();
    for (const g of activeGuests) {
      const gid = String(g.room_group_id || g.room_pref?.group_id || '').trim();
      if (!gid) continue;
      const arr = map.get(gid) || [];
      arr.push(g);
      map.set(gid, arr);
    }
    return map;
  }, [activeGuests]);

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
  const validHotelIds = React.useMemo(() => {
    const s = new Set(hotels.map((h) => h.id));
    for (const hid of Object.keys(board?.all_hotel_names || {})) {
      if (hid) s.add(hid);
    }
    return s;
  }, [hotels, board?.all_hotel_names]);
  const otherHotelLockedGuests = React.useMemo(
    () => (board?.other_hotel_locked_guests || {}) as Record<string, { hotel_id?: string; hotel_name?: string; room_no?: string } | string | boolean>,
    [board?.other_hotel_locked_guests],
  );

  const getGuestHotelId = React.useCallback(
    (g: GuestRecord) => {
      const h = String(g.assigned_hotel_id || board?.hotel_assignments?.[g.guest_id] || '').trim();
      return h && validHotelIds.has(h) ? h : '';
    },
    [board, validHotelIds],
  );

  // 每日时间轴统计
  const dayStats = React.useMemo(() => {
    const out = new Map<string, { assigned: number; expected: number; conflictCount: number }>();
    const hotelAssigned = activeHotel ? activeGuests.filter((g) => getGuestHotelId(g) === activeHotel.id) : [];
    const hasHotelScope = Boolean(activeHotel && (hotelAssigned.length > 0 || activeStays.some((s) => hotelRoomIds.has(s.room_id))));

    for (const d of timelineDays) {
      const anyStayOnDay = new Set<string>();
      const assignedOnDay = new Set<string>();
      for (const st of activeStays) {
        if (!(st.check_in <= d && d < st.check_out)) continue;
        anyStayOnDay.add(st.guest_id);
        if (!hasHotelScope || hotelRoomIds.has(st.room_id)) assignedOnDay.add(st.guest_id);
      }
      const expectedSet = new Set(assignedOnDay);
      const baseList = hasHotelScope ? hotelAssigned : activeGuests;
      for (const g of baseList) {
        if (anyStayOnDay.has(g.guest_id)) continue;
        if (hasHotelScope && g.assigned_hotel_from && d < g.assigned_hotel_from) continue;
        const w = tripWindows[g.guest_id];
        if (!w || (w.check_in <= d && d < w.check_out)) expectedSet.add(g.guest_id);
      }
      const conflictCount = (board?.stay_conflicts || []).filter(
        (c) => c.day === d && (!c.room_id || hotelRoomIds.has(c.room_id)),
      ).length;
      out.set(d, { assigned: assignedOnDay.size, expected: expectedSet.size, conflictCount });
    }
    return out;
  }, [timelineDays, activeHotel, activeGuests, activeStays, hotelRoomIds, tripWindows, getGuestHotelId, board]);

  // 三大待分池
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

  const poolDeptCounts = React.useMemo(() => {
    const map = new Map<string, number>();
    for (const g of pools[poolScope] || []) {
      const dp = String(g.dept || '').trim();
      if (dp) map.set(dp, (map.get(dp) || 0) + 1);
    }
    return Array.from(map.entries()).sort(([a], [b]) => a.localeCompare(b, 'zh-CN'));
  }, [pools, poolScope]);

  const filteredPool = React.useMemo(() => {
    const base = pools[poolScope] || [];
    const q = poolSearch.trim().toLowerCase();
    return base.filter((g) => {
      if (sexFilter !== 'all' && g.gender !== sexFilter) return false;
      const isStaff = g.is_staff === 1 || g.is_staff === true;
      if (roleFilter === 'staff' && !isStaff) return false;
      if (roleFilter === 'client' && isStaff) return false;
      if (deptFilters.length > 0 && !deptFilters.includes(String(g.dept || '').trim())) return false;
      if (q) {
        const last4 = String(g.id_card || '').slice(-4);
        if (!`${g.name} ${g.dept || ''} ${g.mobile || ''} ${last4}`.toLowerCase().includes(q)) return false;
      }
      return true;
    });
  }, [pools, poolScope, poolSearch, sexFilter, roleFilter, deptFilters]);

  const poolVirtualizer = useVirtualizer({
    count: filteredPool.length,
    getScrollElement: () => poolScrollRef.current,
    estimateSize: () => 56,
    overscan: 10,
  });

  // 搜索框同时高亮已在房间里的命中人员
  const matchedSeatedGuestIds = React.useMemo(() => {
    const q = poolSearch.trim().toLowerCase();
    const s = new Set<string>();
    if (!q) return s;
    for (const g of activeGuests) {
      const last4 = String(g.id_card || '').slice(-4);
      if (`${g.name} ${g.dept || ''} ${g.mobile || ''} ${last4}`.toLowerCase().includes(q)) s.add(g.guest_id);
    }
    return s;
  }, [activeGuests, poolSearch]);

  const dayConflicts = React.useMemo(
    () => (board?.stay_conflicts || []).filter((c) => c.day === effectiveDay && (!c.room_id || hotelRoomIds.has(c.room_id))),
    [board, effectiveDay, hotelRoomIds],
  );
  const conflictByRoom = React.useMemo(() => {
    const m = new Map<string, StayConflictRecord>();
    for (const c of dayConflicts) if (c.room_id && !m.has(c.room_id)) m.set(c.room_id, c);
    return m;
  }, [dayConflicts]);

  // 房间聚焦统计与过滤
  const focusCounts = React.useMemo(() => {
    let conflict = 0;
    let arriving = 0;
    let departing = 0;
    let empty = 0;
    let unconfirmed = 0;
    for (const rm of hotelRooms) {
      const stList = (staysByRoom.get(rm.room_id) || []).filter((s) => s.check_in <= effectiveDay && effectiveDay < s.check_out);
      const phCnt = (rm.slots || []).filter((sl) => sl.type === 'placeholder').length;
      const cap = Math.max(1, Number(rm.capacity || 2) + Number(rm.extra_cap || 0));
      if (conflictByRoom.has(rm.room_id)) conflict += 1;
      if (stList.some((s) => s.check_in === effectiveDay)) arriving += 1;
      if (stList.some((s) => s.check_out === nextDayStr)) departing += 1;
      if (stList.length + phCnt < cap) empty += 1;
      if (stList.some((s) => (s.check_in === effectiveDay || s.check_out === nextDayStr) && !(s.checked_in_days || []).includes(effectiveDay))) {
        unconfirmed += 1;
      }
    }
    return { conflict, arriving, departing, empty, unconfirmed };
  }, [hotelRooms, staysByRoom, effectiveDay, nextDayStr, conflictByRoom]);

  const neverUsedRoomIds = React.useMemo(() => {
    const out: string[] = [];
    for (const rm of hotelRooms) {
      const allStays = staysByRoom.get(rm.room_id) || [];
      const phCnt = (rm.slots || []).filter((sl) => sl.type === 'placeholder').length;
      if (allStays.length === 0 && phCnt === 0) out.push(rm.room_id);
    }
    return out;
  }, [hotelRooms, staysByRoom]);

  const neverUsedSet = React.useMemo(() => new Set(neverUsedRoomIds), [neverUsedRoomIds]);

  const emptyTodayCount = React.useMemo(() => {
    let cnt = 0;
    for (const rm of hotelRooms) {
      const stList = (staysByRoom.get(rm.room_id) || []).filter((s) => s.check_in <= effectiveDay && effectiveDay < s.check_out);
      const phCnt = (rm.slots || []).filter((sl) => sl.type === 'placeholder').length;
      if (stList.length === 0 && phCnt === 0) cnt += 1;
    }
    return cnt;
  }, [hotelRooms, staysByRoom, effectiveDay]);

  const visibleHotelRooms = React.useMemo(() => {
    return hotelRooms.filter((rm) => {
      const stList = (staysByRoom.get(rm.room_id) || []).filter((s) => s.check_in <= effectiveDay && effectiveDay < s.check_out);
      const phCnt = (rm.slots || []).filter((sl) => sl.type === 'placeholder').length;
      const cap = Math.max(1, Number(rm.capacity || 2) + Number(rm.extra_cap || 0));
      if (focusFilter === 'never_used') return neverUsedSet.has(rm.room_id);
      if (hideEmptyToday && stList.length === 0 && phCnt === 0) return false;
      if (focusFilter === 'all') return true;
      if (focusFilter === 'conflict') return conflictByRoom.has(rm.room_id);
      if (focusFilter === 'arriving') return stList.some((s) => s.check_in === effectiveDay);
      if (focusFilter === 'departing') return stList.some((s) => s.check_out === nextDayStr);
      if (focusFilter === 'empty') return stList.length + phCnt < cap;
      if (focusFilter === 'unconfirmed') {
        return stList.some((s) => (s.check_in === effectiveDay || s.check_out === nextDayStr) && !(s.checked_in_days || []).includes(effectiveDay));
      }
      return true;
    });
  }, [hotelRooms, focusFilter, hideEmptyToday, neverUsedSet, staysByRoom, effectiveDay, nextDayStr, conflictByRoom]);

  const compareRoomsInType = React.useCallback(
    (a: RoomRecord, b: RoomRecord) => {
      if (roomSortMode === 'room_no') return compareByRoomNo(a, b);
      const getEarliestCheckIn = (rm: RoomRecord): string => {
        const list = staysByRoom.get(rm.room_id) || [];
        let best = '';
        for (const st of list) {
          const ci = String(st.check_in || '').trim();
          if (ci && (!best || ci < best)) best = ci;
        }
        return best;
      };
      const ciA = getEarliestCheckIn(a);
      const ciB = getEarliestCheckIn(b);
      if (ciA && ciB) {
        if (ciA !== ciB) return ciA.localeCompare(ciB);
        return compareByRoomNo(a, b);
      }
      if (ciA && !ciB) return -1;
      if (!ciA && ciB) return 1;
      return compareByRoomNo(a, b);
    },
    [roomSortMode, staysByRoom],
  );

  const roomsByType = React.useMemo(() => {
    const map = new Map<string, RoomRecord[]>();
    for (const r of visibleHotelRooms) {
      const key = r.room_type || '标准房型';
      const arr = map.get(key) || [];
      arr.push(r);
      map.set(key, arr);
    }
    for (const arr of map.values()) {
      arr.sort(compareRoomsInType);
    }
    return Array.from(map.entries());
  }, [visibleHotelRooms, compareRoomsInType]);

  // 预计算每间房当日入住列表与同住确认备注，保持引用稳定避免击穿 HighDensityRoomCard 的 React.memo
  const dayStaysByRoom = React.useMemo(() => {
    const map = new Map<string, RoomStayRecord[]>();
    for (const r of visibleHotelRooms) {
      const list = staysByRoom.get(r.room_id);
      if (!list || list.length === 0) continue;
      const filtered = list.filter((st) => st.check_in <= effectiveDay && effectiveDay < st.check_out);
      if (filtered.length > 0) map.set(r.room_id, filtered);
    }
    return map;
  }, [visibleHotelRooms, staysByRoom, effectiveDay]);

  const emptyDayStaysRef = React.useRef<RoomStayRecord[]>([]);

  const sortedGanttRooms = React.useMemo(() => {
    const map = new Map<string, RoomRecord[]>();
    for (const r of hotelRooms) {
      const key = r.room_type || '标准房型';
      const arr = map.get(key) || [];
      arr.push(r);
      map.set(key, arr);
    }
    const flat: RoomRecord[] = [];
    for (const arr of map.values()) {
      arr.sort(compareRoomsInType);
      flat.push(...arr);
    }
    return flat;
  }, [hotelRooms, compareRoomsInType]);

  const capConflictByHotel = React.useMemo(
    () => new Map((board?.hotel_cap_conflicts || []).map((c) => [c.hotel_id, c])),
    [board],
  );

  const activeFilterCount = (sexFilter !== 'all' ? 1 : 0) + (roleFilter !== 'all' ? 1 : 0) + deptFilters.length;
  const hasPoolFilter = activeFilterCount > 0 || Boolean(poolSearch.trim());
  const allHotelLocked = hotelRooms.length > 0 && hotelRooms.every((r) => Boolean(r.locked));
  const hotelOwnedCount = activeHotel ? activeGuests.filter((g) => getGuestHotelId(g) === activeHotel.id).length : 0;
  const undoDepth = Number(board?.room_undo_depth || 0);

  // 实时上报排房上下文给右侧 AI 同屏助手
  React.useEffect(() => {
    if (!onUiContextChange || !board) return;
    const st = dayStats.get(effectiveDay);
    onUiContextChange(
      [
        `当前视图：住宿排房（${activeHotel?.name || '酒店'} · ${effectiveDay} 周${getWeekdayCn(effectiveDay)}）`,
        `当晚已排 ${st?.assigned ?? 0} / 应住 ${st?.expected ?? 0} 人${isClosedDay ? '（已封账）' : ''}${dayConflicts.length ? ` · 冲突 ${dayConflicts.length} 项` : ''}`,
        `本店待分 ${pools.hotel.length} 人，未分店 ${pools.unassigned.length} 人`,
        filteredPool.length > 0 ? `左侧筛选结果 ${filteredPool.length} 人：${filteredPool.slice(0, 25).map((g) => g.name).join('、')}` : '',
      ]
        .filter(Boolean)
        .join('\n'),
    );
  }, [onUiContextChange, board, activeHotel, effectiveDay, dayStats, isClosedDay, dayConflicts.length, pools, filteredPool]);

  const UNDOABLE_ACTIONS = React.useMemo(
    () =>
      new Set([
        'place_guest',
        'place_guest_stay',
        'remove_slot',
        'remove_stay',
        'remove_guest_from_all',
        'rough_assign',
        'repack_room_type',
        'clear_unlocked',
        'update_stay_dates',
        'split_stay',
        'resolve_stay_conflict',
        'extra_bed',
        'reduce_bed',
        'add_placeholder',
        'add_one_room',
        'delete_room',
      ]),
    [],
  );

  const mixedApprovals = React.useMemo(
    () =>
      ((board as unknown as Record<string, unknown>)?.mixed_gender_approvals || {}) as Record<
        string,
        { note?: string; approved_at?: string }
      >,
    [board],
  );

  const mixedNoteByRoom = React.useMemo(() => {
    const map = new Map<string, string>();
    for (const [roomId, dStays] of dayStaysByRoom.entries()) {
      if (dStays.length < 2) continue;
      const pk = `${roomId}|${dStays.map((st) => st.guest_id).sort().join(',')}`;
      const ap = mixedApprovals[pk];
      if (ap) map.set(roomId, ap.note || '夫妻/家属同住已确认');
    }
    return map;
  }, [dayStaysByRoom, mixedApprovals]);

  React.useEffect(() => {
    setSelectedRoomIds([]);
  }, [selectedHotelId, effectiveDay]);

  const toggleSelectRoom = React.useCallback((roomId: string) => {
    setSelectedRoomIds((prev) => (prev.includes(roomId) ? prev.filter((x) => x !== roomId) : [...prev, roomId]));
  }, []);

  const handleBatchRoomOp = async (op: 'batch_set_lock' | 'batch_checkin' | 'batch_delete', val?: boolean) => {
    if (selectedRoomIds.length === 0) return;
    const payload: Record<string, unknown> = { room_ids: selectedRoomIds };
    if (op === 'batch_set_lock') payload.locked = Boolean(val);
    if (op === 'batch_checkin') {
      payload.checked_in = true;
      payload.day = effectiveDay;
    }
    const msg =
      op === 'batch_set_lock'
        ? val
          ? `已批量锁定 ${selectedRoomIds.length} 间房`
          : `已批量解锁 ${selectedRoomIds.length} 间房`
        : op === 'batch_checkin'
          ? `已批量确认入住 ${selectedRoomIds.length} 间房`
          : `已批量删除 ${selectedRoomIds.length} 间房`;
    await runAction(op, payload, msg);
    if (op === 'batch_delete') setSelectedRoomIds([]);
  };

  const handleCloseOrReopenDay = async () => {
    if (!activeHotel) return;
    if (isClosedDay) {
      await runAction('reopen_day', { hotel_id: activeHotel.id, day: effectiveDay }, `已解锁 ${activeHotel.name} ${shortMd(effectiveDay)}`);
      return;
    }
    setBusyAction('close_day');
    try {
      const res = await logisticsRoomAction(projectId, 'close_day', {
        hotel_id: activeHotel.id,
        day: effectiveDay,
        force: true,
      });
      if (res && res.logistics_board) {
        qc.setQueryData(['logistics-board', projectId], res.logistics_board);
      } else {
        qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
      }
      qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
      toast(`${shortMd(effectiveDay)} 已完成日结封账锁定`, 'success');
    } catch (err) {
      toast(err instanceof Error ? err.message : '封账失败', 'error');
    } finally {
      setBusyAction('');
    }
  };

  const runAction = async (action: RoomActionName, payload: Record<string, unknown>, okMsg: string): Promise<boolean> => {
    setBusyAction(action);
    try {
      const res = await logisticsRoomAction(projectId, action, payload);
      if (res && res.logistics_board) {
        qc.setQueryData(['logistics-board', projectId], res.logistics_board);
      } else {
        qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
      }
      qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
      const actionRes = (res?.action_result || null) as { warnings?: string[] } | null;
      const warnings = Array.isArray(actionRes?.warnings)
        ? actionRes!.warnings.map((w) => String(w || '').trim()).filter(Boolean)
        : [];
      if (!isHotelRestricted && action !== 'undo' && UNDOABLE_ACTIONS.has(action)) {
        toast(okMsg, 'success', {
          action: {
            label: '撤回',
            onClick: () => {
              void runAction('undo', {}, '已撤回上一步排房');
            },
          },
        });
      } else {
        toast(okMsg, 'success');
      }
      if (warnings.length > 0) {
        toast(warnings.slice(0, 2).join('；'), 'neutral');
      }
      return true;
    } catch (err) {
      toast(err instanceof Error ? err.message : '操作失败', 'error');
      return false;
    } finally {
      setBusyAction('');
    }
  };

  const handleClearScope = async (scope: 'day_hotel' | 'day_all' | 'all_hotel' | 'all_all') => {
    if (!activeHotel) return;
    if (confirmClearAll) setConfirmClearAll(false);
    setConfirmClearAll(false);
    const payload: Record<string, unknown> = {};
    if (scope === 'day_hotel') {
      payload.hotel_id = activeHotel.id;
      payload.day = effectiveDay;
    } else if (scope === 'day_all') {
      payload.day = effectiveDay;
    } else if (scope === 'all_hotel') {
      payload.hotel_id = activeHotel.id;
    }
    const labels = {
      day_hotel: `已清空 ${activeHotel.name} ${shortMd(effectiveDay)} 未锁房`,
      day_all: `已清空全部酒店 ${shortMd(effectiveDay)} 未锁房`,
      all_hotel: `已清空 ${activeHotel.name} 全期未封账未锁房`,
      all_all: '已清空全部酒店全期未封账未锁房',
    };
    await runAction('clear_unlocked', payload, `${labels[scope]}（已锁与封账保留）`);
  };

  const handleDragStart = (ev: DragStartEvent) => {
    const id = String(ev.active.id || '');
    if (id.startsWith('guest::')) {
      const rest = id.slice('guest::'.length);
      const sep = rest.lastIndexOf('::');
      const gid = sep >= 0 ? rest.slice(0, sep) : rest;
      setActiveDragGuest(guestMap.get(gid) || null);
    }
  };

  const handleDragEnd = async (ev: DragEndEvent) => {
    setActiveDragGuest(null);
    if (!canEdit || isClosedDay || !ev.over) return;
    const activeId = String(ev.active.id || '');
    const overId = String(ev.over.id || '');
    if (!activeId.startsWith('guest::')) return;
    const rest = activeId.slice('guest::'.length);
    const sep = rest.lastIndexOf('::');
    const guestId = sep >= 0 ? rest.slice(0, sep) : rest;
    const sourceRoomId = sep >= 0 ? rest.slice(sep + 2) : '';
    if (!guestId) return;

    const boardKey = ['logistics-board', projectId] as const;

    const applyOptimisticPlace = (targetRoomId: string, fromDay: string) => {
      const prevBoard = qc.getQueryData<LogisticsBoard>(boardKey);
      if (!prevBoard) return prevBoard;
      const w = tripWindows[guestId];
      const baseCi = w?.check_in || fromDay || effectiveDay;
      const baseCo = w?.check_out || addDaysYmd(baseCi, 1);
      const effCi = fromDay && baseCi < fromDay && fromDay < baseCo ? fromDay : baseCi;
      const effCo = baseCo > effCi ? baseCo : addDaysYmd(effCi, 1);
      const prevStays = prevBoard.room_stays || [];
      const nextStays: RoomStayRecord[] = [];
      for (const st of prevStays) {
        if (st.guest_id !== guestId) {
          nextStays.push(st);
          continue;
        }
        if (st.check_out <= effCi) {
          nextStays.push(st);
          continue;
        }
        if (st.check_in < effCi && st.check_out > effCi) {
          nextStays.push({ ...st, check_out: effCi });
        }
      }
      nextStays.push({
        stay_id: `opt_${guestId}_${Date.now()}`,
        room_id: targetRoomId,
        guest_id: guestId,
        check_in: effCi,
        check_out: effCo,
        status: 'planned',
        checked_in_days: [],
      });
      qc.setQueryData<LogisticsBoard>(boardKey, { ...prevBoard, room_stays: nextStays });
      return prevBoard;
    };

    if (overId === 'pool::unassign' && sourceRoomId) {
      if (!canMove) {
        toast('当前账号无调房/退池权限', 'error');
        return;
      }
      const matchStay =
        activeStays.find(
          (st) => st.guest_id === guestId && st.room_id === sourceRoomId && st.check_in <= effectiveDay && effectiveDay < st.check_out,
        ) || activeStays.find((st) => st.guest_id === guestId && st.room_id === sourceRoomId);
      const fallbackStay =
        matchStay ||
        (staysByRoom.get(sourceRoomId) || []).find((st) => st.guest_id === guestId);
      if (fallbackStay?.stay_id) {
        const prevBoard = qc.getQueryData<LogisticsBoard>(boardKey);
        if (prevBoard) {
          qc.setQueryData<LogisticsBoard>(boardKey, {
            ...prevBoard,
            room_stays: (prevBoard.room_stays || []).filter((st) => st.stay_id !== fallbackStay.stay_id),
          });
        }
        void qc.cancelQueries({ queryKey: boardKey });
        markGuestPending(guestId, 1);
        try {
          const ok = await runAction('remove_stay', { stay_id: fallbackStay.stay_id }, '已移出当前入住段');
          if (!ok && prevBoard) qc.setQueryData(boardKey, prevBoard);
        } finally {
          markGuestPending(guestId, -1);
        }
      } else {
        const srcRoom = (board?.rooms || []).find((r) => r.room_id === sourceRoomId);
        const exactSlotIdx = Array.isArray(srcRoom?.slots)
          ? srcRoom.slots.findIndex((sl) => sl && sl.guest_id === guestId)
          : -1;
        if (exactSlotIdx >= 0) {
          markGuestPending(guestId, 1);
          try {
            await runAction('remove_slot', { room_id: sourceRoomId, slot_index: exactSlotIdx }, '已移出当前房间');
          } finally {
            markGuestPending(guestId, -1);
          }
        } else {
          toast('未定位到该入住记录，请刷新页面后重试', 'error');
        }
      }
      return;
    }
    if (overId.startsWith('gantt::')) {
      if (otherHotelLockedGuests[guestId]) {
        toast('该人员已在其他酒店锁房，不可跨店抢调', 'error');
        return;
      }
      const [, targetRoomId, targetDay] = overId.split('::');
      if (!targetRoomId) return;
      if (targetRoomId === sourceRoomId && (!targetDay || targetDay === effectiveDay)) return;
      const fromDay = targetDay || effectiveDay;
      const prevBoard = applyOptimisticPlace(targetRoomId, fromDay);
      void qc.cancelQueries({ queryKey: boardKey });
      markGuestPending(guestId, 1);
      try {
        const ok = await runAction(
          'place_guest_stay',
          { room_id: targetRoomId, guest_id: guestId, from_day: fromDay, check_cap: true },
          `已排入房态时间轴（${shortMd(fromDay)}起）`,
        );
        if (!ok && prevBoard) qc.setQueryData(boardKey, prevBoard);
      } finally {
        markGuestPending(guestId, -1);
      }
      return;
    }
    if (overId.startsWith('room::')) {
      if (otherHotelLockedGuests[guestId]) {
        toast('该人员已在其他酒店锁房，不可跨店抢调', 'error');
        return;
      }
      const targetRoomId = overId.slice(6);
      if (targetRoomId === sourceRoomId) return;
      const prevBoard = applyOptimisticPlace(targetRoomId, effectiveDay);
      void qc.cancelQueries({ queryKey: boardKey });
      markGuestPending(guestId, 1);
      try {
        const ok = await runAction(
          'place_guest_stay',
          { room_id: targetRoomId, guest_id: guestId, from_day: effectiveDay, check_cap: true },
          '已更新房间分配',
        );
        if (!ok && prevBoard) qc.setQueryData(boardKey, prevBoard);
      } finally {
        markGuestPending(guestId, -1);
      }
    }
  };

  const openPrefModal = (g: GuestRecord) => {
    const p = resolveGuestPref(g, groupMembersMap);
    setPrefGuest(g);
    setPrefMode(p.mode);
    setPrefRoomType(p.roomTypePref);
    setPrefPartnerIds(p.teammates.map((t) => t.guest_id));
    setPrefPartnerSearch('');
  };

  const savePref = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!prefGuest) return;
    const payload: Record<string, unknown> =
      prefMode === 'paired' && prefPartnerIds.length > 0
        ? { guest_ids: [prefGuest.guest_id, ...prefPartnerIds], mode: 'paired', room_type_pref: prefRoomType }
        : { guest_id: prefGuest.guest_id, mode: prefMode, room_type_pref: prefRoomType, unbind: prefMode !== 'paired' };
    await runAction('set_room_pref', payload, `已保存「${prefGuest.name}」住宿偏好`);
    setPrefGuest(null);
  };

  const openStayModal = (st: RoomStayRecord) => {
    const splitDays = timelineDays.filter((d) => d > st.check_in && d < st.check_out && !closedSet.has(d));
    const otherRooms = (board?.rooms || []).filter((r) => r.room_id !== st.room_id);
    setStayModal({
      stay: st,
      checkIn: st.check_in,
      checkOut: st.check_out,
      splitDay: splitDays[0] || '',
      splitRoomId: otherRooms[0]?.room_id || '',
    });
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
      const targetId =
        hotelModal.mode === 'edit' && hotelModal.id
          ? hotelModal.id
          : `h_${Date.now().toString(36).slice(-6)}`;
      const normalizedTypes = hotelModal.types.map((t, idx) => ({
        id: t.id || `${targetId}_rt_${idx + 1}`,
        name: t.name.trim() || '标间',
        cap: Math.max(1, Number(t.cap) || 2),
        count: Math.max(1, Number(t.count) || 1),
        unit_price: Math.max(0, Number(t.unit_price) || 0),
        order: idx + 1,
      }));

      const nextHotelsConfig =
        hotelModal.mode === 'edit'
          ? hotels.map((h) =>
              h.id === targetId
                ? {
                    ...h,
                    name: hotelModal.name.trim(),
                    active_from: hotelModal.active_from,
                    active_to: hotelModal.active_to,
                    roomTypes: normalizedTypes,
                  }
                : {
                    ...h,
                    roomTypes: (h.roomTypes || h.room_types || []).map((t, idx) => ({
                      id: t.id || `${h.id}_rt_${idx + 1}`,
                      name: t.name,
                      cap: Math.max(1, Number(t.cap ?? t.capacity ?? 2)),
                      count: Math.max(1, Number(t.count ?? 1)),
                      unit_price: Math.max(0, Number(t.unit_price ?? 0)),
                      order: idx + 1,
                    })),
                  },
            )
          : [
              ...hotels.map((h) => ({
                ...h,
                roomTypes: (h.roomTypes || h.room_types || []).map((t, idx) => ({
                  id: t.id || `${h.id}_rt_${idx + 1}`,
                  name: t.name,
                  cap: Math.max(1, Number(t.cap ?? t.capacity ?? 2)),
                  count: Math.max(1, Number(t.count ?? 1)),
                  unit_price: Math.max(0, Number(t.unit_price ?? 0)),
                  order: idx + 1,
                })),
              })),
              {
                id: targetId,
                name: hotelModal.name.trim(),
                billing_mode: 'room_nights',
                nights: Math.max(1, timelineDays.length),
                discount: 1.0,
                active_from: hotelModal.active_from,
                active_to: hotelModal.active_to,
                roomTypes: normalizedTypes,
              },
            ];

      await callAppTool('app_save_hotels_config', {
        task_id: projectId,
        hotels_config: nextHotelsConfig,
        sync_rooms: true,
      });
      toast(hotelModal.mode === 'add' ? '已新增酒店与房型' : '已更新酒店配置', 'success');
      if (hotelModal.mode === 'add') setSelectedHotelId(targetId);
      setHotelModal(null);
      qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
      qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
    } catch (err) {
      toast(err instanceof Error ? err.message : '保存失败', 'error');
    }
  };

  const hotelRoomTypeNames = React.useMemo(() => {
    const s = new Set<string>();
    for (const rt of activeHotel?.roomTypes || activeHotel?.room_types || []) if (rt.name) s.add(rt.name);
    for (const r of hotelRooms) if (r.room_type) s.add(r.room_type);
    return Array.from(s);
  }, [activeHotel, hotelRooms]);

  // 房费核算计算
  const feeBreakdown = React.useMemo(() => {
    if (!feeModal || !activeHotel) return { rows: [], grandTotal: 0, cycleNights: 1 };
    const rts = activeHotel.roomTypes || activeHotel.room_types || [];
    const cycleNights = Math.max(1, timelineDays.length);
    let grandTotal = 0;
    const rows = rts.map((rt) => {
      const rtRms = hotelRooms.filter((r) => (rt.id && r.room_type_id ? r.room_type_id === rt.id : r.room_type === rt.name));
      let actualNights = 0;
      let closedNights = 0;
      for (const r of rtRms) {
        const rStays = staysByRoom.get(r.room_id) || [];
        const hasPh = (r.slots || []).some((sl) => sl.type === 'placeholder');
        for (const d of timelineDays) {
          if (hasPh || rStays.some((st) => st.check_in <= d && d < st.check_out)) {
            actualNights += 1;
            if (closedSet.has(d)) closedNights += 1;
          }
        }
      }
      const billNights =
        feeModal.mode === 'booked'
          ? rtRms.length * cycleNights
          : feeModal.mode === 'closed_nights'
            ? closedNights
            : actualNights;
      const price = Number(rt.unit_price || 0);
      const sub = billNights * price * feeModal.discount;
      grandTotal += sub;
      return { name: rt.name, price, bookedCnt: rtRms.length, billNights, sub };
    });
    return { rows, grandTotal, cycleNights };
  }, [feeModal, activeHotel, hotelRooms, staysByRoom, timelineDays, closedSet]);

  if (boardQuery.isLoading) {
    return (
      <div className="flex flex-1 items-center justify-center gap-2 text-[13px] text-[var(--text-tertiary)]">
        <Loader2 className="h-4 w-4 animate-spin" />
        <span>正在加载住宿排房…</span>
      </div>
    );
  }

  const isAssignMode = poolScope === 'unassigned';
  const batchIds = filteredPool.map((g) => g.guest_id);

  return (
    <DndContext sensors={sensors} collisionDetection={roomsCollisionDetection} onDragStart={handleDragStart} onDragEnd={handleDragEnd}>
      <div className="animate-view-in flex min-h-0 flex-1 flex-col overflow-hidden bg-[var(--bg-canvas)]">
        {/* 第 1 行：酒店卡片切换 + 智能批量按钮 + 撤回 + 更多（含 4 级明确范围清空与房费核算） */}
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
                  onClick={() => setSelectedHotelId(h.id)}
                  className={cn(
                    'inline-flex items-center gap-2 rounded-[8px] border px-3 py-1 text-[12px] transition-all cursor-pointer select-none',
                    isAct
                      ? 'border-[var(--btn-primary-bg)] bg-[var(--btn-primary-bg)] text-[var(--btn-primary-text)] shadow-xs'
                      : 'border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--text-secondary)] hover:border-[var(--border-default)] hover:text-[var(--text-primary)]',
                    cf && !isAct && 'border-rose-500/50',
                  )}
                >
                  <span className="font-semibold">{h.name}</span>
                  <span className={cn('text-[11px] tabular-nums', isAct ? 'opacity-80' : 'text-[var(--text-tertiary)]')}>
                    {hUsedGuests}/{hCap}人 · {hUsedRms}/{hRms.length}房
                  </span>
                  {cf && (
                    <span className="rounded bg-rose-500/20 px-1 text-[10.5px] font-medium text-rose-400 tabular-nums">
                      缺{cf.shortage}床
                    </span>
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
            {/* 1. 智能排房（唯一主按钮） */}
            {canAssign && activeHotel && poolScope !== 'other' && (
              <Button
                size="sm"
                variant="primary"
                disabled={batchIds.length === 0 || (!isAssignMode && isClosedDay) || busyAction === 'rough_assign'}
                onClick={() =>
                  isAssignMode
                    ? runAction('assign_guests_hotel', { hotel_id: activeHotel.id, guest_ids: batchIds }, `已归入 ${activeHotel.name} (${batchIds.length}人)`)
                    : runAction(
                        'rough_assign',
                        { hotel_id: activeHotel.id, guest_ids: batchIds, day: effectiveDay },
                        `已完成智能排房 (${batchIds.length}人)`,
                      )
                }
              >
                <Sparkles className="h-3.5 w-3.5" />
                <span>
                  {isAssignMode
                    ? `归入本店 (${batchIds.length})`
                    : hasPoolFilter
                      ? `智能排房 (${batchIds.length})`
                      : `智能排房${batchIds.length > 0 ? ` (${batchIds.length})` : ''}`}
                </span>
              </Button>
            )}

            {/* 2. 撤回 */}
            {canEdit && !isHotelRestricted && (
              <Button
                size="sm"
                variant="ghost"
                disabled={undoDepth === 0 || busyAction === 'undo'}
                onClick={() => runAction('undo', {}, '已撤回上一步排房')}
                title={undoDepth > 0 ? `可撤回 ${undoDepth} 步` : '暂无可撤回操作'}
              >
                <Undo2 className="h-3.5 w-3.5" />
                <span className="hidden sm:inline">撤回</span>
              </Button>
            )}

            {/* 3. 锁定（锁定当前酒店+当前日期，禁止误操作调整；再点解锁） */}
            {(isClosedDay ? canReopen : canClose) && activeHotel && (
              <Button
                size="sm"
                variant={isClosedDay ? 'secondary' : 'ghost'}
                disabled={busyAction === 'close_day'}
                onClick={handleCloseOrReopenDay}
                title={isClosedDay ? '当前酒店当日已锁定，点击解锁以允许调整' : '锁定当前酒店当日排房状态，防止误操作'}
                className={isClosedDay ? 'border-amber-500/50 bg-amber-500/10 text-amber-600 dark:text-amber-300' : ''}
              >
                {isClosedDay ? <Lock className="h-3.5 w-3.5" /> : <Unlock className="h-3.5 w-3.5" />}
                <span>{isClosedDay ? '已锁定' : '锁定'}</span>
              </Button>
            )}

            {/* 4. 更多管理（极简命名：设置 / 核算 / 导出 / 重排） */}
            {activeHotel && (
              <DropdownMenu
                onOpenChange={(o) => {
                  if (!o) {
                    setConfirmCleanUnused(false);
                  }
                }}
              >
                <DropdownMenuTrigger asChild>
                  <Button size="icon" variant="ghost" title="设置、核算、导出、重排">
                    <MoreHorizontal className="h-4 w-4" />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="w-[184px]">
                  {canInventory && (
                    <DropdownMenuItem onSelect={() => openEditHotelModal(activeHotel)}>
                      <Settings2 className="h-3.5 w-3.5 opacity-75" />
                      <span>设置</span>
                    </DropdownMenuItem>
                  )}
                  {canEdit && (
                    <DropdownMenuItem onSelect={() => {
                      const rawH = activeHotel as unknown as { billing_mode?: string; discount?: number };
                      const bm = rawH.billing_mode === 'closed_nights' || rawH.billing_mode === 'booked' ? rawH.billing_mode : 'room_nights';
                      const disc = Number(rawH.discount);
                      setFeeModal({ mode: bm, discount: Number.isFinite(disc) && disc >= 0.1 && disc <= 1 ? disc : 1 });
                    }}>
                      <Calculator className="h-3.5 w-3.5 opacity-75" />
                      <span>核算</span>
                    </DropdownMenuItem>
                  )}
                  <DropdownMenuItem onSelect={() => { window.location.href = exportLogisticsExcelUrl(projectId, 'rooms'); }}>
                  <Download className="h-3.5 w-3.5 opacity-75" />
                  <span>导出</span>
                </DropdownMenuItem>
                  {canEdit && (
                    <DropdownMenuItem
                      onSelect={() => {
                        setRearrHotelScope('hotel');
                        setRearrTimeScope('day');
                        setRearrOpen(true);
                      }}
                    >
                      <Eraser className="h-3.5 w-3.5 opacity-75" />
                      <span>重排</span>
                    </DropdownMenuItem>
                  )}
                  {canEdit && (neverUsedRoomIds.length > 0 || hotelOwnedCount > 0) && (
                    <>
                      <DropdownMenuSeparator />
                      {neverUsedRoomIds.length > 0 && (
                        <DropdownMenuItem
                          danger={confirmCleanUnused}
                          disabled={isClosedDay}
                          onSelect={async (e) => {
                            if (!confirmCleanUnused) {
                              e.preventDefault();
                              setConfirmCleanUnused(true);
                              return;
                            }
                            setConfirmCleanUnused(false);
                            await runAction(
                              'batch_delete',
                              { room_ids: neverUsedRoomIds },
                              `已清理 ${neverUsedRoomIds.length} 间全期空房`,
                            );
                            if (focusFilter === 'never_used') setFocusFilter('all');
                          }}
                        >
                          <Trash2 className="h-3.5 w-3.5 opacity-80" />
                          <span>
                            {confirmCleanUnused
                              ? `确认清理 (${neverUsedRoomIds.length}间)`
                              : `清理空房 (${neverUsedRoomIds.length})`}
                          </span>
                        </DropdownMenuItem>
                      )}
                      {hotelOwnedCount > 0 && (
                        <DropdownMenuItem
                          onSelect={() => {
                            const ids = activeGuests.filter((g) => getGuestHotelId(g) === activeHotel.id).map((g) => g.guest_id);
                            runAction('assign_guests_hotel', { hotel_id: '', guest_ids: ids }, `已将本店 ${ids.length} 人退回未分店`);
                          }}
                        >
                          <Undo2 className="h-3.5 w-3.5 opacity-75" />
                          <span>退回归属 ({hotelOwnedCount})</span>
                        </DropdownMenuItem>
                      )}
                    </>
                  )}
                </DropdownMenuContent>
              </DropdownMenu>            )}
          </div>
        </div>

        {/* 第 2 行：完整按日时间轴 + 冲突直达 + 双视图 + 本店封账 */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] bg-[var(--bg-subtle)]/60 px-3 py-1.5">
          <div className="no-scrollbar flex min-w-0 flex-1 items-center gap-1 overflow-x-auto">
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
                    'flex shrink-0 items-center gap-1 rounded-[6px] border px-1.5 py-0.5 text-[11px] transition-all cursor-pointer tabular-nums',
                    isAct
                      ? 'border-[var(--btn-primary-bg)] bg-[var(--btn-primary-bg)] text-[var(--btn-primary-text)] font-semibold'
                      : 'border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--text-secondary)] hover:border-[var(--border-default)] hover:text-[var(--text-primary)]',
                  )}
                >
                  <span
                    className={cn(
                      'h-1.5 w-1.5 rounded-full shrink-0',
                      hasCf ? 'bg-rose-400' : isDone ? 'bg-emerald-400' : hasPending ? 'bg-amber-400' : 'bg-zinc-500',
                    )}
                  />
                  <span>
                    {shortMd(d)}
                    <span className="ml-0.5 opacity-65 text-[10.5px]">周{getWeekdayCn(d)}</span>
                  </span>
                  <span className={cn('text-[10.5px]', isAct ? 'opacity-85' : 'text-[var(--text-tertiary)]')}>
                    {st.assigned}/{st.expected}
                  </span>
                  {isClosed && <Lock className="h-2.5 w-2.5 text-emerald-700 dark:text-emerald-400" />}
                </button>
              );
            })}
          </div>

          <div className="flex shrink-0 items-center gap-1.5">
            {dayConflicts.length > 0 && (
              <button
                type="button"
                onClick={() => setConflictModal({ conflict: dayConflicts[0], mixedNote: '夫妻/家属同住已确认' })}
                className="inline-flex h-6 items-center gap-1 rounded-full bg-rose-500/20 px-2.5 text-[11.5px] font-medium text-rose-400 hover:bg-rose-500/30 cursor-pointer tabular-nums"
              >
                <AlertTriangle className="h-3 w-3" />
                <span>冲突 {dayConflicts.length}</span>
              </button>
            )}

            <UnderlineTabs
              value={viewMode}
              onChange={setViewMode}
              items={[
                { id: 'cards', label: '日卡片', icon: <LayoutGrid className="h-3.5 w-3.5" /> },
                { id: 'gantt', label: '甘特', icon: <GanttChart className="h-3.5 w-3.5" /> },
              ]}
            />
          </div>
        </div>

        {/* 主体：可自由拖宽与折叠的待分池 + 容器自适应高密度房间矩阵 / PMS 交互甘特图 */}
        <Group
          orientation="horizontal"
          defaultLayout={roomsSplitStorage.defaultLayout}
          onLayoutChanged={roomsSplitStorage.onLayoutChanged}
          className="flex min-h-0 flex-1 overflow-hidden"
        >
          <Panel
            id="rooms-pool"
            panelRef={poolPanelRef}
            defaultSize={196}
            minSize={160}
            maxSize={440}
            collapsible
            collapsedSize={0}
            groupResizeBehavior="preserve-pixel-size"
            onResize={(sz) => setPoolCollapsed(sz.asPercentage <= 0.5)}
            className="flex min-h-0 flex-col overflow-hidden"
          >
            <aside
              ref={setPoolDropRef}
              className={cn(
                'flex h-full min-h-0 flex-col bg-[var(--bg-subtle)]/40 transition-colors',
                isPoolOver && 'bg-amber-500/10',
              )}
            >
              <div className="space-y-1.5 border-b border-[var(--border-hairline)] p-2">
                <div className="flex items-center gap-1 min-w-0">
                  <div className="flex min-w-0 flex-1 items-center rounded-[6px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-0.5">
                    {(
                      [
                        ['hotel', '本店', pools.hotel.length],
                        ['unassigned', '未分', pools.unassigned.length],
                        ['other', '他店', pools.other.length],
                      ] as const
                    ).map(([id, lbl, cnt]) => (
                      <button
                        key={id}
                        type="button"
                        onClick={() => {
                          setPoolScope(id);
                          setDeptFilters([]);
                        }}
                        className={cn(
                          'flex-1 truncate rounded-[4px] px-1 py-0.5 text-[11px] transition-colors cursor-pointer tabular-nums',
                          poolScope === id
                            ? 'bg-[var(--bg-active)] font-semibold text-[var(--text-primary)]'
                            : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]',
                        )}
                      >
                        {lbl} {cnt}
                      </button>
                    ))}
                  </div>
                  <button
                    type="button"
                    onClick={() => poolPanelRef.current?.collapse()}
                    title="收起待排池（也可拖动分隔线折叠）"
                    className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                  >
                    <PanelLeftClose className="h-3.5 w-3.5" />
                  </button>
                </div>

                {/* 搜索 + 完整 3 维筛选气泡（身份：客户/工作人员 + 性别 + 部门多选） */}
                <div className="flex items-center gap-1">
                  <PillSearchInput
                    value={poolSearch}
                    onChange={setPoolSearch}
                    placeholder="搜姓名/部门/尾号…"
                    className="flex-1"
                  />

                  <Popover>
                    <PopoverTrigger asChild>
                      <button
                        type="button"
                        title="按身份（客户/工作人员）、性别、部门多维筛选"
                        className={cn(
                          'inline-flex h-7 shrink-0 items-center gap-1 rounded-full border px-2 text-[11.5px] transition-colors cursor-pointer',
                          activeFilterCount > 0
                            ? 'border-[var(--btn-primary-bg)] bg-[var(--btn-primary-bg)] text-[var(--btn-primary-text)] font-medium'
                            : 'border-[var(--border-default)] bg-[var(--bg-elevated)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]',
                        )}
                      >
                        <Filter className="h-3 w-3" />
                        {activeFilterCount > 0 && <span className="tabular-nums">{activeFilterCount}</span>}
                      </button>
                    </PopoverTrigger>
                    <PopoverContent align="start" className="w-[260px] p-3 space-y-3">
                      <div className="flex items-center justify-between">
                        <span className="text-[12px] font-semibold">待分池筛选</span>
                        {activeFilterCount > 0 && (
                          <button
                            type="button"
                            onClick={() => {
                              setSexFilter('all');
                              setRoleFilter('all');
                              setDeptFilters([]);
                            }}
                            className="text-[11px] text-[var(--text-tertiary)] hover:text-[var(--text-primary)] cursor-pointer"
                          >
                            清空
                          </button>
                        )}
                      </div>

                      {/* 身份：客户 / 工作人员 */}
                      <div className="space-y-1">
                        <div className="text-[11px] text-[var(--text-tertiary)]">人员身份</div>
                        <SegmentedPills
                          value={roleFilter}
                          onChange={setRoleFilter}
                          items={[
                            { id: 'all', label: '全部' },
                            { id: 'client', label: '客户' },
                            { id: 'staff', label: '工作人员' },
                          ]}
                        />
                      </div>

                      {/* 性别 */}
                      <div className="space-y-1">
                        <div className="text-[11px] text-[var(--text-tertiary)]">性别</div>
                        <SegmentedPills
                          value={sexFilter}
                          onChange={setSexFilter}
                          items={[
                            { id: 'all', label: '全部' },
                            { id: '男', label: '男' },
                            { id: '女', label: '女' },
                          ]}
                        />
                      </div>

                      {/* 部门多选 */}
                      {poolDeptCounts.length > 0 && (
                        <div className="space-y-1">
                          <div className="text-[11px] text-[var(--text-tertiary)]">部门（可多选）</div>
                          <div className="max-h-40 overflow-y-auto space-y-0.5 pr-0.5">
                            {poolDeptCounts.map(([dp, cnt]) => {
                              const on = deptFilters.includes(dp);
                              return (
                                <button
                                  key={dp}
                                  type="button"
                                  onClick={() =>
                                    setDeptFilters((prev) => (prev.includes(dp) ? prev.filter((x) => x !== dp) : [...prev, dp]))
                                  }
                                  className="flex w-full items-center justify-between rounded-[5px] px-1.5 py-1 text-[12px] hover:bg-[var(--bg-hover)] cursor-pointer"
                                >
                                  <span className="flex items-center gap-2 min-w-0">
                                    <span
                                      className={cn(
                                        'flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-[3px] border',
                                        on
                                          ? 'border-[var(--btn-primary-bg)] bg-[var(--btn-primary-bg)] text-[var(--btn-primary-text)]'
                                          : 'border-[var(--border-strong)]',
                                      )}
                                    >
                                      {on && <Check className="h-2.5 w-2.5 stroke-[3]" />}
                                    </span>
                                    <span className="truncate">{dp}</span>
                                  </span>
                                  <span className="text-[11px] text-[var(--text-tertiary)] tabular-nums">{cnt}</span>
                                </button>
                              );
                            })}
                          </div>
                        </div>
                      )}
                    </PopoverContent>
                  </Popover>
                </div>

                {/* 已激活筛选胶囊快捷回显 */}
                {activeFilterCount > 0 && (
                  <div className="flex flex-wrap gap-1 pt-0.5">
                    {roleFilter !== 'all' && (
                      <button
                        type="button"
                        onClick={() => setRoleFilter('all')}
                        className="inline-flex items-center gap-0.5 rounded-full bg-[var(--bg-active)] px-2 py-0.5 text-[10.5px] cursor-pointer"
                      >
                        <span>{roleFilter === 'staff' ? '工作人员' : '客户'}</span>
                        <X className="h-2.5 w-2.5" />
                      </button>
                    )}
                    {sexFilter !== 'all' && (
                      <button
                        type="button"
                        onClick={() => setSexFilter('all')}
                        className="inline-flex items-center gap-0.5 rounded-full bg-[var(--bg-active)] px-2 py-0.5 text-[10.5px] cursor-pointer"
                      >
                        <span>{sexFilter}</span>
                        <X className="h-2.5 w-2.5" />
                      </button>
                    )}
                    {deptFilters.map((dp) => (
                      <button
                        key={dp}
                        type="button"
                        onClick={() => setDeptFilters((prev) => prev.filter((x) => x !== dp))}
                        className="inline-flex items-center gap-0.5 rounded-full bg-[var(--bg-active)] px-2 py-0.5 text-[10.5px] cursor-pointer"
                      >
                        <span className="max-w-[100px] truncate">{dp}</span>
                        <X className="h-2.5 w-2.5" />
                      </button>
                    ))}
                  </div>
                )}
              </div>

              <div ref={poolScrollRef} className="flex-1 overflow-y-auto p-2">
                {isPoolOver && (
                  <div className="mb-1.5 rounded-[6px] border border-dashed border-amber-400 bg-amber-500/15 py-1.5 text-center text-[11.5px] text-amber-700 dark:text-amber-300">
                    松手移回待分池
                  </div>
                )}
                {filteredPool.length === 0 ? (
                  <div className="py-10 text-center text-[12px] text-[var(--text-tertiary)]">
                    {poolScope === 'hotel' && !hasPoolFilter ? '当日待排已清零' : '无匹配人员'}
                  </div>
                ) : (
                  <div
                    className="relative w-full"
                    style={{ height: `${poolVirtualizer.getTotalSize()}px` }}
                  >
                    {poolVirtualizer.getVirtualItems().map((vRow) => {
                      const g = filteredPool[vRow.index];
                      if (!g) return null;
                      return (
                        <div
                          key={g.guest_id}
                          data-index={vRow.index}
                          ref={poolVirtualizer.measureElement}
                          style={{
                            position: 'absolute',
                            top: 0,
                            left: 0,
                            width: '100%',
                            transform: `translateY(${vRow.start}px)`,
                          }}
                          className="pb-1"
                        >
                          <CompactGuestRow
                            dragId={`guest::${g.guest_id}::`}
                            guest={g}
                            windowInfo={tripWindows[g.guest_id]}
                            pref={resolveGuestPref(g, groupMembersMap)}
                            selectedDay={effectiveDay}
                            isPending={pendingGuestIds.has(g.guest_id)}
                            canEdit={canEdit && !isClosedDay && !(poolScope === 'other' && Boolean(otherHotelLockedGuests[g.guest_id]))}
                            onClickPref={() => openPrefModal(g)}
                            extraAction={
                              activeHotel && poolScope === 'other' && Boolean(otherHotelLockedGuests[g.guest_id]) ? (
                                <span
                                  title="该人员已在其他酒店锁房，不可跨店抢调"
                                  className="inline-flex h-5 items-center gap-0.5 rounded bg-amber-500/15 px-1.5 text-[10px] font-medium text-amber-600 dark:text-amber-300"
                                >
                                  <Lock className="h-2.5 w-2.5" />
                                  <span>他店已锁</span>
                                </span>
                              ) : ((poolScope === 'unassigned' && canAssign) || (poolScope === 'other' && canMove)) && activeHotel ? (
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
                                  className="inline-flex h-5 items-center gap-0.5 rounded bg-indigo-500/20 px-1.5 text-[10px] font-medium text-indigo-700 dark:text-indigo-300 hover:bg-indigo-500/35 cursor-pointer"
                                >
                                  <ArrowRightLeft className="h-2.5 w-2.5" />
                                  <span>调入</span>
                                </button>
                              ) : canAssign && activeHotel && poolScope === 'hotel' ? (
                                <button
                                  type="button"
                                  onPointerDown={(e) => e.stopPropagation()}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    runAction(
                                      'assign_guests_hotel',
                                      { hotel_id: '', guest_ids: [g.guest_id] },
                                      `已将「${g.name}」退回未分店`,
                                    );
                                  }}
                                  title="退回「未分店」池"
                                  className="inline-flex h-5 items-center rounded bg-[var(--bg-hover)] px-1.5 text-[10px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                                >
                                  退回
                                </button>
                              ) : undefined
                            }
                          />
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </aside>
          </Panel>

          <ResizeSeparator />

          {/* 右侧主画布（CSS Container Query 自适应卡片网格 + 交互式甘特时间轴） */}
          <Panel id="rooms-canvas" minSize="45%" className="flex min-h-0 flex-col overflow-hidden">
          <div className="rooms-cq-wrap relative flex-1 overflow-auto p-3">
            <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                {poolCollapsed && (
                  <Button size="sm" variant="secondary" onClick={() => poolPanelRef.current?.expand()}>
                    <PanelLeftOpen className="h-3.5 w-3.5" />
                    <span>待排池 ({pools.hotel.length})</span>
                  </Button>
                )}

                {/* 房间聚焦快筛 + 空房隐藏/清理 */}
                {viewMode === 'cards' ? (
                  <>
                    <SegmentedPills
                      value={focusFilter}
                      onChange={(v) => {
                        setFocusFilter(v);
                        setConfirmCleanUnused(false);
                      }}
                      items={[
                        { id: 'all', label: '全部', count: hotelRooms.length },
                        ...(focusCounts.conflict > 0 ? [{ id: 'conflict' as const, label: '冲突', count: focusCounts.conflict }] : []),
                        { id: 'empty', label: '空床', count: focusCounts.empty },
                        { id: 'arriving', label: '今日入住', count: focusCounts.arriving },
                        { id: 'departing', label: '今日离店', count: focusCounts.departing },
                        { id: 'unconfirmed', label: '待实住', count: focusCounts.unconfirmed },
                        ...(neverUsedRoomIds.length > 0 ? [{ id: 'never_used' as const, label: '全期空房', count: neverUsedRoomIds.length }] : []),
                      ]}
                    />

                    {emptyTodayCount > 0 && focusFilter !== 'never_used' && (
                      <button
                        type="button"
                        onClick={() => setHideEmptyToday((v) => !v)}
                        title="仅展示当日有人入住的房间（隐藏当日空房，切换日期随时恢复）"
                        className={cn(
                          'inline-flex h-7 items-center gap-1 rounded-full border px-2.5 text-[11.5px] transition-colors cursor-pointer tabular-nums',
                          hideEmptyToday
                            ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)] font-medium'
                            : 'border-[var(--border-hairline)] bg-[var(--bg-subtle)] text-[var(--text-secondary)] hover:border-[var(--border-default)] hover:text-[var(--text-primary)]',
                        )}
                      >
                        <span>{hideEmptyToday ? '仅看已住 ✓' : '仅看已住'}</span>
                      </button>
                    )}
                  </>
                ) : (
                  <div className="flex flex-wrap items-center gap-2">
                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <Button
                          size="sm"
                          variant="ghost"
                          title={roomSortMode === 'room_no' ? '当前按房号排序（点击切换）' : '当前按到达入住时间排序（点击切换）'}
                        >
                          <ArrowUpDown className="h-3 w-3" />
                          <span>排序</span>
                        </Button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="start" className="min-w-[110px]">
                        <DropdownMenuItem
                          onSelect={() => updateRoomSortMode('room_no')}
                          className="flex items-center justify-between gap-2"
                        >
                          <span>房号</span>
                          {roomSortMode === 'room_no' && <Check className="h-3.5 w-3.5 text-[var(--accent)]" />}
                        </DropdownMenuItem>
                        <DropdownMenuItem
                          onSelect={() => updateRoomSortMode('checkin')}
                          className="flex items-center justify-between gap-2"
                        >
                          <span>时间</span>
                          {roomSortMode === 'checkin' && <Check className="h-3.5 w-3.5 text-[var(--accent)]" />}
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                    <div className="text-[11.5px] text-[var(--text-tertiary)]">
                      支持从左侧待排池直接拖人进某房某天 · 拖入住条换房 · 拖左右边缘改晚数 · 点击拆段
                    </div>
                  </div>
                )}
              </div>
            </div>

            {viewMode === 'cards' && canEdit && selectedRoomIds.length > 0 && (
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-[8px] border border-[var(--accent)]/45 bg-[var(--accent-soft)]/50 px-3 py-2 text-[12px]">
                <span className="font-semibold text-[var(--text-primary)] tabular-nums">
                  已选中 {selectedRoomIds.length} 间房
                </span>
                <div className="flex flex-wrap items-center gap-1.5">
                  <Button size="sm" variant="secondary" onClick={() => handleBatchRoomOp('batch_set_lock', true)}>
                    <Lock className="h-3 w-3" />
                    <span>批量锁房</span>
                  </Button>
                  <Button size="sm" variant="secondary" onClick={() => handleBatchRoomOp('batch_set_lock', false)}>
                    <Unlock className="h-3 w-3" />
                    <span>批量解锁</span>
                  </Button>
                  <Button size="sm" variant="secondary" disabled={isClosedDay} onClick={() => handleBatchRoomOp('batch_checkin', true)}>
                    <Check className="h-3 w-3" />
                    <span>批量确认入住</span>
                  </Button>
                  <Button size="sm" variant="danger" disabled={isClosedDay} onClick={() => handleBatchRoomOp('batch_delete')}>
                    <Trash2 className="h-3 w-3" />
                    <span>批量删房</span>
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => setSelectedRoomIds([])}>
                    取消选中
                  </Button>
                </div>
              </div>
            )}

            {viewMode === 'cards' ? (
              roomsByType.length === 0 ? (
                <div className="flex flex-col items-center justify-center py-24 text-center space-y-2">
                  <BedDouble className="h-8 w-8 text-[var(--text-tertiary)] opacity-45" />
                  <div className="text-[13.5px] text-[var(--text-secondary)]">
                    {focusFilter === 'all' ? '暂无酒店房型库存' : '当前聚焦条件下无匹配房间'}
                  </div>
                  {focusFilter !== 'all' ? (
                    <Button size="sm" variant="secondary" onClick={() => setFocusFilter('all')}>
                      显示全部房间
                    </Button>
                  ) : (
                    canEdit &&
                    session.is_admin && (
                      <Button size="sm" variant="primary" onClick={openAddHotelModal}>
                        <Plus className="h-3.5 w-3.5" />
                        <span>添加酒店</span>
                      </Button>
                    )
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
                          <div className="flex items-center gap-1">
                            <DropdownMenu>
                              <DropdownMenuTrigger asChild>
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  title={roomSortMode === 'room_no' ? '当前按房号排序（点击切换）' : '当前按到达入住时间排序（点击切换）'}
                                >
                                  <ArrowUpDown className="h-3 w-3" />
                                  <span>排序</span>
                                </Button>
                              </DropdownMenuTrigger>
                              <DropdownMenuContent align="end" className="min-w-[110px]">
                                <DropdownMenuItem
                                  onSelect={() => updateRoomSortMode('room_no')}
                                  className="flex items-center justify-between gap-2"
                                >
                                  <span>房号</span>
                                  {roomSortMode === 'room_no' && <Check className="h-3.5 w-3.5 text-[var(--accent)]" />}
                                </DropdownMenuItem>
                                <DropdownMenuItem
                                  onSelect={() => updateRoomSortMode('checkin')}
                                  className="flex items-center justify-between gap-2"
                                >
                                  <span>时间</span>
                                  {roomSortMode === 'checkin' && <Check className="h-3.5 w-3.5 text-[var(--accent)]" />}
                                </DropdownMenuItem>
                              </DropdownMenuContent>
                            </DropdownMenu>
                            {canEdit && !isClosedDay && activeHotel && (
                              <>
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
                                onClick={() => {
                                  const rtMeta = (activeHotel.roomTypes || activeHotel.room_types || []).find(
                                    (t) => t.name === typeName,
                                  );
                                  const sampleRoom = rooms[0];
                                  runAction(
                                    'add_one_room',
                                    {
                                      hotel_id: activeHotel.id,
                                      hotel_name: activeHotel.name,
                                      room_type_id: rtMeta?.id || sampleRoom?.room_type_id || `${activeHotel.id}_rt_extra`,
                                      room_type: typeName,
                                      capacity: Number(rtMeta?.cap ?? rtMeta?.capacity ?? sampleRoom?.capacity ?? 2),
                                      unit_price: Number(rtMeta?.unit_price ?? sampleRoom?.unit_price ?? 0),
                                    },
                                    `已新增 1 间${typeName}`,
                                  );
                                }}
                              >
                                <Plus className="h-3 w-3" />
                                <span>加房</span>
                              </Button>
                              </>
                            )}
                          </div>
                        </div>

                        <div className="rooms-cq-grid">
                          {rooms.map((rm) => {
                            const dayStays = dayStaysByRoom.get(rm.room_id) || emptyDayStaysRef.current;
                            return (
                              <HighDensityRoomCard
                                key={rm.room_id}
                                room={rm}
                                dayStays={dayStays}
                                guestMap={guestMap}
                                groupMembersMap={groupMembersMap}
                                selectedDay={effectiveDay}
                                conflict={conflictByRoom.get(rm.room_id)}
                                mixedApprovalNote={mixedNoteByRoom.get(rm.room_id)}
                                selected={selectedRoomIds.includes(rm.room_id)}
                                onToggleSelect={() => toggleSelectRoom(rm.room_id)}
                                matchedGuestIds={matchedSeatedGuestIds}
                                pendingGuestIds={pendingGuestIds}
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
                                  runAction(op as RoomActionName, { room_id: rm.room_id, ...(extra || {}) }, '已更新房间状态')
                                }
                                onRemoveStay={(stayId, guestId) => {
                                  const targetStayId =
                                    stayId ||
                                    (staysByRoom.get(rm.room_id) || []).find((st) => st.guest_id === guestId)?.stay_id ||
                                    '';
                                  if (targetStayId) {
                                    const boardKey = ['logistics-board', projectId] as const;
                                    const prevBoard = qc.getQueryData<LogisticsBoard>(boardKey);
                                    if (prevBoard) {
                                      qc.setQueryData<LogisticsBoard>(boardKey, {
                                        ...prevBoard,
                                        room_stays: (prevBoard.room_stays || []).filter((st) => st.stay_id !== targetStayId),
                                      });
                                    }
                                    void qc.cancelQueries({ queryKey: boardKey });
                                    markGuestPending(guestId, 1);
                                    void runAction('remove_stay', { stay_id: targetStayId }, '已退回待分池').then((ok) => {
                                      if (!ok && prevBoard) qc.setQueryData(boardKey, prevBoard);
                                    }).finally(() => markGuestPending(guestId, -1));
                                    return;
                                  }
                                  const slotIdx = Array.isArray(rm.slots) ? rm.slots.findIndex((sl) => sl && sl.guest_id === guestId) : -1;
                                  if (slotIdx >= 0) {
                                    void runAction('remove_slot', { room_id: rm.room_id, slot_index: slotIdx }, '已退回待分池');
                                  } else {
                                    toast('未定位到该入住记录，请刷新页面后重试', 'error');
                                  }
                                }}
                                onOpenStayModal={openStayModal}
                                onOpenPref={openPrefModal}
                                onToggleStayCheckin={(stayId) =>
                                  runAction(
                                    'toggle_stay_day_checkin',
                                    { stay_id: stayId, day: effectiveDay },
                                    '已更新当日入住确认状态',
                                  )
                                }
                                onOpenConflict={(c) => setConflictModal({ conflict: c, mixedNote: '夫妻/家属同住已确认' })}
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
              /* 真·酒店 PMS 交互式房态甘特图 */
              <InteractiveGanttBoard
                rooms={sortedGanttRooms}
                timelineDays={timelineDays}
                effectiveDay={effectiveDay}
                closedSet={closedSet}
                dayStats={dayStats}
                staysByRoom={staysByRoom}
                guestMap={guestMap}
                groupMembersMap={groupMembersMap}
                matchedGuestIds={matchedSeatedGuestIds}
                canEdit={canEdit}
                onSelectDayCards={(d) => {
                  setSelectedDay(d);
                  setViewMode('cards');
                }}
                onOpenStayModal={openStayModal}
                onResizeStay={(st, nextIn, nextOut) =>
                  runAction(
                    'update_stay_dates',
                    { stay_id: st.stay_id, check_in: nextIn, check_out: nextOut },
                    `已调整日期为 ${shortMd(nextIn)}–${shortMd(nextOut)}`,
                  )
                }
              />
            )}
          </div>
          </Panel>
        </Group>
      </div>

      {/* 拖拽浮层 */}
      {/* 重排弹窗（选范围 + 周期后确认） */}
      <Dialog open={rearrOpen} onOpenChange={setRearrOpen}>
        <DialogContent title="重排房间" description="清空未锁定的排房记录以便重新安排（已锁房间与已锁日期受保护）" className="max-w-[400px]">
          <div className="space-y-4">
            <div className="space-y-1.5">
              <div className="text-[12px] font-medium text-[var(--text-secondary)]">重排范围</div>
              <SegmentedPills
                value={rearrHotelScope}
                onChange={(v) => setRearrHotelScope(v as 'hotel' | 'all')}
                items={[
                  { id: 'hotel', label: `本店（${activeHotel?.name || '当前酒店'}）` },
                  ...(!isHotelRestricted ? [{ id: 'all' as const, label: '全店（全部酒店）' }] : []),
                ]}
              />
            </div>

            <div className="space-y-1.5">
              <div className="text-[12px] font-medium text-[var(--text-secondary)]">重排周期</div>
              <SegmentedPills
                value={rearrTimeScope}
                onChange={(v) => setRearrTimeScope(v as 'day' | 'all')}
                items={[
                  { id: 'day', label: `当日（${shortMd(effectiveDay)}）` },
                  { id: 'all', label: '全期（全部未锁日期）' },
                ]}
              />
            </div>

            <div className="flex justify-end gap-2 pt-2 border-t border-[var(--border-hairline)]">
              <Button size="sm" variant="ghost" onClick={() => setRearrOpen(false)}>
                取消
              </Button>
              <Button
                size="sm"
                variant="danger"
                disabled={rearrTimeScope === 'day' && isClosedDay}
                onClick={async () => {
                  const scope: 'day_hotel' | 'day_all' | 'all_hotel' | 'all_all' =
                    rearrTimeScope === 'day'
                      ? rearrHotelScope === 'hotel'
                        ? 'day_hotel'
                        : 'day_all'
                      : rearrHotelScope === 'hotel'
                        ? 'all_hotel'
                        : 'all_all';
                  setRearrOpen(false);
                  await handleClearScope(scope);
                }}
              >
                确认重排
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      <DragOverlay dropAnimation={null} className="pointer-events-none will-change-transform">
        {activeDragGuest && (
          <div className="rounded-[7px] border border-indigo-400 bg-[var(--bg-elevated)] px-2.5 py-1.5 text-[12.5px] font-medium text-[var(--text-primary)] shadow-[var(--shadow-popover)]">
            {activeDragGuest.name}
            {activeDragGuest.dept ? <span className="ml-1.5 text-[11px] text-[var(--text-tertiary)]">{activeDragGuest.dept}</span> : null}
          </div>
        )}
      </DragOverlay>

      {/* 弹窗 1：cmdk 极速命令式选人排房（方向键 + 回车秒排） */}
      <Dialog open={Boolean(pickerRoom)} onOpenChange={(open) => !open && setPickerRoom(null)}>
        <DialogContent
          hideHeader
          title={`调入人员至 ${pickerRoom?.room_no || ''}`}
          className="w-[min(92vw,480px)] p-0 overflow-hidden"
        >
          {pickerRoom && (
            <Command label="快速选人入房" className="bg-[var(--bg-elevated)]">
              <div className="flex items-center justify-between border-b border-[var(--border-hairline)] px-3.5 py-2.5">
                <div className="flex min-w-0 flex-1 items-center gap-2">
                  <BedDouble className="h-4 w-4 shrink-0 text-indigo-400" />
                  <Command.Input
                    autoFocus
                    value={pickerQuery}
                    onValueChange={setPickerQuery}
                    placeholder={`搜姓名 / 部门 / 手机，回车排入 ${pickerRoom.room_no || pickerRoom.room_type}…`}
                  />
                </div>
                <span className="ml-2 shrink-0 rounded bg-[var(--bg-hover)] px-1.5 py-0.5 text-[10.5px] text-[var(--text-tertiary)] tabular-nums">
                  {shortMd(effectiveDay)}
                </span>
              </div>

              <Command.List className="max-h-[340px] overflow-y-auto p-1.5">
                <Command.Empty className="py-10 text-center text-[12.5px] text-[var(--text-tertiary)]">
                  未找到匹配人员
                </Command.Empty>

                {pools.hotel.length > 0 && (
                  <Command.Group heading={`本店当日待排 (${pools.hotel.length})`}>
                    {pools.hotel.map((g) => {
                      const pr = resolveGuestPref(g, groupMembersMap);
                      return (
                        <Command.Item
                          key={`h_${g.guest_id}`}
                          value={`${g.name} ${g.dept || ''} ${g.mobile || ''} ${pr.roomTypePref} ${pr.mode === 'solo' ? '单住' : pr.mode === 'paired' ? '同住' : ''}`}
                          onSelect={() => {
                            runAction(
                              'place_guest_stay',
                              { room_id: pickerRoom.room_id, guest_id: g.guest_id, from_day: effectiveDay, check_cap: true },
                              `已安排「${g.name}」入住 ${pickerRoom.room_no}`,
                            );
                            setPickerRoom(null);
                          }}
                          className="flex items-center justify-between gap-2 rounded-[6px] px-2.5 py-2 text-[12.5px]"
                        >
                          <div className="flex min-w-0 items-center gap-1.5">
                            <span className={cn('h-2 w-2 shrink-0 rounded-full', g.gender === '男' ? 'bg-sky-400' : 'bg-pink-400')} />
                            {(g.is_staff === 1 || g.is_staff === true) && <StaffIcon />}
                            {Boolean(g.vip_level && g.vip_level !== '普通' && g.vip_level !== '无') && (
                              <Crown className="h-3 w-3 shrink-0 text-amber-400" />
                            )}
                            <span className="font-medium text-[var(--text-primary)]">{g.name}</span>
                            {g.dept && <span className="truncate text-[11px] text-[var(--text-tertiary)]">{g.dept}</span>}
                            <PrefPill pref={pr} actualRoomType={pickerRoom.room_type} canEdit={false} />
                          </div>
                          <span className="shrink-0 text-[11px] text-[var(--text-tertiary)] tabular-nums">
                            {tripWindows[g.guest_id]
                              ? `${shortMd(tripWindows[g.guest_id].check_in)}–${shortMd(tripWindows[g.guest_id].check_out)}`
                              : ''}
                          </span>
                        </Command.Item>
                      );
                    })}
                  </Command.Group>
                )}

                <Command.Group heading="其他在册人员">
                  {activeGuests
                    .filter((g) => !pools.hotel.some((h) => h.guest_id === g.guest_id))
                    .slice(0, 200)
                    .map((g) => {
                      const pr = resolveGuestPref(g, groupMembersMap);
                      const isOtherLocked = Boolean(otherHotelLockedGuests[g.guest_id]);
                      return (
                        <Command.Item
                          key={`o_${g.guest_id}`}
                          value={`${g.name} ${g.dept || ''} ${g.mobile || ''} ${pr.roomTypePref}`}
                          disabled={isOtherLocked}
                          onSelect={() => {
                            if (isOtherLocked) {
                              toast('该人员已在其他酒店锁房，不可跨店抢调', 'error');
                              return;
                            }
                            runAction(
                              'place_guest_stay',
                              { room_id: pickerRoom.room_id, guest_id: g.guest_id, from_day: effectiveDay, check_cap: true },
                              `已安排「${g.name}」入住 ${pickerRoom.room_no}`,
                            );
                            setPickerRoom(null);
                          }}
                          className={cn(
                            'flex items-center justify-between gap-2 rounded-[6px] px-2.5 py-1.5 text-[12.5px]',
                            isOtherLocked && 'opacity-50 pointer-events-none',
                          )}
                        >
                          <div className="flex min-w-0 items-center gap-1.5">
                            <span className={cn('h-2 w-2 shrink-0 rounded-full', g.gender === '男' ? 'bg-sky-400' : 'bg-pink-400')} />
                            {(g.is_staff === 1 || g.is_staff === true) && <StaffIcon />}
                            <span className="font-medium text-[var(--text-primary)]">{g.name}</span>
                            {g.dept && <span className="truncate text-[11px] text-[var(--text-tertiary)]">{g.dept}</span>}
                            <PrefPill pref={pr} actualRoomType={pickerRoom.room_type} canEdit={false} />
                          </div>
                          <span className="shrink-0 text-[11px] text-[var(--text-tertiary)] tabular-nums">
                            {tripWindows[g.guest_id]
                              ? `${shortMd(tripWindows[g.guest_id].check_in)}–${shortMd(tripWindows[g.guest_id].check_out)}`
                              : ''}
                          </span>
                        </Command.Item>
                      );
                    })}
                </Command.Group>
              </Command.List>
              <div className="flex items-center justify-between border-t border-[var(--border-hairline)] bg-[var(--bg-subtle)]/50 px-3 py-1.5 text-[11px] text-[var(--text-tertiary)]">
                <span>↑↓ 选择 · Enter 立即入住 · Esc 关闭</span>
                <span>{pickerRoom.room_no} · {pickerRoom.room_type}</span>
              </div>
            </Command>
          )}
        </DialogContent>
      </Dialog>

      {/* 弹窗 2：住宿偏好 + 多人绑定同住 */}
      <Dialog open={Boolean(prefGuest)} onOpenChange={(open) => !open && setPrefGuest(null)}>
        <DialogContent title={`住宿偏好 · ${prefGuest?.name || ''}`} className="w-[min(92vw,460px)]">
          <form onSubmit={savePref} className="p-5 space-y-4">
            <div className="space-y-1.5">
              <div className="text-[12px] font-medium text-[var(--text-secondary)]">居住方式</div>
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
              <div className="space-y-2">
                <div className="flex flex-wrap gap-1">
                  {prefPartnerIds.map((pid) => {
                    const pg = guestMap.get(pid);
                    return (
                      <span
                        key={pid}
                        className="inline-flex items-center gap-1 rounded-full bg-violet-500/20 px-2.5 py-0.5 text-[12px] text-violet-700 dark:text-violet-300"
                      >
                        <span>{pg?.name || pid}</span>
                        <button
                          type="button"
                          onClick={() => setPrefPartnerIds((prev) => prev.filter((x) => x !== pid))}
                          className="cursor-pointer"
                        >
                          <X className="h-3 w-3" />
                        </button>
                      </span>
                    );
                  })}
                </div>
                <PillSearchInput value={prefPartnerSearch} onChange={setPrefPartnerSearch} placeholder="搜索同住人姓名或部门…" />
                <div className="max-h-40 overflow-y-auto divide-y divide-[var(--border-hairline)] rounded-[8px] border border-[var(--border-hairline)]">
                  {activeGuests
                    .filter((g) => g.guest_id !== prefGuest?.guest_id)
                    .filter((g) => {
                      const q = prefPartnerSearch.trim().toLowerCase();
                      return !q || `${g.name} ${g.dept || ''}`.toLowerCase().includes(q);
                    })
                    .slice(0, 50)
                    .map((g) => {
                      const sel = prefPartnerIds.includes(g.guest_id);
                      return (
                        <button
                          key={g.guest_id}
                          type="button"
                          onClick={() =>
                            setPrefPartnerIds((prev) =>
                              prev.includes(g.guest_id) ? prev.filter((x) => x !== g.guest_id) : [...prev, g.guest_id],
                            )
                          }
                          className={cn(
                            'flex w-full items-center justify-between px-2.5 py-1.5 text-[12.5px] cursor-pointer',
                            sel ? 'bg-violet-500/15 text-violet-800 dark:text-violet-200' : 'hover:bg-[var(--bg-hover)]',
                          )}
                        >
                          <span className="flex items-center gap-1.5">
                            <span className={cn('h-2 w-2 rounded-full', g.gender === '男' ? 'bg-sky-400' : 'bg-pink-400')} />
                            <span>{g.name}</span>
                            <span className="text-[11px] text-[var(--text-tertiary)]">{g.dept || ''}</span>
                          </span>
                          {sel && <Check className="h-3.5 w-3.5 text-violet-400" />}
                        </button>
                      );
                    })}
                </div>
              </div>
            )}

            <div className="space-y-1.5">
              <div className="text-[12px] font-medium text-[var(--text-secondary)]">指定房型</div>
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

            <div className="flex items-center justify-between pt-2 border-t border-[var(--border-hairline)]">
              <Button
                size="sm"
                variant="ghost"
                onClick={() => {
                  if (!prefGuest) return;
                  runAction(
                    'set_room_pref',
                    { guest_id: prefGuest.guest_id, mode: 'default', room_type_pref: '', unbind: true },
                    '已恢复默认偏好',
                  );
                  setPrefGuest(null);
                }}
              >
                恢复默认
              </Button>
              <div className="flex gap-2">
                <Button variant="ghost" onClick={() => setPrefGuest(null)}>
                  取消
                </Button>
                <Button type="submit" variant="primary">
                  保存
                </Button>
              </div>
            </div>
          </form>
        </DialogContent>
      </Dialog>

      {/* 弹窗 3：入住段日期调整 & 中途拆段换房 */}
      <Dialog open={Boolean(stayModal)} onOpenChange={(open) => !open && setStayModal(null)}>
        <DialogContent
          title={`入住段设置 · ${stayModal ? guestMap.get(stayModal.stay.guest_id)?.name || '' : ''}`}
          className="w-[min(92vw,460px)]"
        >
          {stayModal && (() => {
            const st = stayModal.stay;
            const splitDays = timelineDays.filter((d) => d > st.check_in && d < st.check_out && !closedSet.has(d));
            const otherRooms = (board?.rooms || []).filter((r) => r.room_id !== st.room_id);
            const g = guestMap.get(st.guest_id);
            return (
              <div className="p-5 space-y-4">
                <div className="grid grid-cols-2 gap-3">
                  <div className="space-y-1">
                    <label className="text-[12px] text-[var(--text-secondary)]">入住首晚</label>
                    <Input
                      value={stayModal.checkIn}
                      onChange={(e) => setStayModal({ ...stayModal, checkIn: e.target.value })}
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[12px] text-[var(--text-secondary)]">退房离店日</label>
                    <Input
                      value={stayModal.checkOut}
                      onChange={(e) => setStayModal({ ...stayModal, checkOut: e.target.value })}
                    />
                  </div>
                </div>

                {canEdit && splitDays.length > 0 && otherRooms.length > 0 && (
                  <div className="rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)] p-3 space-y-2.5">
                    <div className="text-[12px] font-semibold">中途换房 / 换酒店（拆段）</div>
                    <div className="grid grid-cols-[120px_1fr] gap-2">
                      <select
                        value={stayModal.splitDay}
                        onChange={(e) => setStayModal({ ...stayModal, splitDay: e.target.value })}
                        className="h-8 rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-input)] px-2 text-[12px]"
                      >
                        {splitDays.map((d) => (
                          <option key={d} value={d}>
                            {shortMd(d)} 起
                          </option>
                        ))}
                      </select>
                      <select
                        value={stayModal.splitRoomId}
                        onChange={(e) => setStayModal({ ...stayModal, splitRoomId: e.target.value })}
                        className="h-8 rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-input)] px-2 text-[12px]"
                      >
                        {otherRooms.map((r) => (
                          <option key={r.room_id} value={r.room_id}>
                            {r.hotel_name || ''} {r.room_no || r.room_id} · {r.room_type}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="flex justify-end">
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() => {
                          runAction(
                            'split_stay',
                            { stay_id: st.stay_id, split_date: stayModal.splitDay, target_room_id: stayModal.splitRoomId },
                            '已执行拆段换房',
                          );
                          setStayModal(null);
                        }}
                      >
                        执行拆段换房
                      </Button>
                    </div>
                  </div>
                )}

                <div className="flex items-center justify-between pt-2 border-t border-[var(--border-hairline)]">
                  <div className="flex gap-1.5">
                    {canEdit && (
                      <Button
                        size="sm"
                        variant="danger"
                        onClick={() => {
                          runAction('remove_stay', { stay_id: st.stay_id }, '已移回待分池');
                          setStayModal(null);
                        }}
                      >
                        移回待分
                      </Button>
                    )}
                    {canEdit && g && (
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => {
                          setStayModal(null);
                          openPrefModal(g);
                        }}
                      >
                        住宿偏好
                      </Button>
                    )}
                  </div>
                  <div className="flex gap-2">
                    <Button variant="ghost" onClick={() => setStayModal(null)}>
                      关闭
                    </Button>
                    {canEdit && (
                      <Button
                        variant="primary"
                        onClick={() => {
                          runAction(
                            'update_stay_dates',
                            { stay_id: st.stay_id, check_in: stayModal.checkIn, check_out: stayModal.checkOut },
                            '已保存入住日期',
                          );
                          setStayModal(null);
                        }}
                      >
                        保存日期
                      </Button>
                    )}
                  </div>
                </div>
              </div>
            );
          })()}
        </DialogContent>
      </Dialog>

      {/* 弹窗 4：冲突一键解决 */}
      <Dialog open={Boolean(conflictModal)} onOpenChange={(open) => !open && setConflictModal(null)}>
        <DialogContent
          title={`冲突处理 · ${conflictModal?.conflict.room_no || ''} (${shortMd(conflictModal?.conflict.day)})`}
          className="w-[min(92vw,480px)]"
        >
          {conflictModal && (() => {
            const cf = conflictModal.conflict;
            const cfStays = activeStays.filter((s) => (cf.stay_ids || []).includes(String(s.stay_id)));
            const targetStay = cfStays[cfStays.length - 1];
            const freeRoom = hotelRooms.find((r) => {
              if (r.room_id === cf.room_id || r.locked) return false;
              const cap = Number(r.capacity || 2) + Number(r.extra_cap || 0);
              const occ = (staysByRoom.get(r.room_id) || []).filter((s) => s.check_in <= String(cf.day) && String(cf.day) < s.check_out);
              return occ.length < cap;
            });
            return (
              <div className="p-5 space-y-3">
                <div className="rounded-[8px] bg-rose-500/10 border border-rose-500/30 p-3 text-[12.5px] text-rose-700 dark:text-rose-300">
                  {cf.desc}
                </div>
                {canEdit && (
                  <div className="space-y-2">
                    {cf.kind === 'mixed_gender' && canException && (
                      <div className="space-y-2 rounded-[8px] border border-[var(--border-hairline)] p-3">
                        <Input
                          value={conflictModal.mixedNote}
                          onChange={(e) => setConflictModal({ ...conflictModal, mixedNote: e.target.value })}
                          placeholder="说明：夫妻/家属同住已确认"
                        />
                        <Button
                          size="sm"
                          variant="primary"
                          className="w-full"
                          onClick={() => {
                            runAction(
                              'resolve_stay_conflict',
                              {
                                mode: 'approve_mixed_gender',
                                room_id: cf.room_id,
                                conflict_day: cf.day,
                                guest_ids: cf.guest_ids || [],
                                note: conflictModal.mixedNote,
                              },
                              '已确认合规同住并留档',
                            );
                            setConflictModal(null);
                          }}
                        >
                          确认合规同住并留档
                        </Button>
                      </div>
                    )}
                    {freeRoom && targetStay && (
                      <Button
                        size="sm"
                        variant="secondary"
                        className="w-full justify-between"
                        onClick={() => {
                          runAction(
                            'resolve_stay_conflict',
                            { mode: 'move_whole', stay_id: targetStay.stay_id, target_room_id: freeRoom.room_id },
                            `已改排至 ${freeRoom.room_no}`,
                          );
                          setConflictModal(null);
                        }}
                      >
                        <span>将 {guestMap.get(targetStay.guest_id)?.name} 改排至空房 {freeRoom.room_no}</span>
                        <span className="text-[11px] opacity-70">执行</span>
                      </Button>
                    )}
                    {cf.kind === 'overcap' && cf.room_id && (
                      <Button
                        size="sm"
                        variant="secondary"
                        className="w-full justify-between"
                        onClick={() => {
                          runAction(
                            'resolve_stay_conflict',
                            { mode: 'extra_bed', room_id: cf.room_id },
                            '已临时加床 (+1)',
                          );
                          setConflictModal(null);
                        }}
                      >
                        <span>为 {cf.room_no} 临时加床 (+1)</span>
                        <span className="text-[11px] opacity-70">加床</span>
                      </Button>
                    )}
                    {cf.kind === 'trip_mismatch' && targetStay && cf.trip_check_in && cf.trip_check_out && (
                      <Button
                        size="sm"
                        variant="primary"
                        className="w-full"
                        onClick={() => {
                          runAction(
                            'update_stay_dates',
                            { stay_id: targetStay.stay_id, check_in: cf.trip_check_in, check_out: cf.trip_check_out },
                            '已按行程对齐入住日期',
                          );
                          setConflictModal(null);
                        }}
                      >
                        按行程对齐日期 ({shortMd(cf.trip_check_in)}–{shortMd(cf.trip_check_out)})
                      </Button>
                    )}
                    {targetStay && (
                      <Button
                        size="sm"
                        variant="danger"
                        className="w-full"
                        onClick={() => {
                          runAction('remove_stay', { stay_id: targetStay.stay_id }, '已移出当前房间');
                          setConflictModal(null);
                        }}
                      >
                        移出当前房间退回待分池
                      </Button>
                    )}
                  </div>
                )}
              </div>
            );
          })()}
        </DialogContent>
      </Dialog>

      {/* 弹窗 5：房费核算 */}
      <Dialog open={Boolean(feeModal)} onOpenChange={(open) => !open && setFeeModal(null)}>
        <DialogContent title={`房费核算 · ${activeHotel?.name || ''}`} className="w-[min(92vw,540px)]">
          {feeModal && activeHotel && (
            <div className="p-5 space-y-4">
              <div className="grid grid-cols-[1.6fr_1fr] gap-3">
                <div className="space-y-1">
                  <label className="text-[12px] text-[var(--text-secondary)]">计费口径</label>
                  <select
                    value={feeModal.mode}
                    onChange={(e) => setFeeModal({ ...feeModal, mode: e.target.value as 'room_nights' | 'closed_nights' | 'booked' })}
                    className="h-8 w-full rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-input)] px-2 text-[12.5px]"
                  >
                    <option value="room_nights">按实际排房/实住间夜数</option>
                    <option value="closed_nights">仅按已封账实住间夜数</option>
                    <option value="booked">按预定全房 × 周期（{feeBreakdown.cycleNights}晚）</option>
                  </select>
                </div>
                <div className="space-y-1">
                  <label className="text-[12px] text-[var(--text-secondary)]">折扣 (0.1~1)</label>
                  <Input
                    type="number"
                    min={0.1}
                    max={1}
                    step={0.05}
                    value={feeModal.discount}
                    onChange={(e) => setFeeModal({ ...feeModal, discount: Math.max(0.1, Math.min(1, Number(e.target.value) || 1)) })}
                  />
                </div>
              </div>

              <table className="w-full text-[12.5px] tabular-nums border-collapse">
                <thead>
                  <tr className="border-b border-[var(--border-hairline)] text-[var(--text-secondary)]">
                    <th className="py-1.5 text-left font-medium">房型</th>
                    <th className="py-1.5 text-right font-medium">单价</th>
                    <th className="py-1.5 text-right font-medium">预定</th>
                    <th className="py-1.5 text-right font-medium">间夜</th>
                    <th className="py-1.5 text-right font-medium">小计</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-hairline)]">
                  {feeBreakdown.rows.map((r) => (
                    <tr key={r.name}>
                      <td className="py-1.5">{r.name}</td>
                      <td className="py-1.5 text-right">{r.price > 0 ? `¥${r.price}` : '未填'}</td>
                      <td className="py-1.5 text-right">{r.bookedCnt}间</td>
                      <td className="py-1.5 text-right font-medium">{r.billNights}</td>
                      <td className="py-1.5 text-right font-semibold">¥{r.sub.toFixed(0)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>

              <div className="flex items-center justify-between pt-2 border-t border-[var(--border-hairline)]">
                <div className="text-[13px] tabular-nums">
                  预计总房费：<strong className="text-[16px]">¥{feeBreakdown.grandTotal.toFixed(0)}</strong>
                </div>
                <div className="flex gap-2">
                  <Button variant="ghost" onClick={() => setFeeModal(null)}>
                    关闭
                  </Button>
                  <Button
                    variant="primary"
                    onClick={async () => {
                      const cfg = hotels.map((h) =>
                        h.id === activeHotel.id
                          ? { ...h, billing_mode: feeModal.mode, discount: feeModal.discount }
                          : h,
                      );
                      try {
                        await callAppTool('app_save_hotels_config', {
                          task_id: projectId,
                          hotels_config: cfg,
                          sync_rooms: false,
                        });
                        toast('已保存房费核算口径', 'success');
                        setFeeModal(null);
                      } catch (err) {
                        toast(err instanceof Error ? err.message : '保存失败', 'error');
                      }
                    }}
                  >
                    保存口径
                  </Button>
                </div>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* 弹窗 6：新增 / 编辑酒店与房型配额 */}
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
                  <span className="text-[12px] font-medium text-[var(--text-secondary)]">
                    房型配额（名称 / 人数 / 房数 / 单价）
                  </span>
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
