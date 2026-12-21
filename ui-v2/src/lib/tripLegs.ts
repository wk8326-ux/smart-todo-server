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
