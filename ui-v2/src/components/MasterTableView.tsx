import * as React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Archive,
  Download,
  Loader2,
  MoreHorizontal,
  MoreVertical,
  Pencil,
  Plus,
  RotateCcw,
  Search,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import {
  exportMasterExcelUrl,
  getLogisticsBoard,
  listArchivedGuests,
  removeMasterGuests,
  restoreArchivedGuest,
  upsertMasterGuest,
  type AuthSession,
  type GuestRecord,
  type LogisticsBoard,
} from '../lib/api';
import { detectMultilegTimingIssue, parseTripLegs, type RawTripLeg } from '../lib/tripLegs';
import { cn } from '../lib/utils';
import { ImportSheetDialog } from './ImportSheetDialog';
import { NotionDataGrid, type GridColumnMeta } from './ui/NotionDataGrid';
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
  SegmentedPills,
  useToast,
} from './ui/primitives';

interface MasterRow {
  guest_id: string;
  name: string;
  dept: string;
  gender: string;
  mobile: string;
  id_card: string;
  is_staff_label: string;
  vip_level: string;
  inviter: string;
  arr_date: string;
  arr_flight: string;
  arr_time: string;
  arr_route: string;
  arr_legs?: RawTripLeg[];
  dep_date: string;
  dep_flight: string;
  dep_time: string;
  dep_route: string;
  dep_legs?: RawTripLeg[];
  hotel_room: string;
  diet: string;
  note: string;
  attendance_status: string;
  extra: Record<string, string>;
  raw: GuestRecord;
}

type ColGroupId = 'basic' | 'trips' | 'logistics' | 'extra';
type QuickFilter = 'all' | 'missing_trip' | 'unassigned_room' | 'vip' | 'cancelled';

function buildMasterRows(board?: LogisticsBoard): { rows: MasterRow[]; extraKeys: string[] } {
  if (!board) return { rows: [], extraKeys: [] };
  const guests = Array.isArray(board.guests) ? board.guests : [];
  const trips = Array.isArray(board.trips) ? board.trips : [];
  const rooms = Array.isArray(board.rooms) ? board.rooms : [];
  const stays = Array.isArray(board.room_stays) ? board.room_stays : [];

  const hotelNameById = new Map<string, string>();
  for (const h of board.hotels_config || []) {
    const id = String(h.id || h.hotel_id || '');
    const nm = String(h.name || h.hotel_name || '');
    if (id && nm) hotelNameById.set(id, nm);
  }

  const arrTripMap = new Map<string, typeof trips[number]>();
  const depTripMap = new Map<string, typeof trips[number]>();
  for (const tr of trips) {
    if (!tr.guest_id) continue;
    if (tr.direction === 'departure') depTripMap.set(tr.guest_id, tr);
    else arrTripMap.set(tr.guest_id, tr);
  }

  const roomMetaById = new Map<string, string>();
  const roomByGuest = new Map<string, string>();
  for (const rm of rooms) {
    const hName = rm.hotel_name || (rm.hotel_id ? hotelNameById.get(rm.hotel_id) : '') || '';
    const lbl = [hName, rm.room_no].filter(Boolean).join(' · ');
    if (rm.room_id && lbl) roomMetaById.set(rm.room_id, lbl);
    for (const sl of rm.slots || []) {
      if (sl.type === 'guest' && sl.guest_id && lbl) {
        roomByGuest.set(sl.guest_id, lbl);
      }
    }
  }
  for (const st of stays) {
    if (st.status === 'cancelled' || !st.guest_id || !st.room_id) continue;
    if (!roomByGuest.has(st.guest_id) && roomMetaById.has(st.room_id)) {
      roomByGuest.set(st.guest_id, roomMetaById.get(st.room_id) || '');
    }
  }

  const orderedExtraKeys: string[] = [];
  const seenExtraKey = new Set<string>();
  const addExtraKey = (k: string) => {
    const clean = String(k || '').trim();
    if (!clean || clean.startsWith('_') || seenExtraKey.has(clean)) return;
    seenExtraKey.add(clean);
    orderedExtraKeys.push(clean);
  };
  const boardExtraCols = (board as unknown as { master_extra_columns?: string[] })?.master_extra_columns;
  if (Array.isArray(boardExtraCols)) {
    for (const c of boardExtraCols) addExtraKey(c);
  }
  const rows: MasterRow[] = [];

  for (const g of guests) {
    if (!g.guest_id || (g.status && g.status !== 'active')) continue;
    const arr = arrTripMap.get(g.guest_id);
    const dep = depTripMap.get(g.guest_id);

    let extraObj: Record<string, string> = {};
    if (g.extra_fields && typeof g.extra_fields === 'object') {
      for (const [k, v] of Object.entries(g.extra_fields)) {
        if (k && !k.startsWith('_')) {
          const vStr = v == null ? '' : String(v);
          if (vStr.trim()) addExtraKey(k);
          extraObj[k] = vStr;
        }
      }
    } else if (typeof g.extra_json === 'string' && g.extra_json.trim().startsWith('{')) {
      try {
        const parsed = JSON.parse(g.extra_json);
        for (const [k, v] of Object.entries(parsed)) {
          if (k && !k.startsWith('_')) {
            const vStr = v == null ? '' : String(v);
            if (vStr.trim()) addExtraKey(k);
            extraObj[k] = vStr;
          }
        }
      } catch {
        // ignore
      }
    }

    const isStaff = g.is_staff === 1 || g.is_staff === true;
    rows.push({
      guest_id: g.guest_id,
      name: String(g.name || '').trim(),
      dept: String(g.dept || g.department || '').trim(),
      gender: String(g.gender || '').trim(),
      mobile: String(g.mobile || '').trim(),
      id_card: String(g.id_card || '').trim(),
      is_staff_label: isStaff ? '员工' : '嘉宾',
      vip_level: String(g.vip_level || g.role || g.title || '').trim(),
      inviter: String(g.inviter || '').trim(),
      arr_date: String(arr?.trip_date || g.arr_date || '').trim(),
      arr_flight: String(arr?.transport_no || g.arr_flight || '').trim(),
      arr_time: String(arr?.trip_time || g.arr_time || '').trim(),
      arr_route: String(arr?.route || g.arr_route || '').trim(),
      arr_legs: (arr as unknown as { legs?: RawTripLeg[] } | undefined)?.legs,
      dep_date: String(dep?.trip_date || g.dep_date || '').trim(),
      dep_flight: String(dep?.transport_no || g.dep_flight || '').trim(),
      dep_time: String(dep?.trip_time || g.dep_time || '').trim(),
      dep_route: String(dep?.route || g.dep_route || '').trim(),
      dep_legs: (dep as unknown as { legs?: RawTripLeg[] } | undefined)?.legs,
      hotel_room: roomByGuest.get(g.guest_id) || '',
      diet: String((g as unknown as Record<string, string>).diet_note || g.diet || g.dietary || '').trim(),
      note: String(g.note || g.source_note || '').trim(),
      attendance_status: String(g.attendance_status || 'confirmed'),
      extra: extraObj,
      raw: g,
    });
  }

  return { rows, extraKeys: orderedExtraKeys };
}

export function MasterTableView({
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

  const [search, setSearch] = React.useState('');
  const [quickFilter, setQuickFilter] = React.useState<QuickFilter>('all');
  const [activeGroups, setActiveGroups] = React.useState<Record<ColGroupId, boolean>>({
    basic: true,
    trips: true,
    logistics: true,
    extra: false,
  });

  // 弹窗状态
  const [editGuest, setEditGuest] = React.useState<MasterRow | null>(null);
  const [creatingNew, setCreatingNew] = React.useState(false);
  const [archiveOpen, setArchiveOpen] = React.useState(false);
  const [importOpen, setImportOpen] = React.useState(false);

  // 编辑/新增表单草稿
  const [formState, setFormState] = React.useState<Record<string, string>>({});
  const [submitting, setSubmitting] = React.useState(false);

  const canEdit = React.useMemo(() => {
    if (session.is_admin && !session.account?.allowed_hotels?.length) return true;
    const actions = session.capabilities?.actions || [];
    return actions.includes('master.update') || session.account?.permissions?.master === 'edit';
  }, [session]);

  const boardQuery = useQuery({
    queryKey: ['logistics-board', projectId],
    queryFn: () => getLogisticsBoard(projectId),
    staleTime: 15_000,
  });

  const archivedQuery = useQuery({
    queryKey: ['archived-guests', projectId],
    queryFn: () => listArchivedGuests(projectId),
    enabled: archiveOpen,
  });

  const { rows: allRows, extraKeys } = React.useMemo(
    () => buildMasterRows(boardQuery.data),
    [boardQuery.data],
  );

  const filteredRows = React.useMemo(() => {
    if (quickFilter === 'all') return allRows.filter((r) => r.attendance_status !== 'cancelled');
    if (quickFilter === 'cancelled') return allRows.filter((r) => r.attendance_status === 'cancelled');
    const active = allRows.filter((r) => r.attendance_status !== 'cancelled');
    if (quickFilter === 'missing_trip') return active.filter((r) => !r.arr_flight);
    if (quickFilter === 'unassigned_room') return active.filter((r) => !r.hotel_room);
    if (quickFilter === 'vip') return active.filter((r) => Boolean(r.vip_level));
    return active;
  }, [allRows, quickFilter]);

  const invalidateBoard = () => {
    qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
    qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
    qc.invalidateQueries({ queryKey: ['collab-requests', projectId] });
  };

  const commitInlineField = React.useCallback(
    async (row: MasterRow, field: string, value: string) => {
      const boardKey = ['logistics-board', projectId];
      const prevBoard = qc.getQueryData<LogisticsBoard>(boardKey);
      if (prevBoard) {
        const nextGuests = (prevBoard.guests || []).map((g) => {
          if (g.guest_id !== row.guest_id) return g;
          return { ...g, [field]: value };
        });
        qc.setQueryData<LogisticsBoard>(boardKey, { ...prevBoard, guests: nextGuests });
      }
      try {
        const res = await upsertMasterGuest(projectId, {
          guest_id: row.guest_id,
          name: row.name,
          [field]: value,
        });
        if (res.needs_review && prevBoard) {
          qc.setQueryData(boardKey, prevBoard);
        }
        toast(res.needs_review ? '已提交协同审核' : '已保存更新', 'success');
        invalidateBoard();
      } catch (err) {
        if (prevBoard) qc.setQueryData(boardKey, prevBoard);
        toast(err instanceof Error ? err.message : '更新失败', 'error');
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [projectId],
  );

  const columns = React.useMemo<GridColumnMeta<MasterRow>[]>(() => {
    const cols: GridColumnMeta<MasterRow>[] = [
      {
        key: 'name',
        label: '姓名',
        width: 112,
        stickyLeft: true,
        getValue: (r) => r.name,
        renderCell: (r) => (
          <div className="flex items-center gap-1.5 min-w-0">
            <span className={cn('truncate', r.attendance_status === 'cancelled' && 'line-through opacity-55')}>
              {r.name}
            </span>
            {r.attendance_status === 'cancelled' && <Badge tone="neutral">已退</Badge>}
          </div>
        ),
      },
    ];

    if (activeGroups.basic) {
      cols.push(
        {
          key: 'dept',
          label: '部门',
          width: 130,
          editable: true,
          getValue: (r) => r.dept,
          onCommitEdit: (r, v) => commitInlineField(r, 'dept', v),
        },
        {
          key: 'gender',
          label: '性别',
          width: 76,
          editable: true,
          editOptions: ['男', '女'],
          getValue: (r) => r.gender,
          onCommitEdit: (r, v) => commitInlineField(r, 'gender', v),
        },
        {
          key: 'mobile',
          label: '手机号',
          width: 126,
          tabular: true,
          editable: true,
          getValue: (r) => r.mobile,
          renderCell: (_r, v) =>
            v ? <span>{v}</span> : <span className="text-[var(--status-amber)] text-[12px]">待补</span>,
          onCommitEdit: (r, v) => commitInlineField(r, 'mobile', v),
        },
        {
          key: 'id_card',
          label: '身份证号',
          width: 170,
          tabular: true,
          getValue: (r) => r.id_card,
        },
        {
          key: 'is_staff_label',
          label: '类型',
          width: 76,
          getValue: (r) => r.is_staff_label,
          renderCell: (_r, v) => <Badge tone={v === '员工' ? 'blue' : 'neutral'}>{v}</Badge>,
        },
        {
          key: 'vip_level',
          label: '身份/VIP',
          width: 116,
          editable: true,
          getValue: (r) => r.vip_level,
          onCommitEdit: (r, v) => commitInlineField(r, 'vip_level', v),
        },
        {
          key: 'inviter',
          label: '邀请人',
          width: 100,
          editable: true,
          getValue: (r) => r.inviter,
          onCommitEdit: (r, v) => commitInlineField(r, 'inviter', v),
        },
      );
    }

    if (activeGroups.trips) {
      const renderLegStack = (
        r: MasterRow,
        dir: 'arrival' | 'departure',
        kind: 'date' | 'flight' | 'time',
      ) => {
        const { legs, hasMulti } = parseTripLegs({
          baseDate: dir === 'departure' ? r.dep_date : r.arr_date,
          transportNo: dir === 'departure' ? r.dep_flight : r.arr_flight,
          tripTime: dir === 'departure' ? r.dep_time : r.arr_time,
          route: dir === 'departure' ? r.dep_route : r.arr_route,
          rawLegs: dir === 'departure' ? r.dep_legs : r.arr_legs,
          direction: dir,
        });
        const timingIssue = hasMulti ? detectMultilegTimingIssue(legs) : { level: '', message: '' };
        const conflictMsg = timingIssue.level === 'conflict' ? timingIssue.message : '';
        const warnMsg = timingIssue.level === 'warn' ? timingIssue.message : '';
        if (!hasMulti) {
          const lg = legs[0];
          if (kind === 'date') {
            return (
              <span className="inline-flex items-center gap-1">
                <span>{lg?.date || '—'}</span>
                {lg && lg.dayOffset > 0 && (
                  <span className="rounded bg-amber-500/15 px-1 text-[10px] font-semibold text-amber-500">
                    +{lg.dayOffset}
                  </span>
                )}
              </span>
            );
          }
          if (kind === 'flight') {
            if (lg?.code) return <span className="font-mono font-medium">{lg.code}</span>;
            return dir === 'arrival' && r.attendance_status !== 'cancelled' ? (
              <span className="text-[var(--status-amber)] text-[12px]">待补</span>
            ) : (
              <span className="text-[var(--text-tertiary)]">—</span>
            );
          }
          return <span>{lg?.time || '—'}</span>;
        }
        return (
          <div className="flex flex-col gap-0.5 py-0.5 leading-tight" title={conflictMsg || warnMsg || undefined}>
            {legs.map((lg, idx) => (
              <div
                key={idx}
                className={cn(
                  'flex items-center gap-1 text-[11.5px]',
                  kind === 'flight' && 'font-mono',
                  kind === 'time' && conflictMsg
                    ? 'font-medium text-[var(--status-red)]'
                    : kind === 'time' && warnMsg
                      ? 'font-medium text-[var(--status-amber)]'
                      : lg.isPrimary
                        ? 'font-semibold text-[var(--text-primary)]'
                        : 'text-[var(--text-tertiary)]',
                )}
              >
                <span>{kind === 'date' ? lg.date || '—' : kind === 'flight' ? lg.code || '—' : lg.time || '—'}</span>
                {kind === 'date' && lg.dayOffset > 0 && (
                  <span className="rounded bg-amber-500/15 px-1 text-[9.5px] font-semibold text-amber-500">
                    +{lg.dayOffset}
                  </span>
                )}
                {kind === 'time' && idx === 0 && conflictMsg && (
                  <span className="rounded bg-rose-500/15 px-1 text-[9.5px] font-semibold text-rose-500">冲突</span>
                )}
                {kind === 'time' && idx === 0 && !conflictMsg && warnMsg && (
                  <span className="rounded bg-amber-500/15 px-1 text-[9.5px] font-semibold text-amber-500">提醒</span>
                )}
              </div>
            ))}
          </div>
        );
      };

      cols.push(
        {
          key: 'arr_date',
          label: '去程日期',
          width: 112,
          tabular: true,
          multiline: true,
          editable: true,
          getValue: (r) => {
            const { legs, hasMulti } = parseTripLegs({ baseDate: r.arr_date, transportNo: r.arr_flight, tripTime: r.arr_time, route: r.arr_route, rawLegs: r.arr_legs, direction: 'arrival' });
            return hasMulti ? legs.map((l) => l.date || r.arr_date).join(' / ') : r.arr_date;
          },
          renderCell: (r) => renderLegStack(r, 'arrival', 'date'),
          onCommitEdit: (r, v) => commitInlineField(r, 'arr_date', v),
        },
        {
          key: 'arr_flight',
          label: '去程班次',
          width: 112,
          tabular: true,
          multiline: true,
          editable: true,
          getValue: (r) => r.arr_flight,
          renderCell: (r) => renderLegStack(r, 'arrival', 'flight'),
          onCommitEdit: (r, v) => commitInlineField(r, 'arr_flight', v),
        },
        {
          key: 'arr_time',
          label: '去程时刻',
          width: 126,
          tabular: true,
          multiline: true,
          editable: true,
          getValue: (r) => r.arr_time,
          renderCell: (r) => renderLegStack(r, 'arrival', 'time'),
          onCommitEdit: (r, v) => commitInlineField(r, 'arr_time', v),
        },
        {
          key: 'dep_date',
          label: '返程日期',
          width: 112,
          tabular: true,
          multiline: true,
          editable: true,
          getValue: (r) => {
            const { legs, hasMulti } = parseTripLegs({ baseDate: r.dep_date, transportNo: r.dep_flight, tripTime: r.dep_time, route: r.dep_route, rawLegs: r.dep_legs, direction: 'departure' });
            return hasMulti ? legs.map((l) => l.date || r.dep_date).join(' / ') : r.dep_date;
          },
          renderCell: (r) => renderLegStack(r, 'departure', 'date'),
          onCommitEdit: (r, v) => commitInlineField(r, 'dep_date', v),
        },
        {
          key: 'dep_flight',
          label: '返程班次',
          width: 112,
          tabular: true,
          multiline: true,
          editable: true,
          getValue: (r) => r.dep_flight,
          renderCell: (r) => renderLegStack(r, 'departure', 'flight'),
          onCommitEdit: (r, v) => commitInlineField(r, 'dep_flight', v),
        },
        {
          key: 'dep_time',
          label: '返程时刻',
          width: 126,
          tabular: true,
          multiline: true,
          editable: true,
          getValue: (r) => r.dep_time,
          renderCell: (r) => renderLegStack(r, 'departure', 'time'),
          onCommitEdit: (r, v) => commitInlineField(r, 'dep_time', v),
        },
      );
    }

    if (activeGroups.logistics) {
      cols.push(
        {
          key: 'hotel_room',
          label: '酒店 / 房号',
          width: 152,
          getValue: (r) => r.hotel_room,
          renderCell: (_r, v) =>
            v ? <span>{v}</span> : <span className="text-[var(--text-tertiary)]">待排</span>,
        },
        {
          key: 'diet',
          label: '饮食忌口',
          width: 112,
          editable: true,
          getValue: (r) => r.diet,
          onCommitEdit: (r, v) => commitInlineField(r, 'diet_note', v),
        },
        {
          key: 'note',
          label: '备注',
          width: 196,
          editable: true,
          getValue: (r) => r.note,
          onCommitEdit: (r, v) => commitInlineField(r, 'source_note', v),
        },
      );
    }

    if (activeGroups.extra && extraKeys.length > 0) {
      for (const ek of extraKeys) {
        cols.push({
          key: `extra__${ek}`,
          label: ek,
          width: 132,
          getValue: (r) => r.extra[ek] || '',
        });
      }
    }

    return cols;
  }, [activeGroups, extraKeys, commitInlineField]);

  const openCreateModal = () => {
    setEditGuest(null);
    setCreatingNew(true);
    setFormState({
      name: '',
      dept: '',
      gender: '',
      mobile: '',
      id_card: '',
      vip_level: '',
      arr_date: '',
      arr_flight: '',
      arr_time: '',
      dep_date: '',
      dep_flight: '',
      dep_time: '',
      diet: '',
      note: '',
    });
  };

  const openEditModal = (row: MasterRow) => {
    setCreatingNew(false);
    setEditGuest(row);
    setFormState({
      name: row.name,
      dept: row.dept,
      gender: row.gender,
      mobile: row.mobile,
      id_card: row.id_card,
      vip_level: row.vip_level,
      arr_date: (() => {
        const { legs, hasMulti } = parseTripLegs({ baseDate: row.arr_date, transportNo: row.arr_flight, tripTime: row.arr_time, route: row.arr_route, rawLegs: row.arr_legs, direction: 'arrival' });
        return hasMulti ? legs.map((l) => l.date || row.arr_date).join(' / ') : row.arr_date;
      })(),
      arr_flight: row.arr_flight,
      arr_time: row.arr_time,
      dep_date: (() => {
        const { legs, hasMulti } = parseTripLegs({ baseDate: row.dep_date, transportNo: row.dep_flight, tripTime: row.dep_time, route: row.dep_route, rawLegs: row.dep_legs, direction: 'departure' });
        return hasMulti ? legs.map((l) => l.date || row.dep_date).join(' / ') : row.dep_date;
      })(),
      dep_flight: row.dep_flight,
      dep_time: row.dep_time,
      diet: row.diet,
      note: row.note,
    });
  };

  const handleSaveModal = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!formState.name?.trim()) {
      toast('请填写姓名', 'error');
      return;
    }
    setSubmitting(true);
    try {
      const { diet: _dietVal, note: _noteVal, ...restForm } = formState;
      const payload: Record<string, unknown> = {
        ...restForm,
        name: formState.name.trim(),
        diet_note: _dietVal ?? '',
        source_note: _noteVal ?? '',
      };
      if (editGuest) payload.guest_id = editGuest.guest_id;
      const res = await upsertMasterGuest(projectId, payload);
      toast(res.needs_review ? '已提交协同审批' : editGuest ? '已保存修改' : '已新增人员', 'success');
      setEditGuest(null);
      setCreatingNew(false);
      invalidateBoard();
    } catch (err) {
      toast(err instanceof Error ? err.message : '保存失败', 'error');
    } finally {
      setSubmitting(false);
    }
  };

  const handleArchiveGuest = async (row: MasterRow) => {
    if (!window.confirm(`确定将「${row.name}」移入回收站吗？移出后将同步清理该人员未封账的排房/排车/排餐记录（可在回收站随时恢复）。`)) {
      return;
    }
    const boardKey = ['logistics-board', projectId];
    const prevBoard = qc.getQueryData<LogisticsBoard>(boardKey);
    if (prevBoard) {
      qc.setQueryData<LogisticsBoard>(boardKey, {
        ...prevBoard,
        guests: (prevBoard.guests || []).filter((g) => g.guest_id !== row.guest_id),
      });
    }
    try {
      const res = await removeMasterGuests(projectId, [row.guest_id]);
      if (res.needs_review && prevBoard) {
        qc.setQueryData(boardKey, prevBoard);
      }
      toast(res.needs_review ? '已提交移出申请' : `已将「${row.name}」移入回收站`, 'success');
      invalidateBoard();
    } catch (err) {
      if (prevBoard) qc.setQueryData(boardKey, prevBoard);
      toast(err instanceof Error ? err.message : '移出失败', 'error');
    }
  };

  const handleRestoreGuest = async (g: GuestRecord) => {
    try {
      await restoreArchivedGuest(projectId, g.guest_id);
      toast(`已恢复「${g.name}」至总表`, 'success');
      qc.invalidateQueries({ queryKey: ['archived-guests', projectId] });
      invalidateBoard();
    } catch (err) {
      toast(err instanceof Error ? err.message : '恢复失败', 'error');
    }
  };

  const toggleGroup = (id: ColGroupId) => {
    setActiveGroups((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const groupMeta: Array<{ id: ColGroupId; label: string; count?: number }> = [
    { id: 'basic', label: '基础信息' },
    { id: 'trips', label: '行程信息' },
    { id: 'logistics', label: '住餐状态' },
    ...(extraKeys.length > 0 ? [{ id: 'extra' as ColGroupId, label: '扩展列', count: extraKeys.length }] : []),
  ];

  const filterChips: Array<{ id: QuickFilter; label: string }> = [
    { id: 'all', label: '在册' },
    { id: 'missing_trip', label: '缺去程' },
    { id: 'unassigned_room', label: '待分房' },
    { id: 'vip', label: 'VIP' },
  ];

  const handleGridVisibleChange = React.useCallback(
    ({ visibleRows, activeFilters }: { visibleRows: MasterRow[]; activeFilters: string[] }) => {
      if (!onUiContextChange) return;
      const chipLabel = filterChips.find((c) => c.id === quickFilter)?.label || '在册';
      const parts = [`当前页面：人员总表`, `视角：${chipLabel}`];
      if (search.trim()) parts.push(`搜索词：「${search.trim()}」`);
      if (activeFilters.length > 0) parts.push(`列筛选：${activeFilters.join('；')}`);
      const names = visibleRows.slice(0, 35).map((r) => r.name).filter(Boolean);
      parts.push(
        `当前视图结果 ${visibleRows.length} 人（总在册 ${allRows.length} 人）${
          names.length > 0 ? `：${names.join('、')}${visibleRows.length > 35 ? ' 等' : ''}` : ''
        }`,
      );
      onUiContextChange(parts.join('\n'));
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [onUiContextChange, quickFilter, search, allRows.length],
  );

  return (
    <div className="animate-view-in flex min-h-0 flex-1 flex-col overflow-hidden bg-[var(--bg-canvas)]">
      {/* 顶部 GPT 极简工具栏 */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <SegmentedPills value={quickFilter} onChange={setQuickFilter} items={filterChips} />

          {/* 列分组显隐胶囊 */}
          <div className="hidden lg:flex items-center gap-1 pl-1 border-l border-[var(--border-hairline)]">
            {groupMeta.map((g) => (
              <button
                key={g.id}
                type="button"
                onClick={() => toggleGroup(g.id)}
                className={cn(
                  'inline-flex h-7 items-center gap-1.5 rounded-full px-2.5 text-[12px] transition-all duration-150 active:scale-[0.97] cursor-pointer',
                  activeGroups[g.id]
                    ? 'bg-[var(--bg-hover)] text-[var(--text-primary)] font-medium'
                    : 'text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-secondary)]',
                )}
              >
                <span
                  className={cn(
                    'h-1.5 w-1.5 rounded-full',
                    activeGroups[g.id] ? 'bg-[var(--text-primary)]' : 'bg-[var(--border-strong)]',
                  )}
                />
                <span>{g.label}</span>
                {g.count ? <span className="tabular-nums text-[11px] opacity-65">{g.count}</span> : null}
              </button>
            ))}
          </div>
        </div>

        {/* 右侧操作：搜索 + 新增 + ···（回收站 / 导入 / 导出） */}
        <div className="flex flex-wrap items-center gap-1.5">
          <PillSearchInput value={search} onChange={setSearch} placeholder="搜姓名 / 部门 / 手机…" className="w-[180px]" />

          {canEdit && (
            <Button size="sm" variant="primary" onClick={openCreateModal}>
              <Plus className="h-3.5 w-3.5" />
              <span>新增</span>
            </Button>
          )}

          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button size="icon" variant="ghost" title="更多操作（导入、导出、回收站）">
                <MoreHorizontal className="h-4 w-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-[168px]">
              {canEdit && (
                <DropdownMenuItem onSelect={() => setImportOpen(true)}>
                  <Upload className="h-3.5 w-3.5 opacity-75" />
                  <span>导入</span>
                </DropdownMenuItem>
              )}
              <DropdownMenuItem onSelect={() => { window.location.href = exportMasterExcelUrl(projectId); }}>
                  <Download className="h-3.5 w-3.5 opacity-75" />
                  <span>导出</span>
                </DropdownMenuItem>
              {canEdit && (
                <>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem onSelect={() => setArchiveOpen(true)}>
                    <Archive className="h-3.5 w-3.5 opacity-75" />
                    <span>回收站</span>
                  </DropdownMenuItem>
                </>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>

      {/* 主表格区 */}
      {boardQuery.isLoading ? (
        <div className="flex flex-1 items-center justify-center gap-2 text-[13px] text-[var(--text-tertiary)]">
          <Loader2 className="h-4 w-4 animate-spin" />
          <span>正在加载人员总表…</span>
        </div>
      ) : boardQuery.isError ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-2 text-[13px] text-[var(--status-red)]">
          <span>{boardQuery.error instanceof Error ? boardQuery.error.message : '加载总表失败'}</span>
          <Button size="sm" onClick={() => boardQuery.refetch()}>
            重试
          </Button>
        </div>
      ) : (
        <NotionDataGrid
          data={filteredRows}
          columns={columns}
          getRowId={(r) => r.guest_id}
          globalSearch={search}
          canEdit={canEdit}
          onVisibleStateChange={handleGridVisibleChange}
          emptyText="当前筛选条件下暂无人员记录"
          renderRowActions={
            canEdit
              ? (row) => (
                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <button
                        type="button"
                        aria-label="行操作"
                        className="inline-flex h-6 w-6 items-center justify-center rounded-[5px] text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                      >
                        <MoreVertical className="h-3.5 w-3.5" />
                      </button>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent align="end">
                      <DropdownMenuItem onSelect={() => openEditModal(row)}>
                        <Pencil className="h-3.5 w-3.5 opacity-70" />
                        <span>编辑全部字段</span>
                      </DropdownMenuItem>
                      <DropdownMenuSeparator />
                      <DropdownMenuItem danger onSelect={() => handleArchiveGuest(row)}>
                        <Trash2 className="h-3.5 w-3.5" />
                        <span>移入回收站</span>
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                )
              : undefined
          }
        />
      )}

      {/* 新增 / 编辑人员详情弹窗 */}
      <Dialog
        open={creatingNew || Boolean(editGuest)}
        onOpenChange={(open) => {
          if (!open) {
            setCreatingNew(false);
            setEditGuest(null);
          }
        }}
      >
        <DialogContent title={editGuest ? `编辑人员 · ${editGuest.name}` : '新增总表人员'} className="w-[min(92vw,580px)]">
          <form onSubmit={handleSaveModal} className="p-5 space-y-4 max-h-[75vh] overflow-y-auto">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              {[
                { key: 'name', label: '姓名 *', placeholder: '必填' },
                { key: 'dept', label: '部门', placeholder: '如 公益一部' },
                { key: 'gender', label: '性别', placeholder: '男 / 女' },
                { key: 'mobile', label: '手机号', placeholder: '11 位手机号' },
                { key: 'id_card', label: '身份证号', placeholder: '18 位身份证号' },
                { key: 'vip_level', label: '身份 / VIP', placeholder: '如 VIP / 领导' },
                { key: 'arr_date', label: '去程日期', placeholder: 'YYYY-MM-DD' },
                { key: 'arr_flight', label: '去程航班/车次', placeholder: '如 CZ6657' },
                { key: 'arr_time', label: '去程时刻', placeholder: '如 07:00-11:35' },
                { key: 'dep_date', label: '返程日期', placeholder: 'YYYY-MM-DD' },
                { key: 'dep_flight', label: '返程航班/车次', placeholder: '如 CZ6658' },
                { key: 'dep_time', label: '返程时刻', placeholder: '如 12:20-16:50' },
                { key: 'diet', label: '饮食忌口', placeholder: '如 清真 / 素食' },
                { key: 'note', label: '备注', placeholder: '其他补充说明' },
              ].map((f) => (
                <div key={f.key} className="space-y-1">
                  <label className="block text-[12px] font-medium text-[var(--text-secondary)]">{f.label}</label>
                  <Input
                    value={formState[f.key] || ''}
                    onChange={(e) => setFormState((prev) => ({ ...prev, [f.key]: e.target.value }))}
                    placeholder={f.placeholder}
                  />
                </div>
              ))}
            </div>
            <div className="flex justify-end gap-2 pt-2 border-t border-[var(--border-hairline)]">
              <Button
                variant="ghost"
                onClick={() => {
                  setCreatingNew(false);
                  setEditGuest(null);
                }}
              >
                取消
              </Button>
              <Button type="submit" variant="primary" disabled={submitting}>
                {submitting ? '保存中…' : '保存'}
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>

      {/* 导入表格弹窗 */}
      <ImportSheetDialog
        open={importOpen}
        onOpenChange={setImportOpen}
        projectId={projectId}
        module="master"
        onImported={() => {
          qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
          qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
          qc.invalidateQueries({ queryKey: ['collab-requests', projectId] });
        }}
      />

      {/* 回收站（归档名单）弹窗 */}
      <Dialog open={archiveOpen} onOpenChange={setArchiveOpen}>
        <DialogContent
          title="总表回收站"
          description="已移出人员的归档记录（保留明文信息，方便退改签核查或一键恢复）"
          className="w-[min(92vw,680px)]"
        >
          <div className="max-h-[65vh] overflow-y-auto p-4">
            {archivedQuery.isLoading ? (
              <div className="flex items-center justify-center py-12 text-[13px] text-[var(--text-tertiary)] gap-2">
                <Loader2 className="h-4 w-4 animate-spin" />
                <span>正在加载归档名单…</span>
              </div>
            ) : archivedQuery.isError ? (
              <div className="py-12 text-center text-[13px] text-[var(--status-red)]">加载回收站失败，请重试</div>
            ) : !(archivedQuery.data?.guests || []).length ? (
              <div className="py-12 text-center text-[13px] text-[var(--text-tertiary)]">回收站为空</div>
            ) : (
              <div className="divide-y divide-[var(--border-hairline)]">
                {(archivedQuery.data?.guests || []).map((g) => (
                  <div key={g.guest_id} className="flex items-center justify-between gap-3 py-3 first:pt-0 last:pb-0">
                    <div className="min-w-0 space-y-0.5">
                      <div className="flex items-center gap-2 text-[13.5px] font-medium">
                        <span>{g.name}</span>
                        {g.dept && <Badge tone="neutral">{g.dept}</Badge>}
                      </div>
                      <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-[12px] text-[var(--text-secondary)] tabular-nums">
                        {g.mobile && <span>手机：{g.mobile}</span>}
                        {g.id_card && <span>身份证：{g.id_card}</span>}
                        {((g as unknown as { removed_reason?: string }).removed_reason || g.archive_reason) && <span>原因：{(g as unknown as { removed_reason?: string }).removed_reason || g.archive_reason}</span>}
                      </div>
                    </div>
                    {canEdit && (
                      <Button size="sm" variant="secondary" onClick={() => handleRestoreGuest(g)}>
                        <RotateCcw className="h-3.5 w-3.5" />
                        <span>恢复</span>
                      </Button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
