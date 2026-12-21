export interface RawTripLeg {
  code?: string;
  date?: string;
  is_primary?: boolean;
}

export interface ParsedTripLeg {
  date: string;
  code: string;
  time: string;
  route: string;
  dayOffset: number;
  isPrimary: boolean;
}

export function calcLegDayOffset(timeStr: string): number {
  const s = String(timeStr || '').trim();
  if (!s) return 0;
  const pm = s.match(/\(\+(\d+)\)|(?<![0-9:])\+(\d+)\b/);
  if (pm) {
    const v = parseInt(pm[1] || pm[2] || '0', 10);
    if (v >= 0 && v <= 7) return v;
  }
  const ms = Array.from(s.matchAll(/(\d{1,2})[:：](\d{2})/g));
  if (ms.length >= 2) {
    const dM = parseInt(ms[0][1], 10) * 60 + parseInt(ms[0][2], 10);
    const aM = parseInt(ms[ms.length - 1][1], 10) * 60 + parseInt(ms[ms.length - 1][2], 10);
    if (aM < dM) return 1;
  }
  return 0;
}

function splitSegDateAndTime(seg: string, baseDate: string): { date: string; time: string } {
  const s = String(seg || '').trim();
  if (!s) return { date: '', time: '' };
  const fm = s.match(/^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\s+(.+)$/);
  if (fm) {
    return {
      date: `${fm[1]}-${fm[2].padStart(2, '0')}-${fm[3].padStart(2, '0')}`,
      time: fm[4].trim(),
    };
  }
  const sm = s.match(/^(\d{1,2})[-/.](\d{1,2})\s+(.+)$/);
  if (sm) {
    const yr = String(baseDate || '').slice(0, 4) || String(new Date().getFullYear());
    return {
      date: `${yr}-${sm[1].padStart(2, '0')}-${sm[2].padStart(2, '0')}`,
      time: sm[3].trim(),
    };
  }
  return { date: '', time: s };
}

export function parseTripLegs(opts: {
  baseDate?: string;
  transportNo?: string;
  tripTime?: string;
  route?: string;
  direction?: 'arrival' | 'departure';
  rawLegs?: RawTripLeg[];
}): { legs: ParsedTripLeg[]; hasMulti: boolean } {
  const isDep = opts.direction === 'departure';
  const baseDate = String(opts.baseDate || '').trim().slice(0, 10);
  const fSegs = String(opts.transportNo || '')
    .split(/[/、,，]+/)
    .map((x) => x.trim())
    .filter(Boolean);
  const tSegs = String(opts.tripTime || '')
    .split(/[/；;]+/)
    .map((x) => x.trim())
    .filter(Boolean);
  const rSegs = String(opts.route || '')
    .split(/[/；;]+/)
    .map((x) => x.trim())
    .filter(Boolean);
  const rawLegs = Array.isArray(opts.rawLegs) ? opts.rawLegs : [];

  const legCount = Math.max(rawLegs.length, fSegs.length, tSegs.length, rSegs.length, 1);
  const hasMulti = legCount > 1;
  const hasExplicitPrimary = rawLegs.some((lg) => Boolean(lg?.is_primary));

  const legs: ParsedTripLeg[] = Array.from({ length: legCount }, (_, idx) => {
    const rl = rawLegs[idx];
    const sp = splitSegDateAndTime(tSegs[idx] || '', String(rl?.date || baseDate));
    const dayOffset = calcLegDayOffset(sp.time);
    const effDate = sp.date || String(rl?.date || '').trim().slice(0, 10) || baseDate;
    const effCode = String(rl?.code || fSegs[idx] || '').trim();
    const isPrimary = hasExplicitPrimary
      ? Boolean(rl?.is_primary)
      : isDep
        ? idx === 0
        : idx === legCount - 1;
    return {
      date: effDate,
      code: effCode,
      time: sp.time,
      route: rSegs[idx] || '',
      dayOffset,
      isPrimary,
    };
  });

  return { legs, hasMulti };
}

export interface MultilegTimingIssue {
  level: '' | 'warn' | 'conflict';
  message: string;
}

function isTrainCode(code: string): boolean {
  return /^[GDZKCTVNYSL]\d{1,5}$/i.test(String(code || '').trim());
}

function normStationBase(st: string): string {
  return String(st || '')
    .trim()
    .replace(/\s+T\d+$/i, '')
    .replace(/(?:国际)?机场$/g, '')
    .replace(/(?:火车|高铁|客运)?站$/g, '')
    .trim();
}

function splitRouteEndpoints(route: string): { dep: string; arr: string } {
  const s = String(route || '').trim();
  if (!s) return { dep: '', arr: '' };
  const parts = s.split(/\s*[-—–→至到]+\s*/).map((x) => x.trim()).filter(Boolean);
  if (parts.length >= 2) return { dep: parts[0], arr: parts[parts.length - 1] };
  return { dep: s, arr: '' };
}

function getTransferWarnThreshold(l1: ParsedTripLeg, l2: ParsedTripLeg): { min: number; label: string } {
  const t1 = isTrainCode(l1.code);
  const t2 = isTrainCode(l2.code);
  const arr1 = normStationBase(splitRouteEndpoints(l1.route).arr);
  const dep2 = normStationBase(splitRouteEndpoints(l2.route).dep);
  const hasBothStations = Boolean(arr1 && dep2);
  const isSameStation = hasBothStations && arr1 === dep2;

  if (t1 && t2) {
    if (isSameStation) return { min: 15, label: '同站换乘' };
    if (hasBothStations) return { min: 60, label: '跨站换乘' };
    return { min: 20, label: '铁路换乘' };
  }
  if (!t1 && !t2) {
    if (isSameStation) return { min: 60, label: '同机场中转' };
    if (hasBothStations) return { min: 150, label: '跨机场中转' };
    return { min: 60, label: '航班中转' };
  }
  return { min: 90, label: '空铁联运' };
}

export function detectMultilegTimingIssue(legs: ParsedTripLeg[]): MultilegTimingIssue {
  if (!Array.isArray(legs) || legs.length < 2) return { level: '', message: '' };
  const parseLegDt = (lg: ParsedTripLeg) => {
    const dStr = String(lg.date || '').slice(0, 10);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(dStr)) {
      return { dep: null as number | null, arr: null as number | null, depStr: '', arrStr: '' };
    }
    const [y, m, d] = dStr.split('-').map(Number);
    const ms = Array.from(String(lg.time || '').matchAll(/(\d{1,2})[:：](\d{2})/g));
    if (ms.length === 0) return { dep: null, arr: null, depStr: '', arrStr: '' };
    const dh = Number(ms[0][1]);
    const dm = Number(ms[0][2]);
    const dep = Date.UTC(y, m - 1, d, dh, dm);
    const depStr = `${String(dh).padStart(2, '0')}:${String(dm).padStart(2, '0')}`;
    if (ms.length < 2) return { dep, arr: null, depStr, arrStr: '' };
    const ah = Number(ms[ms.length - 1][1]);
    const am = Number(ms[ms.length - 1][2]);
    const off = lg.dayOffset || 0;
    const arr = Date.UTC(y, m - 1, d + off, ah, am);
    const arrStr = `${String(ah).padStart(2, '0')}:${String(am).padStart(2, '0')}${off > 0 ? `(+${off})` : ''}`;
    return { dep, arr, depStr, arrStr };
  };

  let bestWarn = '';
  for (let i = 0; i < legs.length - 1; i++) {
    const l1 = legs[i];
    const l2 = legs[i + 1];
    const t1 = parseLegDt(l1);
    const t2 = parseLegDt(l2);
    if (t1.arr !== null && t2.dep !== null) {
      const gapMin = Math.floor((t2.dep - t1.arr) / 60000);
      if (gapMin < 0) {
        return {
          level: 'conflict',
          message: `时间交叉冲突：${l1.code || '第1段'}(${l1.date.slice(5)} ${t1.arrStr}到) 晚于 ${l2.code || '第2段'}(${l2.date.slice(5)} ${t2.depStr}出发)`,
        };
      }
      const { min, label } = getTransferWarnThreshold(l1, l2);
      if (gapMin < min && !bestWarn) {
        bestWarn = `换乘偏紧（仅 ${gapMin} 分钟，${label}建议 ≥ ${min} 分钟）：${l1.code || '第1段'}(${t1.arrStr}到) → ${l2.code || '第2段'}(${t2.depStr}出发)`;
      }
    }
  }
  if (bestWarn) return { level: 'warn', message: bestWarn };
  return { level: '', message: '' };
}

export function detectMultilegConflict(legs: ParsedTripLeg[]): string {
  const issue = detectMultilegTimingIssue(legs);
  return issue.level === 'conflict' ? issue.message : '';
}
