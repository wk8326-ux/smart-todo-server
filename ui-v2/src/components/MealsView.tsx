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
import {
  Calendar,
  Check,
  ChevronDown,
  ChevronUp,
  Crown,
  Download,
  Eraser,
  GripVertical,
  Loader2,
  Lock,
  MoreHorizontal,
  Plus,
  Sparkles,
  Trash2,
  Unlock,
  Upload,
  UserPlus,
  X,
} from 'lucide-react';
import {
  createCollabRequest,
  exportLogisticsExcelUrl,
  getLogisticsBoard,
  logisticsMealAction,
  type MealActionName,
  type AuthSession,
  type GuestRecord,
  type LogisticsBoard,
  type MealTableRecord,
} from '../lib/api';
import { cn } from '../lib/utils';
import { ImportSheetDialog } from './ImportSheetDialog';
import {
  Badge,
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
  useToast,
} from './ui/primitives';

const MEAL_SLOTS = ['早餐', '午餐', '晚餐'] as const;
const DEFAULT_PRESETS = ['自行安排·事后报销', '酒店自助', '工作简餐/盒饭', '统一桌餐'];
const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
const DEPT_COLORS = [
  '#3b82f6',
  '#10b981',
  '#f59e0b',
  '#8b5cf6',
  '#ec4899',
  '#06b6d4',
  '#f97316',
  '#6366f1',
  '#14b8a6',
  '#ef4444',
];

interface DaySlotPlan {
  mode: string;
  note: string;
  need_seating: boolean;
}

type DayPlanMap = Record<(typeof MEAL_SLOTS)[number], DaySlotPlan>;

interface ExternalGuestItem {
  id: string;
  name: string;
  meal_id?: string;
}

function fmtShortDate(ymd: string): string {
  if (!ymd || ymd.length < 10) return ymd || '';
  return `${Number(ymd.slice(5, 7))}/${Number(ymd.slice(8, 10))}`;
}

function fmtWeekday(ymd: string): string {
  if (!ymd || ymd.length < 10) return '';
  const d = new Date(`${ymd.slice(0, 10)}T00:00:00`);
  return Number.isNaN(d.getTime()) ? '' : WEEKDAYS[d.getDay()];
}

const VIP_NEG_VALUES = new Set(['0', 'false', 'no', 'none', '普通', '否', '-']);

function isGuestVip(g: GuestRecord): boolean {
  const vl = String(g.vip_level || '').trim().toLowerCase();
  if (vl && !VIP_NEG_VALUES.has(vl)) return true;
  const raw = g as unknown as { extra_fields?: Record<string, unknown>; extra_fields_json?: string };
  let ef: Record<string, unknown> | null = raw.extra_fields && typeof raw.extra_fields === 'object' ? raw.extra_fields : null;
  if (!ef && typeof raw.extra_fields_json === 'string' && raw.extra_fields_json.trim()) {
    try {
      const parsed = JSON.parse(raw.extra_fields_json);
      if (parsed && typeof parsed === 'object') ef = parsed as Record<string, unknown>;
    } catch {
      ef = null;
    }
  }
  if (ef) {
    for (const [k, v] of Object.entries(ef)) {
      const ks = String(k || '').trim().toLowerCase();
      if (ks.includes('vip') || ks.includes('主桌') || ks.includes('重要') || ks.includes('贵宾')) {
        const vs = String(v ?? '').trim().toLowerCase();
        if (vs && !VIP_NEG_VALUES.has(vs)) return true;
      }
    }
  }
  return false;
}

function isGuestHalal(g: GuestRecord): boolean {
  const d = `${g.diet || ''} ${g.dietary || ''} ${(g as unknown as Record<string, string>).diet_note || ''} ${g.note || ''}`;
  return /清真|回民|回族|穆斯林|halal|不吃猪|忌猪/i.test(d);
}

function getGuestRole(g: GuestRecord): 'vip' | 'staff' | 'client' {
  if (isGuestVip(g)) return 'vip';
  if (g.is_staff === 1 || g.is_staff === true) return 'staff';
  return 'client';
}

function isGuestPresentOnDate(
  g: GuestRecord,
  dateStr: string,
  tripBounds?: Map<string, { arr: string; dep: string }>,
): boolean {
  if (!dateStr) return true;
  const tb = tripBounds?.get(g.guest_id);
  const arr = String(g.arr_date || tb?.arr || '').slice(0, 10);
  const dep = String(g.dep_date || tb?.dep || '').slice(0, 10);
  if (arr && dateStr < arr) return false;
  if (dep && dateStr > dep) return false;
  return true;
}

function getDefaultDayPlan(): DayPlanMap {
  return {
    早餐: { mode: '酒店自助', note: '', need_seating: false },
    午餐: { mode: '自行安排·事后报销', note: '', need_seating: false },
    晚餐: { mode: '自行安排·事后报销', note: '', need_seating: false },
  };
}

function getDayPlanFromBoard(board: Record<string, unknown> | undefined, day: string): DayPlanMap {
  const cal = (board?.meal_calendar || {}) as Record<string, Record<string, Partial<DaySlotPlan>>>;
  const raw = cal[day] || {};
  const def = getDefaultDayPlan();
  return {
    早餐: { ...def.早餐, ...(raw['早餐'] || {}) },
    午餐: { ...def.午餐, ...(raw['午餐'] || {}) },
    晚餐: { ...def.晚餐, ...(raw['晚餐'] || {}) },
  };
}

const mealsCollisionDetection: CollisionDetection = (args) => {
  const pointerHits = pointerWithin(args);
  if (pointerHits.length > 0) return pointerHits;
  return rectIntersection(args);
};

const MealGuestChip = React.memo(function MealGuestChip({
  dragId,
  guest,
  selected,
  highlighted,
  canEdit,
  onSelect,
  onRemove,
}: {
  dragId: string;
  guest: GuestRecord;
  selected?: boolean;
  highlighted?: boolean;
  canEdit: boolean;
  onSelect?: (e: React.MouseEvent) => void;
  onRemove?: () => void;
}) {
  const { attributes, listeners, setNodeRef, isDragging } = useDraggable({ id: dragId, disabled: !canEdit });
  const diet = String((guest as unknown as Record<string, string>).diet_note || guest.diet || guest.dietary || '').trim();
  const role = getGuestRole(guest);
  const halal = isGuestHalal(guest);

  const roleCls =
    role === 'vip'
      ? 'border-amber-500/55 bg-amber-500/15'
      : role === 'staff'
        ? 'border-emerald-500/50 bg-emerald-500/12'
        : 'border-sky-500/40 bg-sky-500/[0.07]';

  return (
    <div
      ref={setNodeRef}
      {...listeners}
      {...attributes}
      onClick={(e) => {
        if (!canEdit || !onSelect) return;
        e.stopPropagation();
        onSelect(e);
      }}
      title={`${guest.name} · ${guest.dept || guest.department || '未分部门'}${diet ? ` · 忌口：${diet}` : ''}（点击快捷移桌，Ctrl 多选，拖拽移桌）`}
      className={cn(
        'group inline-flex min-w-[66px] items-center justify-center gap-1 rounded-[5px] border px-1.5 py-0.5 text-[11.5px] leading-snug transition-all select-none touch-none hover:brightness-110',
        canEdit ? 'cursor-pointer active:cursor-grabbing' : 'cursor-default',
        roleCls,
        selected && 'border-[var(--accent)] ring-2 ring-[var(--accent)]/40 bg-[var(--accent-soft)]',
        !selected && highlighted && 'ring-1 ring-[var(--accent)]',
        isDragging && 'opacity-35',
      )}
    >
      <span className="max-w-[92px] truncate font-medium text-[var(--text-primary)]">{guest.name}</span>
      {role === 'vip' && (
        <span className="rounded bg-amber-500/20 px-1 text-[9.5px] font-semibold text-amber-700 dark:text-amber-300">
          VIP
        </span>
      )}
      {halal ? (
        <span className="rounded bg-emerald-500/20 px-1 text-[9.5px] font-semibold text-emerald-700 dark:text-emerald-300">
          清
        </span>
      ) : diet ? (
        <span className="rounded bg-amber-500/20 px-1 text-[9.5px] font-semibold text-amber-700 dark:text-amber-300">
          忌
        </span>
      ) : null}
      {onRemove && (
        <button
          type="button"
          onPointerDown={(e) => e.stopPropagation()}
          onClick={(e) => {
            e.stopPropagation();
            onRemove();
          }}
          className="inline-flex h-3.5 w-3.5 items-center justify-center rounded text-[var(--text-tertiary)] opacity-0 group-hover:opacity-100 hover:text-[var(--status-red)] cursor-pointer"
        >
          <X className="h-2.5 w-2.5" />
        </button>
      )}
    </div>
  );
});

const MealExternalChip = React.memo(function MealExternalChip({
  dragId,
  ext,
  selected,
  highlighted,
  canEdit,
  onSelect,
  onRemove,
}: {
  dragId: string;
  ext: ExternalGuestItem;
  selected?: boolean;
  highlighted?: boolean;
  canEdit: boolean;
  onSelect?: (e: React.MouseEvent) => void;
  onRemove?: () => void;
}) {
  const { attributes, listeners, setNodeRef, isDragging } = useDraggable({ id: dragId, disabled: !canEdit });
  return (
    <div
      ref={setNodeRef}
      {...listeners}
      {...attributes}
      onClick={(e) => {
        if (!canEdit || !onSelect) return;
        e.stopPropagation();
        onSelect(e);
      }}
      title={`${ext.name} · 名单外占位（点击快捷移桌或移除，拖拽移桌）`}
      className={cn(
        'group inline-flex min-w-[66px] items-center justify-center gap-1 rounded-[5px] border border-dashed border-purple-500/50 bg-purple-500/10 px-1.5 py-0.5 text-[11.5px] leading-snug text-purple-700 dark:text-purple-300 select-none touch-none transition-all',
        canEdit ? 'cursor-pointer active:cursor-grabbing' : 'cursor-default',
        selected && 'border-solid border-[var(--accent)] ring-2 ring-[var(--accent)]/40',
        !selected && highlighted && 'ring-1 ring-[var(--accent)]',
        isDragging && 'opacity-35',
      )}
    >
      <span className="max-w-[92px] truncate font-medium">{ext.name}</span>
      {onRemove && (
        <button
          type="button"
          onPointerDown={(e) => e.stopPropagation()}
          onClick={(e) => {
            e.stopPropagation();
            onRemove();
          }}
          className="inline-flex h-3.5 w-3.5 items-center justify-center rounded opacity-60 hover:opacity-100 hover:text-[var(--status-red)] cursor-pointer"
        >
          <X className="h-2.5 w-2.5" />
        </button>
      )}
    </div>
  );
});

const DroppableMealTable = React.memo(function DroppableMealTable({
  table,
  guestMap,
  deptColorMap,
  selectedIds,
  canEdit,
  dimmed,
  matched,
  justSwapped,
  searchQ,
  onSelectItem,
  onEditTable,
  onHoverTable,
  onToggleMain,
  onToggleLock,
  onDelete,
  onUnseatGuest,
  onRemoveExternal,
}: {
  table: MealTableRecord;
  guestMap: Map<string, GuestRecord>;
  deptColorMap: Map<string, string>;
  selectedIds: Set<string>;
  canEdit: boolean;
  dimmed: boolean;
  matched: boolean;
  justSwapped: boolean;
  searchQ: string;
  onSelectItem: (id: string, scopeIds: string[], e: React.MouseEvent) => void;
  onEditTable: () => void;
  onHoverTable?: (mealId?: string) => void;
  onToggleMain: () => void;
  onToggleLock: () => void;
  onDelete: () => void;
  onUnseatGuest: (guestId: string) => void;
  onRemoveExternal: (extId: string) => void;
}) {
  const { setNodeRef: setDropRef, isOver } = useDroppable({ id: `table::${table.meal_id}` });
  const {
    attributes: tblAttr,
    listeners: tblListeners,
    setNodeRef: setDragHeadRef,
    isDragging: isTableDragging,
  } = useDraggable({ id: `tabledrag::${table.meal_id}`, disabled: !canEdit });

  const slots = table.slots || [];
  const cap = Math.max(1, Number(table.capacity || 10));
  const isMain = Boolean(table.is_main) || (table as unknown as Record<string, string>).table_kind === 'main';
  const isHalal =
    (table as unknown as Record<string, string>).table_kind === 'halal' ||
    String(table.table_no || '').includes('清真');
  const isLocked = Boolean(table.locked);

  const scopeIds = React.useMemo(() => {
    const out: string[] = [];
    for (const sl of slots) {
      const slRec = sl as unknown as Record<string, string>;
      if (slRec.type === 'placeholder' || sl.ext_id || slRec.id) {
        const eid = sl.ext_id || slRec.id || '';
        if (eid) out.push(eid);
      } else if (sl.guest_id) {
        out.push(sl.guest_id);
      }
    }
    return out;
  }, [slots]);

  const deptCounts = new Map<string, number>();
  for (const sl of slots) {
    if (sl.guest_id) {
      const g = guestMap.get(sl.guest_id);
      if (g) {
        const dn = String(g.dept || g.department || '未分部门').trim() || '未分部门';
        deptCounts.set(dn, (deptCounts.get(dn) || 0) + 1);
      }
    }
  }
  const deptEntries = Array.from(deptCounts.entries()).sort((a, b) => b[1] - a[1]);
  const emptyCnt = Math.max(0, cap - slots.length);

  return (
    <div
      ref={setDropRef}
      onMouseEnter={() => onHoverTable?.(table.meal_id)}
      onMouseLeave={() => onHoverTable?.(undefined)}
      className={cn(
        'group/tbl flex flex-col overflow-hidden rounded-[9px] border bg-[var(--bg-elevated)] transition-all',
        isOver
          ? 'border-[var(--accent)] ring-2 ring-[var(--accent-soft)]'
          : justSwapped
            ? 'border-emerald-500 ring-2 ring-emerald-500/35'
            : isMain
              ? 'border-amber-500/50'
              : isHalal
                ? 'border-emerald-500/45'
                : 'border-[var(--border-hairline)]',
        matched && 'ring-1 ring-[var(--accent)]',
        dimmed && 'opacity-35',
        isTableDragging && 'opacity-40',
      )}
    >
      {/* 顶部部门占比色带 */}
      <div className="flex h-1 w-full bg-[var(--bg-subtle)]">
        {deptEntries.map(([dn, cnt]) => (
          <span
            key={dn}
            style={{
              width: `${(cnt / Math.max(cap, slots.length)) * 100}%`,
              backgroundColor: deptColorMap.get(dn) || '#64748b',
            }}
            title={`${dn} ${cnt}人`}
          />
        ))}
      </div>

      {/* 桌头（拖拽此处可与其他桌整桌互换位置） */}
      <div
        ref={setDragHeadRef}
        {...tblListeners}
        {...tblAttr}
        title={canEdit ? '拖拽此桌头到其他桌卡可整桌互换位置' : undefined}
        className={cn(
          'flex items-center justify-between gap-1.5 border-b border-[var(--border-hairline)] px-2.5 py-1.5 select-none',
          canEdit && 'cursor-grab active:cursor-grabbing',
        )}
      >
        <div className="flex min-w-0 items-center gap-1.5">
          {canEdit && <GripVertical className="h-3.5 w-3.5 shrink-0 text-[var(--text-tertiary)] opacity-50" />}
          <button
            type="button"
            disabled={!canEdit}
            onPointerDown={(e) => e.stopPropagation()}
            onClick={onEditTable}
            title={canEdit ? '点击编辑桌号/座位数' : undefined}
            className="shrink-0 whitespace-nowrap text-[12.5px] font-semibold text-[var(--text-primary)] hover:underline cursor-pointer disabled:cursor-default"
          >
            {table.table_no || '桌位'}
          </button>
          {isMain && <Badge tone="amber">主桌</Badge>}
          {isHalal && <Badge tone="green">清真</Badge>}
        </div>

        <div className="flex shrink-0 items-center gap-1" onPointerDown={(e) => e.stopPropagation()}>
          <span
            className={cn(
              'rounded-full px-2 py-0.5 text-[11px] font-medium tabular-nums',
              slots.length > cap
                ? 'bg-[var(--status-red-soft)] text-[var(--status-red)]'
                : 'bg-[var(--bg-hover)] text-[var(--text-secondary)]',
            )}
          >
            {slots.length}/{cap}
          </span>
          {canEdit && (
            <>
              <button
                type="button"
                onClick={onToggleMain}
                title={isMain ? '取消主桌' : '设为主桌'}
                className={cn(
                  'inline-flex h-5 w-5 items-center justify-center rounded-[4px] transition-colors cursor-pointer',
                  isMain
                    ? 'bg-amber-500/20 text-amber-600 dark:text-amber-300'
                    : 'text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)]',
                )}
              >
                <Crown className="h-3 w-3" />
              </button>
              <button
                type="button"
                onClick={onToggleLock}
                title={isLocked ? '已锁定（粗排不覆盖），点击解锁' : '锁定桌位'}
                className={cn(
                  'inline-flex h-5 w-5 items-center justify-center rounded-[4px] transition-colors cursor-pointer',
                  isLocked
                    ? 'bg-amber-500/20 text-amber-600 dark:text-amber-300'
                    : 'text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)]',
                )}
              >
                {isLocked ? <Lock className="h-3 w-3" /> : <Unlock className="h-3 w-3" />}
              </button>
              <button
                type="button"
                onClick={onDelete}
                title="删除此桌"
                className="inline-flex h-5 w-5 items-center justify-center rounded-[4px] text-[var(--text-tertiary)] opacity-45 group-hover/tbl:opacity-100 hover:bg-[var(--status-red-soft)] hover:text-[var(--status-red)] cursor-pointer"
              >
                <Trash2 className="h-3 w-3" />
              </button>
            </>
          )}
        </div>
      </div>

      {/* 座位芯片区 */}
      <div className="flex flex-wrap gap-1 p-2 min-h-[46px]">
        {slots.map((sl, idx) => {
          const slRec = sl as unknown as Record<string, string>;
          if (slRec.type === 'placeholder' || sl.ext_id || slRec.id) {
            const eid = sl.ext_id || slRec.id || '';
            const lbl = slRec.label || sl.name || '外部占位';
            const hit = Boolean(searchQ && lbl.toLowerCase().includes(searchQ));
            return (
              <MealExternalChip
                key={`ext_${eid || idx}`}
                dragId={`mguest::${eid}::${table.meal_id}`}
                ext={{ id: eid, name: lbl, meal_id: table.meal_id }}
                selected={Boolean(eid && selectedIds.has(eid))}
                highlighted={hit}
                canEdit={canEdit && Boolean(eid)}
                onSelect={(e) => eid && onSelectItem(eid, scopeIds, e)}
                onRemove={canEdit && eid ? () => onRemoveExternal(eid) : undefined}
              />
            );
          }
          const gid = sl.guest_id || '';
          const g = guestMap.get(gid) || { guest_id: gid, name: sl.name || gid };
          const hit = Boolean(searchQ && `${g.name} ${g.dept || ''} ${(g as unknown as Record<string, string>).diet_note || ''} ${g.diet || ''}`.toLowerCase().includes(searchQ));
          return (
            <MealGuestChip
              key={`${table.meal_id}_${gid}`}
              dragId={`mguest::${gid}::${table.meal_id}`}
              guest={g}
              selected={selectedIds.has(gid)}
              highlighted={hit}
              canEdit={canEdit}
              onSelect={(e) => onSelectItem(gid, scopeIds, e)}
              onRemove={canEdit ? () => onUnseatGuest(gid) : undefined}
            />
          );
        })}
        {emptyCnt > 0 && (
          <span className="inline-flex items-center rounded-[6px] border border-dashed border-[var(--border-hairline)] px-2 py-0.5 text-[11px] text-[var(--text-tertiary)] tabular-nums">
            空位 ×{emptyCnt}
          </span>
        )}
      </div>
    </div>
  );
}, (prev, next) => (
  prev.table === next.table &&
  prev.guestMap === next.guestMap &&
  prev.deptColorMap === next.deptColorMap &&
  prev.selectedIds === next.selectedIds &&
  prev.canEdit === next.canEdit &&
  prev.dimmed === next.dimmed &&
  prev.matched === next.matched &&
  prev.justSwapped === next.justSwapped &&
  prev.searchQ === next.searchQ
));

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

  const [calCollapsed, setCalCollapsed] = React.useState(false);
  const [activeKey, setActiveKey] = React.useState('');
  const [search, setSearch] = React.useState('');
  const [selectedDept, setSelectedDept] = React.useState('');
  const [selectedRole, setSelectedRole] = React.useState<'' | 'vip' | 'client' | 'staff' | 'external'>('');
  const [onlyPresent, setOnlyPresent] = React.useState(true);
  const [activeDragLabel, setActiveDragLabel] = React.useState('');
  const [hoveredTable, setHoveredTable] = React.useState<{ title: string; depts: Map<string, number> } | null>(null);
  const [busy, setBusy] = React.useState(false);

  // 点击人名多选 & 快捷移桌目录浮窗
  const [selectedIds, setSelectedIds] = React.useState<string[]>([]);
  const lastClickedRef = React.useRef<string>('');
  const [swappedIds, setSwappedIds] = React.useState<string[]>([]);

  // 策略配置
  const [stdCap, setStdCap] = React.useState(10);
  const [staffMode, setStaffMode] = React.useState<'with_dept' | 'separate'>('with_dept');
  const [halalSep, setHalalSep] = React.useState(true);
  const [balancedSplit, setBalancedSplit] = React.useState(true);

  // 单日用餐安排弹窗 + 自定义预设
  const [editDay, setEditDay] = React.useState('');
  const [dayDraft, setDayDraft] = React.useState<DayPlanMap>(getDefaultDayPlan());
  const [presetsDraft, setPresetsDraft] = React.useState<string[] | null>(null);
  const [customPresetInput, setCustomPresetInput] = React.useState('');
  const [addDayOpen, setAddDayOpen] = React.useState(false);
  const [newDayInput, setNewDayInput] = React.useState('');

  // 编辑餐桌弹窗
  const [editTable, setEditTable] = React.useState<MealTableRecord | null>(null);
  const [editTableNo, setEditTableNo] = React.useState('');
  const [editTableCap, setEditTableCap] = React.useState(10);
  const [editTableMain, setEditTableMain] = React.useState(false);

  // 批量外部占位弹窗
  const [extOpen, setExtOpen] = React.useState(false);
  const [extNamesText, setExtNamesText] = React.useState('');
  const [extTargetMealId, setExtTargetMealId] = React.useState('');

  const [importOpen, setImportOpen] = React.useState(false);

  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 4 } }));
  const { setNodeRef: poolRef, isOver: poolOver } = useDroppable({ id: 'mpool::unassign' });

  const canEdit = React.useMemo(() => {
    if (session.is_admin && !session.account?.allowed_hotels?.length) return true;
    const actions = session.capabilities?.actions || [];
    return actions.includes('meals.edit') || session.account?.permissions?.meals === 'edit';
  }, [session]);

  const canEditVipDirect = React.useMemo(() => {
    if (session.is_admin && !session.account?.allowed_hotels?.length) return true;
    return (session.capabilities?.actions || []).includes('master.update');
  }, [session]);

  const boardQuery = useQuery({
    queryKey: ['logistics-board', projectId],
    queryFn: () => getLogisticsBoard(projectId),
    staleTime: 15_000,
  });

  const board = boardQuery.data;
  const boardRaw = board as unknown as Record<string, unknown> | undefined;

  const days = React.useMemo(() => {
    const s = new Set<string>();
    for (const d of Object.keys((boardRaw?.meal_calendar || {}) as Record<string, unknown>)) {
      if (d) s.add(d.slice(0, 10));
    }
    for (const m of board?.meals || []) {
      if (m.meal_date) s.add(m.meal_date.slice(0, 10));
    }
    for (const tr of board?.trips || []) {
      if (tr.trip_date) s.add(tr.trip_date.slice(0, 10));
    }
    return Array.from(s).sort();
  }, [board, boardRaw]);

  const tripBoundsMap = React.useMemo(() => {
    const m = new Map<string, { minDate: string; maxDate: string }>();
    for (const tr of board?.trips || []) {
      const gid = String(tr.guest_id || '').trim();
      const dt = String(tr.trip_date || '').slice(0, 10);
      if (!gid || !dt) continue;
      const cur = m.get(gid);
      if (!cur) m.set(gid, { minDate: dt, maxDate: dt });
      else {
        if (dt < cur.minDate) cur.minDate = dt;
        if (dt > cur.maxDate) cur.maxDate = dt;
      }
    }
    return m;
  }, [board?.trips]);

  const guestTripWindows = React.useMemo(
    () =>
      ((boardRaw?.guest_trip_windows || {}) as Record<
        string,
        { has_trip_dates?: boolean; check_in?: string; check_out?: string }
      >),
    [boardRaw],
  );

  const isPresentOn = React.useCallback(
    (g: GuestRecord, dateStr: string) => {
      if (!dateStr) return true;
      const w = guestTripWindows[g.guest_id];
      if (w && w.has_trip_dates) {
        const ci = String(w.check_in || '').slice(0, 10);
        const co = String(w.check_out || '').slice(0, 10);
        if (ci && dateStr < ci) return false;
        if (co && dateStr > co) return false;
        return true;
      }
      const tb = tripBoundsMap.get(g.guest_id);
      if (tb) return tb.minDate <= dateStr && dateStr <= tb.maxDate;
      return isGuestPresentOnDate(g, dateStr);
    },
    [guestTripWindows, tripBoundsMap],
  );

  const savedPresets = React.useMemo(() => {
    const saved = boardRaw?.meal_presets;
    return Array.isArray(saved) && saved.length > 0 ? (saved as string[]) : DEFAULT_PRESETS;
  }, [boardRaw]);

  const activePresets = presetsDraft ?? savedPresets;

  const { calSeatingKeys, seatingKeys } = React.useMemo(() => {
    const calOut: Array<{ key: string; date: string; slot: string; label: string }> = [];
    const seenCal = new Set<string>();
    for (const d of days) {
      const plan = getDayPlanFromBoard(boardRaw, d);
      for (const sl of MEAL_SLOTS) {
        if (plan[sl]?.mode === '统一桌餐' && plan[sl]?.need_seating) {
          const k = `${d}|${sl}`;
          if (!seenCal.has(k)) {
            seenCal.add(k);
            calOut.push({ key: k, date: d, slot: sl, label: `${fmtShortDate(d)} ${sl}` });
          }
        }
      }
    }
    const out = [...calOut];
    const seen = new Set(seenCal);
    const calMap = (boardRaw?.meal_calendar || {}) as Record<string, Record<string, { mode?: string; need_seating?: boolean }>>;
    for (const ml of board?.meals || []) {
      const d = String(ml.meal_date || '').slice(0, 10);
      const sl = String(ml.meal_slot || '晚餐');
      if (!d && calOut.length > 0) continue;
      // 若日历已对该日期配置过方案且该餐次关闭了排桌，不再复活旧残留标签
      if (d && calMap[d] && !(calMap[d][sl]?.mode === '统一桌餐' && calMap[d][sl]?.need_seating)) continue;
      const k = `${d}|${sl}`;
      if (!seen.has(k)) {
        seen.add(k);
        out.push({ key: k, date: d, slot: sl, label: d ? `${fmtShortDate(d)} ${sl}` : `默认 · ${sl}` });
      }
    }
    return { calSeatingKeys: calOut, seatingKeys: out };
  }, [days, boardRaw, board?.meals]);

  React.useEffect(() => {
    if (!activeKey || !seatingKeys.some((x) => x.key === activeKey)) {
      if (seatingKeys.length > 0) setActiveKey(seatingKeys[0].key);
      else if (days.length > 0) setActiveKey(`${days[0]}|晚餐`);
      else setActiveKey('|晚餐');
    }
  }, [seatingKeys, days, activeKey]);

  // 切换餐次时清空选中
  React.useEffect(() => {
    setSelectedIds([]);
  }, [activeKey]);

  const [activeDate, activeSlot] = React.useMemo(() => {
    const parts = (activeKey || '|晚餐').split('|');
    return [parts[0] || '', parts[1] || '晚餐'];
  }, [activeKey]);

  const activeGuests = React.useMemo(
    () =>
      (board?.guests || []).filter(
        (g) => g.guest_id && (!g.status || g.status === 'active') && g.attendance_status !== 'cancelled',
      ),
    [board?.guests],
  );

  const guestMap = React.useMemo(() => {
    const m = new Map<string, GuestRecord>();
    for (const g of activeGuests) m.set(g.guest_id, g);
    return m;
  }, [activeGuests]);

  const presentGuests = React.useMemo(
    () => (onlyPresent && activeDate ? activeGuests.filter((g) => isPresentOn(g, activeDate)) : activeGuests),
    [activeGuests, onlyPresent, activeDate, isPresentOn],
  );

  const slotTables = React.useMemo(
    () =>
      (board?.meals || []).filter(
        (m) => String(m.meal_date || '').slice(0, 10) === activeDate && String(m.meal_slot || '晚餐') === activeSlot,
      ),
    [board?.meals, activeDate, activeSlot],
  );

  const { seatedIds, extMap, unseatedExternals, totalExtCount } = React.useMemo(() => {
    const s = new Set<string>();
    const em = new Map<string, ExternalGuestItem>();
    let seatedExt = 0;
    for (const t of slotTables) {
      for (const sl of t.slots || []) {
        const slRec = sl as unknown as Record<string, string>;
        if (sl.guest_id && slRec.type !== 'placeholder') {
          s.add(sl.guest_id);
        } else if (slRec.type === 'placeholder' || sl.ext_id || slRec.id) {
          const eid = sl.ext_id || slRec.id || '';
          seatedExt += 1;
          if (eid) em.set(eid, { id: eid, name: slRec.label || sl.name || '外部占位', meal_id: t.meal_id });
        }
      }
    }
    const poolRaw = ((boardRaw?.meal_external_pool || {}) as Record<string, ExternalGuestItem[]>)[activeKey] || [];
    const unseatedExt: ExternalGuestItem[] = [];
    for (const ex of poolRaw) {
      if (ex?.id && !em.has(ex.id)) {
        const item = { id: ex.id, name: ex.name || '外部占位', meal_id: '' };
        em.set(ex.id, item);
        unseatedExt.push(item);
      }
    }
    return { seatedIds: s, extMap: em, unseatedExternals: unseatedExt, totalExtCount: seatedExt + unseatedExt.length };
  }, [slotTables, boardRaw, activeKey]);

  const searchQ = search.trim().toLowerCase();

  const unseatedGuests = React.useMemo(() => {
    if (selectedRole === 'external') return [];
    return presentGuests.filter((g) => {
      if (seatedIds.has(g.guest_id)) return false;
      if (selectedDept && String(g.dept || g.department || '未分部门').trim() !== selectedDept) return false;
      if (selectedRole && getGuestRole(g) !== selectedRole) return false;
      if (searchQ && !`${g.name} ${g.dept || ''} ${(g as unknown as Record<string, string>).diet_note || ''} ${g.diet || ''}`.toLowerCase().includes(searchQ)) return false;
      return true;
    });
  }, [presentGuests, seatedIds, selectedDept, selectedRole, searchQ]);

  const visibleUnseatedExt = React.useMemo(() => {
    if (!searchQ) return unseatedExternals;
    return unseatedExternals.filter((ex) => ex.name.toLowerCase().includes(searchQ));
  }, [unseatedExternals, searchQ]);

  const poolScopeIds = React.useMemo(
    () => [...visibleUnseatedExt.map((x) => x.id), ...unseatedGuests.slice(0, 100).map((g) => g.guest_id)],
    [visibleUnseatedExt, unseatedGuests],
  );

  const dietGuests = React.useMemo(
    () =>
      presentGuests.filter((g) =>
        Boolean(String((g as unknown as Record<string, string>).diet_note || g.diet || g.dietary || '').trim()),
      ),
    [presentGuests],
  );

  const { deptColorMap, deptSorted, roleCounts } = React.useMemo(() => {
    const dCnt = new Map<string, number>();
    const rCnt = { vip: 0, client: 0, staff: 0, external: totalExtCount };
    for (const g of presentGuests) {
      const dn = String(g.dept || g.department || '未分部门').trim() || '未分部门';
      dCnt.set(dn, (dCnt.get(dn) || 0) + 1);
      rCnt[getGuestRole(g)] += 1;
    }
    const sorted = Array.from(dCnt.entries()).sort((a, b) => b[1] - a[1]);
    const cMap = new Map<string, string>();
    sorted.forEach(([dn], i) => cMap.set(dn, DEPT_COLORS[i % DEPT_COLORS.length]));
    return { deptColorMap: cMap, deptSorted: sorted, roleCounts: rCnt };
  }, [presentGuests, totalExtCount]);

  React.useEffect(() => {
    if (!onUiContextChange || !board) return;
    onUiContextChange(
      [
        `当前视图：餐食排桌（${activeDate || '默认日期'} · ${activeSlot}）`,
        `全周期 ${days.length} 天，当前餐次 ${slotTables.length} 桌，在场 ${presentGuests.length} 人，已排 ${seatedIds.size} 人`,
      ].join('\n'),
    );
  }, [onUiContextChange, board, activeDate, activeSlot, days.length, slotTables.length, presentGuests.length, seatedIds.size]);

  const runAction = async (
    action: MealActionName,
    payload: Record<string, unknown>,
    okMsg: string,
    opts?: { silentBusy?: boolean },
  ): Promise<boolean> => {
    if (!opts?.silentBusy) setBusy(true);
    try {
      const res = await logisticsMealAction(projectId, action, payload);
      if (res && res.logistics_board) {
        qc.setQueryData(['logistics-board', projectId], res.logistics_board);
      } else {
        qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
      }
      if (okMsg) toast(okMsg, 'success');
      qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
      return true;
    } catch (err) {
      toast(err instanceof Error ? err.message : '排桌操作失败', 'error');
      return false;
    } finally {
      if (!opts?.silentBusy) setBusy(false);
    }
  };

  // 0ms 乐观更新：本地立即移动座位芯片并异步落库，失败自动回滚
  const runOptimisticMove = async (
    guestIds: string[],
    targetMealId: string,
    okMsg: string,
  ): Promise<boolean> => {
    const boardKey = ['logistics-board', projectId] as const;
    const prevBoard = qc.getQueryData<LogisticsBoard>(boardKey);
    if (prevBoard) {
      const moveSet = new Set(guestIds);
      const regIds = guestIds.filter((id) => !id.startsWith('ext_'));
      const extIds = guestIds.filter((id) => id.startsWith('ext_'));
      const extLabels = new Map<string, string>();
      const prevRaw = prevBoard as unknown as Record<string, unknown>;
      const prevPoolMap = { ...((prevRaw.meal_external_pool || {}) as Record<string, Array<{ id: string; name: string }>>) };
      const poolKey = `${activeDate}|${activeSlot}`;
      const curPool = Array.isArray(prevPoolMap[poolKey]) ? prevPoolMap[poolKey] : [];
      for (const ex of curPool) {
        if (moveSet.has(ex.id)) extLabels.set(ex.id, ex.name);
      }

      const nextMeals = (prevBoard.meals || []).map((m) => {
        if ((m.meal_date || '') !== activeDate || (m.meal_slot || '') !== activeSlot) return m;
        const origSlots = m.slots || [];
        let changed = false;
        const kept = origSlots.filter((sl) => {
          const slRec = sl as unknown as Record<string, string>;
          if ((slRec.type === 'placeholder' || sl.ext_id || slRec.id) && !sl.guest_id) {
            const eid = sl.ext_id || slRec.id || '';
            if (eid && moveSet.has(eid)) {
              extLabels.set(eid, slRec.label || sl.name || '外部占位');
              changed = true;
              return false;
            }
            return true;
          }
          if (sl.guest_id && moveSet.has(sl.guest_id)) {
            changed = true;
            return false;
          }
          return true;
        });

        if (m.meal_id === targetMealId) {
          const appended = [...kept];
          const existingG = new Set(appended.map((s) => s.guest_id).filter(Boolean));
          const existingE = new Set(
            appended
              .map((s) => {
                const r = s as unknown as Record<string, string>;
                return s.ext_id || r.id || '';
              })
              .filter(Boolean),
          );
          for (const gid of regIds) {
            if (!existingG.has(gid)) {
              const gObj = guestMap.get(gid);
              appended.push({ type: 'guest', guest_id: gid, name: gObj?.name } as unknown as NonNullable<MealTableRecord['slots']>[number]);
              existingG.add(gid);
            }
          }
          for (const eid of extIds) {
            if (!existingE.has(eid)) {
              appended.push({ type: 'placeholder', id: eid, label: extLabels.get(eid) || extMap.get(eid)?.name || '外部占位' } as unknown as NonNullable<MealTableRecord['slots']>[number]);
              existingE.add(eid);
            }
          }
          return { ...m, slots: appended };
        }
        return changed ? { ...m, slots: kept } : m;
      });

      if (extIds.length > 0) {
        const nextPool = curPool.filter((ex) => !moveSet.has(ex.id));
        if (!targetMealId) {
          const seen = new Set(nextPool.map((x) => x.id));
          for (const eid of extIds) {
            if (!seen.has(eid)) {
              nextPool.push({ id: eid, name: extLabels.get(eid) || extMap.get(eid)?.name || '外部占位' });
              seen.add(eid);
            }
          }
        }
        prevPoolMap[poolKey] = nextPool;
      }

      qc.setQueryData<LogisticsBoard>(boardKey, {
        ...prevBoard,
        meals: nextMeals,
        ...(extIds.length > 0 ? { meal_external_pool: prevPoolMap } : {}),
      } as LogisticsBoard);
    }
    void qc.cancelQueries({ queryKey: boardKey });
    const ok = await runAction(
      'move_guest',
      { guest_ids: guestIds, target_meal_id: targetMealId, meal_date: activeDate, meal_slot: activeSlot },
      okMsg,
      { silentBusy: true },
    );
    if (!ok && prevBoard) {
      qc.setQueryData(boardKey, prevBoard);
    }
    return ok;
  };

  // 0ms 乐观整桌互换
  const runOptimisticSwap = async (srcId: string, dstId: string): Promise<boolean> => {
    const boardKey = ['logistics-board', projectId] as const;
    const prevBoard = qc.getQueryData<LogisticsBoard>(boardKey);
    if (prevBoard) {
      const srcTbl = (prevBoard.meals || []).find((m) => m.meal_id === srcId);
      const dstTbl = (prevBoard.meals || []).find((m) => m.meal_id === dstId);
      if (srcTbl && dstTbl) {
        const nextMeals = (prevBoard.meals || []).map((m) => {
          if (m.meal_id === srcId) return { ...m, slots: dstTbl.slots || [] };
          if (m.meal_id === dstId) return { ...m, slots: srcTbl.slots || [] };
          return m;
        });
        qc.setQueryData<LogisticsBoard>(boardKey, { ...prevBoard, meals: nextMeals });
      }
    }
    void qc.cancelQueries({ queryKey: boardKey });
    setSwappedIds([srcId, dstId]);
    setTimeout(() => setSwappedIds([]), 1200);
    const ok = await runAction('swap_tables', { meal_id_a: srcId, meal_id_b: dstId }, '已互换两张餐桌位置', {
      silentBusy: true,
    });
    if (!ok && prevBoard) {
      qc.setQueryData(boardKey, prevBoard);
    }
    return ok;
  };

  // 点击人名选中（支持 Ctrl 多选、Shift 连选）
  const handleSelectItem = React.useCallback((id: string, scopeIds: string[], e: React.MouseEvent) => {
    if (e.shiftKey && lastClickedRef.current && scopeIds.includes(lastClickedRef.current) && scopeIds.includes(id)) {
      const a = scopeIds.indexOf(lastClickedRef.current);
      const b = scopeIds.indexOf(id);
      const slice = scopeIds.slice(Math.min(a, b), Math.max(a, b) + 1);
      setSelectedIds((prev) => Array.from(new Set([...prev, ...slice])));
      return;
    }
    lastClickedRef.current = id;
    if (e.ctrlKey || e.metaKey) {
      setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
    } else {
      setSelectedIds((prev) => (prev.length === 1 && prev[0] === id ? [] : [id]));
    }
  }, []);

  const validSelectedIds = React.useMemo(
    () => selectedIds.filter((id) => guestMap.has(id) || extMap.has(id)),
    [selectedIds, guestMap, extMap],
  );
  const selectedIdSet = React.useMemo(() => new Set(validSelectedIds), [validSelectedIds]);

  // 快捷移桌目录执行
  const handleQuickMove = async (targetMealId: string) => {
    if (validSelectedIds.length === 0) return;
    const ids = [...validSelectedIds];
    setSelectedIds([]);
    await runOptimisticMove(
      ids,
      targetMealId,
      targetMealId ? `已移动 ${ids.length} 人到目标桌` : `已将 ${ids.length} 人退回待排池`,
    );
  };

  const handleToggleVip = async (g: GuestRecord) => {
    if (canEditVipDirect) {
      await runAction('toggle_guest_vip', { guest_id: g.guest_id }, '已更新 VIP 标识');
    } else {
      setBusy(true);
      try {
        const curVip = isGuestVip(g);
        await createCollabRequest({
          project_id: projectId,
          target_entity: g.name,
          summary: `${curVip ? '申请取消' : '申请设为'} ${g.name} 的 VIP 嘉宾标识`,
          affected_modules: ['master', 'meals'],
        });
        toast('已提交 VIP 变更协同申请', 'success');
        setSelectedIds([]);
      } catch (err) {
        toast(err instanceof Error ? err.message : '提交申请失败', 'error');
      } finally {
        setBusy(false);
      }
    }
  };

  const handleDeleteSelectedExt = async () => {
    const extIds = validSelectedIds.filter((id) => extMap.has(id));
    if (extIds.length === 0) return;
    await runAction(
      'delete_external_guests',
      { ext_ids: extIds, meal_date: activeDate, meal_slot: activeSlot },
      `已移除 ${extIds.length} 张名单外占位卡`,
    );
    setSelectedIds([]);
  };

  const openDayModal = (d: string) => {
    if (!canEdit) return;
    setEditDay(d);
    setDayDraft(getDayPlanFromBoard(boardRaw, d));
    setPresetsDraft(null);
    setCustomPresetInput('');
  };

  const handleAddCustomPreset = () => {
    const val = customPresetInput.trim();
    if (!val) return;
    const base = [...activePresets];
    if (!base.includes(val)) base.push(val);
    setPresetsDraft(base);
    setCustomPresetInput('');
  };

  const handleDeletePreset = (pm: string) => {
    if (pm === '统一桌餐') return;
    setPresetsDraft(activePresets.filter((x) => x !== pm));
  };

  const handleSaveDayPlan = async () => {
    if (!editDay) return;
    const slotsPayload: Record<string, DaySlotPlan> = {};
    let firstSeating = '';
    for (const sl of MEAL_SLOTS) {
      const cur = dayDraft[sl];
      const need_seating = cur.mode === '统一桌餐' ? Boolean(cur.need_seating) : false;
      slotsPayload[sl] = { mode: cur.mode, note: cur.note.trim(), need_seating };
      if (need_seating && !firstSeating) firstSeating = `${editDay}|${sl}`;
    }
    setBusy(true);
    try {
      if (presetsDraft && presetsDraft.length > 0) {
        await logisticsMealAction(projectId, 'save_presets', { presets: presetsDraft });
      }
      await logisticsMealAction(projectId, 'save_calendar_day', { date: editDay, slots: slotsPayload });
      toast(`已保存 ${editDay} 用餐安排`, 'success');
      qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
      qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
      if (firstSeating) setActiveKey(firstSeating);
      setEditDay('');
      setPresetsDraft(null);
    } catch (err) {
      toast(err instanceof Error ? err.message : '保存失败', 'error');
    } finally {
      setBusy(false);
    }
  };

  const handleAddDay = (e: React.FormEvent) => {
    e.preventDefault();
    const dt = newDayInput.trim();
    if (!dt) return;
    setAddDayOpen(false);
    setNewDayInput('');
    openDayModal(dt);
  };

  const handleSaveTableModal = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editTable) return;
    await runAction(
      'update_table',
      {
        meal_id: editTable.meal_id,
        table_no: editTableNo.trim() || editTable.table_no,
        capacity: editTableCap,
        is_main: editTableMain,
      },
      '已更新餐桌设置',
    );
    setEditTable(null);
  };

  const handleAddExternals = async (e: React.FormEvent) => {
    e.preventDefault();
    const names = extNamesText
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (names.length === 0) {
      toast('请至少输入一个姓名（每行一人）', 'error');
      return;
    }
    await runAction(
      'add_external_guests',
      {
        meal_date: activeDate,
        meal_slot: activeSlot,
        names,
        target_meal_id: extTargetMealId,
      },
      `已添加 ${names.length} 名外部占位人员`,
    );
    setExtOpen(false);
    setExtNamesText('');
    setExtTargetMealId('');
  };

  const handleDragStart = (ev: DragStartEvent) => {
    const id = String(ev.active.id);
    if (id.startsWith('mguest::')) {
      const rest = id.slice('mguest::'.length);
      const sep = rest.lastIndexOf('::');
      const gid = sep >= 0 ? rest.slice(0, sep) : rest;
      const baseName = guestMap.get(gid)?.name || extMap.get(gid)?.name || gid;
      const cnt = selectedIdSet.has(gid) && validSelectedIds.length > 1 ? validSelectedIds.length : 1;
      setActiveDragLabel(cnt > 1 ? `${baseName} 等 ${cnt} 人` : baseName);
    } else if (id.startsWith('tabledrag::')) {
      const mid = id.slice('tabledrag::'.length);
      const t = slotTables.find((x) => x.meal_id === mid);
      setActiveDragLabel(`整桌互换：${t?.table_no || mid}`);
    }
  };

  const handleDragEnd = (ev: DragEndEvent) => {
    setActiveDragLabel('');
    if (!canEdit || !ev.over) return;
    const activeId = String(ev.active.id);
    const overId = String(ev.over.id);

    // 1. 拖桌头整桌互换
    if (activeId.startsWith('tabledrag::') && overId.startsWith('table::')) {
      const srcId = activeId.slice('tabledrag::'.length);
      const dstId = overId.slice('table::'.length);
      if (srcId && dstId && srcId !== dstId) {
        void runOptimisticSwap(srcId, dstId);
      }
      return;
    }

    // 2. 拖人名芯片（guest_id 本身含 '::' 如 部门::姓名，必须按 lastIndexOf('::') 拆分）
    if (!activeId.startsWith('mguest::')) return;
    const rest = activeId.slice('mguest::'.length);
    const sep = rest.lastIndexOf('::');
    const guestId = sep >= 0 ? rest.slice(0, sep) : rest;
    const sourceTableId = sep >= 0 ? rest.slice(sep + 2) : '';
    const rawBatch = selectedIdSet.has(guestId) && validSelectedIds.length > 1 ? validSelectedIds : [guestId];
    const batchIds = rawBatch.filter((id) => guestMap.has(id) || extMap.has(id));
    if (batchIds.length === 0) return;

    if (overId === 'mpool::unassign' && sourceTableId) {
      setSelectedIds([]);
      void runOptimisticMove(batchIds, '', '已移回待排区');
      return;
    }
    if (overId.startsWith('table::')) {
      const targetMealId = overId.slice('table::'.length);
      if (targetMealId === sourceTableId && batchIds.length === 1) return;
      setSelectedIds([]);
      void runOptimisticMove(batchIds, targetMealId, '已更新桌位安排');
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

  // 快捷移桌目录浮窗信息
  const singleId = validSelectedIds.length === 1 ? validSelectedIds[0] : '';
  const singleGuest = singleId ? guestMap.get(singleId) || null : null;
  const singleExt = singleId ? extMap.get(singleId) || null : null;
  const allSelectedExt = validSelectedIds.length > 0 && validSelectedIds.every((id) => extMap.has(id));
  const curTableIdOfSingle = singleGuest
    ? slotTables.find((t) => (t.slots || []).some((sl) => sl.guest_id === singleGuest.guest_id))?.meal_id || ''
    : singleExt?.meal_id || '';

  return (
    <DndContext sensors={sensors} collisionDetection={mealsCollisionDetection} onDragStart={handleDragStart} onDragEnd={handleDragEnd}>
      <div
        className="animate-view-in relative flex min-h-0 flex-1 flex-col overflow-hidden bg-[var(--bg-canvas)]"
        onClick={() => validSelectedIds.length > 0 && setSelectedIds([])}
      >
        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          {/* ===== 一、全周期用餐日历 ===== */}
          <section className="rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Calendar className="h-4 w-4 text-[var(--text-secondary)]" />
                <span className="text-[13.5px] font-semibold text-[var(--text-primary)]">全周期用餐日历</span>
                <Badge tone="neutral">{days.length} 天</Badge>
                <Badge tone="amber">需预排桌 {calSeatingKeys.length} 餐</Badge>
              </div>
              <div className="flex items-center gap-1.5">
                {canEdit && (
                  <Button size="sm" variant="secondary" onClick={() => setAddDayOpen(true)}>
                    <Plus className="h-3.5 w-3.5" />
                    <span>添加日期</span>
                  </Button>
                )}
                <Button size="sm" variant="ghost" onClick={() => setCalCollapsed((v) => !v)}>
                  {calCollapsed ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronUp className="h-3.5 w-3.5" />}
                  <span>{calCollapsed ? '展开日历' : '收起日历'}</span>
                </Button>
              </div>
            </div>

            {calCollapsed ? (
              <div className="flex flex-wrap items-center gap-1.5">
                {seatingKeys.length > 0 ? (
                  seatingKeys.map((sk) => (
                    <button
                      key={sk.key}
                      type="button"
                      onClick={() => setActiveKey(sk.key)}
                      className={cn(
                        'rounded-full border px-3 py-1 text-[12px] transition-colors cursor-pointer',
                        sk.key === activeKey
                          ? 'border-[var(--accent)] bg-[var(--accent-soft)] font-medium text-[var(--accent)]'
                          : 'border-[var(--border-default)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]',
                      )}
                    >
                      {sk.label}
                    </button>
                  ))
                ) : (
                  <span className="text-[12px] text-[var(--text-tertiary)]">
                    尚未开启预排桌餐次，展开日历点击某日即可设置「统一桌餐 · 启用预排桌」。
                  </span>
                )}
              </div>
            ) : days.length === 0 ? (
              <div className="py-6 text-center text-[12.5px] text-[var(--text-tertiary)]">
                暂无项目日期，请先录入行程或点击右上角「+ 添加日期」。
              </div>
            ) : (
              <div className="grid gap-1.5 grid-cols-[repeat(auto-fit,minmax(132px,1fr))]">
                {days.map((d) => {
                  const plan = getDayPlanFromBoard(boardRaw, d);
                  const dayCnt = activeGuests.filter((g) => isPresentOn(g, d)).length;
                  return (
                    <div
                      key={d}
                      onClick={() => openDayModal(d)}
                      className={cn(
                        'rounded-[7px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)] p-2 space-y-1 transition-colors',
                        canEdit && 'cursor-pointer hover:border-[var(--accent)]',
                      )}
                    >
                      <div className="flex items-center justify-between">
                        <div className="flex items-baseline gap-1.5">
                          <span className="text-[13px] font-semibold text-[var(--text-primary)] tabular-nums">
                            {fmtShortDate(d)}
                          </span>
                          <span className="text-[11px] text-[var(--text-tertiary)]">{fmtWeekday(d)}</span>
                        </div>
                        <span className="text-[11px] text-[var(--text-tertiary)] tabular-nums">{dayCnt}人</span>
                      </div>
                      <div className="space-y-1">
                        {MEAL_SLOTS.map((sl) => {
                          const info = plan[sl];
                          const k = `${d}|${sl}`;
                          const isSeat = info.mode === '统一桌餐' && info.need_seating;
                          const isAct = isSeat && activeKey === k;
                          return (
                            <div
                              key={sl}
                              onClick={(e) => {
                                if (isSeat) {
                                  e.stopPropagation();
                                  setActiveKey(k);
                                }
                              }}
                              className={cn(
                                'flex items-center justify-between gap-1 rounded-[5px] px-1.5 py-0.5 text-[11px]',
                                isAct
                                  ? 'bg-[var(--accent)] text-white font-medium'
                                  : isSeat
                                    ? 'bg-amber-500/15 text-amber-700 dark:text-amber-300 cursor-pointer hover:bg-amber-500/25'
                                    : 'text-[var(--text-secondary)]',
                              )}
                            >
                              <span className="truncate">
                                <strong>{sl[0]}</strong> · {info.mode}
                                {info.note ? ` (${info.note})` : ''}
                              </span>
                              {isSeat && <span className="shrink-0 text-[10px]">排桌</span>}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          {/* ===== 二、排桌主工作台 + 右侧图例栏 ===== */}
          <div className="grid grid-cols-1 gap-3 xl:grid-cols-[1fr_192px]">
            <div className="min-w-0 space-y-3">
              {/* 顶部操作条 */}
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3.5 py-2.5">
                <div className="flex flex-wrap items-center gap-2">
                  {seatingKeys.length > 1 ? (
                    <div className="flex flex-wrap items-center gap-1">
                      {seatingKeys.map((sk) => (
                        <button
                          key={sk.key}
                          type="button"
                          onClick={() => setActiveKey(sk.key)}
                          className={cn(
                            'rounded-[6px] px-2.5 py-1 text-[12px] transition-colors cursor-pointer',
                            sk.key === activeKey
                              ? 'bg-[var(--bg-active)] font-semibold text-[var(--text-primary)]'
                              : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]',
                          )}
                        >
                          {sk.label}
                        </button>
                      ))}
                    </div>
                  ) : (
                    <span className="text-[13.5px] font-semibold text-[var(--text-primary)]">
                      {activeDate ? `${fmtShortDate(activeDate)} ${activeSlot}` : `默认 · ${activeSlot}`}
                    </span>
                  )}
                  <Badge tone="neutral">
                    在场 {presentGuests.length}
                    {totalExtCount > 0 ? ` + 占位 ${totalExtCount}` : ''} · 已排 {seatedIds.size} · {slotTables.length} 桌
                  </Badge>
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  <PillSearchInput value={search} onChange={setSearch} placeholder="搜姓名 / 部门 / 忌口…" className="w-[160px]" />

                  {canEdit && (
                    <>
                      <Button size="sm" variant="secondary" onClick={() => setExtOpen(true)} title="批量添加名单外占位人员">
                        <UserPlus className="h-3.5 w-3.5" />
                        <span className="hidden sm:inline">外部占位</span>
                      </Button>
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={busy}
                        onClick={() =>
                          runAction(
                            'add_table',
                            { meal_date: activeDate, meal_slot: activeSlot, capacity: stdCap, is_main: false },
                            '已新增空桌',
                          )
                        }
                      >
                        <Plus className="h-3.5 w-3.5" />
                        <span>加桌</span>
                      </Button>
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={busy}
                        onClick={() =>
                          runAction(
                            'auto_assign',
                            {
                              meal_date: activeDate,
                              meal_slot: activeSlot,
                              config: {
                                std_cap: stdCap,
                                staff_mode: staffMode,
                                halal_sep: halalSep,
                                balanced_split: balancedSplit,
                              },
                            },
                            '已完成自动粗排',
                          )
                        }
                      >
                        <Sparkles className="h-3.5 w-3.5" />
                        <span>粗排</span>
                      </Button>
                    </>
                  )}

                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <Button size="icon" variant="ghost" title="更多操作（清理空桌、导入、导出）">
                        <MoreHorizontal className="h-4 w-4" />
                      </Button>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent align="end" className="w-[160px]">
                      {canEdit && (
                        <>
                          <DropdownMenuItem
                            disabled={busy}
                            onSelect={() =>
                              runAction('clean_empty_tables', { meal_date: activeDate, meal_slot: activeSlot }, '已清理空桌')
                            }
                          >
                            <Eraser className="h-3.5 w-3.5 opacity-75" />
                            <span>清理空桌</span>
                          </DropdownMenuItem>
                          <DropdownMenuItem onSelect={() => setImportOpen(true)}>
                            <Upload className="h-3.5 w-3.5 opacity-75" />
                            <span>导入</span>
                          </DropdownMenuItem>
                          <DropdownMenuSeparator />
                        </>
                      )}
                      <DropdownMenuItem onSelect={() => { window.location.href = exportLogisticsExcelUrl(projectId, 'meals'); }}>
                  <Download className="h-3.5 w-3.5 opacity-75" />
                  <span>导出</span>
                </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                </div>
              </div>

              {/* 策略配置条 */}
              {canEdit && (
                <div className="flex flex-wrap items-center gap-2 rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-3 py-2 text-[12px]">
                  <label className="inline-flex items-center gap-1.5 text-[var(--text-secondary)]">
                    <span>默认桌型</span>
                    <select
                      value={stdCap}
                      onChange={(e) => setStdCap(Number(e.target.value))}
                      className="rounded border border-[var(--border-default)] bg-[var(--bg-base)] px-1.5 py-0.5 text-[12px] text-[var(--text-primary)]"
                    >
                      {[8, 10, 12, 14, 16].map((n) => (
                        <option key={n} value={n}>
                          {n}座
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="inline-flex items-center gap-1.5 text-[var(--text-secondary)]">
                    <span>员工</span>
                    <select
                      value={staffMode}
                      onChange={(e) => setStaffMode(e.target.value as 'with_dept' | 'separate')}
                      className="rounded border border-[var(--border-default)] bg-[var(--bg-base)] px-1.5 py-0.5 text-[12px] text-[var(--text-primary)]"
                    >
                      <option value="with_dept">随部门陪餐</option>
                      <option value="separate">单设工作桌</option>
                    </select>
                  </label>
                  <button
                    type="button"
                    onClick={() => setHalalSep((v) => !v)}
                    className={cn(
                      'rounded-full border px-2.5 py-0.5 text-[11.5px] cursor-pointer',
                      halalSep
                        ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 font-medium'
                        : 'border-[var(--border-default)] text-[var(--text-tertiary)]',
                    )}
                  >
                    清真专桌：{halalSep ? '开' : '关'}
                  </button>
                  <button
                    type="button"
                    onClick={() => setBalancedSplit((v) => !v)}
                    className={cn(
                      'rounded-full border px-2.5 py-0.5 text-[11.5px] cursor-pointer',
                      balancedSplit
                        ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)] font-medium'
                        : 'border-[var(--border-default)] text-[var(--text-tertiary)]',
                    )}
                  >
                    均衡拆桌：{balancedSplit ? '开' : '关'}
                  </button>
                  <button
                    type="button"
                    onClick={() => setOnlyPresent((v) => !v)}
                    className={cn(
                      'rounded-full border px-2.5 py-0.5 text-[11.5px] cursor-pointer',
                      onlyPresent
                        ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)] font-medium'
                        : 'border-[var(--border-default)] text-[var(--text-tertiary)]',
                    )}
                  >
                    {onlyPresent ? '仅看当日在场' : '显示全部人员'}
                  </button>
                  <span className="ml-auto hidden xl:inline text-[11px] text-[var(--text-tertiary)]">
                    点人名快捷移桌（Ctrl多选）· 拖桌头整桌互换
                  </span>
                </div>
              )}

              {/* 桌卡网格 */}
              {slotTables.length === 0 ? (
                <div className="rounded-[10px] border border-dashed border-[var(--border-default)] py-14 text-center text-[13px] text-[var(--text-tertiary)]">
                  当前餐次尚未排桌，点击右上角「粗排」或「加桌」开始配置。
                </div>
              ) : (
                <div className="grid gap-2.5 grid-cols-[repeat(auto-fill,minmax(268px,1fr))]">
                  {slotTables.map((t) => {
                    const gList = (t.slots || [])
                      .map((sl) => (sl.guest_id ? guestMap.get(sl.guest_id) : undefined))
                      .filter(Boolean) as GuestRecord[];
                    const hasExt = (t.slots || []).some((sl) => {
                      const r = sl as unknown as Record<string, string>;
                      return r.type === 'placeholder' || Boolean(sl.ext_id || r.id);
                    });
                    let matched = false;
                    let dimmed = false;
                    if (selectedDept) {
                      if (gList.some((g) => String(g.dept || g.department || '未分部门').trim() === selectedDept)) matched = true;
                      else dimmed = true;
                    }
                    if (selectedRole) {
                      const okRole = selectedRole === 'external' ? hasExt : gList.some((g) => getGuestRole(g) === selectedRole);
                      if (okRole) matched = true;
                      else dimmed = true;
                    }
                    if (searchQ) {
                      const hay = `${t.table_no || ''} ${gList.map((g) => `${g.name} ${g.dept || ''} ${(g as unknown as Record<string, string>).diet_note || ''} ${g.diet || ''}`).join(' ')}`.toLowerCase();
                      if (hay.includes(searchQ)) matched = true;
                      else dimmed = true;
                    }
                    const tDepts = new Map<string, number>();
                    for (const g of gList) {
                      const dn = String(g.dept || g.department || '未分部门').trim() || '未分部门';
                      tDepts.set(dn, (tDepts.get(dn) || 0) + 1);
                    }
                    return (
                      <div
                        key={t.meal_id}
                        onMouseEnter={() => { if (!activeDragLabel) setHoveredTable({ title: t.table_no || '桌位', depts: tDepts }); }}
                        onMouseLeave={() => { if (!activeDragLabel) setHoveredTable(null); }}
                      >
                      <DroppableMealTable
                        table={t}
                        guestMap={guestMap}
                        deptColorMap={deptColorMap}
                        selectedIds={selectedIdSet}
                        canEdit={canEdit}
                        dimmed={dimmed}
                        matched={matched}
                        justSwapped={swappedIds.includes(t.meal_id)}
                        searchQ={searchQ}
                        onSelectItem={handleSelectItem}
                        onHoverTable={(mid) => { if (!activeDragLabel) setHoveredTable(mid ? { title: t.table_no || '桌位', depts: tDepts } : null); }}
                        onEditTable={() => {
                          setEditTable(t);
                          setEditTableNo(t.table_no || '');
                          setEditTableCap(Number(t.capacity || 10));
                          setEditTableMain(Boolean(t.is_main));
                        }}
                        onToggleMain={() =>
                          runAction('update_table', { meal_id: t.meal_id, is_main: !t.is_main }, '已更新主桌标记')
                        }
                        onToggleLock={() =>
                          runAction(
                            'update_table',
                            { meal_id: t.meal_id, locked: !t.locked },
                            t.locked ? '已解锁桌位' : '已锁定桌位',
                          )
                        }
                        onDelete={() => { if (window.confirm(`确认删除「${t.table_no || '该餐桌'}」？已入座人员将退回待排池。`)) void runAction('delete_table', { meal_id: t.meal_id }, '已删除桌位'); }}
                        onUnseatGuest={(gid) => void runOptimisticMove([gid], '', '已移回待排区')}
                        onRemoveExternal={(eid) =>
                          runAction(
                            'delete_external_guests',
                            { ext_ids: [eid], meal_date: activeDate, meal_slot: activeSlot },
                            '已移除外部占位',
                          )
                        }
                      />
                      </div>
                    );
                  })}
                </div>
              )}

              {/* 待排人员池（含名单外占位待排池） */}
              <div
                ref={poolRef}
                className={cn(
                  'rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3 space-y-2 transition-colors',
                  poolOver && 'border-[var(--accent)] bg-[var(--accent-soft)]/30',
                )}
              >
                <div className="flex items-center justify-between text-[12.5px] font-semibold text-[var(--text-primary)]">
                  <span>待排人员（{unseatedGuests.length + visibleUnseatedExt.length} 人）</span>
                  <span className="text-[11px] font-normal text-[var(--text-tertiary)]">
                    点击快捷移桌（Ctrl 多选 / Shift 连选）或拖拽至上方桌卡
                  </span>
                </div>
                <div className="flex flex-wrap gap-1.5 max-h-[180px] overflow-y-auto">
                  {visibleUnseatedExt.map((ex) => (
                    <MealExternalChip
                      key={ex.id}
                      dragId={`mguest::${ex.id}::`}
                      ext={ex}
                      selected={selectedIdSet.has(ex.id)}
                      canEdit={canEdit}
                      onSelect={(e) => handleSelectItem(ex.id, poolScopeIds, e)}
                      onRemove={
                        canEdit
                          ? () =>
                              runAction(
                                'delete_external_guests',
                                { ext_ids: [ex.id], meal_date: activeDate, meal_slot: activeSlot },
                                '已移除外部占位',
                              )
                          : undefined
                      }
                    />
                  ))}
                  {unseatedGuests.slice(0, 100).map((g) => (
                    <MealGuestChip
                      key={g.guest_id}
                      dragId={`mguest::${g.guest_id}::`}
                      guest={g}
                      selected={selectedIdSet.has(g.guest_id)}
                      canEdit={canEdit}
                      onSelect={(e) => handleSelectItem(g.guest_id, poolScopeIds, e)}
                    />
                  ))}
                  {unseatedGuests.length > 100 && (
                    <span className="inline-flex items-center rounded bg-[var(--bg-hover)] px-2 py-0.5 text-[11px] text-[var(--text-tertiary)]">
                      另有 {unseatedGuests.length - 100} 人未展开，请搜索姓名定位
                    </span>
                  )}
                  {unseatedGuests.length === 0 && visibleUnseatedExt.length === 0 && (
                    <span className="text-[12px] text-[var(--text-tertiary)]">当前已全部排桌</span>
                  )}
                </div>
              </div>

              {/* 特殊忌口条 */}
              {dietGuests.length > 0 && (
                <div className="rounded-[10px] border border-amber-500/35 bg-amber-500/10 px-3.5 py-2.5 space-y-1">
                  <div className="text-[12px] font-semibold text-amber-700 dark:text-amber-300">
                    特殊忌口汇总（{dietGuests.length} 人）
                  </div>
                  <div className="flex flex-wrap gap-x-3 gap-y-1 text-[12px] text-[var(--text-secondary)]">
                    {dietGuests.map((g) => (
                      <span key={g.guest_id}>
                        <strong className="text-[var(--text-primary)]">{g.name}</strong>{' '}
                        {(g as unknown as Record<string, string>).diet_note || g.diet || g.dietary}
                      </span>
                    ))}
                  </div>
                </div>
              )}
            </div>

            {/* 右侧图例栏 */}
            <aside className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3 space-y-4 h-fit xl:sticky xl:top-3">
              <div className="space-y-1.5">
                <div className="flex items-center justify-between gap-1 text-[12px] font-semibold text-[var(--text-primary)]">
                  <span className="truncate">
                    {hoveredTable ? `${hoveredTable.title} · 含 ${hoveredTable.depts.size} 个部门` : '部门色带图例'}
                  </span>
                  {selectedDept && (
                    <button
                      type="button"
                      onClick={() => setSelectedDept('')}
                      className="text-[11px] font-normal text-[var(--accent)] hover:underline cursor-pointer"
                    >
                      重置
                    </button>
                  )}
                </div>
                <div className="space-y-0.5 max-h-[280px] overflow-y-auto">
                  {deptSorted.map(([dn, cnt]) => {
                    const hCnt = hoveredTable?.depts.get(dn) || 0;
                    const isHoverHit = Boolean(hoveredTable && hCnt > 0);
                    const isHoverDim = Boolean(hoveredTable && hCnt === 0);
                    return (
                      <button
                        key={dn}
                        type="button"
                        onClick={() => setSelectedDept(selectedDept === dn ? '' : dn)}
                        className={cn(
                          'flex w-full items-center justify-between gap-2 rounded-[5px] px-2 py-1 text-[12px] transition-all cursor-pointer',
                          selectedDept === dn || isHoverHit
                            ? 'bg-[var(--bg-active)] font-semibold text-[var(--text-primary)] ring-1 ring-[var(--border-strong)]'
                            : isHoverDim
                              ? 'opacity-35 text-[var(--text-tertiary)]'
                              : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]',
                        )}
                      >
                        <span className="flex min-w-0 items-center gap-1.5">
                          <span
                            className="h-2.5 w-2.5 shrink-0 rounded-[3px]"
                            style={{ backgroundColor: deptColorMap.get(dn) || '#64748b' }}
                          />
                          <span className="truncate">{dn}</span>
                        </span>
                        <span className="shrink-0 text-[11px] tabular-nums">
                          {hoveredTable ? (hCnt > 0 ? `${hCnt}/${cnt}` : `0/${cnt}`) : cnt}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="space-y-1.5 pt-2 border-t border-[var(--border-hairline)]">
                <div className="flex items-center justify-between text-[12px] font-semibold text-[var(--text-primary)]">
                  <span>身份卡片底色</span>
                  {selectedRole && (
                    <button
                      type="button"
                      onClick={() => setSelectedRole('')}
                      className="text-[11px] font-normal text-[var(--accent)] hover:underline cursor-pointer"
                    >
                      重置
                    </button>
                  )}
                </div>
                {(
                  [
                    ['vip', 'VIP 嘉宾', 'bg-amber-500/30 border-amber-500/60', roleCounts.vip],
                    ['client', '客户', 'bg-sky-500/20 border-sky-500/60', roleCounts.client],
                    ['staff', '工作人员', 'bg-emerald-500/25 border-emerald-500/60', roleCounts.staff],
                    ['external', '名单外（占位）', 'bg-purple-500/25 border-purple-500/60', roleCounts.external],
                  ] as const
                ).map(([rk, lbl, swCls, cnt]) => (
                  <button
                    key={rk}
                    type="button"
                    onClick={() => setSelectedRole(selectedRole === rk ? '' : rk)}
                    className={cn(
                      'flex w-full items-center justify-between gap-2 rounded-[5px] px-2 py-1 text-[12px] transition-colors cursor-pointer',
                      selectedRole === rk
                        ? 'bg-[var(--bg-active)] font-medium text-[var(--text-primary)]'
                        : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]',
                    )}
                  >
                    <span className="flex items-center gap-1.5">
                      <span className={cn('h-2.5 w-2.5 rounded-[3px] border', swCls)} />
                      <span>{lbl}</span>
                    </span>
                    <span className="text-[11px] text-[var(--text-tertiary)] tabular-nums">{cnt}</span>
                  </button>
                ))}
              </div>
            </aside>
          </div>
        </div>

        {/* ===== 非阻断快捷移桌目录浮窗（点击人名弹出，对齐 v1 ml2-popover） ===== */}
        {canEdit && validSelectedIds.length > 0 && (
          <div
            onClick={(e) => e.stopPropagation()}
            className="animate-pop-in fixed bottom-5 right-5 z-40 w-[290px] overflow-hidden rounded-[12px] border border-[var(--border-default)] bg-[var(--bg-elevated)] shadow-[var(--shadow-dialog)]"
          >
            <div className="flex items-center justify-between gap-2 border-b border-[var(--border-hairline)] px-3 py-2">
              <div className="min-w-0">
                <div className="truncate text-[13px] font-semibold text-[var(--text-primary)]">
                  {singleGuest
                    ? singleGuest.name
                    : singleExt
                      ? singleExt.name
                      : `已选中 ${validSelectedIds.length} 人`}
                </div>
                <div className="truncate text-[11px] text-[var(--text-tertiary)]">
                  {singleGuest
                    ? singleGuest.dept || singleGuest.department || '未分部门'
                    : singleExt
                      ? '名单外占位'
                      : '点击下方目录一键批量移入'}
                </div>
              </div>
              <button
                type="button"
                onClick={() => setSelectedIds([])}
                className="inline-flex h-6 w-6 items-center justify-center rounded text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>

            <div className="max-h-[260px] overflow-y-auto divide-y divide-[var(--border-hairline)]">
              <button
                type="button"
                disabled={busy}
                onClick={() => handleQuickMove('')}
                className={cn(
                  'flex w-full items-center justify-between px-3 py-2 text-[12px] transition-colors hover:bg-[var(--bg-hover)] cursor-pointer',
                  singleId && !curTableIdOfSingle && 'bg-[var(--accent-soft)]/50 font-medium',
                )}
              >
                <span className="text-[var(--text-primary)]">退回待排池</span>
                <Badge tone="neutral">待排</Badge>
              </button>
              {slotTables.map((t) => {
                const used = (t.slots || []).length;
                const cap = Math.max(1, Number(t.capacity || 10));
                const rem = cap - used;
                const isM = Boolean(t.is_main);
                const isL = Boolean(t.locked);
                const isCur = Boolean(singleId && curTableIdOfSingle === t.meal_id);
                return (
                  <button
                    key={t.meal_id}
                    type="button"
                    disabled={busy}
                    onClick={() => handleQuickMove(t.meal_id)}
                    className={cn(
                      'flex w-full items-center justify-between gap-2 px-3 py-2 text-[12px] transition-colors hover:bg-[var(--bg-hover)] cursor-pointer',
                      isCur && 'bg-[var(--accent-soft)]/50 font-medium',
                    )}
                  >
                    <span className="flex min-w-0 items-center gap-1 truncate text-[var(--text-primary)]">
                      <span className="truncate">{t.table_no || '桌位'}</span>
                      {isM && <Badge tone="amber">主</Badge>}
                      {isL && <Badge tone="neutral">锁</Badge>}
                    </span>
                    <span className="flex shrink-0 items-center gap-1.5 tabular-nums">
                      <span className="text-[11px] text-[var(--text-tertiary)]">
                        {used}/{cap}
                      </span>
                      <Badge tone={used === 0 ? 'neutral' : rem > 0 ? 'green' : 'red'}>
                        {used === 0 ? '空桌' : rem > 0 ? `余 ${rem}` : '已满'}
                      </Badge>
                    </span>
                  </button>
                );
              })}
            </div>

            <div className="flex items-center justify-between gap-2 border-t border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-3 py-2">
              {allSelectedExt ? (
                <Button size="sm" variant="danger" disabled={busy} onClick={handleDeleteSelectedExt}>
                  移除占位{validSelectedIds.length > 1 ? ` (${validSelectedIds.length})` : ''}
                </Button>
              ) : singleGuest ? (
                <Button size="sm" variant="secondary" disabled={busy} onClick={() => handleToggleVip(singleGuest)}>
                  <Crown className="h-3 w-3" />
                  <span>
                    {canEditVipDirect
                      ? isGuestVip(singleGuest)
                        ? '取消 VIP'
                        : '设为 VIP'
                      : isGuestVip(singleGuest)
                        ? '申请取消 VIP'
                        : '申请设为 VIP'}
                  </span>
                </Button>
              ) : (
                <span />
              )}
              <span className="text-[10.5px] text-[var(--text-tertiary)]">Ctrl多选 · Shift连选</span>
            </div>
          </div>
        )}

        {/* 单日用餐安排弹窗（含自定义增删用餐形式预设） */}
        <Dialog open={Boolean(editDay)} onOpenChange={(o) => !o && setEditDay('')}>
          <DialogContent
            title={editDay ? `${editDay} ${fmtWeekday(editDay)} 用餐安排` : '用餐安排'}
            className="w-[min(92vw,580px)]"
          >
            <div className="p-4 space-y-4 max-h-[76vh] overflow-y-auto">
              {/* 自定义用餐形式预设管理 */}
              <div className="flex items-center gap-2 rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-3 py-2">
                <Input
                  value={customPresetInput}
                  onChange={(e) => setCustomPresetInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault();
                      handleAddCustomPreset();
                    }
                  }}
                  placeholder="新增自定义用餐形式，如：茶歇/冷餐会"
                  className="h-7 text-[12px]"
                />
                <Button size="sm" variant="secondary" disabled={!customPresetInput.trim()} onClick={handleAddCustomPreset}>
                  <Plus className="h-3.5 w-3.5" />
                  <span>加预设</span>
                </Button>
              </div>

              {MEAL_SLOTS.map((sl) => {
                const info = dayDraft[sl];
                const isBanquet = info.mode === '统一桌餐';
                return (
                  <div
                    key={sl}
                    className="rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)] p-3 space-y-2.5"
                  >
                    <div className="text-[13px] font-semibold text-[var(--text-primary)]">{sl}</div>
                    <div className="flex flex-wrap gap-1.5">
                      {activePresets.map((pm) => (
                        <span
                          key={pm}
                          className={cn(
                            'inline-flex items-center rounded-[6px] border text-[12px] transition-colors',
                            info.mode === pm
                              ? 'border-[var(--accent)] bg-[var(--accent-soft)] font-medium text-[var(--accent)]'
                              : 'border-[var(--border-default)] bg-[var(--bg-base)] text-[var(--text-secondary)]',
                          )}
                        >
                          <button
                            type="button"
                            onClick={() =>
                              setDayDraft((prev) => ({
                                ...prev,
                                [sl]: { ...prev[sl], mode: pm, need_seating: pm === '统一桌餐' ? prev[sl].need_seating : false },
                              }))
                            }
                            className="px-2.5 py-1 cursor-pointer"
                          >
                            {pm}
                          </button>
                          {pm !== '统一桌餐' && (
                            <button
                              type="button"
                              onClick={() => handleDeletePreset(pm)}
                              title="删除此用餐形式"
                              className="pr-1.5 text-[var(--text-tertiary)] hover:text-[var(--status-red)] cursor-pointer"
                            >
                              <X className="h-3 w-3" />
                            </button>
                          )}
                        </span>
                      ))}
                    </div>
                    {isBanquet && (
                      <label className="flex items-center gap-2 text-[12px] text-[var(--text-primary)] cursor-pointer">
                        <input
                          type="checkbox"
                          checked={info.need_seating}
                          onChange={(e) =>
                            setDayDraft((prev) => ({
                              ...prev,
                              [sl]: { ...prev[sl], need_seating: e.target.checked },
                            }))
                          }
                        />
                        <span className="font-medium">启用预排桌</span>
                        <span className="text-[11px] text-[var(--text-tertiary)]">（开启后纳入下方排桌工作台）</span>
                      </label>
                    )}
                    <Input
                      value={info.note}
                      onChange={(e) =>
                        setDayDraft((prev) => ({
                          ...prev,
                          [sl]: { ...prev[sl], note: e.target.value },
                        }))
                      }
                      placeholder="补充说明（如：各自酒店用早 / 宴会厅欢迎晚宴）"
                    />
                  </div>
                );
              })}

              <div className="flex justify-end gap-2 pt-1">
                <Button variant="ghost" onClick={() => setEditDay('')}>
                  取消
                </Button>
                <Button variant="primary" disabled={busy} onClick={handleSaveDayPlan}>
                  <Check className="h-3.5 w-3.5" />
                  <span>保存当日安排</span>
                </Button>
              </div>
            </div>
          </DialogContent>
        </Dialog>

        {/* 添加日期弹窗 */}
        <Dialog open={addDayOpen} onOpenChange={setAddDayOpen}>
          <DialogContent title="添加用餐日期" className="w-[min(92vw,380px)]">
            <form onSubmit={handleAddDay} className="p-4 space-y-3">
              <Input type="date" value={newDayInput} onChange={(e) => setNewDayInput(e.target.value)} required />
              <div className="flex justify-end gap-2">
                <Button variant="ghost" onClick={() => setAddDayOpen(false)}>
                  取消
                </Button>
                <Button variant="primary" type="submit" disabled={!newDayInput}>
                  下一步配置
                </Button>
              </div>
            </form>
          </DialogContent>
        </Dialog>

        {/* 编辑餐桌弹窗 */}
        <Dialog open={Boolean(editTable)} onOpenChange={(o) => !o && setEditTable(null)}>
          <DialogContent title="编辑餐桌" className="w-[min(92vw,420px)]">
            <form onSubmit={handleSaveTableModal} className="p-4 space-y-3">
              <label className="block space-y-1">
                <span className="text-[12px] text-[var(--text-secondary)]">桌号 / 自定义名称</span>
                <Input value={editTableNo} onChange={(e) => setEditTableNo(e.target.value)} placeholder="如 1号桌 / 主办方主桌" />
              </label>
              <label className="block space-y-1">
                <span className="text-[12px] text-[var(--text-secondary)]">座位数</span>
                <select
                  value={editTableCap}
                  onChange={(e) => setEditTableCap(Number(e.target.value))}
                  className="w-full rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-input)] px-2.5 py-1.5 text-[13px]"
                >
                  {[6, 8, 10, 12, 14, 16, 18, 20].map((n) => (
                    <option key={n} value={n}>
                      {n} 座
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex items-center gap-2 text-[12.5px] cursor-pointer">
                <input type="checkbox" checked={editTableMain} onChange={(e) => setEditTableMain(e.target.checked)} />
                <span>设为主桌</span>
              </label>
              <div className="flex justify-end gap-2 pt-2">
                <Button variant="ghost" onClick={() => setEditTable(null)}>
                  取消
                </Button>
                <Button variant="primary" type="submit" disabled={busy}>
                  保存
                </Button>
              </div>
            </form>
          </DialogContent>
        </Dialog>

        {/* 批量添加名单外占位弹窗 */}
        <Dialog open={extOpen} onOpenChange={setExtOpen}>
          <DialogContent
            title="批量添加名单外人员（占位）"
            description="仅用于本餐桌位占位（如主办方领导、随行司机等），不写入总名单。"
            className="w-[min(92vw,440px)]"
          >
            <form onSubmit={handleAddExternals} className="p-4 space-y-3">
              <label className="block space-y-1">
                <span className="text-[12px] text-[var(--text-secondary)]">姓名列表（每行一人）</span>
                <textarea
                  rows={5}
                  value={extNamesText}
                  onChange={(e) => setExtNamesText(e.target.value)}
                  placeholder={'孙某某\n王某某\n刘某'}
                  className="w-full rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-input)] p-2.5 text-[13px] focus:outline-none"
                />
              </label>
              <label className="block space-y-1">
                <span className="text-[12px] text-[var(--text-secondary)]">直接落入餐桌</span>
                <select
                  value={extTargetMealId}
                  onChange={(e) => setExtTargetMealId(e.target.value)}
                  className="w-full rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-input)] px-2.5 py-1.5 text-[13px]"
                >
                  <option value="">先放入待排区</option>
                  {slotTables.map((t) => (
                    <option key={t.meal_id} value={t.meal_id}>
                      {t.table_no}（{(t.slots || []).length}/{t.capacity || 10}）
                    </option>
                  ))}
                </select>
              </label>
              <div className="flex justify-end gap-2 pt-1">
                <Button variant="ghost" onClick={() => setExtOpen(false)}>
                  取消
                </Button>
                <Button variant="primary" type="submit" disabled={busy}>
                  生成人名卡
                </Button>
              </div>
            </form>
          </DialogContent>
        </Dialog>

        <ImportSheetDialog
          open={importOpen}
          onOpenChange={setImportOpen}
          projectId={projectId}
          module="meals"
          onImported={() => {
            qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
            qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
          }}
        />
      </div>

      <DragOverlay dropAnimation={null} className="pointer-events-none will-change-transform">
        {activeDragLabel ? (
          <div className="rounded-[6px] border border-[var(--accent)] bg-[var(--bg-elevated)] px-2.5 py-1 text-[12.5px] font-medium shadow-lg">
            {activeDragLabel}
          </div>
        ) : null}
      </DragOverlay>
    </DndContext>
  );
}
