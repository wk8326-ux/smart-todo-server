import * as React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  Bus,
  Check,
  Copy,
  Download,
  Loader2,
  Plus,
  Trash2,
  Upload,
  MoreHorizontal,
} from 'lucide-react';
import {
  exportLogisticsExcelUrl,
  getLogisticsBoard,
  getProjectDashboard,
  logisticsTransferAction,
  type AuthSession,
  type GuestRecord,
  type LogisticsBoard,
} from '../lib/api';
import { cn, copyToClipboard } from '../lib/utils';
import { ImportSheetDialog } from './ImportSheetDialog';
import { NotionDataGrid, type GridColumnMeta } from './ui/NotionDataGrid';
import {
  Badge,
  Button,
  Dialog,
  DialogContent,
  Input,
  PillSearchInput,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  SegmentedPills,
  UnderlineTabs,
  useToast,
} from './ui/primitives';

interface TransferPlan {
  block_id?: string;
  mode?: string;
  bus_ids?: string[];
  depart_time?: string;
  driver?: string;
  leader?: string;
  note?: string;
}

interface TransferBlock {
  blockId: string;
  date: string;
  direction: 'arrival' | 'departure';
  code: string;
  time: string;
  station: string;
  guests: GuestRecord[];
  guestConnecting: Record<string, string>;
  plan?: TransferPlan;
}

interface DaySummary {
  day: string;
  short: string;
  weekday: string;
  arrBlocks: TransferBlock[];
  depBlocks: TransferBlock[];
  arrTotal: number;
  depTotal: number;
}

const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
const DIR_COLORS = {
  arrival: { solid: '#0ea5e9', soft: 'rgba(14, 165, 233, 0.16)', border: 'rgba(56, 189, 248, 0.65)' },
  departure: { solid: '#f59e0b', soft: 'rgba(245, 158, 11, 0.16)', border: 'rgba(251, 191, 36, 0.65)' },
} as const;

function fmtShortDay(ymd: string): string {
  if (!ymd || ymd.length < 10) return ymd || '';
  return `${Number(ymd.slice(5, 7))}/${Number(ymd.slice(8, 10))}`;
}

function fmtWeekday(ymd: string): string {
  if (!ymd || ymd.length < 10) return '';
  const d = new Date(`${ymd.slice(0, 10)}T00:00:00`);
  return Number.isNaN(d.getTime()) ? '' : WEEKDAYS[d.getDay()];
}

function addDaysIso(ymd: string, delta: number): string {
  if (!ymd || !delta) return ymd;
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(ymd).trim());
  if (!m) return ymd;
  const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + Number(delta)));
  return d.toISOString().slice(0, 10);
}

function extractLegDayOffset(timeSeg: string): number {
  const s = String(timeSeg || '').trim();
  if (!s) return 0;
  const explicit = /\(\+(\d+)\)|(?<![0-9:])\+(\d+)\b/.exec(s);
  if (explicit) {
    const v = parseInt(explicit[1] || explicit[2] || '0', 10);
    if (v >= 0 && v <= 7) return v;
  }
  const matches = Array.from(s.matchAll(/(\d{1,2})[:：](\d{2})/g));
  if (matches.length >= 2) {
    const dM = parseInt(matches[0][1], 10) * 60 + parseInt(matches[0][2], 10);
    const aM = parseInt(matches[matches.length - 1][1], 10) * 60 + parseInt(matches[matches.length - 1][2], 10);
    if (aM < dM) return 1;
  }
  return 0;
}

const SELF_TRAVEL_RE = /^(自理|自驾|自行前往|自行到达|自行返程|自行返回|自行安排|自行打车|包车|拼车|顺风车|大巴|长途车|客车|汽车|班车|当地|本地|同城|市内|不用接|无需接|不用送|无需送|免接送|打车|地铁)/;
function isSelfTravelCode(rawNo: string): boolean {
  return SELF_TRAVEL_RE.test(String(rawNo || '').trim());
}

function resolvePrimaryTransferLeg(
  tr: {
    direction?: string;
    trip_date?: string;
    transport_no?: string;
    trip_time?: string;
    eta?: string;
    route?: string;
    terminal?: string;
    remark?: string;
    legs?: Array<{ code?: string; date?: string; is_primary?: boolean }>;
  },
  fallbackDir: 'arrival' | 'departure',
) {
  const direction: 'arrival' | 'departure' = tr?.direction === 'departure' ? 'departure' : fallbackDir;
  let day = String(tr?.trip_date || '').trim().slice(0, 10);
  const rawNo = String(tr?.transport_no || '').trim().toUpperCase();
  const legs = Array.isArray(tr?.legs) ? tr.legs : [];

  let code = rawNo;
  const rawSegs = rawNo ? rawNo.split(/[/、,，]+/).map((x) => x.trim()).filter(Boolean) : [];
  const legCodes = legs.map((lg) => String(lg?.code || '').trim().toUpperCase()).filter(Boolean);
  const legsAligned =
    legs.length > 0 &&
    rawSegs.length > 0 &&
    legCodes.length === rawSegs.length &&
    legCodes.every((c, idx) => c === rawSegs[idx]);
  if (legsAligned) {
    const prim = legs.find((lg) => lg?.is_primary) || (direction === 'departure' ? legs[0] : legs[legs.length - 1]);
    if (prim?.code) code = String(prim.code).trim().toUpperCase();
    if (prim?.date) day = String(prim.date).trim().slice(0, 10);
  } else if (rawSegs.length > 1) {
    code = direction === 'departure' ? rawSegs[0] : rawSegs[rawSegs.length - 1];
  }

  const rawTime = String(tr?.trip_time || tr?.eta || '').trim();
  let effTime = '';
  if (rawTime) {
    const tSegs = rawTime.split(/[/；;]+/).map((x) => x.trim()).filter(Boolean);
    const pickSeg = tSegs.length ? (direction === 'departure' ? tSegs[0] : tSegs[tSegs.length - 1]) : rawTime;
    const matches = Array.from(pickSeg.matchAll(/(\d{1,2})[:：](\d{2})/g));
    if (matches.length > 0) {
      const m = direction === 'departure' ? matches[0] : matches[matches.length - 1];
      effTime = `${String(parseInt(m[1], 10)).padStart(2, '0')}:${m[2]}`;
    } else {
      effTime = pickSeg;
    }
    if (direction === 'arrival' && day) {
      const off = extractLegDayOffset(pickSeg);
      if (off > 0) day = addDaysIso(day, off);
    }
  }

  const route = String(tr?.route || '').trim();
  const term = String(tr?.terminal || '').trim();
  let station = '';
  if (route) {
    const rSegs = route.split(/[/；;]+/).map((x) => x.trim()).filter(Boolean);
    const pickR = rSegs.length ? (direction === 'departure' ? rSegs[0] : rSegs[rSegs.length - 1]) : route;
    const parts = pickR.split(/[-—–→>至到]+/).map((x) => x.trim()).filter(Boolean);
    if (parts.length >= 2) {
      station = (direction === 'departure' ? parts[0] : parts[parts.length - 1]).slice(0, 18);
    } else if (parts.length === 1) {
      station = parts[0].slice(0, 18);
    }
  }
  if (!station && term) station = term.slice(0, 18);
  const isSelfTravel = isSelfTravelCode(rawNo) || isSelfTravelCode(String(tr?.remark || ''));
  if (!station) {
    if (isSelfTravel) station = '自行安排';
    else if (/^(?:[GDCZK]\d+|[TVNYSL]\d{2,})/.test(code)) station = '高铁/火车站';
    else if (code) station = '机场';
    else station = '待定站点';
  }

  const isConnecting = legs.length > 1 || rawSegs.length > 1;
  const connectingRaw = isConnecting
    ? legs.length > 1
      ? legs.map((l) => String(l?.code || '').trim().toUpperCase()).filter(Boolean).join(' → ')
      : rawSegs.join(' → ')
    : '';
  return { day, direction, code: code || '未填车次', effTime, station, isSelfTravel, isConnecting, connectingRaw };
}

function buildAllBlocks(board: LogisticsBoard | undefined): {
  days: DaySummary[];
  allBlocks: TransferBlock[];
  rankedStations: string[];
  missingArr: GuestRecord[];
  missingDep: GuestRecord[];
} {
  if (!board) return { days: [], allBlocks: [], rankedStations: [], missingArr: [], missingDep: [] };
  const guests = (board.guests || []).filter(
    (g) => g.guest_id && (!g.status || g.status === 'active') && g.attendance_status !== 'cancelled',
  );
  const trips = board.trips || [];
  const plans = (board.transfer_plans || {}) as Record<string, TransferPlan>;

  const arrTripMap = new Map<string, (typeof trips)[number]>();
  const depTripMap = new Map<string, (typeof trips)[number]>();
  for (const tr of trips) {
    if (!tr.guest_id) continue;
    if (tr.direction === 'departure') depTripMap.set(tr.guest_id, tr);
    else arrTripMap.set(tr.guest_id, tr);
  }

  const blockMap = new Map<string, TransferBlock>();
  const stationCount = new Map<string, number>();
  const missingArr: GuestRecord[] = [];
  const missingDep: GuestRecord[] = [];

  for (const dir of ['arrival', 'departure'] as const) {
    const tMap = dir === 'departure' ? depTripMap : arrTripMap;
    for (const g of guests) {
      const tr = tMap.get(g.guest_id);
      const rawDate = String(tr?.trip_date || (dir === 'departure' ? g.dep_date : g.arr_date) || '').trim();
      const rawCode = String(tr?.transport_no || (dir === 'departure' ? g.dep_flight : g.arr_flight) || '').trim();
      const leg = resolvePrimaryTransferLeg(
        {
          direction: dir,
          trip_date: rawDate,
          transport_no: rawCode,
          trip_time: tr?.trip_time || tr?.eta || (dir === 'departure' ? g.dep_time : g.arr_time) || '',
          route: tr?.route || (dir === 'departure' ? g.dep_route : g.arr_route) || '',
          terminal: tr?.terminal || '',
          remark: tr?.remark || '',
          legs: (tr as unknown as { legs?: Array<{ code?: string; date?: string; is_primary?: boolean }> })?.legs,
        },
        dir,
      );

      if (leg.isSelfTravel) continue;
      if (!leg.day || !rawCode) {
        if (dir === 'arrival') missingArr.push(g);
        else missingDep.push(g);
        continue;
      }

      // 与 v1 / dashboard_details.py 完全对齐的 4 段式 blockId
      let blockId = `${leg.day}|${leg.direction}|${leg.station}|${leg.code}`;
      let matchedPlan = plans[blockId];
      if (!matchedPlan) {
        const cands = Object.keys(plans).filter((k) => {
          const ps = k.split('|');
          return ps.length === 4 && ps[0] === leg.day && ps[1] === leg.direction && ps[3] === leg.code;
        });
        if (cands.length === 1) {
          blockId = cands[0];
          matchedPlan = plans[cands[0]];
        }
      }

      stationCount.set(leg.station, (stationCount.get(leg.station) || 0) + 1);
      if (!blockMap.has(blockId)) {
        blockMap.set(blockId, {
          blockId,
          date: leg.day,
          direction: dir,
          code: leg.code,
          time: leg.effTime,
          station: leg.station,
          guests: [],
          guestConnecting: {},
          plan: matchedPlan,
        });
      }
      const blk = blockMap.get(blockId)!;
      if (!blk.time && leg.effTime) blk.time = leg.effTime;
      blk.guests.push(g);
      if (leg.isConnecting && leg.connectingRaw) blk.guestConnecting[g.guest_id] = leg.connectingRaw;
    }
  }

  const allBlocks = Array.from(blockMap.values()).sort((a, b) =>
    `${a.date}_${a.time}_${a.code}`.localeCompare(`${b.date}_${b.time}_${b.code}`),
  );

  const dayMap = new Map<string, DaySummary>();
  for (const b of allBlocks) {
    if (!dayMap.has(b.date)) {
      dayMap.set(b.date, {
        day: b.date,
        short: fmtShortDay(b.date),
        weekday: fmtWeekday(b.date),
        arrBlocks: [],
        depBlocks: [],
        arrTotal: 0,
        depTotal: 0,
      });
    }
    const d = dayMap.get(b.date)!;
    if (b.direction === 'arrival') {
      d.arrBlocks.push(b);
      d.arrTotal += b.guests.length;
    } else {
      d.depBlocks.push(b);
      d.depTotal += b.guests.length;
    }
  }

  const days = Array.from(dayMap.values()).sort((a, b) => a.day.localeCompare(b.day));
  const rankedStations = Array.from(stationCount.entries())
    .sort((a, b) => b[1] - a[1])
    .slice(0, 4)
    .map(([s]) => s);

  return { days, allBlocks, rankedStations, missingArr, missingDep };
}

export function TransfersView({
  projectId,
  session,
  initialFilter,
  onUiContextChange,
}: {
  projectId: string;
  session: AuthSession;
  initialFilter?: 'all' | 'arrival' | 'departure' | 'conflict';
  onUiContextChange?: (ctx: string) => void;
}) {
  const qc = useQueryClient();
  const { toast } = useToast();

  const [viewMode, setViewMode] = React.useState<'overview' | 'dispatch'>('overview');
  const [selectedDay, setSelectedDay] = React.useState('');
  const [dayFilter, setDayFilter] = React.useState('');
  const [listFilter, setListFilter] = React.useState<'all' | 'arrival' | 'departure' | 'conflict'>(initialFilter || 'all');

  React.useEffect(() => {
    if (initialFilter) {
      setListFilter(initialFilter);
      setDayFilter('');
    }
  }, [initialFilter]);
  const [selectedBlockId, setSelectedBlockId] = React.useState('');
  const [search, setSearch] = React.useState('');
  const [scatterOpen, setScatterOpen] = React.useState(false);

  const [fleetOpen, setFleetOpen] = React.useState(false);
  const [missingOpen, setMissingOpen] = React.useState(false);
  const [importOpen, setImportOpen] = React.useState(false);

  // Inspector / 派车编辑草稿
  const inspectorRef = React.useRef<HTMLDivElement | null>(null);
  const [planMode, setPlanMode] = React.useState<'bus' | 'car' | 'self' | 'host'>('bus');
  const [planBusIds, setPlanBusIds] = React.useState<string[]>([]);
  const [planDepartTime, setPlanDepartTime] = React.useState('');
  const [planLeader, setPlanLeader] = React.useState('');
  const [planDriver, setPlanDriver] = React.useState('');
  const [planNote, setPlanNote] = React.useState('');
  const [saving, setSaving] = React.useState(false);

  // 车队表单
  const [vehName, setVehName] = React.useState('');
  const [vehSeats, setVehSeats] = React.useState('45');
  const [vehPlate, setVehPlate] = React.useState('');
  const [vehDriver, setVehDriver] = React.useState('');

  const canEdit = React.useMemo(() => {
    if (session.is_admin && !session.account?.allowed_hotels?.length) return true;
    const actions = session.capabilities?.actions || [];
    return actions.includes('transfers.edit') || session.account?.permissions?.transfers === 'edit';
  }, [session]);

  const boardQuery = useQuery({
    queryKey: ['logistics-board', projectId],
    queryFn: () => getLogisticsBoard(projectId),
    staleTime: 15_000,
  });

  const dashQuery = useQuery({
    queryKey: ['project-dashboard', projectId],
    queryFn: () => getProjectDashboard(projectId),
    staleTime: 20_000,
  });

  const fleet = React.useMemo(() => boardQuery.data?.transfer_fleet || [], [boardQuery.data]);
  const fleetMap = React.useMemo(() => new Map(fleet.map((v) => [v.id, v])), [fleet]);
  const guestOverrides = React.useMemo(
    () => (boardQuery.data?.transfer_guest_overrides || {}) as Record<string, { mode?: string; note?: string }>,
    [boardQuery.data],
  );
  const getGuestOverride = React.useCallback(
    (blockId: string, guestId: string) => guestOverrides[`${blockId}::${guestId}`] || null,
    [guestOverrides],
  );
  const getBlockRiders = React.useCallback(
    (b: TransferBlock) =>
      b.guests.filter((g) => {
        const ovMode = getGuestOverride(b.blockId, g.guest_id)?.mode;
        return ovMode !== 'self' && ovMode !== 'host' && ovMode !== 'car';
      }),
    [getGuestOverride],
  );

  const model = React.useMemo(() => buildAllBlocks(boardQuery.data), [boardQuery.data]);

  React.useEffect(() => {
    if (!selectedDay && model.days.length > 0) {
      setSelectedDay(model.days[0].day);
    }
  }, [model.days, selectedDay]);

  React.useEffect(() => {
    if (model.allBlocks.length > 0 && (!selectedBlockId || !model.allBlocks.some((b) => b.blockId === selectedBlockId))) {
      setSelectedBlockId(model.allBlocks[0].blockId);
      setSelectedDay(model.allBlocks[0].date);
    }
  }, [model.allBlocks, selectedBlockId]);

  const selectedBlock = React.useMemo(
    () => model.allBlocks.find((b) => b.blockId === selectedBlockId) || null,
    [model.allBlocks, selectedBlockId],
  );

  // Sync inspector draft when selectedBlock changes
  React.useEffect(() => {
    if (!selectedBlock) return;
    setPlanMode((selectedBlock.plan?.mode as 'bus' | 'car' | 'self' | 'host') || 'bus');
    setPlanBusIds(selectedBlock.plan?.bus_ids || []);
    setPlanDepartTime(selectedBlock.plan?.depart_time || '');
    setPlanLeader(selectedBlock.plan?.leader || '');
    setPlanDriver((selectedBlock.plan as unknown as Record<string, string> | undefined)?.custom_vehicle || selectedBlock.plan?.driver || '');
    setPlanNote(selectedBlock.plan?.note || '');
  }, [selectedBlock]);

  const isBlockPlanned = React.useCallback(
    (b: TransferBlock) =>
      Boolean(b.plan && ((b.plan.bus_ids && b.plan.bus_ids.length > 0) || b.plan.mode === 'self' || b.plan.mode === 'car' || b.plan.mode === 'host' || b.plan.leader || (b.plan as unknown as Record<string, string>)?.custom_vehicle)),
    [],
  );

  const stats = React.useMemo(() => {
    const totalArr = model.days.reduce((s, d) => s + d.arrTotal, 0);
    const totalDep = model.days.reduce((s, d) => s + d.depTotal, 0);
    const totalBlocks = model.allBlocks.length;
    let assignedBlocks = 0;
    let overcapBlocks = 0;
    for (const b of model.allBlocks) {
      if (isBlockPlanned(b)) assignedBlocks += 1;
      if (b.plan?.bus_ids?.length) {
        const cap = b.plan.bus_ids.reduce((s, id) => s + Number(fleetMap.get(id)?.seats || 0), 0);
        if (cap > 0 && b.guests.length > cap) overcapBlocks += 1;
      }
    }
    return { totalArr, totalDep, totalBlocks, assignedBlocks, overcapBlocks };
  }, [model, isBlockPlanned, fleetMap]);

  const filteredDispatchBlocks = React.useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return model.allBlocks;
    return model.allBlocks.filter(
      (b) =>
        b.code.toLowerCase().includes(q) ||
        b.date.includes(q) ||
        b.station.toLowerCase().includes(q) ||
        (b.plan?.leader || '').toLowerCase().includes(q) ||
        ((b.plan as unknown as Record<string, string> | undefined)?.custom_vehicle || b.plan?.driver || '').toLowerCase().includes(q) ||
        b.guests.some((g) => g.name.toLowerCase().includes(q) || (g.dept || '').toLowerCase().includes(q)),
    );
  }, [model.allBlocks, search]);

  const scatterRows = React.useMemo(() => {
    const out: Array<{
      id: string;
      name: string;
      dept: string;
      dirLabel: string;
      date: string;
      flight: string;
      time: string;
      bus: string;
      leader: string;
      mode: string;
    }> = [];
    for (const b of model.allBlocks) {
      const busText = (b.plan?.bus_ids || []).map((id) => fleetMap.get(id)?.name || id).join('、') || '-';
      const modeText = b.plan?.mode === 'car' ? '专车' : b.plan?.mode === 'self' ? '自理' : '大巴';
      for (const g of b.guests) {
        out.push({
          id: `${b.blockId}_${g.guest_id}`,
          name: g.name,
          dept: String(g.dept || g.department || ''),
          dirLabel: b.direction === 'departure' ? '送机' : '接机',
          date: b.date,
          flight: b.code,
          time: b.time,
          bus: busText,
          leader: b.plan?.leader || '-',
          mode: modeText,
        });
      }
    }
    return out;
  }, [model.allBlocks, fleetMap]);

  const scatterCols = React.useMemo<GridColumnMeta<(typeof scatterRows)[number]>[]>(
    () => [
      { key: 'name', label: '姓名', width: 95, getValue: (r) => r.name },
      { key: 'dept', label: '部门/单位', width: 120, getValue: (r) => r.dept },
      { key: 'dirLabel', label: '方向', width: 65, getValue: (r) => r.dirLabel },
      { key: 'date', label: '日期', width: 100, tabular: true, getValue: (r) => r.date },
      { key: 'flight', label: '航班/车次', width: 105, tabular: true, getValue: (r) => r.flight },
      { key: 'time', label: '时刻', width: 85, tabular: true, getValue: (r) => r.time },
      { key: 'mode', label: '方式', width: 70, getValue: (r) => r.mode },
      { key: 'bus', label: '指派车辆', width: 145, getValue: (r) => r.bus },
      { key: 'leader', label: '负责人', width: 95, getValue: (r) => r.leader },
    ],
    [],
  );

  React.useEffect(() => {
    if (!onUiContextChange) return;
    onUiContextChange(
      [
        `当前页面：接送排车（${viewMode === 'overview' ? '调度总览' : '车次排班'}）`,
        `接机 +${stats.totalArr} 人次，送机 -${stats.totalDep} 人次，已排 ${stats.assignedBlocks}/${stats.totalBlocks} 批，车队 ${fleet.length} 台`,
      ].join('\n'),
    );
  }, [onUiContextChange, viewMode, selectedDay, stats, fleet.length]);

  const handleSavePlan = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (!selectedBlock || saving) return;
    setSaving(true);
    const boardKey = ['logistics-board', projectId];
    const prevBoard = qc.getQueryData<LogisticsBoard>(boardKey);
    const nextPlan: TransferPlan = {
      block_id: selectedBlock.blockId,
      mode: planMode,
      bus_ids: planMode === 'bus' ? planBusIds : [],
      driver: planDriver.trim(),
      depart_time: planDepartTime.trim(),
      leader: planLeader.trim(),
      note: planNote.trim(),
    };
    if (prevBoard) {
      qc.setQueryData<LogisticsBoard>(boardKey, {
        ...prevBoard,
        transfer_plans: {
          ...(prevBoard.transfer_plans || {}),
          [selectedBlock.blockId]: nextPlan,
        },
      });
    }
    try {
      await logisticsTransferAction(projectId, 'save_block_plan', {
        block_id: selectedBlock.blockId,
        mode: planMode,
        bus_ids: planMode === 'bus' ? planBusIds : [],
        custom_vehicle: planDriver.trim(),
        depart_time: planDepartTime.trim(),
        leader: planLeader.trim(),
        note: planNote.trim(),
      });
      toast('派车方案已保存', 'success');
      qc.invalidateQueries({ queryKey: boardKey });
      qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
    } catch (err) {
      if (prevBoard) qc.setQueryData(boardKey, prevBoard);
      toast(err instanceof Error ? err.message : '保存失败', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleClearPlan = async () => {
    if (!selectedBlock || saving) return;
    setSaving(true);
    const boardKey = ['logistics-board', projectId];
    const prevBoard = qc.getQueryData<LogisticsBoard>(boardKey);
    const prevForm = { planMode, planBusIds, planDepartTime, planLeader, planDriver, planNote };
    setPlanMode('bus');
    setPlanBusIds([]);
    setPlanDepartTime('');
    setPlanLeader('');
    setPlanDriver('');
    setPlanNote('');
    if (prevBoard) {
      const nextPlans = { ...(prevBoard.transfer_plans || {}) };
      delete nextPlans[selectedBlock.blockId];
      qc.setQueryData<LogisticsBoard>(boardKey, {
        ...prevBoard,
        transfer_plans: nextPlans,
      });
    }
    try {
      await logisticsTransferAction(projectId, 'save_block_plan', {
        block_id: selectedBlock.blockId,
        clear: true,
      });
      toast('已清除该批次排车', 'success');
      qc.invalidateQueries({ queryKey: boardKey });
      qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
    } catch (err) {
      if (prevBoard) qc.setQueryData(boardKey, prevBoard);
      setPlanMode(prevForm.planMode);
      setPlanBusIds(prevForm.planBusIds);
      setPlanDepartTime(prevForm.planDepartTime);
      setPlanLeader(prevForm.planLeader);
      setPlanDriver(prevForm.planDriver);
      setPlanNote(prevForm.planNote);
      toast(err instanceof Error ? err.message : '清除失败', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleAddVehicle = async (e: React.FormEvent) => {
    e.preventDefault();
    const nameTrim = vehName.trim();
    if (!nameTrim) return;
    const seatsNum = Math.max(1, Number(vehSeats) || 45);
    const plateTrim = vehPlate.trim();
    const driverTrim = vehDriver.trim();
    const boardKey = ['logistics-board', projectId];
    const prevBoard = qc.getQueryData<LogisticsBoard>(boardKey);
    if (prevBoard) {
      qc.setQueryData<LogisticsBoard>(boardKey, {
        ...prevBoard,
        transfer_fleet: [
          ...(prevBoard.transfer_fleet || []),
          { id: `tmp_veh_${Date.now()}`, name: nameTrim, seats: seatsNum, plate: plateTrim, driver: driverTrim },
        ],
      });
    }
    setVehName('');
    setVehPlate('');
    setVehDriver('');
    try {
      await logisticsTransferAction(projectId, 'add_vehicle', {
        name: nameTrim,
        seats: seatsNum,
        plate: plateTrim,
        driver: driverTrim,
      });
      toast('已添加车辆', 'success');
      qc.invalidateQueries({ queryKey: boardKey });
    } catch (err) {
      if (prevBoard) qc.setQueryData(boardKey, prevBoard);
      setVehName(nameTrim);
      setVehPlate(plateTrim);
      setVehDriver(driverTrim);
      toast(err instanceof Error ? err.message : '添加车辆失败', 'error');
    }
  };

  const handleDeleteVehicle = async (vid: string) => {
    const usedCnt = model.allBlocks.filter((b) => (b.plan?.bus_ids || []).includes(vid)).length;
    const vName = fleetMap.get(vid)?.name || vid;
    const tip = usedCnt > 0 ? `车辆「${vName}」当前已关联 ${usedCnt} 个接送批次，确认删除？` : `确认删除车辆「${vName}」？`;
    if (!window.confirm(tip)) return;
    const boardKey = ['logistics-board', projectId];
    const prevBoard = qc.getQueryData<LogisticsBoard>(boardKey);
    if (prevBoard) {
      const nextPlans: Record<string, TransferPlan> = {};
      for (const [k, p] of Object.entries((prevBoard.transfer_plans || {}) as Record<string, TransferPlan>)) {
        nextPlans[k] = { ...p, bus_ids: (p.bus_ids || []).filter((id) => id !== vid) };
      }
      qc.setQueryData<LogisticsBoard>(boardKey, {
        ...prevBoard,
        transfer_fleet: (prevBoard.transfer_fleet || []).filter((v) => v.id !== vid),
        transfer_plans: nextPlans,
      });
    }
    try {
      await logisticsTransferAction(projectId, 'delete_vehicle', { id: vid });
      toast('已删除车辆', 'success');
      qc.invalidateQueries({ queryKey: boardKey });
    } catch (err) {
      if (prevBoard) qc.setQueryData(boardKey, prevBoard);
      toast(err instanceof Error ? err.message : '删除失败', 'error');
    }
  };

  const copyBlockWechat = async (b: TransferBlock) => {
    const busNames = (b.plan?.bus_ids || []).map((id) => {
      const v = fleetMap.get(id);
      return v ? `${v.name}${v.plate ? `(${v.plate})` : ''}` : id;
    });
    const riders = getBlockRiders(b);
    const customVeh = (b.plan as unknown as Record<string, string> | undefined)?.custom_vehicle || b.plan?.driver || '';
    const modeLabel =
      b.plan?.mode === 'car'
        ? '专车'
        : b.plan?.mode === 'host'
          ? '交由邀请人'
          : b.plan?.mode === 'self'
            ? '自理'
            : '待分配';
    const dirTxt = b.direction === 'departure' ? '送机/送站' : '接机/接站';
    const overrideNotes = b.guests
      .map((g) => {
        const ov = getGuestOverride(b.blockId, g.guest_id);
        if (!ov?.mode || ov.mode === 'follow') return '';
        const lbl = ov.mode === 'self' ? '自理' : ov.mode === 'host' ? `邀请人(${g.inviter || '待补'})` : ov.mode === 'car' ? '专车' : ov.mode;
        return `${g.name}[${lbl}]`;
      })
      .filter(Boolean);
    const text = [
      `【${dirTxt}派车单】${b.date} ${b.code} ${b.time}`,
      `站点：${b.station} · 乘车 ${riders.length} 人（总 ${b.guests.length} 人）`,
      `车辆：${busNames.length ? busNames.join('、') : customVeh || modeLabel}`,
      b.plan?.depart_time ? `发车时间：${b.plan.depart_time}` : '',
      b.plan?.leader ? `接送负责人：${b.plan.leader}` : '',
      customVeh ? `司机/车辆：${customVeh}` : '',
      `乘车人：${riders.map((g) => g.name).join('、') || '无（已全员例外安排）'}`,
      overrideNotes.length ? `例外安排：${overrideNotes.join('、')}` : '',
      b.plan?.note ? `备注：${b.plan.note}` : '',
    ]
      .filter(Boolean)
      .join('\n');
    const ok = await copyToClipboard(text);
    if (ok) toast('已复制该批次微信派车单', 'success');
  };

  const handleCopyAllWechat = async () => {
    const lines = ['【接送排车汇总单】'];
    for (const b of model.allBlocks) {
      const riders = getBlockRiders(b);
      const busNames = (b.plan?.bus_ids || []).map((id) => fleetMap.get(id)?.name || id);
      const customVeh = (b.plan as unknown as Record<string, string> | undefined)?.custom_vehicle || b.plan?.driver || '';
      const dirTxt = b.direction === 'departure' ? '送' : '接';
      const vehTxt = busNames.join('、') || customVeh || (b.plan?.mode === 'host' ? '邀请人' : b.plan?.mode === 'car' ? '专车' : b.plan?.mode === 'self' ? '自理' : '待定');
      lines.push(
        `\n[${dirTxt}] ${b.date} ${b.code} (${b.time || '-'}) · 乘车${riders.length}/${b.guests.length}人 · 车：${vehTxt}${b.plan?.leader ? ` · 带队：${b.plan.leader}` : ''}`,
      );
      lines.push(`名单：${riders.map((g) => g.name).join('、') || '无'}`);
    }
    const ok = await copyToClipboard(lines.join('\n'));
    if (ok) toast('已复制全部微信派车单', 'success');
  };

  const selectBlockInOverview = (b: TransferBlock) => {
    setViewMode('overview');
    setSelectedDay(b.date);
    setSelectedBlockId(b.blockId);
    window.setTimeout(() => {
      inspectorRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }, 40);
  };

  const handleSetGuestOverride = async (blockId: string, guestId: string, mode: string) => {
    try {
      await logisticsTransferAction(projectId, 'set_guest_override', {
        block_id: blockId,
        guest_id: guestId,
        mode,
      });
      toast(mode === 'follow' ? '已恢复跟随本批次' : '已更新个人接送方式', 'success');
      qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
      qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
    } catch (err) {
      toast(err instanceof Error ? err.message : '更新失败', 'error');
    }
  };

  const handleStaffSelfBatch = async (b: TransferBlock) => {
    const staffGuests = b.guests.filter((g) => g.is_staff === 1 || g.is_staff === true);
    if (staffGuests.length === 0) return;
    try {
      await logisticsTransferAction(projectId, 'batch_guest_override', {
        items: staffGuests.map((g) => ({ block_id: b.blockId, guest_id: g.guest_id, mode: 'self' })),
      });
      toast(`已将本批次 ${staffGuests.length} 名工作人员设为自理`, 'success');
      qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
      qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
    } catch (err) {
      toast(err instanceof Error ? err.message : '批量设置失败', 'error');
    }
  };

  // 单一真源：优先复用后端 dashboard_details.py 返回的冲突结果，保证态势总览与排车页 100% 一致
  const blockConflictMap = React.useMemo(() => {
    const map = new Map<string, { overcap: boolean; collision: boolean; label: string }>();
    const scatter = (dashQuery.data as unknown as {
      transfer_scatter_points?: Array<{
        id?: string;
        date?: string;
        direction?: string;
        code?: string;
        status?: string;
        overcapacity?: boolean;
        schedule_conflict?: boolean;
      }>;
    } | undefined)?.transfer_scatter_points;

    if (Array.isArray(scatter)) {
      const cfPoints = scatter.filter((p) => p.status === 'conflict');
      for (const b of model.allBlocks) {
        const hit = cfPoints.find(
          (p) =>
            p.id === b.blockId ||
            (p.date === b.date && p.direction === b.direction && p.code === b.code),
        );
        if (hit) {
          const overcap = Boolean(hit.overcapacity);
          const collision = Boolean(hit.schedule_conflict);
          const label = [overcap ? '超载' : '', collision ? '时段冲突' : ''].filter(Boolean).join(' / ') || '冲突';
          map.set(b.blockId, { overcap, collision, label });
        }
      }
      return map;
    }

    // 兜底（总览尚未返回时）：与后端同口径（同日期+同方向+同航班视为同批次合算，不自撞）
    const parseMin = (t?: string): number | null => {
      const m = String(t || '').match(/(\d{1,2})[:：](\d{2})/);
      if (!m) return null;
      return parseInt(m[1], 10) * 60 + parseInt(m[2], 10);
    };
    for (const b of model.allBlocks) {
      const busIds = b.plan?.bus_ids || [];
      if (busIds.length === 0) continue;
      const seats = busIds.reduce((acc, id) => acc + Number(fleetMap.get(id)?.seats || 0), 0);
      let pooled = b.guests.length;
      let collision = false;
      const aMin = parseMin(b.plan?.depart_time || b.time);
      for (const other of model.allBlocks) {
        if (other.blockId === b.blockId || other.date !== b.date) continue;
        const oBus = other.plan?.bus_ids || [];
        if (!oBus.some((id) => busIds.includes(id))) continue;
        const zMin = parseMin(other.plan?.depart_time || other.time);
        if (aMin === null || zMin === null || Math.abs(aMin - zMin) <= 90) {
          const sameFlight = b.code !== '' && b.code !== '未填车次' && other.code === b.code;
          if (other.direction === b.direction && (other.station === b.station || sameFlight)) {
            pooled += other.guests.length;
          } else {
            collision = true;
          }
        }
      }
      const overcap = seats > 0 && pooled > seats;
      if (overcap || collision) {
        const label = [overcap ? '超载' : '', collision ? '时段冲突' : ''].filter(Boolean).join(' / ');
        map.set(b.blockId, { overcap, collision, label });
      }
    }
    return map;
  }, [dashQuery.data, model.allBlocks, fleetMap]);

  const conflictBlocksCount = blockConflictMap.size;


  // 切到冲突筛选时自动选中第一条冲突批次
  React.useEffect(() => {
    if (listFilter === 'conflict' && (!selectedBlockId || !blockConflictMap.has(selectedBlockId))) {
      const firstCf = model.allBlocks.find((b) => blockConflictMap.has(b.blockId));
      if (firstCf) {
        setSelectedBlockId(firstCf.blockId);
        setSelectedDay(firstCf.date);
      }
    }
  }, [listFilter, selectedBlockId, blockConflictMap, model.allBlocks]);


  if (boardQuery.isLoading) {
    return (
      <div className="flex flex-1 items-center justify-center gap-2 text-[13px] text-[var(--text-tertiary)]">
        <Loader2 className="h-4 w-4 animate-spin" />
        <span>正在加载接送排车…</span>
      </div>
    );
  }

  const maxDirTotal = Math.max(1, ...model.days.map((d) => Math.max(d.arrTotal, d.depTotal)));
  const maxBlockGuests = Math.max(1, ...model.allBlocks.map((b) => b.guests.length));

  const overviewBlocks = model.allBlocks.filter((b) => {
    if (dayFilter && b.date !== dayFilter) return false;
    if (listFilter === 'arrival' && b.direction !== 'arrival') return false;
    if (listFilter === 'departure' && b.direction !== 'departure') return false;
    if (listFilter === 'conflict' && !blockConflictMap.has(b.blockId)) return false;
    return true;
  });

  const overviewGroupedDays = (() => {
    const map = new Map<string, { day: string; short: string; weekday: string; blocks: TransferBlock[] }>();
    for (const d of model.days) {
      if (dayFilter && d.day !== dayFilter) continue;
      map.set(d.day, { day: d.day, short: d.short, weekday: d.weekday, blocks: [] });
    }
    for (const b of overviewBlocks) {
      const entry = map.get(b.date);
      if (entry) entry.blocks.push(b);
    }
    return Array.from(map.values()).filter((g) => g.blocks.length > 0);
  })();

  const getStripeBg = (solid: string, soft: string) =>
    `repeating-linear-gradient(-45deg, ${solid}66, ${solid}66 3px, ${soft} 3px, ${soft} 7px)`;

  const selectedSeatsTotal = planBusIds.reduce((s, id) => s + Number(fleetMap.get(id)?.seats || 0), 0);
  const selectedRidersCount = selectedBlock ? getBlockRiders(selectedBlock).length : 0;
  const selectedOvercap = Boolean(selectedBlock && selectedSeatsTotal > 0 && selectedRidersCount > selectedSeatsTotal);

  return (
    <div className="animate-view-in flex min-h-0 flex-1 flex-col overflow-hidden bg-[var(--bg-canvas)]">
      {/* 顶部工具栏 */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] px-4 py-2">
        <div className="flex flex-wrap items-center gap-3">
          <UnderlineTabs
            value={viewMode}
            onChange={(v) => setViewMode(v as 'overview' | 'dispatch')}
            items={[
              { id: 'overview', label: '调度总览' },
              { id: 'dispatch', label: '车次排班' },
            ]}
          />

          {(model.missingArr.length > 0 || model.missingDep.length > 0) && (
            <>
              <span className="h-4 w-px bg-[var(--border-hairline)]" />
              <button
                type="button"
                onClick={() => setMissingOpen(true)}
                className="inline-flex h-6 items-center gap-1 rounded-full border border-[var(--status-amber)]/40 bg-[var(--status-amber-soft)] px-2.5 text-[11.5px] font-medium text-[var(--status-amber)] hover:brightness-110 transition-all cursor-pointer tabular-nums"
              >
                <AlertTriangle className="h-3 w-3" />
                <span>缺行程 · 去 {model.missingArr.length} / 返 {model.missingDep.length}</span>
              </button>
            </>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {viewMode === 'dispatch' && (
            <PillSearchInput value={search} onChange={setSearch} placeholder="搜车次 / 司机 / 乘车人…" className="w-[175px]" />
          )}

          <Button size="sm" variant="secondary" onClick={() => setFleetOpen(true)}>
            <Bus className="h-3.5 w-3.5" />
            <span className="tabular-nums">车辆 ({fleet.length})</span>
          </Button>

          <Button
            size="sm"
            variant={scatterOpen ? 'primary' : 'secondary'}
            onClick={() => setScatterOpen((v) => !v)}
          >
            <span className="tabular-nums">明细表 ({scatterRows.length})</span>
          </Button>

          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button size="icon" variant="ghost" title="派车单 / 导入 / 导出">
                <MoreHorizontal className="h-4 w-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-[168px]">
              <DropdownMenuItem onSelect={handleCopyAllWechat}>
                <Copy className="h-3.5 w-3.5 opacity-75" />
                <span>复制汇总派车单</span>
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              {canEdit && (
                <DropdownMenuItem onSelect={() => setImportOpen(true)}>
                  <Upload className="h-3.5 w-3.5 opacity-75" />
                  <span>导入</span>
                </DropdownMenuItem>
              )}
              <DropdownMenuItem onSelect={() => { window.location.href = exportLogisticsExcelUrl(projectId, 'transfers'); }}>
                  <Download className="h-3.5 w-3.5 opacity-75" />
                  <span>导出</span>
                </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>

      {/* 主滚动区 */}
      <div className="flex-1 overflow-y-auto p-4 space-y-4">
        {/* 紧凑四段式指标条（消除大卡片空洞） */}
        <div className="grid grid-cols-2 divide-y lg:grid-cols-4 lg:divide-y-0 lg:divide-x divide-[var(--border-hairline)] rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
          <div className="flex items-center justify-between gap-2 px-3.5 py-2">
            <span className="text-[11.5px] text-[var(--text-tertiary)]">↑ 接机总人次</span>
            <span className="text-[17px] font-semibold text-[var(--text-primary)] tabular-nums">+{stats.totalArr}</span>
          </div>
          <div className="flex items-center justify-between gap-2 px-3.5 py-2">
            <span className="text-[11.5px] text-[var(--text-tertiary)]">↓ 送机总人次</span>
            <span className="text-[17px] font-semibold text-[var(--text-primary)] tabular-nums">-{stats.totalDep}</span>
          </div>
          <div className="flex items-center justify-between gap-2 px-3.5 py-2">
            <span className="text-[11.5px] text-[var(--text-tertiary)]">批次排车进度</span>
            <span className="flex items-center gap-1.5 text-[17px] font-semibold text-[var(--text-primary)] tabular-nums">
              <span>{stats.assignedBlocks} / {stats.totalBlocks}</span>
              {stats.overcapBlocks > 0 && <Badge tone="red">超载 {stats.overcapBlocks}</Badge>}
            </span>
          </div>
          <div className="flex items-center justify-between gap-2 px-3.5 py-2">
            <span className="text-[11.5px] text-[var(--text-tertiary)]">缺行程待核查</span>
            <span className="text-[17px] font-semibold text-[var(--text-primary)] tabular-nums">
              {model.missingArr.length + model.missingDep.length}
            </span>
          </div>
        </div>

        {model.days.length === 0 ? (
          <div className="rounded-[12px] border border-dashed border-[var(--border-default)] py-20 text-center text-[13px] text-[var(--text-tertiary)]">
            暂无带日期的航班/车次数据。请先在「行程航班」导入或同步主表行程，系统将自动生成接送机调度视图。
          </div>
        ) : viewMode === 'overview' ? (
          /* ===== 方案 A：顶部全周期负荷概览条 + 左批次清单（内联比例条） / 右宽敞派车工作区 ===== */
          <div className="space-y-3.5">
            {/* 一、顶部全周期双轨负荷概览条（上轨接机天蓝 / 下轨送机暖橙，紧凑无冗余字样） */}
            <div className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3.5 py-2.5 space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-[12.5px] font-semibold text-[var(--text-primary)]">全周期负荷概览</span>
                  <span className="text-[11px] text-[var(--text-tertiary)]">
                    点击日期筛选 · 点击色段直达批次
                  </span>
                </div>
                <div className="flex flex-wrap items-center gap-2.5 text-[11px] text-[var(--text-secondary)]">
                  <span className="inline-flex items-center gap-1">
                    <i className="inline-block h-2 w-2.5 rounded-[2px] bg-[#0ea5e9]" />
                    接机
                  </span>
                  <span className="inline-flex items-center gap-1">
                    <i className="inline-block h-2 w-2.5 rounded-[2px] bg-[#f59e0b]" />
                    送机
                  </span>
                  <span className="inline-flex items-center gap-1 border-l border-[var(--border-hairline)] pl-2">
                    <i
                      className="inline-block h-2 w-3 rounded-[2px] border border-[#0ea5e9]/75"
                      style={{
                        background:
                          'repeating-linear-gradient(-45deg, rgba(14,165,233,0.45), rgba(14,165,233,0.45) 2.5px, rgba(14,165,233,0.12) 2.5px, rgba(14,165,233,0.12) 5px)',
                      }}
                    />
                    待排车（实色=已排）
                  </span>
                  {dayFilter && (
                    <button
                      type="button"
                      onClick={() => setDayFilter('')}
                      className="rounded-full border border-[var(--accent)]/40 bg-[var(--accent-soft)] px-2 py-0.5 text-[11px] font-medium text-[var(--accent)] hover:brightness-110 cursor-pointer"
                    >
                      显示全部日期
                    </button>
                  )}
                </div>
              </div>

              <div className="grid gap-1.5 grid-cols-[repeat(auto-fit,minmax(108px,1fr))]">
                {model.days.map((d) => {
                  const dayBlocks = [...d.arrBlocks, ...d.depBlocks];
                  const plannedCnt = dayBlocks.filter((b) => isBlockPlanned(b)).length;
                  const isAct = dayFilter === d.day;
                  const arrPct = d.arrTotal > 0 ? Math.max(12, Math.round((d.arrTotal / maxDirTotal) * 100)) : 0;
                  const depPct = d.depTotal > 0 ? Math.max(12, Math.round((d.depTotal / maxDirTotal) * 100)) : 0;
                  return (
                    <div
                      key={d.day}
                      role="button"
                      tabIndex={0}
                      onClick={() => {
                        if (isAct) {
                          setDayFilter('');
                        } else {
                          setDayFilter(d.day);
                          setSelectedDay(d.day);
                          if (dayBlocks[0]) setSelectedBlockId(dayBlocks[0].blockId);
                        }
                      }}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault();
                          if (isAct) setDayFilter('');
                          else {
                            setDayFilter(d.day);
                            setSelectedDay(d.day);
                            if (dayBlocks[0]) setSelectedBlockId(dayBlocks[0].blockId);
                          }
                        }
                      }}
                      className={cn(
                        'flex flex-col gap-1.5 rounded-[8px] border px-2.5 py-1.5 text-left transition-all cursor-pointer select-none',
                        isAct
                          ? 'border-[var(--accent)] bg-[var(--accent-soft)]/45 ring-1 ring-[var(--accent)]/35'
                          : 'border-[var(--border-hairline)] bg-[var(--bg-subtle)]/70 hover:border-[var(--border-default)] hover:bg-[var(--bg-hover)]',
                      )}
                    >
                      <div className="flex items-baseline justify-between gap-1 tabular-nums">
                        <span className="text-[11.5px] font-semibold text-[var(--text-primary)]">
                          {d.short}
                          <span className="ml-1 text-[10px] font-normal text-[var(--text-tertiary)]">{d.weekday}</span>
                        </span>
                        <span className="flex items-center gap-1 text-[10.5px] font-semibold">
                          {d.arrTotal > 0 && <span className="text-sky-600 dark:text-sky-400">+{d.arrTotal}</span>}
                          {d.depTotal > 0 && <span className="text-amber-600 dark:text-amber-400">-{d.depTotal}</span>}
                        </span>
                      </div>

                      {/* 紧贴双轨：上轨接机(蓝) + 下轨送机(橙)，无文字噪点 */}
                      <div className="flex flex-col gap-[3px]">
                        {/* 上轨：接机 */}
                        <div className="h-[7px] w-full overflow-hidden rounded-[2px] bg-[var(--bg-hover)]/80">
                          {arrPct > 0 && (
                            <div className="flex h-full gap-[1.5px]" style={{ width: `${arrPct}%` }}>
                              {d.arrBlocks.map((b) => {
                                const planned = isBlockPlanned(b);
                                const isSel = selectedBlock?.blockId === b.blockId;
                                const col = DIR_COLORS.arrival;
                                return (
                                  <span
                                    key={b.blockId}
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      selectBlockInOverview(b);
                                    }}
                                    title={`接机 ${b.code} ${b.time || ''} · ${b.station} · ${b.guests.length}人（${planned ? '已排车' : '待排车'}）`}
                                    style={{
                                      flexGrow: Math.max(1, b.guests.length),
                                      background: planned ? col.solid : getStripeBg(col.solid, col.soft),
                                      borderColor: planned ? 'transparent' : col.border,
                                    }}
                                    className={cn(
                                      'h-full rounded-[1.5px] transition-opacity hover:opacity-85',
                                      !planned && 'border',
                                      isSel && 'ring-1 ring-white/90',
                                    )}
                                  />
                                );
                              })}
                            </div>
                          )}
                        </div>

                        {/* 下轨：送机 */}
                        <div className="h-[7px] w-full overflow-hidden rounded-[2px] bg-[var(--bg-hover)]/80">
                          {depPct > 0 && (
                            <div className="flex h-full gap-[1.5px]" style={{ width: `${depPct}%` }}>
                              {d.depBlocks.map((b) => {
                                const planned = isBlockPlanned(b);
                                const isSel = selectedBlock?.blockId === b.blockId;
                                const col = DIR_COLORS.departure;
                                return (
                                  <span
                                    key={b.blockId}
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      selectBlockInOverview(b);
                                    }}
                                    title={`送机 ${b.code} ${b.time || ''} · ${b.station} · ${b.guests.length}人（${planned ? '已排车' : '待排车'}）`}
                                    style={{
                                      flexGrow: Math.max(1, b.guests.length),
                                      background: planned ? col.solid : getStripeBg(col.solid, col.soft),
                                      borderColor: planned ? 'transparent' : col.border,
                                    }}
                                    className={cn(
                                      'h-full rounded-[1.5px] transition-opacity hover:opacity-85',
                                      !planned && 'border',
                                      isSel && 'ring-1 ring-white/90',
                                    )}
                                  />
                                );
                              })}
                            </div>
                          )}
                        </div>
                      </div>

                      <div className="flex items-center justify-between text-[10px] text-[var(--text-tertiary)] tabular-nums">
                        <span>{dayBlocks.length} 批</span>
                        <span className={plannedCnt === dayBlocks.length && dayBlocks.length > 0 ? 'text-emerald-600 dark:text-emerald-400 font-medium' : ''}>
                          已排 {plannedCnt}/{dayBlocks.length}
                        </span>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>

            {/* 二、主调度双栏：左 45% 批次清单（卡片底色区分接/送） + 右 55% 宽敞派车工作区 */}
            <div className="grid grid-cols-1 gap-3.5 md:grid-cols-[minmax(320px,0.92fr)_minmax(0,1.08fr)] items-start">
              {/* 左侧：按日分组批次清单 */}
              <div className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] overflow-hidden flex flex-col">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] bg-[var(--bg-subtle)]/50 px-3 py-2">
                  <SegmentedPills
                    value={listFilter}
                    onChange={(v) => setListFilter(v as 'all' | 'arrival' | 'departure' | 'conflict')}
                    items={[
                      { id: 'all', label: '全部' },
                      { id: 'arrival', label: '接机' },
                      { id: 'departure', label: '送机' },
                      { id: 'conflict', label: '冲突', count: conflictBlocksCount > 0 ? conflictBlocksCount : undefined },
                    ]}
                  />
                  <span className="text-[11px] text-[var(--text-tertiary)] tabular-nums">
                    {overviewBlocks.length} 批
                  </span>
                </div>

                <div className="max-h-[calc(100vh-305px)] min-h-[380px] overflow-y-auto divide-y divide-[var(--border-hairline)]">
                  {overviewGroupedDays.length === 0 ? (
                    <div className="py-14 text-center text-[12.5px] text-[var(--text-tertiary)]">
                      当前筛选条件下无接送批次
                    </div>
                  ) : (
                    overviewGroupedDays.map((grp) => (
                      <div key={grp.day} className="p-2.5 space-y-1.5">
                        <div className="flex items-center justify-between px-1 text-[11px] font-semibold text-[var(--text-tertiary)] tabular-nums">
                          <span>
                            {grp.short} {grp.weekday}
                          </span>
                          <span>{grp.blocks.length} 批</span>
                        </div>

                        <div className="space-y-1.5">
                          {grp.blocks.map((b) => {
                            const isDep = b.direction === 'departure';
                            const col = isDep ? DIR_COLORS.departure : DIR_COLORS.arrival;
                            const planned = isBlockPlanned(b);
                            const isSel = selectedBlock?.blockId === b.blockId;
                            const busNames = (b.plan?.bus_ids || []).map((id) => fleetMap.get(id)?.name || id);
                            const barWidth = Math.max(8, Math.round((b.guests.length / maxBlockGuests) * 100));
                            const cfInfo = blockConflictMap.get(b.blockId);

                            return (
                              <button
                                key={b.blockId}
                                type="button"
                                onClick={() => selectBlockInOverview(b)}
                                className={cn(
                                  'w-full rounded-[8px] border px-2.5 py-2 text-left transition-all cursor-pointer space-y-1.5',
                                  isDep
                                    ? isSel
                                      ? 'border-amber-400 bg-amber-500/[0.16] ring-1 ring-amber-400/45'
                                      : 'border-amber-500/25 bg-amber-500/[0.06] hover:border-amber-500/45 hover:bg-amber-500/[0.11]'
                                    : isSel
                                      ? 'border-sky-400 bg-sky-500/[0.16] ring-1 ring-sky-400/45'
                                      : 'border-sky-500/25 bg-sky-500/[0.06] hover:border-sky-500/45 hover:bg-sky-500/[0.11]',
                                )}
                              >
                                <div className="flex items-center justify-between gap-2">
                                  <div className="flex min-w-0 items-center gap-1.5">
                                    <span className="truncate font-mono text-[12.5px] font-semibold text-[var(--text-primary)]">
                                      {b.code}
                                    </span>
                                    {Object.keys(b.guestConnecting).length > 0 && (
                                      <span className="shrink-0 rounded bg-[var(--bg-hover)] px-1 py-0.2 text-[9.5px] font-medium text-[var(--text-secondary)]">
                                        联程{Object.keys(b.guestConnecting).length}
                                      </span>
                                    )}
                                    {b.time && (
                                      <span className="shrink-0 text-[11px] text-[var(--text-tertiary)] tabular-nums">
                                        {b.time}
                                      </span>
                                    )}
                                  </div>

                                  <div className="flex shrink-0 items-center gap-1.5 tabular-nums">
                                    {cfInfo ? (
                                      <span className="rounded bg-[var(--status-red-soft)] px-1.5 py-0.5 text-[10px] font-semibold text-[var(--status-red)]">
                                        {cfInfo.label}
                                      </span>
                                    ) : planned ? (
                                      <span className="max-w-[115px] truncate text-[11px] font-medium text-emerald-600 dark:text-emerald-400">
                                        {busNames.length > 0
                                          ? busNames.join('+')
                                          : b.plan?.mode === 'car'
                                            ? '专车'
                                            : b.plan?.mode === 'host'
                                              ? '邀请人'
                                              : b.plan?.mode === 'self'
                                                ? '自理'
                                              : '已排'}
                                      </span>
                                    ) : (
                                      <span className="text-[11px] text-[var(--text-tertiary)]">待排</span>
                                    )}
                                    <span className="min-w-[34px] text-right text-[12px] font-semibold text-[var(--text-primary)]">
                                      {b.guests.length}人
                                    </span>
                                  </div>
                                </div>

                                {/* 内联比例条（实色已排 / 斜纹待排） + 站点标签 */}
                                <div className="flex items-center gap-2">
                                  <div className="h-[7px] flex-1 overflow-hidden rounded-[2px] bg-[var(--bg-hover)]/80">
                                    <div
                                      style={{
                                        width: `${barWidth}%`,
                                        background: planned ? col.solid : getStripeBg(col.solid, col.soft),
                                        borderColor: planned ? 'transparent' : col.border,
                                      }}
                                      className={cn('h-full rounded-[2px] transition-all', !planned && 'border')}
                                    />
                                  </div>
                                  <span className="max-w-[120px] shrink-0 truncate text-[10.5px] text-[var(--text-tertiary)]">
                                    {b.station}
                                  </span>
                                </div>
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    ))
                  )}
                </div>
              </div>

              {/* 右侧：宽敞派车工作区 */}
              <div ref={inspectorRef} className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4 md:sticky md:top-3">
                {!selectedBlock ? (
                  <div className="py-20 text-center text-[13px] text-[var(--text-tertiary)]">
                    点击左侧任意航班 / 车次批次，在此直接分配车辆与带队人
                  </div>
                ) : (
                  <form onSubmit={handleSavePlan} className="space-y-3.5">
                    <div className="flex items-start justify-between gap-2 pb-2.5 border-b border-[var(--border-hairline)]">
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <Badge tone={selectedBlock.direction === 'departure' ? 'amber' : 'blue'}>
                            {selectedBlock.direction === 'departure' ? '送机' : '接机'}
                          </Badge>
                          <span className="font-mono text-[15px] font-semibold text-[var(--text-primary)]">
                            {selectedBlock.code}
                          </span>
                          <span className="text-[12px] text-[var(--text-tertiary)] tabular-nums">
                            {selectedBlock.date} {selectedBlock.time}
                          </span>
                          <Badge tone={isBlockPlanned(selectedBlock) ? 'green' : 'amber'}>
                            {isBlockPlanned(selectedBlock) ? '已排车' : '待排车'}
                          </Badge>
                        </div>
                        <div className="mt-1 text-[12px] text-[var(--text-secondary)]">
                          {selectedBlock.station} · 共 <strong className="text-[var(--text-primary)] tabular-nums">{selectedBlock.guests.length}</strong> 人
                        </div>
                      </div>
                      <Button size="sm" variant="secondary" type="button" onClick={() => copyBlockWechat(selectedBlock)}>
                        <Copy className="h-3.5 w-3.5" />
                        <span>派车单</span>
                      </Button>
                    </div>

                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[12px] font-medium text-[var(--text-secondary)]">接送方式</span>
                      <SegmentedPills
                        value={planMode}
                        onChange={(v) => { if (canEdit) setPlanMode(v as 'bus' | 'car' | 'self' | 'host'); }}
                        items={[
                          { id: 'bus', label: '大巴 / 中巴' },
                          { id: 'car', label: '专车' },
                          { id: 'host', label: '邀请人' },
                          { id: 'self', label: '自理' },
                        ]}
                      />
                    </div>

                    {planMode === 'bus' && (
                      <div className="space-y-1.5">
                        <div className="flex items-center justify-between text-[12px]">
                          <span className="font-medium text-[var(--text-secondary)]">指派车辆</span>
                          {selectedSeatsTotal > 0 && (
                            <span
                              className={cn(
                                'tabular-nums text-[11.5px]',
                                selectedOvercap ? 'font-semibold text-[var(--status-red)]' : 'text-[var(--text-tertiary)]',
                              )}
                            >
                              座位数 {selectedSeatsTotal} / 乘车 {selectedRidersCount}
                              {selectedOvercap ? '（超载！）' : ''}
                            </span>
                          )}
                        </div>
                        {fleet.length === 0 ? (
                          <div className="text-[12px] text-[var(--text-tertiary)]">
                            暂无车辆，请先点右上角「车辆」添加
                          </div>
                        ) : (
                          <div className="flex flex-wrap gap-1.5">
                            {fleet.map((v) => {
                              const picked = planBusIds.includes(v.id);
                              return (
                                <button
                                  key={v.id}
                                  type="button"
                                  disabled={!canEdit}
                                  onClick={() =>
                                    setPlanBusIds((prev) =>
                                      prev.includes(v.id) ? prev.filter((x) => x !== v.id) : [...prev, v.id],
                                    )
                                  }
                                  className={cn(
                                    'inline-flex items-center gap-1 rounded-[6px] border px-2.5 py-1 text-[12px] transition-colors cursor-pointer',
                                    picked
                                      ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)] font-medium'
                                      : 'border-[var(--border-default)] bg-[var(--bg-subtle)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]',
                                  )}
                                >
                                  {picked && <Check className="h-3 w-3" />}
                                  <span>
                                    {v.name} ({v.seats}座)
                                  </span>
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    )}

                    <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                      <label className="space-y-1">
                        <span className="text-[11.5px] text-[var(--text-secondary)]">发车 / 集合时间</span>
                        <Input
                          value={planDepartTime}
                          onChange={(e) => setPlanDepartTime(e.target.value)}
                          placeholder="如 14:30"
                          disabled={!canEdit}
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="text-[11.5px] text-[var(--text-secondary)]">接送负责人</span>
                        <Input
                          value={planLeader}
                          onChange={(e) => setPlanLeader(e.target.value)}
                          placeholder="带队同事"
                          disabled={!canEdit}
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="text-[11.5px] text-[var(--text-secondary)]">司机及联系方式</span>
                        <Input
                          value={planDriver}
                          onChange={(e) => setPlanDriver(e.target.value)}
                          placeholder="张师傅 138xxxx"
                          disabled={!canEdit}
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="text-[11.5px] text-[var(--text-secondary)]">调度备注</span>
                        <Input
                          value={planNote}
                          onChange={(e) => setPlanNote(e.target.value)}
                          placeholder="航站楼出口 / 举牌要求等"
                          disabled={!canEdit}
                        />
                      </label>
                    </div>

                    <div className="space-y-1.5 pt-2 border-t border-[var(--border-hairline)]">
                      <div className="flex items-center justify-between gap-2 text-[11.5px] text-[var(--text-tertiary)]">
                        <span>
                          乘车人名单（实乘 {selectedRidersCount} / 共 {selectedBlock.guests.length} 人）
                        </span>
                        {canEdit && selectedBlock.guests.some((g) => g.is_staff === 1 || g.is_staff === true) && (
                          <button
                            type="button"
                            onClick={() => handleStaffSelfBatch(selectedBlock)}
                            className="rounded border border-[var(--border-default)] bg-[var(--bg-subtle)] px-2 py-0.5 text-[10.5px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                          >
                            员工一键自理
                          </button>
                        )}
                      </div>
                      <div className="space-y-1 max-h-[210px] overflow-y-auto pr-0.5">
                        {selectedBlock.guests.map((g) => {
                          const conn = selectedBlock.guestConnecting[g.guest_id];
                          const ov = getGuestOverride(selectedBlock.blockId, g.guest_id);
                          const ovMode = ov?.mode || 'follow';
                          const isHostEff = ovMode === 'host' || (ovMode === 'follow' && planMode === 'host');
                          const invPhone = String((g as unknown as Record<string, string>).inviter_phone || '').trim();
                          const invTxt = [g.inviter || '', invPhone].filter(Boolean).join(' ');
                          return (
                            <div
                              key={g.guest_id}
                              title={conn ? `联程：${conn}` : undefined}
                              className={cn(
                                'flex items-center justify-between gap-2 rounded-[6px] border px-2 py-1 text-[11.5px]',
                                ovMode !== 'follow'
                                  ? 'border-amber-500/35 bg-amber-500/[0.06]'
                                  : 'border-[var(--border-hairline)] bg-[var(--bg-subtle)]',
                              )}
                            >
                              <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                                <span className="font-medium text-[var(--text-primary)]">{g.name}</span>
                                {(g.is_staff === 1 || g.is_staff === true) && (
                                  <span className="rounded bg-[var(--bg-hover)] px-1 text-[9.5px] text-[var(--text-tertiary)]">员工</span>
                                )}
                                {g.dept && <span className="text-[10.5px] text-[var(--text-tertiary)]">{g.dept}</span>}
                                {conn && (
                                  <span className="rounded bg-sky-500/15 px-1 font-mono text-[10px] text-sky-600 dark:text-sky-300">
                                    {conn}
                                  </span>
                                )}
                                {isHostEff && (
                                  <span className="text-[10.5px] text-amber-600 dark:text-amber-300">
                                    {invTxt ? `邀请人：${invTxt}` : '邀请人未填'}
                                  </span>
                                )}
                              </div>
                              {canEdit ? (
                                <select
                                  value={ovMode}
                                  onChange={(e) => handleSetGuestOverride(selectedBlock.blockId, g.guest_id, e.target.value)}
                                  className="h-6 shrink-0 rounded border border-[var(--border-default)] bg-[var(--bg-elevated)] px-1.5 text-[10.5px] text-[var(--text-secondary)] outline-none"
                                >
                                  <option value="follow">跟本批</option>
                                  <option value="car">单排专车</option>
                                  <option value="host">交邀请人</option>
                                  <option value="self">自行安排</option>
                                </select>
                              ) : ovMode !== 'follow' ? (
                                <span className="shrink-0 text-[10.5px] text-amber-600 dark:text-amber-300">
                                  {ovMode === 'self' ? '自理' : ovMode === 'host' ? '邀请人' : '专车'}
                                </span>
                              ) : null}
                            </div>
                          );
                        })}
                      </div>
                    </div>

                    {canEdit && (
                      <div className="flex items-center justify-between gap-2 pt-1.5 border-t border-[var(--border-hairline)]">
                        {isBlockPlanned(selectedBlock) ? (
                          <Button size="sm" variant="ghost" type="button" disabled={saving} onClick={handleClearPlan}>
                            <Trash2 className="h-3.5 w-3.5 text-[var(--status-red)]" />
                            <span className="text-[var(--status-red)]">清除排车</span>
                          </Button>
                        ) : (
                          <span className="text-[11px] text-[var(--text-tertiary)]">选车后保存即同步至顶部概览条</span>
                        )}
                        <Button size="sm" variant="primary" type="submit" disabled={saving}>
                          {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
                          <span>保存排车方案</span>
                        </Button>
                      </div>
                    )}
                  </form>
                )}
              </div>
            </div>
          </div>
        ) : (
          /* ===== 车次排班视图 ===== */
          <div className="space-y-2.5">
            {filteredDispatchBlocks.length === 0 ? (
              <div className="py-16 text-center text-[13px] text-[var(--text-tertiary)]">暂无匹配车次排班</div>
            ) : (
              filteredDispatchBlocks.map((b) => {
                const planned = isBlockPlanned(b);
                const busNames = (b.plan?.bus_ids || []).map((id) => fleetMap.get(id)?.name || id);
                return (
                  <div
                    key={b.blockId}
                    className="rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 space-y-2"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge tone={b.direction === 'departure' ? 'green' : 'blue'}>
                          {b.direction === 'departure' ? '送机' : '接机'}
                        </Badge>
                        <span className="font-mono text-[13.5px] font-semibold text-[var(--text-primary)]">
                          {b.code}
                        </span>
                        <span className="text-[12px] text-[var(--text-secondary)] tabular-nums">
                          {b.date} {b.time}
                        </span>
                        <span className="text-[12px] text-[var(--text-tertiary)]">{b.station}</span>
                        <Badge tone={planned ? 'green' : 'amber'}>
                          {planned ? '已排车' : '待排车'} · {b.guests.length} 人
                        </Badge>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <Button size="sm" variant="ghost" onClick={() => copyBlockWechat(b)}>
                          <Copy className="h-3.5 w-3.5" />
                          <span>复制</span>
                        </Button>
                        <Button size="sm" variant={planned ? 'secondary' : 'primary'} onClick={() => selectBlockInOverview(b)}>
                          {planned ? '调整' : '排车'}
                        </Button>
                      </div>
                    </div>
                    {planned && (
                      <div className="text-[12px] text-[var(--text-secondary)]">
                        {[
                          busNames.length
                            ? `车辆：${busNames.join('、')}`
                            : b.plan?.mode === 'car'
                              ? '专车'
                              : b.plan?.mode === 'host'
                                ? '交由邀请人'
                                : '自理',
                          b.plan?.depart_time ? `发车 ${b.plan.depart_time}` : '',
                          b.plan?.leader ? `负责人 ${b.plan.leader}` : '',
                          ((b.plan as unknown as Record<string, string> | undefined)?.custom_vehicle || b.plan?.driver)
                            ? `司机/车辆 ${(b.plan as unknown as Record<string, string> | undefined)?.custom_vehicle || b.plan?.driver}`
                            : '',
                          b.plan?.note || '',
                        ]
                          .filter(Boolean)
                          .join(' · ')}
                      </div>
                    )}
                    <div className="flex flex-wrap gap-1 pt-1 border-t border-[var(--border-hairline)]">
                      {b.guests.map((g) => (
                        <span
                          key={g.guest_id}
                          className="rounded bg-[var(--bg-subtle)] px-2 py-0.5 text-[11.5px] text-[var(--text-primary)]"
                        >
                          {g.name}
                        </span>
                      ))}
                    </div>
                  </div>
                );
              })
            )}
          </div>
        )}

        {/* 底部可展开的散客/明细表 */}
        {scatterOpen && (
          <div className="h-[360px] flex flex-col overflow-hidden rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
            <div className="flex items-center justify-between border-b border-[var(--border-hairline)] px-3.5 py-2">
              <span className="text-[13px] font-semibold text-[var(--text-primary)]">
                接送人员明细表（{scatterRows.length} 人次）
              </span>
              <Button size="sm" variant="ghost" onClick={() => setScatterOpen(false)}>
                收起
              </Button>
            </div>
            <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
              <NotionDataGrid
                data={scatterRows}
                columns={scatterCols}
                getRowId={(r) => r.id}
                globalSearch={search}
                emptyText="暂无明细"
              />
            </div>
          </div>
        )}
      </div>

      {/* 缺行程排查弹窗 */}
      <Dialog open={missingOpen} onOpenChange={setMissingOpen}>
        <DialogContent
          title={`缺行程排查（去程 ${model.missingArr.length} / 返程 ${model.missingDep.length}）`}
          description="以下人员尚未填报有效日期或航班/车次（已排除自理交通），请在「行程航班」中补录。"
          className="w-[min(92vw,600px)]"
        >
          <div className="grid grid-cols-1 gap-4 p-4 max-h-[65vh] overflow-y-auto sm:grid-cols-2">
            <div className="space-y-1.5">
              <div className="text-[12.5px] font-semibold text-[var(--text-primary)]">
                缺去程（{model.missingArr.length} 人）
              </div>
              <div className="divide-y divide-[var(--border-hairline)] rounded-[8px] border border-[var(--border-hairline)]">
                {model.missingArr.length === 0 ? (
                  <div className="py-6 text-center text-[12px] text-[var(--text-tertiary)]">全部完整</div>
                ) : (
                  model.missingArr.map((g) => (
                    <div key={g.guest_id} className="flex items-center justify-between px-2.5 py-1.5 text-[12px]">
                      <span className="font-medium text-[var(--text-primary)]">{g.name}</span>
                      <span className="text-[11px] text-[var(--text-tertiary)]">{g.dept || g.department || '-'}</span>
                    </div>
                  ))
                )}
              </div>
            </div>
            <div className="space-y-1.5">
              <div className="text-[12.5px] font-semibold text-[var(--text-primary)]">
                缺返程（{model.missingDep.length} 人）
              </div>
              <div className="divide-y divide-[var(--border-hairline)] rounded-[8px] border border-[var(--border-hairline)]">
                {model.missingDep.length === 0 ? (
                  <div className="py-6 text-center text-[12px] text-[var(--text-tertiary)]">全部完整</div>
                ) : (
                  model.missingDep.map((g) => (
                    <div key={g.guest_id} className="flex items-center justify-between px-2.5 py-1.5 text-[12px]">
                      <span className="font-medium text-[var(--text-primary)]">{g.name}</span>
                      <span className="text-[11px] text-[var(--text-tertiary)]">{g.dept || g.department || '-'}</span>
                    </div>
                  ))
                )}
              </div>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* 车队管理弹窗 */}
      <Dialog open={fleetOpen} onOpenChange={setFleetOpen}>
        <DialogContent title="车队管理" className="w-[min(92vw,520px)]">
          <div className="p-4 space-y-4 max-h-[72vh] overflow-y-auto">
            {fleet.length === 0 ? (
              <div className="py-6 text-center text-[12.5px] text-[var(--text-tertiary)]">尚未添加车辆</div>
            ) : (
              <div className="divide-y divide-[var(--border-hairline)] rounded-[8px] border border-[var(--border-default)]">
                {fleet.map((v) => (
                  <div key={v.id} className="flex items-center justify-between gap-2 px-3 py-2 text-[13px]">
                    <div className="min-w-0">
                      <span className="font-medium text-[var(--text-primary)]">{v.name}</span>
                      <span className="ml-2 text-[12px] text-[var(--text-tertiary)] tabular-nums">
                        {v.seats}座 {v.plate ? `· ${v.plate}` : ''} {v.driver ? `· ${v.driver}` : ''}
                      </span>
                    </div>
                    {canEdit && (
                      <Button size="sm" variant="ghost" onClick={() => handleDeleteVehicle(v.id)}>
                        <Trash2 className="h-3.5 w-3.5 text-[var(--status-red)]" />
                      </Button>
                    )}
                  </div>
                ))}
              </div>
            )}

            {canEdit && (
              <form onSubmit={handleAddVehicle} className="space-y-2.5 pt-2 border-t border-[var(--border-hairline)]">
                <div className="text-[12px] font-medium text-[var(--text-secondary)]">新增车辆</div>
                <div className="grid grid-cols-2 gap-2">
                  <Input value={vehName} onChange={(e) => setVehName(e.target.value)} placeholder="车辆名，如 1号大巴 *" />
                  <Input type="number" min={1} value={vehSeats} onChange={(e) => setVehSeats(e.target.value)} placeholder="座位数" />
                  <Input value={vehPlate} onChange={(e) => setVehPlate(e.target.value)} placeholder="车牌号（选填）" />
                  <Input value={vehDriver} onChange={(e) => setVehDriver(e.target.value)} placeholder="司机与电话（选填）" />
                </div>
                <div className="flex justify-end">
                  <Button type="submit" size="sm" variant="primary" disabled={!vehName.trim()}>
                    <Plus className="h-3.5 w-3.5" />
                    <span>添加车辆</span>
                  </Button>
                </div>
              </form>
            )}
          </div>
        </DialogContent>
      </Dialog>

      <ImportSheetDialog
        open={importOpen}
        onOpenChange={setImportOpen}
        projectId={projectId}
        module="transfers"
        onImported={() => {
          qc.invalidateQueries({ queryKey: ['logistics-board', projectId] });
          qc.invalidateQueries({ queryKey: ['project-dashboard', projectId] });
        }}
      />
    </div>
  );
}
