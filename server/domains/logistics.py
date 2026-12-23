"""Deterministic SQLite logistics & reception engine (flights, transfers, rooms, meals).

Three-layer collaboration model:
  - AGY (LLM): structures messy chat messages / screenshots into clean items (`agent_pending`, blue).
  - Rule Engine (this module): deterministic persistence, batch Excel import, placeholder capacity,
    rough allocation, 5-rule conflict scanning, and Excel export.
  - Human: 1-click approve blue (`approve_agent_changes`), resolve red conflicts, and drag/tweak
    records (`human_edited`, yellow — protected from automatic overwrites).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import hashlib
from itertools import product
import json
from pathlib import Path
import re
import os
import secrets
import sqlite3
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Iterator
import uuid
from xml.sax.saxutils import escape as xml_escape
import zipfile

from domains.table_audit import _find_col, _parse_date_loose, read_sheet_table
from store.file_lock import resolve_within_dir, validate_safe_id
from store.net_guard import NoRedirectHandler, read_bounded, validate_outbound_url

DEFAULT_REVIEW_COLORS: dict[str, str] = {
    "agent_pending": "#38bdf8",  # 蓝：AGY 刚整理待过目
    "human_edited": "#f59e0b",   # 黄：人工微调/锁定
    "conflict": "#ef4444",       # 红：规则检出冲突/异常
}

VALID_REVIEW_STATES = {"confirmed", "agent_pending", "human_edited", "conflict"}
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")



_PURE_DATE_ONLY_RE = re.compile(r"^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}$")


def _normalize_trip_fields(item: dict[str, Any]) -> tuple[str, str, str, str, str]:
    """Return (trip_date, trip_time, eta, route, remark) from either split or combined inputs."""
    t_date = str(item.get("trip_date") or "").strip()
    t_time = str(item.get("trip_time") or "").strip()
    if t_time and _PURE_DATE_ONLY_RE.match(t_time):
        if not t_date:
            t_date = t_time
        t_time = ""
    eta = str(item.get("eta") or "").strip()
    if eta and (not t_date or not t_time):
        parts = eta.split()
        if len(parts) >= 2:
            if not t_date:
                t_date = parts[0]
            if not t_time and not _PURE_DATE_ONLY_RE.match(parts[1]):
                t_time = parts[1]
        elif "-" in eta or "/" in eta:
            if not t_date:
                t_date = eta
        elif ":" in eta:
            if not t_time:
                t_time = eta
    if not eta and (t_date or t_time):
        eta = f"{t_date} {t_time}".strip()
    route = str(item.get("route") or "").strip()
    term = str(item.get("terminal") or "").strip()
    if not route and term:
        route = term
    remark = str(item.get("remark") or "").strip()
    return t_date, t_time, eta, route, remark


_FLIGHT_OR_TRAIN_RE = re.compile(
    r"(?<![A-Za-z0-9])((?:[A-Z]{2}|[A-Z]\d|\d[A-Z])\d{3,4}|[GDZKC]\d{1,4}|[TVNYSL]\d{2,4})(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_DATE_YMD_RE = re.compile(r"(\d{4})[\-/.年](\d{1,2})[\-/.月](\d{1,2})日?")
_DATE_MD_RE = re.compile(r"(?<!\d)(\d{1,2})[月\-/.](\d{1,2})日?(?!\d)")
_TIME_HM_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:：点]([0-5]\d)(?!\d)")
_ROUTE_RE = re.compile(r"([\u4e00-\u9fff]{2,6}(?:T\d)?)\s*(?:[-—–→到至飞往]+)\s*([\u4e00-\u9fff]{2,6}(?:T\d)?)")
_PENDING_TICKET_WORDS = ("统一安排", "待定", "未定", "自费", "暂定", "未出票", "待出票", "出发", "返程", "到达")
_SELF_TRAVEL_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("自驾", ("自驾", "开车", "私家车")),
    ("包车", ("包车", "拼车", "顺风车")),
    ("大巴", ("大巴", "长途车", "客车", "汽车", "班车")),
    ("当地", ("当地", "本地", "同城", "市内")),
    ("自行前往", ("自行前往", "自行到达", "自行返程", "自行返回", "自行安排", "自行打车", "自行", "不用接", "无需接", "不用送", "无需送", "免接送")),
)
_SELF_TRAVEL_LABELS = {lbl for lbl, _ in _SELF_TRAVEL_RULES} | {"自行安排", "无需接送"}
_PERIOD_RE = re.compile(r"(清晨|凌晨|上午|早上|早间|中午|午间|下午|午后|傍晚|晚上|晚间|夜间)")

STANDARD_TICKET_EXTRA_COLS: tuple[str, ...] = (
    "去程出票",
    "去程实际航班",
    "去程票号",
    "返程出票",
    "返程实际航班",
    "返程票号",
)
DEPRECATED_TICKET_EXTRA_KEYS: frozenset[str] = frozenset({"出票状态", "机票状态", "票号", "实际航班"})
DUPLICATE_CORE_EXTRA_KEYS: frozenset[str] = frozenset(
    {"手机号", "手机", "手机号码", "电话", "联系电话", "身份证号", "身份证", "证件号", "证件号码"}
)
_SPECIAL_TRIP_EXTRA_COLS: tuple[str, ...] = ("是否特殊去程", "是否特殊返程")


def order_master_extra_columns(cols: list[str] | Any) -> list[str]:
    """Deterministically group & order master_extra_columns:
    1) Standard 6 ticket columns (arrival 3 + departure 3)
    2) Special trip flags
    3) Other profile columns (preserving original order, excluding duplicate core keys)
    4) Note/remark columns
    """
    if not isinstance(cols, list):
        return []
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in cols:
        c = str(raw or "").strip()
        if not c or c in seen or c in DUPLICATE_CORE_EXTRA_KEYS:
            continue
        seen.add(c)
        cleaned.append(c)
    ticket_grp = [c for c in STANDARD_TICKET_EXTRA_COLS if c in seen]
    special_grp = [c for c in _SPECIAL_TRIP_EXTRA_COLS if c in seen]
    used = set(ticket_grp) | set(special_grp)
    note_grp = [c for c in cleaned if c not in used and ("备注" in c or c.startswith("邀请人"))]
    used |= set(note_grp)
    # Keep inviter ahead of remarks inside contact/remark group
    note_grp.sort(key=lambda x: (0 if x.startswith("邀请人") else (2 if x == "备注" else 1)))
    other_grp = [c for c in cleaned if c not in used]
    return ticket_grp + special_grp + other_grp + note_grp


def _norm_gender_bucket(gender: Any) -> str:
    g = str(gender or "").strip()
    if g == "男":
        return "男"
    if g == "女":
        return "女"
    return "未知"


def _parse_arrival_dt(eta: Any) -> datetime | None:
    """Parse arrival/landing datetime from 'YYYY-MM-DD HH:MM-HH:MM(+1)' or standard datetime."""
    s = str(eta or "").strip()
    if not s:
        return None
    m = re.search(
        r"(\d{4}[-/.]\d{1,2}[-/.]\d{1,2})\s+\d{1,2}:\d{2}\s*[-—–~至到]\s*(\d{1,2}:\d{2})(?:\s*\+(\d+))?",
        s,
    )
    if m:
        dt = _parse_date_loose(f"{m.group(1)} {m.group(2)}")
        if dt and m.group(3):
            dt = dt + timedelta(days=int(m.group(3)))
        return dt
    return _parse_date_loose(s)


def _detect_self_travel(text: str) -> str:
    s = str(text or "").strip()
    if not s:
        return ""
    if any(u in s for u in ("待定", "未定", "暂定", "未出票", "待出票")):
        return ""
    for lbl, kws in _SELF_TRAVEL_RULES:
        if any(kw in s for kw in kws):
            return lbl
    return ""


def _is_self_travel_no(no: str) -> bool:
    s = str(no or "").strip()
    if not s:
        return False
    if s in _SELF_TRAVEL_LABELS:
        return True
    if _split_transport_codes(s):
        return False
    return bool(_detect_self_travel(s))


def _extract_self_travel_time(text: str) -> str:
    s = str(text or "").strip()
    if not s:
        return ""
    hms = _TIME_HM_RE.findall(s)
    if hms:
        formatted = [f"{int(h):02d}:{m}" for h, m in hms]
        if len(formatted) >= 2:
            return f"{formatted[0]}-{formatted[1]}"
        return formatted[0]
    pm = _PERIOD_RE.search(s)
    return pm.group(1) if pm else ""


def _col_letter_to_idx(letter: str) -> int | None:
    lt = str(letter or "").strip().upper()
    if not lt or not lt.isalpha():
        return None
    idx = 0
    for ch in lt:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


_YEAR_20XX_RE = re.compile(r"(?<!\d)(20[2-3]\d)(?!\d)")


def _iter_iso_dates(start_str: str, end_str: str, *, max_days: int = 90) -> list[str]:
    d1 = _parse_iso_ymd(start_str)
    d2 = _parse_iso_ymd(end_str)
    if not d1 or not d2 or d2 <= d1:
        return []
    out: list[str] = []
    cur = d1
    while cur < d2 and len(out) < max_days:
        out.append(cur.isoformat())
        cur = cur + timedelta(days=1)
    return out


def _add_days_iso(ymd: str, delta: int) -> str:
    d = _parse_iso_ymd(ymd)
    if not d:
        return ymd
    return (d + timedelta(days=delta)).isoformat()


def _parse_iso_ymd(raw: str) -> date | None:
    s = str(raw or "").strip()
    if not s:
        return None
    m = _DATE_YMD_RE.search(s)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _infer_project_year(
    *,
    start_at: str = "",
    due_at: str = "",
    extra_texts: list[str] | tuple[str, ...] = (),
    task_title: str = "",
) -> int:
    """Infer dominant 4-digit year from project schedule, sheet/trip dates, or title."""
    due_dt = _parse_iso_ymd(due_at)
    if due_dt:
        return due_dt.year
    year_counts: Counter[int] = Counter()
    for txt in extra_texts:
        s = str(txt or "").strip()
        if not s:
            continue
        m = _DATE_YMD_RE.search(s)
        if m:
            y = int(m.group(1))
            if 2020 <= y <= 2035:
                year_counts[y] += 1
    if year_counts:
        return year_counts.most_common(1)[0][0]
    start_dt = _parse_iso_ymd(start_at)
    if start_dt:
        return start_dt.year
    m_title = _YEAR_20XX_RE.search(str(task_title or ""))
    if m_title:
        return int(m_title.group(1))
    return datetime.now().year


def _resolve_year_for_md(
    mm: int,
    dd: int,
    *,
    start_at: str = "",
    due_at: str = "",
    default_year: int = 0,
) -> int:
    """Resolve 4-digit year for a month/day pair, anchored to project [start_at, due_at] window."""
    s_dt = _parse_iso_ymd(start_at)
    e_dt = _parse_iso_ymd(due_at)
    if s_dt and e_dt and s_dt <= e_dt and (e_dt - s_dt).days <= 180:
        best_y = e_dt.year
        best_dist = 10**9
        for cand_y in sorted({s_dt.year - 1, s_dt.year, e_dt.year, e_dt.year + 1}):
            try:
                cand_d = date(cand_y, mm, dd)
            except ValueError:
                continue
            if s_dt <= cand_d <= e_dt:
                dist = 0
            else:
                dist = min(abs((cand_d - s_dt).days), abs((cand_d - e_dt).days))
            if dist < best_dist or (dist == best_dist and cand_y == e_dt.year):
                best_dist = dist
                best_y = cand_y
        return best_y
    if default_year and 2000 <= default_year <= 2099:
        return default_year
    anchor = e_dt or s_dt
    if anchor:
        best_y = anchor.year
        best_dist = 10**9
        for cand_y in (anchor.year - 1, anchor.year, anchor.year + 1):
            try:
                cand_d = date(cand_y, mm, dd)
            except ValueError:
                continue
            dist = abs((cand_d - anchor).days)
            if dist < best_dist:
                best_dist = dist
                best_y = cand_y
        return best_y
    return datetime.now().year


def _normalize_trip_date(
    raw_date: str,
    *,
    start_at: str = "",
    due_at: str = "",
    default_year: int = 0,
) -> str:
    """Normalize any YYYY-MM-DD / YYYY/M/D / MM-DD / M月D日 date string into strict YYYY-MM-DD."""
    s = str(raw_date or "").strip()
    if not s:
        return ""
    m_ymd = _DATE_YMD_RE.search(s)
    if m_ymd:
        y, mm, dd = int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3))
        if 2000 <= y <= 2099 and 1 <= mm <= 12 and 1 <= dd <= 31:
            return f"{y:04d}-{mm:02d}-{dd:02d}"
    m_md = _DATE_MD_RE.search(s)
    if m_md:
        mm, dd = int(m_md.group(1)), int(m_md.group(2))
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            y = _resolve_year_for_md(mm, dd, start_at=start_at, due_at=due_at, default_year=default_year)
            return f"{y:04d}-{mm:02d}-{dd:02d}"
    return ""


def _station_base_name(station: str) -> str:
    s = str(station or "").strip()
    if not s:
        return ""
    s = re.sub(r"\s+T\d+$", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"(?:国际)?机场$", "", s).strip()
    return s


def _station_city_name(station: str) -> str:
    s = _station_base_name(station)
    if not s:
        return ""
    s = re.sub(r"火车站$|高铁站$|客运站$|站$", "", s).strip()
    for city, aliases in _CITY_AIRPORT_ALIASES.items():
        if any(a and (a == s or a in s) for a in aliases):
            return city
    trimmed = re.sub(r"[东西南北]$", "", s).strip()
    return trimmed if len(trimmed) >= 2 else s


def _build_train_segments_from_stops(stops: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Convert 12306 train stops into candidate (origin->dest) segments for connecting-trip resolution."""
    if not isinstance(stops, list) or len(stops) < 2:
        return []
    parsed_stops: list[dict[str, Any]] = []
    day_off = 0
    prev_m: int | None = None
    for st in stops:
        if not isinstance(st, dict):
            continue
        name = str(st.get("station_name") or st.get("station") or st.get("name") or "").strip()
        if not name:
            continue
        arr_tm = str(st.get("arrive_time") or "").strip()
        dep_tm = str(st.get("start_time") or st.get("depart_time") or "").strip()
        arr_m = _hhmm_to_minutes(arr_tm)
        if arr_m is not None:
            if prev_m is not None and arr_m < prev_m:
                day_off += 1
            prev_m = arr_m
        arr_day = day_off
        dep_m = _hhmm_to_minutes(dep_tm)
        if dep_m is not None:
            if prev_m is not None and dep_m < prev_m:
                day_off += 1
            prev_m = dep_m
        dep_day = day_off
        parsed_stops.append({
            "name": name,
            "arr_tm": arr_tm if arr_m is not None else "",
            "dep_tm": dep_tm if dep_m is not None else "",
            "arr_day": arr_day,
            "dep_day": dep_day,
        })
    if len(parsed_stops) < 2:
        return []
    segs: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()
    n = len(parsed_stops)
    pairs: list[tuple[int, int]] = [(0, n - 1)]
    for i in range(1, n - 1):
        pairs.append((i, n - 1))
        pairs.append((0, i))
    for i, j in pairs:
        if i >= j or (i, j) in seen:
            continue
        seen.add((i, j))
        s_from = parsed_stops[i]
        s_to = parsed_stops[j]
        dep_tm = s_from["dep_tm"] or s_from["arr_tm"]
        arr_tm = s_to["arr_tm"] or s_to["dep_tm"]
        if not dep_tm or not arr_tm:
            continue
        span_days = max(0, int(s_to["arr_day"]) - int(s_from["dep_day"]))
        segs.append({
            "dep_station": s_from["name"],
            "arr_station": s_to["name"],
            "dep_time": dep_tm,
            "arr_time": arr_tm,
            "day_offset": span_days,
            "trip_time": _format_time_span(dep_tm, arr_tm, span_days),
            "route": f"{s_from['name']}-{s_to['name']}",
        })
    return segs


def _hhmm_to_minutes(tm: str) -> int | None:
    m = re.match(r"^(\d{1,2}):(\d{2})$", str(tm or "").strip())
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return hh * 60 + mm
    return None


def _compute_train_day_offset(
    stops: list[dict[str, Any]] | None,
    dep_time: str = "",
    arr_time: str = "",
) -> int:
    """Compute arrival day offset (+0, +1, +2, ...) by walking stop times sequentially."""
    if isinstance(stops, list) and len(stops) >= 2:
        day_offset = 0
        prev_m: int | None = None
        for st in stops:
            if not isinstance(st, dict):
                continue
            for fld in ("arrive_time", "start_time"):
                cur_m = _hhmm_to_minutes(str(st.get(fld) or "").strip())
                if cur_m is None:
                    continue
                if prev_m is not None and cur_m < prev_m:
                    day_offset += 1
                prev_m = cur_m
        if day_offset > 0 or prev_m is not None:
            return day_offset
    d_m = _hhmm_to_minutes(dep_time)
    a_m = _hhmm_to_minutes(arr_time)
    if d_m is not None and a_m is not None and a_m < d_m:
        return 1
    return 0


def _format_time_span(dep_tm: str, arr_tm: str, day_offset: int = 0) -> str:
    d_s = str(dep_tm or "").strip()
    a_s = str(arr_tm or "").strip()
    if d_s and a_s:
        off = int(day_offset or 0)
        if off <= 0:
            d_m, a_m = _hhmm_to_minutes(d_s), _hhmm_to_minutes(a_s)
            if d_m is not None and a_m is not None and a_m < d_m:
                off = 1
        return f"{d_s}-{a_s}(+{off})" if off > 0 else f"{d_s}-{a_s}"
    return d_s


def _extract_leg_day_offset(time_seg: str) -> int:
    """Extract +N day offset from a single leg time string like '20:20-06:51(+1)' or infer +1 when arr < dep."""
    s = str(time_seg or "").strip()
    if not s:
        return 0
    m = re.search(r"\(\+(\d+)\)|(?<![0-9:])\+(\d+)\b", s)
    if m:
        val = int(m.group(1) or m.group(2) or 0)
        if 0 <= val <= 7:
            return val
    hhmms = re.findall(r"(\d{1,2})[:：](\d{2})", s)
    if len(hhmms) >= 2:
        d_m = int(hhmms[0][0]) * 60 + int(hhmms[0][1])
        a_m = int(hhmms[-1][0]) * 60 + int(hhmms[-1][1])
        if a_m < d_m:
            return 1
    return 0


def _effective_trip_date(tr: dict[str, Any]) -> tuple[str, int]:
    """Return (effective_venue_date, day_offset).

    - arrival: last leg's date + arrival day_offset (+1/+2/+N for overnight/multi-day trips).
    - departure: first leg's departure date (+0; guest checks out & departs venue on departure day).
    """
    direction = "departure" if tr.get("direction") == "departure" else "arrival"
    base_day = str(tr.get("trip_date") or "").strip()
    legs = _reconcile_trip_legs(tr)
    if legs:
        prim = next((lg for lg in legs if lg.get("is_primary")), legs[0] if direction == "departure" else legs[-1])
        if prim.get("date"):
            base_day = str(prim["date"]).strip()
    if not _parse_iso_ymd(base_day):
        return base_day, 0
    if direction == "departure":
        return base_day, 0
    raw_time = str(tr.get("trip_time") or "").strip()
    t_segs = [x.strip() for x in re.split(r"[/；;]+", raw_time) if x.strip()] if raw_time else []
    pick_tseg = t_segs[-1] if t_segs else raw_time
    offset = _extract_leg_day_offset(pick_tseg)
    return (_add_days_iso(base_day, offset) if offset > 0 else base_day), offset


def _trip_needs_schedule_fill(tr: dict[str, Any]) -> bool:
    """True when trip_time or route is blank, mistakenly stores a pure date, or still has unresolved '待查' placeholders."""
    if _is_self_travel_no(str(tr.get("transport_no") or "")):
        return False
    tm = str(tr.get("trip_time") or "").strip()
    rt = str(tr.get("route") or tr.get("terminal") or "").strip()
    return (not tm) or bool(_PURE_DATE_ONLY_RE.match(tm)) or (not rt) or ("待查" in tm) or ("待查" in rt)


def _build_leg_candidates(info: dict[str, Any] | None) -> list[dict[str, Any] | None]:
    """Return candidate segment options for a single flight/train entry.

    For through-flights with >=2 segments (e.g. MU5613 PVG->HRB->HEK), returns the
    full through-flight summary plus each individual leg so connecting trips can pick
    the segment that matches the adjacent leg's airport and layover window.
    """
    if not info:
        return [None]
    dep_tm = str(info.get("dep_time") or "").strip()
    arr_tm = str(info.get("arr_time") or "").strip()
    dep_st = str(info.get("dep_station") or "").strip()
    arr_st = str(info.get("arr_station") or "").strip()
    trip_time = str(info.get("trip_time") or "").strip() or (f"{dep_tm}-{arr_tm}" if dep_tm and arr_tm else dep_tm)
    route = str(info.get("route") or "").strip() or (f"{dep_st}-{arr_st}" if dep_st and arr_st else (dep_st or arr_st))

    raw_segs = info.get("segments")
    if not isinstance(raw_segs, list):
        sj = str(info.get("segments_json") or "").strip()
        if sj:
            try:
                parsed = json.loads(sj)
                if isinstance(parsed, list):
                    raw_segs = parsed
            except Exception:
                raw_segs = []
    segs = [s for s in (raw_segs or []) if isinstance(s, dict)]

    full_dep_iata = str(info.get("dep_iata") or (segs[0].get("dep_iata") if segs else "") or "").strip().upper()
    full_arr_iata = str(info.get("arr_iata") or (segs[-1].get("arr_iata") if segs else "") or "").strip().upper()

    cands: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()

    def _add(cand: dict[str, Any]) -> None:
        key = (cand["dep_station"], cand["arr_station"], cand["dep_time"], cand["arr_time"])
        if key not in seen:
            seen.add(key)
            cand["key"] = f"{cand['dep_station']}|{cand['arr_station']}|{cand['dep_time']}|{cand['arr_time']}"
            cands.append(cand)

    first_dep_st = str(segs[0].get("dep_station") or segs[0].get("dep_iata") or "").strip() if len(segs) >= 2 else ""
    last_arr_st = str(segs[-1].get("arr_station") or segs[-1].get("arr_iata") or "").strip() if len(segs) >= 2 else ""
    first_dep_tm = str(segs[0].get("dep_time") or "").strip() if len(segs) >= 2 else ""
    last_arr_tm = str(segs[-1].get("arr_time") or "").strip() if len(segs) >= 2 else ""

    is_active_full = (len(segs) < 2) or (dep_st == first_dep_st and arr_st == last_arr_st)
    _add({
        "dep_iata": full_dep_iata,
        "arr_iata": full_arr_iata,
        "dep_station": dep_st,
        "arr_station": arr_st,
        "dep_time": dep_tm,
        "arr_time": arr_tm,
        "trip_time": trip_time,
        "route": route,
        "is_full": is_active_full,
    })

    if len(segs) >= 2:
        full_time = f"{first_dep_tm}-{last_arr_tm}" if first_dep_tm and last_arr_tm else first_dep_tm
        full_route = f"{first_dep_st}-{last_arr_st}" if first_dep_st and last_arr_st else (first_dep_st or last_arr_st)
        if full_time or full_route:
            _add({
                "dep_iata": str(segs[0].get("dep_iata") or "").strip().upper(),
                "arr_iata": str(segs[-1].get("arr_iata") or "").strip().upper(),
                "dep_station": first_dep_st,
                "arr_station": last_arr_st,
                "dep_time": first_dep_tm,
                "arr_time": last_arr_tm,
                "trip_time": full_time,
                "route": full_route,
                "is_full": True,
            })
        for s in segs:
            s_dep_tm = str(s.get("dep_time") or "").strip()
            s_arr_tm = str(s.get("arr_time") or "").strip()
            s_dep_st = str(s.get("dep_station") or "").strip()
            s_arr_st = str(s.get("arr_station") or "").strip()
            s_dep_iata = str(s.get("dep_iata") or "").strip().upper()
            s_arr_iata = str(s.get("arr_iata") or "").strip().upper()
            s_off = int(s.get("day_offset") or 0)
            s_time = str(s.get("trip_time") or "").strip() or (_format_time_span(s_dep_tm, s_arr_tm, s_off) if s_dep_tm and s_arr_tm else s_dep_tm)
            s_route = str(s.get("route") or "").strip() or (f"{s_dep_st}-{s_arr_st}" if s_dep_st and s_arr_st else (s_dep_st or s_arr_st))
            if s_time or s_route:
                _add({
                    "dep_iata": s_dep_iata,
                    "arr_iata": s_arr_iata,
                    "dep_station": s_dep_st,
                    "arr_station": s_arr_st,
                    "dep_time": s_dep_tm,
                    "arr_time": s_arr_tm,
                    "trip_time": s_time,
                    "route": s_route,
                    "is_full": False,
                })

    return cands


def _resolve_connecting_legs(legs_info: list[dict[str, Any] | None]) -> list[dict[str, Any] | None]:
    """Select the highest-confidence segment chain for multi-leg connecting flights."""
    if len(legs_info) <= 1:
        return [_build_leg_candidates(legs_info[0])[0]] if legs_info else []

    cand_lists = [_build_leg_candidates(info) for info in legs_info]
    if all(len(cl) <= 1 for cl in cand_lists):
        return [cl[0] for cl in cand_lists]

    best_chain: tuple[dict[str, Any] | None, ...] | None = None
    best_score = -10**9

    for chain in product(*cand_lists):
        score = 0
        for idx in range(len(chain) - 1):
            prev = chain[idx]
            curr = chain[idx + 1]
            if not prev or not curr:
                continue
            p_iata, c_iata = prev.get("arr_iata") or "", curr.get("dep_iata") or ""
            p_st = _station_base_name(prev.get("arr_station") or "")
            c_st = _station_base_name(curr.get("dep_station") or "")
            p_city = _station_city_name(prev.get("arr_station") or "")
            c_city = _station_city_name(curr.get("dep_station") or "")
            if p_iata and c_iata and p_iata == c_iata:
                score += 100
            elif p_st and c_st and p_st == c_st:
                score += 100
            elif p_st and c_st and (p_st in c_st or c_st in p_st):
                score += 90
            elif p_city and c_city and p_city == c_city:
                score += 75
            elif (p_iata and c_iata and p_iata != c_iata) or (p_st and c_st):
                score -= 40

            arr_m = _hhmm_to_minutes(prev.get("arr_time") or "")
            dep_m = _hhmm_to_minutes(curr.get("dep_time") or "")
            if arr_m is not None and dep_m is not None:
                gap = dep_m - arr_m
                if 30 <= gap <= 600:
                    score += 60
                elif 0 <= gap < 30:
                    score += 25
                elif gap > 600:
                    score += 10
                else:
                    score -= 60

        score += sum(1 for c in chain if c and c.get("is_full"))
        if score > best_score:
            best_score = score
            best_chain = chain

    return list(best_chain) if best_chain is not None else [cl[0] for cl in cand_lists]


_CITY_AIRPORT_ALIASES: dict[str, tuple[str, ...]] = {
    "黑河": ("黑河", "瑷珲", "HEK"),
    "哈尔滨": ("哈尔滨", "太平", "HRB"),
    "北京": ("北京", "首都", "大兴", "PEK", "PKX"),
    "上海": ("上海", "虹桥", "浦东", "SHA", "PVG"),
    "广州": ("广州", "白云", "CAN"),
    "深圳": ("深圳", "宝安", "SZX"),
    "成都": ("成都", "双流", "天府", "CTU", "TFU"),
    "海拉尔": ("海拉尔", "呼伦贝尔", "东山", "HLD"),
    "牙克石": ("牙克石", "海拉尔", "东山"),
    "漠河": ("漠河", "古莲", "OHE"),
    "三亚": ("三亚", "凤凰", "SYX"),
    "海口": ("海口", "美兰", "HAK"),
    "西安": ("西安", "咸阳", "XIY"),
    "杭州": ("杭州", "萧山", "HGH"),
    "重庆": ("重庆", "江北", "CKG"),
    "昆明": ("昆明", "长水", "KMG"),
    "乌鲁木齐": ("乌鲁木齐", "地窝堡", "天山", "URC"),
    "长春": ("长春", "龙嘉", "CGQ"),
    "沈阳": ("沈阳", "桃仙", "SHE"),
    "大连": ("大连", "周水子", "DLC"),
    "青岛": ("青岛", "胶东", "TAO"),
    "南京": ("南京", "禄口", "NKG"),
    "武汉": ("武汉", "天河", "WUH"),
    "长沙": ("长沙", "黄花", "CSX"),
    "厦门": ("厦门", "高崎", "XMN"),
    "拉萨": ("拉萨", "贡嘎", "LXA"),
    "桂林": ("桂林", "两江", "KWL"),
    "丽江": ("丽江", "三义", "LJG"),
    "西双版纳": ("西双版纳", "嘎洒", "JHG"),
    "敦煌": ("敦煌", "莫高", "DNH"),
}


def _infer_dest_keywords(task_title: str) -> tuple[str, ...]:
    """Infer project destination city & airport keywords from task_title."""
    title = str(task_title or "").strip()
    if not title:
        return ()
    kws: list[str] = []
    for city, aliases in _CITY_AIRPORT_ALIASES.items():
        if city in title or any(a in title for a in aliases):
            for a in aliases:
                if a not in kws:
                    kws.append(a)
    return tuple(kws)


def _extract_trip_legs(
    text: str,
    *,
    direction: str = "arrival",
    start_at: str = "",
    due_at: str = "",
    default_year: int = 0,
    task_title: str = "",
) -> list[dict[str, Any]]:
    """Extract ordered, deduplicated (date, code) trip legs and mark destination-anchored primary leg.

    Handles messy multi-leg / cross-day layover text (e.g., Beijing->Harbin on 12/23, Harbin->Heihe
    on 12/25 with pasted duplicate lines) by:
      1. Matching all YYYY-MM-DD / M月D日 date tokens and flight/train codes with character spans;
      2. Binding each code to its nearest preceding date token (or nearest following date if none precedes);
      3. Deduplicating by (date, code) in order while merging surrounding context snippets;
      4. Selecting the primary leg anchored to the project destination city (from task_title),
         falling back to last leg for 'arrival' and first leg for 'departure'.
    """
    src = str(text or "").strip()
    if not src:
        return []

    # 1. Collect all date spans (YMD first, then non-overlapping MD)
    date_spans: list[tuple[int, int, str]] = []
    for m in _DATE_YMD_RE.finditer(src):
        y, mm, dd = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 2000 <= y <= 2099 and 1 <= mm <= 12 and 1 <= dd <= 31:
            date_spans.append((m.start(), m.end(), f"{y:04d}-{mm:02d}-{dd:02d}"))
    for m in _DATE_MD_RE.finditer(src):
        ms, me = m.start(), m.end()
        if any(not (me <= ds or ms >= de) for ds, de, _ in date_spans):
            continue
        mm, dd = int(m.group(1)), int(m.group(2))
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            y = _resolve_year_for_md(mm, dd, start_at=start_at, due_at=due_at, default_year=default_year)
            date_spans.append((ms, me, f"{y:04d}-{mm:02d}-{dd:02d}"))
    date_spans.sort(key=lambda x: x[0])

    # 2. Collect all flight/train code matches
    code_matches = [(m.start(), m.end(), m.group(1).upper()) for m in _FLIGHT_OR_TRAIN_RE.finditer(src)]
    if not code_matches:
        return []

    # 3. Bind each code to nearest preceding date (fallback: nearest following date) & deduplicate
    dedup_legs: list[dict[str, Any]] = []
    key_to_idx: dict[tuple[str, str], int] = {}
    for i, (cs, ce, code) in enumerate(code_matches):
        leg_date = ""
        for ds, de, ymd in date_spans:
            if de <= cs:
                leg_date = ymd
            else:
                break
        if not leg_date and date_spans:
            for ds, de, ymd in date_spans:
                if ds >= ce:
                    leg_date = ymd
                    break
        ctx_start = code_matches[i - 1][1] if i > 0 else 0
        ctx_end = code_matches[i + 1][0] if i + 1 < len(code_matches) else len(src)
        ctx = src[ctx_start:ctx_end]

        key = (leg_date, code)
        if key in key_to_idx:
            dedup_legs[key_to_idx[key]]["_ctx"] += " " + ctx
            continue
        key_to_idx[key] = len(dedup_legs)
        dedup_legs.append({
            "date": leg_date,
            "code": code,
            "is_primary": False,
            "_ctx": ctx,
        })

    # 4. Select primary leg anchored to project destination city
    if len(dedup_legs) == 1:
        primary_idx = 0
    else:
        dest_kws = _infer_dest_keywords(task_title)
        matched_indices = [
            idx for idx, lg in enumerate(dedup_legs)
            if dest_kws and any(kw in lg["_ctx"] for kw in dest_kws)
        ]
        if str(direction or "arrival") == "departure":
            primary_idx = matched_indices[0] if matched_indices else 0
        else:
            primary_idx = matched_indices[-1] if matched_indices else (len(dedup_legs) - 1)

    result: list[dict[str, Any]] = []
    for idx, lg in enumerate(dedup_legs):
        result.append({
            "date": lg["date"],
            "code": lg["code"],
            "is_primary": idx == primary_idx,
        })
    return result


def _parse_legs_json(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            items = json.loads(raw)
        except Exception:
            items = []
    else:
        items = []
    out: list[dict[str, Any]] = []
    if isinstance(items, list):
        for it in items:
            if not isinstance(it, dict):
                continue
            code = str(it.get("code") or "").strip().upper()
            dt = str(it.get("date") or "").strip()
            if code or dt:
                out.append({
                    "date": dt,
                    "code": code,
                    "is_primary": bool(it.get("is_primary")),
                })
    return out



_TRANS_DATE_RE = re.compile(r"\b\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\b")
_TRANS_TIME_RE = re.compile(r"\b\d{1,2}[:：]\d{2}(?:\s*[-–—~至]\s*\d{1,2}[:：]\d{2})?(?:\(\+\d+\))?")


def _clean_transport_seg(seg: str) -> str:
    s = str(seg or "").strip().upper()
    if not s:
        return ""
    s = _TRANS_DATE_RE.sub(" ", s)
    s = _TRANS_TIME_RE.sub(" ", s)
    s = re.sub(r"\(\+\d+\)", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -–—~|/、,，;；")
    return s


def _normalize_transport_no(transport_no: Any) -> str:
    """Normalize multi-leg flight/train codes to 'CODE1 / CODE2' and strip accidental date/time tails."""
    raw = str(transport_no or "").strip()
    if not raw:
        return ""
    if _is_self_travel_no(raw):
        return raw.upper()
    raw_parts = [p.strip() for p in re.split(r"[/、,，]+", raw) if p.strip()]
    cleaned: list[str] = []
    for p in raw_parts:
        c = _clean_transport_seg(p)
        if c:
            cleaned.append(c)
    if not cleaned:
        return raw.upper()
    return " / ".join(cleaned)


def _split_trip_leg_codes(transport_no: str) -> list[str]:
    raw = str(transport_no or "").strip()
    if not raw or _is_self_travel_no(raw):
        return []
    norm = _normalize_transport_no(raw)
    if not norm:
        return []
    return [s.strip().upper() for s in re.split(r"[/、,，]+", norm) if s.strip()]


def _rebuild_legs_from_transport(
    transport_no: str,
    trip_date: str,
    direction: str = "arrival",
    prev_legs: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    codes = _split_trip_leg_codes(transport_no)
    if not codes:
        return []
    dir_norm = "departure" if direction == "departure" else "arrival"
    prev_date_by_code = {
        str(lg.get("code") or "").strip().upper(): str(lg.get("date") or "").strip()
        for lg in (prev_legs or [])
        if isinstance(lg, dict) and str(lg.get("code") or "").strip()
    }
    primary_idx = 0 if dir_norm == "departure" else len(codes) - 1
    out: list[dict[str, Any]] = []
    for idx, code in enumerate(codes):
        dt = prev_date_by_code.get(code) or str(trip_date or "").strip()
        out.append({"date": dt, "code": code, "is_primary": idx == primary_idx})
    return out


def _reconcile_trip_legs(tr: dict[str, Any]) -> list[dict[str, Any]]:
    """Ensure trip legs stay strictly aligned with authoritative transport_no (heals stale legs_json)."""
    raw_no = str(tr.get("transport_no") or "").strip()
    trip_date = str(tr.get("trip_date") or "").strip()
    direction = "departure" if tr.get("direction") == "departure" else "arrival"
    legs = tr.get("legs") if isinstance(tr.get("legs"), list) else _parse_legs_json(tr.get("legs_json"))
    if not raw_no:
        return []
    if _is_self_travel_no(raw_no):
        return []
    expected_codes = _split_trip_leg_codes(raw_no)
    if not expected_codes:
        return []
    leg_codes = [str(lg.get("code") or "").strip().upper() for lg in legs if isinstance(lg, dict) and str(lg.get("code") or "").strip()]
    if leg_codes == expected_codes:
        return legs
    if len(expected_codes) == 1 and len(legs) > 1:
        prim = next((lg for lg in legs if isinstance(lg, dict) and lg.get("is_primary")), None)
        if prim and str(prim.get("code") or "").strip().upper() == expected_codes[0]:
            return legs
    return _rebuild_legs_from_transport(raw_no, trip_date, direction, prev_legs=legs)

def _hash_raw_trip(t_raw: str, n_raw: str, rk_raw: str) -> str:
    payload = f"v4||{str(t_raw or '').strip()}||{str(n_raw or '').strip()}||{str(rk_raw or '').strip()}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _parse_raw_trip_cell(
    time_raw: str,
    no_raw: str,
    remark_raw: str = "",
    *,
    direction: str = "arrival",
    start_at: str = "",
    due_at: str = "",
    default_year: int = 0,
    task_title: str = "",
) -> dict[str, Any]:
    """Deterministic Python regex pre-cleaner for messy Excel flight/train cells.

    Extracts standardized YYYY-MM-DD date(s) + flight/train code(s) with:
      - Multi-leg (date, code) extraction and duplicate suppression;
      - Destination-anchored primary leg selection for cross-day layovers (so Rooms & Transfers
        align strictly with project-city arrival/departure date & code);
      - Same-day connecting flight preservation ('CODE1 / CODE2') for Worker segment-chain matching.

    Returns parse_status in:
      - 'empty': no input
      - 'clean': extracted flight/train number(s) cleanly (supports Chinese-adjacent & multi-leg)
      - 'pending_ticket': only date / short note like '统一安排' / '自费' / '待定' (no need to burn AGY tokens)
      - 'dirty': substantial unstructured travel text without a recognizable flight/train number (send to AGY)
    """
    t_str = str(time_raw or "").strip()
    n_str = str(no_raw or "").strip()
    r_str = str(remark_raw or "").strip()
    combined = "\n".join(x for x in (t_str, n_str) if x).strip()
    if not combined:
        return {
            "trip_date": "",
            "transport_no": "",
            "trip_time": "",
            "route": "",
            "remark": r_str,
            "raw_text": "",
            "parse_status": "empty",
            "legs": [],
        }

    legs = _extract_trip_legs(
        combined,
        direction=direction,
        start_at=start_at,
        due_at=due_at,
        default_year=default_year,
        task_title=task_title,
    )

    if legs:
        primary_leg = next((lg for lg in legs if lg.get("is_primary")), legs[-1])
        distinct_dates = {lg["date"] for lg in legs if lg.get("date")}
        if len(distinct_dates) > 1:
            # Cross-day layover (e.g., 12/23 Harbin + 12/25 Heihe): anchor trip_date & transport_no to primary project-city leg
            trip_date = primary_leg.get("date") or ""
            transport_no = primary_leg.get("code") or ""
        else:
            # Single-leg or same-day connecting flight (e.g., 12/24 CA1643 / MU5613): preserve connecting chain
            trip_date = primary_leg.get("date") or _normalize_trip_date(
                combined,
                start_at=start_at,
                due_at=due_at,
                default_year=default_year,
            )
            ordered_codes: list[str] = []
            for lg in legs:
                cd = lg.get("code") or ""
                if cd and cd not in ordered_codes:
                    ordered_codes.append(cd)
            transport_no = " / ".join(ordered_codes)
    else:
        self_lbl = _detect_self_travel(combined)
        transport_no = self_lbl if self_lbl else ""
        trip_date = _normalize_trip_date(
            combined,
            start_at=start_at,
            due_at=due_at,
            default_year=default_year,
        )

    # Strictly leave trip_time & route empty for flights/trains so Worker/12306 populates authoritative values;
    # for self-travel (自驾/自行前往/当地), preserve any stated time/period and mark route as 自行安排.
    if transport_no and _is_self_travel_no(transport_no):
        trip_time = _extract_self_travel_time(combined)
        route = "自行安排"
    else:
        trip_time = ""
        route = ""

    if transport_no:
        parse_status = "clean"
    else:
        # Strip recognized date & common pending-ticket phrases to see if real unstructured content remains
        leftover = _DATE_YMD_RE.sub("", combined)
        leftover = _DATE_MD_RE.sub("", leftover)
        leftover = _TIME_HM_RE.sub("", leftover)
        for w in _PENDING_TICKET_WORDS:
            leftover = leftover.replace(w, "")
        leftover = re.sub(r"[\s\-/.:,，。、；;()（）]+", "", leftover)
        parse_status = "pending_ticket" if len(leftover) <= 4 else "dirty"

    combined_flat = " ".join(x for x in (t_str, n_str) if x).strip()
    remark = r_str if r_str else (combined_flat if parse_status != "clean" else ("" if len(combined_flat) <= 24 else combined_flat))
    return {
        "trip_date": trip_date,
        "transport_no": transport_no,
        "trip_time": trip_time,
        "route": route,
        "remark": remark,
        "raw_text": combined_flat,
        "parse_status": parse_status,
        "legs": legs,
    }


def _make_guest_id(name: str = "", dept: str = "") -> str:
    """Generate an opaque, surname/dept-free surrogate primary key (`gst_<10 hex>`)."""
    return f"gst_{secrets.token_hex(5)}"


def _is_opaque_guest_id(gid: str) -> bool:
    return bool(re.match(r"^gst_[0-9a-f]{8,}$", str(gid or "").strip()))


def _normalize_slots(raw_slots: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if isinstance(raw_slots, str):
        try:
            raw_slots = json.loads(raw_slots)
        except Exception:
            raw_slots = []
    if not isinstance(raw_slots, list):
        return out
    seen_guests: set[str] = set()
    for item in raw_slots:
        if isinstance(item, str):
            gid = item.strip()
            if gid and gid not in seen_guests:
                seen_guests.add(gid)
                out.append({"type": "guest", "guest_id": gid})
        elif isinstance(item, dict):
            stype = str(item.get("type") or "guest").strip().lower()
            if stype == "placeholder":
                lbl = str(item.get("label") or "预留占位").strip() or "预留占位"
                entry: dict[str, str] = {"type": "placeholder", "label": lbl}
                pid = str(item.get("id") or "").strip()
                if pid:
                    entry["id"] = pid
                out.append(entry)
            else:
                gid = str(item.get("guest_id") or item.get("id") or "").strip()
                if gid and gid not in seen_guests:
                    seen_guests.add(gid)
                    out.append({"type": "guest", "guest_id": gid})
    return out


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_PURE_NEG_NUM_RE = re.compile(r"^-\d+(?:\.\d+)?$")
_BAD_SHEET_CHARS_RE = re.compile(r"[\[\]:*?/\\]")


def _safe_excel_cell(val: Any) -> str:
    """Neutralize Excel/CSV formula injection (=, +, -, @, tab, CR) on untrusted string export."""
    s = "" if val is None else str(val)
    if s and s[0] in _FORMULA_PREFIXES and not _PURE_NEG_NUM_RE.fullmatch(s):
        return "'" + s
    return s


def _safe_sheet_title(name: str, fallback: str = "Sheet1") -> str:
    cleaned = _BAD_SHEET_CHARS_RE.sub("_", str(name or "")).strip(" '")
    return (cleaned or fallback)[:31]


def _write_xlsx_table(path: Path, sheet_name: str, rows: list[list[str]]) -> None:
    """Write a clean .xlsx file using openpyxl if available, else pure-stdlib minimal xlsx."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import openpyxl  # type: ignore
        from openpyxl.styles import Font, PatternFill  # type: ignore

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = _safe_sheet_title(sheet_name, "Sheet1")
        header_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
        header_font = Font(bold=True)
        for r_idx, row in enumerate(rows, 1):
            for c_idx, val in enumerate(row, 1):
                cell = ws.cell(row=r_idx, column=c_idx, value=_safe_excel_cell(val))
                if r_idx == 1:
                    cell.fill = header_fill
                    cell.font = header_font
        wb.save(path)
        return
    except Exception:
        pass

    # Pure-stdlib fallback
    def _col(idx: int) -> str:
        res = ""
        n = idx + 1
        while n > 0:
            n, rem = divmod(n - 1, 26)
            res = chr(65 + rem) + res
        return res

    row_xmls: list[str] = []
    for r_idx, row in enumerate(rows, 1):
        cells = []
        for c_idx, val in enumerate(row):
            if val == "":
                continue
            ref = f"{_col(c_idx)}{r_idx}"
            cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{xml_escape(_safe_excel_cell(val))}</t></is></c>')
        row_xmls.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xmls)}</sheetData></worksheet>'
    )
    safe_name = xml_escape(_safe_sheet_title(sheet_name, "Sheet1"), {'"': "&quot;", "'": "&apos;"})
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{safe_name}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '</Relationships>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    ct_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", ct_xml)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)



_TRAIN_CODE_RE = re.compile(r"(?<![A-Z0-9])([GDCKZ]\d{1,4}|[TVNYSL]\d{2,4})(?![A-Z0-9])")
_FLIGHT_CODE_RE = re.compile(r"(?<![A-Z0-9])([A-Z]{2}|[A-Z]\d|\d[A-Z])0*(\d{3,4})(?![A-Z0-9])")
_TRAIN_PREFIX_SINGLE = set("GDCKTZNYSLV")



def _write_xlsx_sheets(path: Path, sheets: list[tuple[str, list[list[str]]]]) -> None:
    """Write a multi-sheet .xlsx workbook using openpyxl if available, else fallback to first sheet."""
    if not sheets:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import openpyxl  # type: ignore
        from openpyxl.styles import Font, PatternFill  # type: ignore

        wb = openpyxl.Workbook()
        header_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
        header_font = Font(bold=True)
        for s_idx, (sheet_name, rows) in enumerate(sheets):
            ws = wb.active if s_idx == 0 else wb.create_sheet()
            ws.title = _safe_sheet_title(sheet_name, f"Sheet{s_idx + 1}")
            for r_idx, row in enumerate(rows, 1):
                for c_idx, val in enumerate(row, 1):
                    cell = ws.cell(row=r_idx, column=c_idx, value=_safe_excel_cell(val))
                    if r_idx == 1:
                        cell.fill = header_fill
                        cell.font = header_font
        wb.save(path)
        return
    except Exception:
        pass
    _write_xlsx_table(path, sheets[0][0], sheets[0][1])


def _extract_transfer_leg_info(tr: dict[str, Any]) -> tuple[str, str, str, str]:
    """Resolve (day, code, effective_time, station) for pickup/dropoff, collapsing connecting flights to primary leg."""
    direction = "departure" if tr.get("direction") == "departure" else "arrival"
    day = str(tr.get("trip_date") or "").strip()
    raw_no = str(tr.get("transport_no") or "").strip().upper()
    legs = _reconcile_trip_legs(tr)

    # 1. Primary code & day from legs (or connecting chain split by '/')
    code = raw_no
    if legs:
        prim = next((lg for lg in legs if lg.get("is_primary")), legs[0] if direction == "departure" else legs[-1])
        if prim.get("code"):
            code = str(prim["code"]).strip().upper()
        if prim.get("date"):
            day = str(prim["date"]).strip()
    elif any(sep in raw_no for sep in ("/", "、", ",", "，")):
        segs = [s.strip() for s in re.split(r"[/、,，]+", raw_no) if s.strip()]
        if segs:
            code = segs[0] if direction == "departure" else segs[-1]

    # 2. Effective time: landing time (last HH:MM) for arrival; takeoff time (first HH:MM) for departure
    raw_time = str(tr.get("trip_time") or "").strip()
    eff_time = ""
    if raw_time:
        t_segs = [s.strip() for s in re.split(r"[/；;]+", raw_time) if s.strip()]
        pick_tseg = (t_segs[0] if direction == "departure" else t_segs[-1]) if t_segs else raw_time
        hhmms = re.findall(r"(\d{1,2})[:：](\d{2})", pick_tseg)
        if hhmms:
            h, m = hhmms[0] if direction == "departure" else hhmms[-1]
            eff_time = f"{int(h):02d}:{m}"
        else:
            eff_time = pick_tseg
        if direction == "arrival" and _parse_iso_ymd(day):
            day_off = _extract_leg_day_offset(pick_tseg)
            if day_off > 0:
                day = _add_days_iso(day, day_off)

    # 3. Station: last segment's destination for arrival; first segment's origin for departure
    route = str(tr.get("route") or "").strip()
    term = str(tr.get("terminal") or "").strip()
    station = ""
    if route:
        r_segs = [s.strip() for s in re.split(r"[/；;]+", route) if s.strip()]
        pick_rseg = (r_segs[0] if direction == "departure" else r_segs[-1]) if r_segs else route
        parts = [x.strip() for x in re.split(r"[-—–→>至到]+", pick_rseg) if x.strip()]
        if len(parts) >= 2:
            station = (parts[0] if direction == "departure" else parts[-1])[:18]
        elif len(parts) == 1:
            station = parts[0][:18]
    if not station and term:
        station = term[:18]
    if not station:
        if _is_self_travel_no(raw_no):
            station = "自行安排"
        elif re.match(r"^(?:[GDCZK]\d+|[TVNYSL]\d{2,})", code):
            station = "高铁/火车站"
        elif code:
            station = "机场"
        else:
            station = "待定站点"

    return day, (code or "未填车次"), eff_time, station


def _extract_transfer_station(tr: dict[str, Any]) -> str:
    return _extract_transfer_leg_info(tr)[3]

def _split_transport_codes(raw_no: str) -> list[tuple[str, str]]:
    """Split raw transport_no (including connecting legs like 'CA1643 / EU2795' or 'G213/G108') into (kind, code)."""
    s = str(raw_no or "").upper()
    if not s.strip():
        return []
    parts = [seg.strip() for seg in re.split(r"[/+,，、;；\s]+", s) if seg.strip()]
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for part in parts:
        tm = _TRAIN_CODE_RE.search(part)
        if tm:
            code = tm.group(1)
            if code not in seen:
                seen.add(code)
                out.append(("train", code))
            continue
        fm = _FLIGHT_CODE_RE.search(part)
        if fm:
            carrier, num = fm.group(1), fm.group(2)
            code = f"{carrier}{num}"
            if code not in seen:
                seen.add(code)
                out.append(("flight", code))
            continue
    return out


def _make_ssl_context(insecure_ssl: bool = False) -> ssl.SSLContext:
    if insecure_ssl:
        return ssl._create_unverified_context()
    try:
        import certifi  # type: ignore
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _build_urllib_opener(proxy_url: str = "", *, insecure_ssl: bool = False) -> urllib.request.OpenerDirector:
    handlers: list[Any] = [NoRedirectHandler()]
    px = str(proxy_url or "").strip()
    if not px:
        px = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or ""
    if px:
        is_srv = os.environ.get("WORKDESK_SERVER_MODE", "").strip() == "1"
        validate_outbound_url(px, allow_http=True, allow_private=not is_srv, label="代理地址")
        handlers.append(urllib.request.ProxyHandler({"http": px, "https": px}))
    handlers.append(urllib.request.HTTPSHandler(context=_make_ssl_context(insecure_ssl)))
    return urllib.request.build_opener(*handlers)


def _call_flight_worker_health(
    worker_url: str,
    worker_token: str = "",
    proxy_url: str = "",
    insecure_ssl: bool = False,
) -> dict[str, Any]:
    base = str(worker_url or "").strip().rstrip("/")
    if not base:
        raise ValueError("请先填写 Cloudflare Worker 地址")
    is_srv = os.environ.get("WORKDESK_SERVER_MODE", "").strip() == "1"
    validate_outbound_url(base, allow_http=not is_srv, label="航班 Worker 地址")
    opener = _build_urllib_opener(proxy_url, insecure_ssl=insecure_ssl)
    headers = {"User-Agent": "zywoo-workdesk/1.1.8"}
    tok = str(worker_token or "").strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
        headers["X-Auth-Token"] = tok
    req = urllib.request.Request(f"{base}/health", headers=headers, method="GET")
    with opener.open(req, timeout=12) as resp:
        health = json.loads(read_bounded(resp, max_bytes=1 * 1024 * 1024).decode("utf-8", errors="replace"))
    # If auth is enabled, also verify token via a lightweight lookup
    if health.get("auth_enabled"):
        req2 = urllib.request.Request(
            f"{base}/lookup?code=EU2795",
            headers=headers,
            method="GET",
        )
        try:
            with opener.open(req2, timeout=15) as resp2:
                sample = json.loads(read_bounded(resp2, max_bytes=1 * 1024 * 1024).decode("utf-8", errors="replace"))
                health["auth_verified"] = True
                health["sample_ok"] = bool(sample.get("ok"))
        except urllib.error.HTTPError as he:
            if he.code == 401:
                raise ValueError("Worker 密钥（AUTH_TOKEN）校验失败（401 Unauthorized）") from he
            health["auth_verified"] = True
            health["sample_ok"] = False
    else:
        health["auth_verified"] = True
    return health


def _call_flight_worker_batch(
    worker_url: str,
    worker_token: str,
    items: list[dict[str, str]],
    proxy_url: str = "",
    nocache: bool = False,
    insecure_ssl: bool = False,
) -> list[dict[str, Any]]:
    base = str(worker_url or "").strip().rstrip("/")
    if not base or not items:
        return []
    is_srv = os.environ.get("WORKDESK_SERVER_MODE", "").strip() == "1"
    validate_outbound_url(base, allow_http=not is_srv, label="航班 Worker 地址")
    opener = _build_urllib_opener(proxy_url, insecure_ssl=insecure_ssl)
    headers = {
        "User-Agent": "zywoo-workdesk/1.1.8",
        "Content-Type": "application/json",
    }
    tok = str(worker_token or "").strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
        headers["X-Auth-Token"] = tok
    all_results: list[dict[str, Any]] = []
    # Send in chunks of 40 so each Worker invocation stays well under subrequest limits
    for start in range(0, len(items), 40):
        chunk = items[start : start + 40]
        payload = json.dumps({"items": chunk, "nocache": bool(nocache)}).encode("utf-8")
        req = urllib.request.Request(f"{base}/batch", data=payload, headers=headers, method="POST")
        with opener.open(req, timeout=45) as resp:
            data = json.loads(read_bounded(resp, max_bytes=4 * 1024 * 1024).decode("utf-8", errors="replace"))
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            all_results.extend(data["results"])
    return all_results


def _call_train_worker_health(
    worker_url: str,
    worker_token: str = "",
    proxy_url: str = "",
    insecure_ssl: bool = False,
) -> dict[str, Any]:
    base = str(worker_url or "").strip().rstrip("/")
    if not base:
        raise ValueError("请先填写 12306 Worker 地址")
    is_srv = os.environ.get("WORKDESK_SERVER_MODE", "").strip() == "1"
    validate_outbound_url(base, allow_http=not is_srv, label="12306 Worker 地址")
    opener = _build_urllib_opener(proxy_url, insecure_ssl=insecure_ssl)
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    tok = str(worker_token or "").strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
        headers["X-Auth-Token"] = tok
    req = urllib.request.Request(f"{base}/health", headers=headers, method="GET")
    with opener.open(req, timeout=12) as resp:
        health = json.loads(read_bounded(resp, max_bytes=1 * 1024 * 1024).decode("utf-8", errors="replace"))
    if not isinstance(health, dict):
        raise ValueError("12306 Worker 返回格式异常")
    if health.get("auth_enabled"):
        req2 = urllib.request.Request(
            f"{base}/train?code=G1&date={datetime.now().strftime('%Y-%m-%d')}",
            headers=headers,
            method="GET",
        )
        try:
            with opener.open(req2, timeout=15) as r2:
                _ = read_bounded(r2, max_bytes=1 * 1024 * 1024)
            health["auth_verified"] = True
        except urllib.error.HTTPError as he:
            if he.code in (401, 403):
                raise ValueError("12306 Worker 密钥校验失败（401），请核对 AUTH_TOKEN")
            health["auth_verified"] = True
    return health


def _call_train_worker_lookup(
    worker_url: str,
    worker_token: str,
    train_code: str,
    trip_date: str,
    *,
    proxy_url: str = "",
    insecure_ssl: bool = False,
) -> dict[str, Any] | None:
    base = str(worker_url or "").strip().rstrip("/")
    code = str(train_code or "").strip().upper()
    dt = str(trip_date or "").strip()
    if not base or not code or not dt:
        return None
    is_srv = os.environ.get("WORKDESK_SERVER_MODE", "").strip() == "1"
    validate_outbound_url(base, allow_http=not is_srv, label="12306 Worker 地址")
    opener = _build_urllib_opener(proxy_url, insecure_ssl=insecure_ssl)
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    tok = str(worker_token or "").strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
        headers["X-Auth-Token"] = tok
    qs = urllib.parse.urlencode({"code": code, "date": dt})
    req = urllib.request.Request(f"{base}/train?{qs}", headers=headers, method="GET")
    try:
        with opener.open(req, timeout=15) as resp:
            data = json.loads(read_bounded(resp, max_bytes=2 * 1024 * 1024).decode("utf-8", errors="replace"))
        if not isinstance(data, dict) or not data.get("ok"):
            return None
        dep_st = str(data.get("dep_station") or "").strip()
        arr_st = str(data.get("arr_station") or "").strip()
        dep_tm = str(data.get("dep_time") or "").strip()
        arr_tm = str(data.get("arr_time") or "").strip()
        if not dep_st or not arr_st:
            return None
        stops_list = data.get("stops") if isinstance(data.get("stops"), list) else []
        day_off = int(data.get("day_offset") or 0) or _compute_train_day_offset(stops_list, dep_tm, arr_tm)
        return {
            "ok": True,
            "code": code,
            "date": dt,
            "transport_type": "train",
            "airline": "铁路12306",
            "dep_time": dep_tm,
            "arr_time": arr_tm,
            "day_offset": day_off,
            "dep_station": dep_st,
            "arr_station": arr_st,
            "is_estimated": False,
            "source": "12306_worker",
            "stops": stops_list,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _call_flight_worker_route(
    worker_url: str,
    worker_token: str,
    origin: str,
    destination: str,
    trip_date: str,
    *,
    dep_after: str = "",
    dep_before: str = "",
    carrier: str = "",
    include_codeshare: bool = False,
    nocache: bool = False,
    proxy_url: str = "",
    insecure_ssl: bool = False,
) -> dict[str, Any]:
    base = str(worker_url or "").strip().rstrip("/")
    if not base:
        return {"ok": False, "error": "未配置航班 Worker 地址"}
    is_srv = os.environ.get("WORKDESK_SERVER_MODE", "").strip() == "1"
    validate_outbound_url(base, allow_http=not is_srv, label="航班 Worker 地址")
    opener = _build_urllib_opener(proxy_url, insecure_ssl=insecure_ssl)
    headers = {"User-Agent": "zywoo-workdesk/2.0.0"}
    tok = str(worker_token or "").strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
        headers["X-Auth-Token"] = tok
    params: dict[str, str] = {
        "from": str(origin or "").strip(),
        "to": str(destination or "").strip(),
        "date": str(trip_date or "").strip(),
    }
    if dep_after:
        params["dep_after"] = str(dep_after).strip()
    if dep_before:
        params["dep_before"] = str(dep_before).strip()
    if carrier:
        params["carrier"] = str(carrier).strip().upper()
    if include_codeshare:
        params["codeshare"] = "1"
    if nocache:
        params["nocache"] = "1"
    qs = urllib.parse.urlencode(params)
    req = urllib.request.Request(f"{base}/route?{qs}", headers=headers, method="GET")
    try:
        with opener.open(req, timeout=30) as resp:
            data = json.loads(read_bounded(resp, max_bytes=4 * 1024 * 1024).decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else {"ok": False, "error": "航班 Worker 返回格式异常"}
    except urllib.error.HTTPError as he:
        body = ""
        try:
            body = read_bounded(he, max_bytes=65536).decode("utf-8", errors="replace")
            parsed = json.loads(body)
            if isinstance(parsed, dict) and parsed.get("error"):
                if he.code == 404 and str(parsed.get("error")) == "Not Found":
                    return {"ok": False, "error": "当前航班 Worker 尚未更新至支持 /route 的版本，请先将新版 flight.js 部署到 Cloudflare Worker。"}
                return {"ok": False, "error": str(parsed["error"]), "status": he.code}
        except Exception:
            pass
        if he.code == 404:
            return {"ok": False, "error": "当前航班 Worker 尚未更新至支持 /route 的版本，请先将新版 flight.js 部署到 Cloudflare Worker。"}
        return {"ok": False, "error": f"航班 Worker 请求失败（HTTP {he.code}）{': ' + body[:160] if body else ''}"}
    except Exception as exc:
        return {"ok": False, "error": f"航班 Worker 请求异常：{exc}"}


def _call_flight_worker_airport(
    worker_url: str,
    worker_token: str,
    airport: str,
    board_type: str,
    trip_date: str,
    *,
    dep_after: str = "",
    dep_before: str = "",
    carrier: str = "",
    include_codeshare: bool = False,
    nocache: bool = False,
    proxy_url: str = "",
    insecure_ssl: bool = False,
) -> dict[str, Any]:
    base = str(worker_url or "").strip().rstrip("/")
    if not base:
        return {"ok": False, "error": "未配置航班 Worker 地址"}
    is_srv = os.environ.get("WORKDESK_SERVER_MODE", "").strip() == "1"
    validate_outbound_url(base, allow_http=not is_srv, label="航班 Worker 地址")
    opener = _build_urllib_opener(proxy_url, insecure_ssl=insecure_ssl)
    headers = {"User-Agent": "zywoo-workdesk/2.0.0"}
    tok = str(worker_token or "").strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
        headers["X-Auth-Token"] = tok
    btype = "arrivals" if str(board_type or "").strip().lower() in ("arrivals", "arr", "in", "进港", "到达") else "departures"
    params: dict[str, str] = {
        "airport": str(airport or "").strip(),
        "type": btype,
        "date": str(trip_date or "").strip(),
    }
    if dep_after:
        params["dep_after"] = str(dep_after).strip()
    if dep_before:
        params["dep_before"] = str(dep_before).strip()
    if carrier:
        params["carrier"] = str(carrier).strip().upper()
    if include_codeshare:
        params["codeshare"] = "1"
    if nocache:
        params["nocache"] = "1"
    qs = urllib.parse.urlencode(params)
    req = urllib.request.Request(f"{base}/airport?{qs}", headers=headers, method="GET")
    try:
        with opener.open(req, timeout=30) as resp:
            data = json.loads(read_bounded(resp, max_bytes=4 * 1024 * 1024).decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else {"ok": False, "error": "航班 Worker 返回格式异常"}
    except urllib.error.HTTPError as he:
        if he.code == 404:
            return {"ok": False, "error": "当前航班 Worker 尚未更新至支持 /airport 的版本，请先将新版 flight.js 部署到 Cloudflare Worker。"}
        return {"ok": False, "error": f"航班 Worker 请求失败（HTTP {he.code}）"}
    except Exception as exc:
        return {"ok": False, "error": f"航班 Worker 请求异常：{exc}"}


def _call_train_worker_tickets(
    worker_url: str,
    worker_token: str,
    origin: str,
    destination: str,
    trip_date: str,
    *,
    dep_after: str = "",
    dep_before: str = "",
    train_types: str = "",
    only_available: bool = False,
    purpose: str = "ADULT",
    proxy_url: str = "",
    insecure_ssl: bool = False,
) -> dict[str, Any]:
    base = str(worker_url or "").strip().rstrip("/")
    if not base:
        return {"ok": False, "error": "未配置 12306 Worker 地址"}
    is_srv = os.environ.get("WORKDESK_SERVER_MODE", "").strip() == "1"
    validate_outbound_url(base, allow_http=not is_srv, label="12306 Worker 地址")
    opener = _build_urllib_opener(proxy_url, insecure_ssl=insecure_ssl)
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    tok = str(worker_token or "").strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
        headers["X-Auth-Token"] = tok
    params: dict[str, str] = {
        "date": str(trip_date or "").strip(),
        "from": str(origin or "").strip(),
        "to": str(destination or "").strip(),
        "purpose": str(purpose or "ADULT").strip().upper(),
    }
    if dep_after:
        params["dep_after"] = str(dep_after).strip()
    if dep_before:
        params["dep_before"] = str(dep_before).strip()
    if train_types:
        params["train_types"] = str(train_types).strip().upper()
    if only_available:
        params["only_available"] = "1"
    qs = urllib.parse.urlencode(params)
    req = urllib.request.Request(f"{base}/tickets?{qs}", headers=headers, method="GET")
    try:
        with opener.open(req, timeout=25) as resp:
            data = json.loads(read_bounded(resp, max_bytes=4 * 1024 * 1024).decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else {"ok": False, "error": "12306 Worker 返回格式异常"}
    except urllib.error.HTTPError as he:
        body = ""
        try:
            body = read_bounded(he, max_bytes=65536).decode("utf-8", errors="replace")
            parsed = json.loads(body)
            if isinstance(parsed, dict) and parsed.get("error"):
                return {"ok": False, "error": str(parsed["error"]), "status": he.code}
        except Exception:
            pass
        return {"ok": False, "error": f"12306 Worker 请求失败（HTTP {he.code}）{': ' + body[:160] if body else ''}"}
    except Exception as exc:
        return {"ok": False, "error": f"12306 Worker 请求异常：{exc}"}


def _lookup_train_12306(train_code: str, trip_date: str) -> dict[str, Any] | None:
    """Direct domestic lookup on 12306 public train schedule endpoints (no login/cookie required)."""
    code = str(train_code or "").strip().upper()
    dt = str(trip_date or "").strip()
    if not code or not dt:
        return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", dt)
    if not m:
        return None
    ymd = f"{m.group(1)}{m.group(2)}{m.group(3)}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://kyfw.12306.cn/otn/queryTrainInfo/init",
    }
    # Direct opener (no proxy) for 12306 domestic endpoint
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        q1 = urllib.parse.urlencode({"keyword": code, "date": ymd})
        req1 = urllib.request.Request(
            f"https://search.12306.cn/search/v1/train/search?{q1}",
            headers=headers,
            method="GET",
        )
        with opener.open(req1, timeout=8) as r1:
            j1 = json.loads(r1.read().decode("utf-8", errors="replace"))
        cand_list = j1.get("data") if isinstance(j1, dict) else None
        if not isinstance(cand_list, list) or not cand_list:
            return None
        chosen = None
        for c in cand_list:
            if str(c.get("station_train_code") or "").upper() == code:
                chosen = c
                break
        if chosen is None:
            chosen = cand_list[0]
        train_no = str(chosen.get("train_no") or "").strip()
        if not train_no:
            return None
        q2 = urllib.parse.urlencode(
            {
                "train_no": train_no,
                "from_station_telecode": "AAA",
                "to_station_telecode": "AAA",
                "depart_date": dt,
            }
        )
        req2 = urllib.request.Request(
            f"https://kyfw.12306.cn/otn/czxx/queryByTrainNo?{q2}",
            headers=headers,
            method="GET",
        )
        with opener.open(req2, timeout=8) as r2:
            j2 = json.loads(r2.read().decode("utf-8", errors="replace"))
        stops = (j2.get("data") or {}).get("data") if isinstance(j2, dict) else None
        if not isinstance(stops, list) or len(stops) < 2:
            return None
        first_stop, last_stop = stops[0], stops[-1]
        dep_st = str(first_stop.get("station_name") or chosen.get("from_station") or "").strip()
        arr_st = str(last_stop.get("station_name") or chosen.get("to_station") or "").strip()
        dep_tm = str(first_stop.get("start_time") or "").strip()
        arr_tm = str(last_stop.get("arrive_time") or "").strip()
        if not dep_st or not arr_st:
            return None
        day_off = _compute_train_day_offset(stops, dep_tm, arr_tm)
        return {
            "ok": True,
            "code": code,
            "date": dt,
            "transport_type": "train",
            "airline": "铁路12306",
            "dep_time": dep_tm,
            "arr_time": arr_tm,
            "day_offset": day_off,
            "dep_station": dep_st,
            "arr_station": arr_st,
            "is_estimated": False,
            "source": "12306",
            "stops": stops,
        }
    except Exception:
        return None



def _effective_room_capacity(
    room: dict[str, Any],
    guest_rows: list[dict[str, Any]],
) -> int:
    """Compute effective capacity for a room given its active occupants on a day.

    Big-bed rooms (capacity == 1 and '大床' in room_type) allow 2 + extra_cap
    ONLY when all active occupants share the same non-empty room_group_id with
    room_pref_mode == 'paired' (e.g. couples/family with paired preference; 3
    people with extra_cap >= 1). Unpaired guests in a 1-capacity big-bed room
    remain capped at 1 + extra_cap so unrelated guests trigger overcap.
    """
    base_cap = int(room.get("capacity") or 2)
    extra_cap = int(room.get("extra_cap") or 0)
    rtype = str(room.get("room_type") or "")
    if base_cap == 1 and "大床" in rtype and len(guest_rows) >= 2:
        grp_ids = {str(g.get("room_group_id") or "").strip() for g in guest_rows}
        modes = {str(g.get("room_pref_mode") or "").strip() for g in guest_rows}
        if len(grp_ids) == 1 and "" not in grp_ids and modes == {"paired"}:
            return 2 + extra_cap
    return base_cap + extra_cap

class LogisticsStore:
    """Single-file SQLite logistics store per project (`data/logistics/<task_id>.db`)."""

    def __init__(self, data_dir: Path) -> None:
        self.base_dir = Path(data_dir) / "logistics"
        self._init_lock = threading.Lock()
        self._initialized_dbs: set[str] = set()
        self._transaction_state = threading.local()

    def db_path(self, task_id: str) -> Path:
        safe_id = validate_safe_id(task_id, "task_id")
        return resolve_within_dir(self.base_dir, f"{safe_id}.db", "保障数据库路径")

    def get_hotels_summary(self, task_id: str) -> list[dict[str, str]]:
        """Lightweight read-only hotel list lookup without full board assembly or DDL writes."""
        p = self.db_path(task_id)
        if not p.exists() or not p.is_file():
            return []
        items: list[dict[str, str]] = []
        seen: set[str] = set()
        conn = sqlite3.connect(str(p), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            try:
                row = conn.execute("SELECT value FROM meta WHERE key = 'hotels_config'").fetchone()
            except sqlite3.OperationalError:
                row = None
            if row and row["value"]:
                try:
                    hotels = json.loads(row["value"])
                except Exception:
                    hotels = []
                if isinstance(hotels, list):
                    for h in hotels:
                        if not isinstance(h, dict):
                            continue
                        hid = str(h.get("id") or "").strip()
                        hname = str(h.get("name") or "").strip()
                        if hid and hid not in seen:
                            seen.add(hid)
                            items.append({"id": hid, "name": hname or hid})
            if not items:
                try:
                    r_rows = conn.execute("SELECT DISTINCT hotel_id, hotel_name FROM rooms").fetchall()
                except sqlite3.OperationalError:
                    try:
                        r_rows = conn.execute("SELECT DISTINCT '' AS hotel_id, hotel_name FROM rooms").fetchall()
                    except sqlite3.OperationalError:
                        r_rows = []
                for r in r_rows:
                    hname = str(r["hotel_name"] or "").strip()
                    hid = str(r["hotel_id"] or (f"legacy_{hname}" if hname else "")).strip()
                    if hid and hid not in seen:
                        seen.add(hid)
                        items.append({"id": hid, "name": hname or hid})
        finally:
            conn.close()
        return items

    @contextmanager
    def _connect(self, task_id: str) -> Iterator[sqlite3.Connection]:
        active = getattr(self._transaction_state, "active", None)
        if active and active[0] == task_id:
            yield active[1]
            return
        self.base_dir.mkdir(parents=True, exist_ok=True)
        p = self.db_path(task_id)
        db_key = str(p.resolve())
        need_init = (db_key not in self._initialized_dbs) or (not p.exists())
        conn = sqlite3.connect(str(p), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON;")
            if need_init:
                with self._init_lock:
                    if (db_key not in self._initialized_dbs) or (not p.exists()):
                        conn.execute("PRAGMA journal_mode=WAL;")
                        self._init_schema(conn)
                        conn.commit()
                        self._initialized_dbs.add(db_key)
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def transaction(self, task_id: str) -> Iterator[sqlite3.Connection]:
        """Serialize read/check/write across processes, reusing the connection in nested domain calls."""
        active = getattr(self._transaction_state, "active", None)
        if active:
            if active[0] != task_id:
                raise ValueError("不可在同一事务跨项目写入")
            yield active[1]
            return
        with self._connect(task_id) as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._transaction_state.active = (task_id, conn)
            try:
                yield conn
            finally:
                self._transaction_state.active = None

    def backup_db(
        self,
        task_id: str,
        reason: str = "auto",
        keep: int = 20,
        conn: sqlite3.Connection | None = None,
    ) -> str:
        """Create a WAL-safe online SQLite snapshot under .backups/ and prune older snapshots."""
        src_path = self.db_path(task_id)
        if not src_path.exists():
            return ""
        bak_dir = src_path.parent / ".backups"
        bak_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:19]
        safe_reason = re.sub(r"[^a-zA-Z0-9_-]+", "", str(reason or "auto"))[:20] or "auto"
        bak_path = bak_dir / f"{src_path.stem}_{ts}_{safe_reason}.db"
        try:
            dst_conn = sqlite3.connect(str(bak_path), timeout=10.0)
            try:
                if conn is not None:
                    conn.backup(dst_conn)
                else:
                    with self._connect(task_id) as src_conn:
                        src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
            snaps = sorted(
                bak_dir.glob(f"{src_path.stem}_*.db"),
                key=lambda p: p.stat().st_mtime_ns,
                reverse=True,
            )
            for old_p in snaps[max(1, int(keep)):]:
                try:
                    old_p.unlink()
                except Exception:
                    pass
            return str(bak_path)
        except Exception:
            return ""


    @property
    def cache_db_path(self) -> Path:
        return self.base_dir / "transport_cache.db"

    @contextmanager
    def _connect_cache(self) -> Iterator[sqlite3.Connection]:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.cache_db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS worker_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS transport_schedule_cache (
                    trip_date TEXT NOT NULL,
                    transport_no TEXT NOT NULL,
                    transport_type TEXT NOT NULL DEFAULT 'flight',
                    airline TEXT NOT NULL DEFAULT '',
                    dep_time TEXT NOT NULL DEFAULT '',
                    arr_time TEXT NOT NULL DEFAULT '',
                    dep_station TEXT NOT NULL DEFAULT '',
                    arr_station TEXT NOT NULL DEFAULT '',
                    route TEXT NOT NULL DEFAULT '',
                    trip_time TEXT NOT NULL DEFAULT '',
                    is_estimated INTEGER NOT NULL DEFAULT 0,
                    source TEXT NOT NULL DEFAULT '',
                    segments_json TEXT NOT NULL DEFAULT '',
                    selected_segment_key TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (trip_date, transport_no)
                );
                """
            )
            for _col_ddl in (
                "ALTER TABLE transport_schedule_cache ADD COLUMN segments_json TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE transport_schedule_cache ADD COLUMN selected_segment_key TEXT NOT NULL DEFAULT ''",
            ):
                try:
                    conn.execute(_col_ddl)
                except sqlite3.OperationalError:
                    pass
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def list_cached_schedules(self) -> list[dict[str, Any]]:
        with self._connect_cache() as conn:
            # Purge legacy untrusted table_template rows so cache only holds authoritative Worker/12306 entries
            conn.execute("DELETE FROM transport_schedule_cache WHERE source = 'table_template'")
            raw_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM transport_schedule_cache WHERE source != 'table_template' ORDER BY updated_at DESC"
                ).fetchall()
            ]
            override_rows = {
                r["key"]: r["value"]
                for r in conn.execute("SELECT key, value FROM worker_settings WHERE key LIKE 'flight_seg_override:%'").fetchall()
            }

        by_code: dict[str, dict[str, Any]] = {}
        dates_by_code: dict[str, set[str]] = defaultdict(set)
        for r in raw_rows:
            code = str(r.get("transport_no") or "").strip().upper()
            if not code:
                continue
            dt_v = str(r.get("trip_date") or "").strip()
            if dt_v:
                dates_by_code[code].add(dt_v)
            cands = _build_leg_candidates(r)
            prev = by_code.get(code)
            if prev is None or len(cands) > len(prev["_cands"]):
                r["_cands"] = cands
                by_code[code] = r

        items: list[dict[str, Any]] = []
        for code, r in by_code.items():
            cands = r.get("_cands") or []
            active_key = f"{str(r.get('dep_station') or '').strip()}|{str(r.get('arr_station') or '').strip()}|{str(r.get('dep_time') or '').strip()}|{str(r.get('arr_time') or '').strip()}"
            sel_key = str(r.get("selected_segment_key") or "").strip()
            has_override = f"flight_seg_override:{code}" in override_rows
            confirmed = bool(sel_key or has_override)
            is_multi = len(cands) > 1
            sorted_dates = sorted(dates_by_code.get(code) or set())
            items.append({
                "transport_no": code,
                "transport_type": str(r.get("transport_type") or "flight"),
                "source": str(r.get("source") or ""),
                "airline": str(r.get("airline") or ""),
                "trip_date": str(r.get("trip_date") or ""),
                "dates": sorted_dates,
                "route": str(r.get("route") or ""),
                "trip_time": str(r.get("trip_time") or ""),
                "active_key": active_key,
                "confirmed": confirmed,
                "is_multi": is_multi,
                "needs_review": bool(is_multi and not confirmed),
                "candidates": [
                    {
                        "key": c.get("key") or "",
                        "dep_station": c.get("dep_station") or "",
                        "arr_station": c.get("arr_station") or "",
                        "dep_time": c.get("dep_time") or "",
                        "arr_time": c.get("arr_time") or "",
                        "route": c.get("route") or "",
                        "trip_time": c.get("trip_time") or "",
                        "is_full": bool(c.get("is_full")),
                    }
                    for c in cands
                ],
            })

        items.sort(key=lambda x: (0 if x["needs_review"] else (1 if x["is_multi"] else 2), x["transport_no"]))
        return items

    def get_worker_config(self, *, include_secret: bool = False) -> dict[str, Any]:
        with self._connect_cache() as conn:
            rows = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM worker_settings").fetchall()}
        url = str(rows.get("worker_url") or "").strip()
        tok = str(rows.get("worker_token") or "").strip()
        train_url = str(rows.get("train_worker_url") or "").strip()
        train_tok = str(rows.get("train_worker_token") or "").strip()
        proxy = rows.get("proxy_url")
        if proxy is None:
            proxy = "" if os.environ.get("WORKDESK_SERVER_MODE") == "1" else "http://127.0.0.1:10808"
        insecure_ssl = str(rows.get("insecure_ssl", "0")) == "1"
        cached_flights = self.list_cached_schedules()
        multi_pending = sum(1 for x in cached_flights if x.get("needs_review"))
        cfg: dict[str, Any] = {
            "worker_url": url,
            "has_token": bool(tok),
            "configured": bool(url),
            "train_worker_url": train_url,
            "train_has_token": bool(train_tok),
            "train_configured": bool(train_url),
            "proxy_url": str(proxy).strip(),
            "enable_12306": False,
            "insecure_ssl": insecure_ssl,
            "cache_count": len(cached_flights),
            "cached_flights": cached_flights,
            "multi_pending_count": int(multi_pending),
        }
        if include_secret:
            cfg["worker_token"] = tok
            cfg["train_worker_token"] = train_tok
        return cfg

    def save_worker_config(
        self,
        worker_url: str,
        worker_token: str = "__KEEP__",
        proxy_url: str = "",
        enable_12306: bool = True,
        insecure_ssl: bool = False,
        train_worker_url: str | None = None,
        train_worker_token: str = "__KEEP__",
    ) -> dict[str, Any]:
        is_srv = os.environ.get("WORKDESK_SERVER_MODE", "").strip() == "1"
        clean_url = str(worker_url or "").strip().rstrip("/")
        if clean_url:
            validate_outbound_url(clean_url, allow_http=not is_srv, label="航班 Worker 地址")
        clean_train_url = None if train_worker_url is None else str(train_worker_url or "").strip().rstrip("/")
        if clean_train_url:
            validate_outbound_url(clean_train_url, allow_http=not is_srv, label="12306 Worker 地址")
        clean_proxy = str(proxy_url or "").strip()
        if clean_proxy:
            validate_outbound_url(clean_proxy, allow_http=True, allow_private=not is_srv, label="代理地址")
        with self._connect_cache() as conn:
            conn.execute(
                "INSERT INTO worker_settings(key, value) VALUES('worker_url', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (clean_url,),
            )
            if worker_token != "__KEEP__":
                conn.execute(
                    "INSERT INTO worker_settings(key, value) VALUES('worker_token', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(worker_token or "").strip(),),
                )
            if clean_train_url is not None:
                conn.execute(
                    "INSERT INTO worker_settings(key, value) VALUES('train_worker_url', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (clean_train_url,),
                )
            if train_worker_token != "__KEEP__":
                conn.execute(
                    "INSERT INTO worker_settings(key, value) VALUES('train_worker_token', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(train_worker_token or "").strip(),),
                )
            conn.execute(
                "INSERT INTO worker_settings(key, value) VALUES('proxy_url', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (clean_proxy,),
            )
            conn.execute(
                "INSERT INTO worker_settings(key, value) VALUES('enable_12306', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                ("1" if enable_12306 else "0",),
            )
            conn.execute(
                "INSERT INTO worker_settings(key, value) VALUES('insecure_ssl', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                ("1" if insecure_ssl else "0",),
            )
        return self.get_worker_config(include_secret=False)

    def test_worker_connection(
        self,
        worker_url: str | None = None,
        worker_token: str | None = None,
        proxy_url: str | None = None,
        insecure_ssl: bool | None = None,
        kind: str = "flight",
    ) -> dict[str, Any]:
        saved = self.get_worker_config(include_secret=True)
        px = str(proxy_url if proxy_url is not None else saved["proxy_url"]).strip()
        insec = bool(saved.get("insecure_ssl", False)) if insecure_ssl is None else bool(insecure_ssl)
        if kind == "train":
            saved_u = str(saved.get("train_worker_url") or "").strip().rstrip("/")
            u = str(worker_url if worker_url is not None else saved_u).strip().rstrip("/")
            reuse_saved = worker_token is None or worker_token == "__KEEP__" or worker_token == ""
            if reuse_saved:
                if saved_u and u and u != saved_u:
                    raise ValueError("更换 12306 Worker 地址测试时必须重新填写密钥，禁止将已保存密钥发送至新地址")
                tok = saved.get("train_worker_token", "") if u == saved_u else ""
            else:
                tok = str(worker_token).strip()
            return _call_train_worker_health(u, tok, px, insecure_ssl=insec)
        saved_u = str(saved.get("worker_url") or "").strip().rstrip("/")
        u = str(worker_url if worker_url is not None else saved_u).strip().rstrip("/")
        reuse_saved = worker_token is None or worker_token == "__KEEP__" or worker_token == ""
        if reuse_saved:
            if saved_u and u and u != saved_u:
                raise ValueError("更换航班 Worker 地址测试时必须重新填写密钥，禁止将已保存密钥发送至新地址")
            tok = saved.get("worker_token", "") if u == saved_u else ""
        else:
            tok = str(worker_token).strip()
        return _call_flight_worker_health(u, tok, px, insecure_ssl=insec)

    def _upsert_schedule_cache(self, entries: list[dict[str, Any]]) -> int:
        if not entries:
            return 0
        now = _now_iso()
        saved = 0
        with self._connect_cache() as conn:
            override_rows = {
                r["key"]: r["value"]
                for r in conn.execute("SELECT key, value FROM worker_settings WHERE key LIKE 'flight_seg_override:%'").fetchall()
            }
            for e in entries:
                dt = str(e.get("trip_date") or "").strip()
                no = str(e.get("transport_no") or "").strip().upper()
                if not dt or not no:
                    continue
                dep_tm = str(e.get("dep_time") or "").strip()
                arr_tm = str(e.get("arr_time") or "").strip()
                dep_st = str(e.get("dep_station") or "").strip()
                arr_st = str(e.get("arr_station") or "").strip()
                trip_time = str(e.get("trip_time") or "").strip() or (f"{dep_tm}-{arr_tm}" if dep_tm and arr_tm else dep_tm)
                route = str(e.get("route") or "").strip() or (f"{dep_st}-{arr_st}" if dep_st and arr_st else (dep_st or arr_st))
                if not trip_time and not route:
                    continue
                segs_val = e.get("segments_json")
                if segs_val is None and isinstance(e.get("segments"), list):
                    segs_val = json.dumps(e.get("segments") or [], ensure_ascii=False)
                segs_json = str(segs_val or "").strip()
                sel_key = str(e.get("selected_segment_key") or "").strip()

                ov_raw = override_rows.get(f"flight_seg_override:{no}")
                if ov_raw and not sel_key:
                    try:
                        ov = json.loads(ov_raw)
                        if isinstance(ov, dict) and (ov.get("route") or ov.get("trip_time")):
                            dep_tm = str(ov.get("dep_time") or dep_tm).strip()
                            arr_tm = str(ov.get("arr_time") or arr_tm).strip()
                            dep_st = str(ov.get("dep_station") or dep_st).strip()
                            arr_st = str(ov.get("arr_station") or arr_st).strip()
                            trip_time = f"{dep_tm}-{arr_tm}" if dep_tm and arr_tm else dep_tm
                            route = f"{dep_st}-{arr_st}" if dep_st and arr_st else (dep_st or arr_st)
                            sel_key = str(ov.get("key") or f"{dep_st}|{arr_st}|{dep_tm}|{arr_tm}")
                    except Exception:
                        pass

                conn.execute(
                    """
                    INSERT INTO transport_schedule_cache(
                        trip_date, transport_no, transport_type, airline,
                        dep_time, arr_time, dep_station, arr_station,
                        route, trip_time, is_estimated, source, segments_json, selected_segment_key, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(trip_date, transport_no) DO UPDATE SET
                        transport_type = excluded.transport_type,
                        airline = CASE WHEN excluded.airline != '' THEN excluded.airline ELSE transport_schedule_cache.airline END,
                        dep_time = CASE WHEN excluded.dep_time != '' THEN excluded.dep_time ELSE transport_schedule_cache.dep_time END,
                        arr_time = CASE WHEN excluded.arr_time != '' THEN excluded.arr_time ELSE transport_schedule_cache.arr_time END,
                        dep_station = CASE WHEN excluded.dep_station != '' THEN excluded.dep_station ELSE transport_schedule_cache.dep_station END,
                        arr_station = CASE WHEN excluded.arr_station != '' THEN excluded.arr_station ELSE transport_schedule_cache.arr_station END,
                        route = CASE WHEN excluded.route != '' THEN excluded.route ELSE transport_schedule_cache.route END,
                        trip_time = CASE WHEN excluded.trip_time != '' THEN excluded.trip_time ELSE transport_schedule_cache.trip_time END,
                        is_estimated = excluded.is_estimated,
                        source = excluded.source,
                        segments_json = CASE WHEN excluded.segments_json != '' THEN excluded.segments_json ELSE transport_schedule_cache.segments_json END,
                        selected_segment_key = CASE WHEN excluded.selected_segment_key != '' THEN excluded.selected_segment_key ELSE transport_schedule_cache.selected_segment_key END,
                        updated_at = excluded.updated_at
                    """,
                    (
                        dt,
                        no,
                        str(e.get("transport_type") or "flight"),
                        str(e.get("airline") or ""),
                        dep_tm,
                        arr_tm,
                        dep_st,
                        arr_st,
                        route,
                        trip_time,
                        1 if e.get("is_estimated") else 0,
                        str(e.get("source") or ""),
                        segs_json,
                        sel_key,
                        now,
                    ),
                )
                saved += 1
        return saved

    def select_flight_segment(
        self,
        task_id: str,
        transport_no: str,
        dep_station: str,
        arr_station: str,
        dep_time: str,
        arr_time: str,
    ) -> dict[str, Any]:
        code = str(transport_no or "").strip().upper()
        if not code:
            raise ValueError("缺少航班/车次编号")
        dep_st = str(dep_station or "").strip()
        arr_st = str(arr_station or "").strip()
        dep_tm = str(dep_time or "").strip()
        arr_tm = str(arr_time or "").strip()
        trip_time = f"{dep_tm}-{arr_tm}" if dep_tm and arr_tm else dep_tm
        route = f"{dep_st}-{arr_st}" if dep_st and arr_st else (dep_st or arr_st)
        sel_key = f"{dep_st}|{arr_st}|{dep_tm}|{arr_tm}"
        now = _now_iso()

        override_payload = json.dumps(
            {
                "key": sel_key,
                "dep_station": dep_st,
                "arr_station": arr_st,
                "dep_time": dep_tm,
                "arr_time": arr_tm,
                "route": route,
                "trip_time": trip_time,
            },
            ensure_ascii=False,
        )
        with self._connect_cache() as conn:
            conn.execute(
                "INSERT INTO worker_settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (f"flight_seg_override:{code}", override_payload),
            )
            conn.execute(
                """
                UPDATE transport_schedule_cache
                SET dep_time = ?, arr_time = ?, dep_station = ?, arr_station = ?,
                    route = ?, trip_time = ?, selected_segment_key = ?, updated_at = ?
                WHERE UPPER(transport_no) = ?
                """,
                (dep_tm, arr_tm, dep_st, arr_st, route, trip_time, sel_key, now, code),
            )

        updated_trips = 0
        if task_id:
            with self._connect(task_id) as conn:
                rows = conn.execute("SELECT trip_id, trip_date, transport_no, review_state FROM trips").fetchall()
                for tr in rows:
                    if tr["review_state"] == "human_edited":
                        continue
                    legs = _split_transport_codes(str(tr["transport_no"] or ""))
                    if len(legs) == 1 and legs[0][1] == code:
                        dt = str(tr["trip_date"] or "").strip()
                        eta = f"{dt} {trip_time}".strip() if trip_time else dt
                        conn.execute(
                            """
                            UPDATE trips
                            SET trip_time = ?, eta = ?, route = ?, parse_status = 'clean', updated_at = ?
                            WHERE trip_id = ?
                            """,
                            (trip_time, eta, route, now, tr["trip_id"]),
                        )
                        updated_trips += 1

        return {
            "transport_no": code,
            "route": route,
            "trip_time": trip_time,
            "updated_trips": updated_trips,
            "worker_config": self.get_worker_config(include_secret=False),
        }

    def refresh_cached_flight(
        self,
        task_id: str,
        transport_no: str,
        trip_date: str = "",
    ) -> dict[str, Any]:
        code = str(transport_no or "").strip().upper()
        if not code:
            raise ValueError("缺少航班/车次编号")
        dt = str(trip_date or "").strip()
        with self._connect_cache() as conn:
            if not dt:
                row = conn.execute(
                    "SELECT trip_date FROM transport_schedule_cache WHERE UPPER(transport_no) = ? ORDER BY updated_at DESC LIMIT 1",
                    (code,),
                ).fetchone()
                if row:
                    dt = str(row["trip_date"] or "").strip()
        if not dt and task_id:
            with self._connect(task_id) as conn:
                for tr in conn.execute("SELECT trip_date, transport_no FROM trips").fetchall():
                    legs = _split_transport_codes(str(tr["transport_no"] or ""))
                    if any(cd == code for _, cd in legs) and str(tr["trip_date"] or "").strip():
                        dt = str(tr["trip_date"]).strip()
                        break
        if not dt:
            dt = datetime.now().strftime("%Y-%m-%d")

        cfg = self.get_worker_config(include_secret=True)
        legs_parsed = _split_transport_codes(code)
        kind = legs_parsed[0][0] if legs_parsed else "flight"

        entry: dict[str, Any] | None = None
        if kind == "train":
            train_w_url = str(cfg.get("train_worker_url") or "").strip()
            train_w_tok = str(cfg.get("train_worker_token") or "").strip()
            r_t = None
            if not train_w_url:
                raise RuntimeError("请先配置 12306 火车 Worker 地址")
            r_t = _call_train_worker_lookup(
                train_w_url,
                train_w_tok,
                code,
                dt,
                proxy_url=str(cfg.get("proxy_url") or ""),
                insecure_ssl=bool(cfg.get("insecure_ssl", True)),
            )
            if not (r_t and r_t.get("ok")):
                raise RuntimeError(f"12306 未查询到 {code}（{dt}）")
            dep_tm = str(r_t.get("dep_time") or "").strip()
            arr_tm = str(r_t.get("arr_time") or "").strip()
            dep_st = str(r_t.get("dep_station") or "").strip()
            arr_st = str(r_t.get("arr_station") or "").strip()
            entry = {
                "trip_date": dt,
                "transport_no": code,
                "transport_type": "train",
                "airline": "铁路12306",
                "dep_time": dep_tm,
                "arr_time": arr_tm,
                "dep_station": dep_st,
                "arr_station": arr_st,
                "trip_time": _format_time_span(dep_tm, arr_tm, int(r_t.get("day_offset") or 0)),
                "route": f"{dep_st}-{arr_st}" if dep_st and arr_st else (dep_st or arr_st),
                "is_estimated": 0,
                "source": "12306",
                "segments_json": "",
            }
        else:
            worker_url = str(cfg.get("worker_url") or "").strip()
            if not worker_url:
                raise RuntimeError("请先配置 Cloudflare 航班 Worker 地址")
            batch_res = _call_flight_worker_batch(
                worker_url,
                str(cfg.get("worker_token") or ""),
                [{"date": dt, "code": code}],
                proxy_url=str(cfg.get("proxy_url") or ""),
                nocache=True,
                insecure_ssl=bool(cfg.get("insecure_ssl", True)),
            )
            r = next((x for x in batch_res if x.get("ok")), None)
            if not r:
                err_msg = str(batch_res[0].get("error") if batch_res else "") or f"Worker 未查到 {code}（{dt}）"
                raise RuntimeError(err_msg)
            dep_tm = str(r.get("dep_time") or "").strip()
            arr_tm = str(r.get("arr_time") or "").strip()
            dep_st = str(r.get("dep_station") or "").strip()
            arr_st = str(r.get("arr_station") or "").strip()
            segs = r.get("segments") if isinstance(r.get("segments"), list) else []
            entry = {
                "trip_date": dt,
                "transport_no": code,
                "transport_type": "flight",
                "airline": str(r.get("airline") or ""),
                "dep_time": dep_tm,
                "arr_time": arr_tm,
                "dep_station": dep_st,
                "arr_station": arr_st,
                "trip_time": f"{dep_tm}-{arr_tm}" if dep_tm and arr_tm else dep_tm,
                "route": f"{dep_st}-{arr_st}" if dep_st and arr_st else (dep_st or arr_st),
                "is_estimated": 1 if r.get("is_estimated") else 0,
                "source": f"worker:{r.get('source') or 'flightstats'}",
                "segments": segs,
                "segments_json": json.dumps(segs, ensure_ascii=False),
            }

        self._upsert_schedule_cache([entry])
        now = _now_iso()
        with self._connect_cache() as conn:
            fresh_row = conn.execute(
                "SELECT * FROM transport_schedule_cache WHERE trip_date = ? AND transport_no = ?",
                (dt, code),
            ).fetchone()
            if fresh_row:
                fr = dict(fresh_row)
                conn.execute(
                    """
                    UPDATE transport_schedule_cache
                    SET dep_time = ?, arr_time = ?, dep_station = ?, arr_station = ?,
                        route = ?, trip_time = ?, segments_json = ?, updated_at = ?
                    WHERE UPPER(transport_no) = ?
                    """,
                    (
                        fr["dep_time"],
                        fr["arr_time"],
                        fr["dep_station"],
                        fr["arr_station"],
                        fr["route"],
                        fr["trip_time"],
                        fr["segments_json"],
                        now,
                        code,
                    ),
                )
                entry = fr

        updated_trips = 0
        if task_id and entry:
            with self._connect(task_id) as conn:
                rows = conn.execute("SELECT trip_id, trip_date, transport_no, review_state FROM trips").fetchall()
                for tr in rows:
                    if tr["review_state"] == "human_edited":
                        continue
                    legs = _split_transport_codes(str(tr["transport_no"] or ""))
                    if len(legs) == 1 and legs[0][1] == code:
                        t_dt = str(tr["trip_date"] or "").strip()
                        t_tm = str(entry.get("trip_time") or "").strip()
                        t_rt = str(entry.get("route") or "").strip()
                        eta = f"{t_dt} {t_tm}".strip() if t_tm else t_dt
                        conn.execute(
                            "UPDATE trips SET trip_time = ?, eta = ?, route = ?, parse_status = 'clean', updated_at = ? WHERE trip_id = ?",
                            (t_tm, eta, t_rt, now, tr["trip_id"]),
                        )
                        updated_trips += 1

        cands = _build_leg_candidates(entry)
        return {
            "transport_no": code,
            "trip_date": dt,
            "route": str((entry or {}).get("route") or ""),
            "trip_time": str((entry or {}).get("trip_time") or ""),
            "candidates_count": len(cands),
            "updated_trips": updated_trips,
            "worker_config": self.get_worker_config(include_secret=False),
        }

    def _get_schedule_cache_map(self, keys: set[tuple[str, str]]) -> dict[tuple[str, str], dict[str, Any]]:
        if not keys:
            return {}
        out: dict[tuple[str, str], dict[str, Any]] = {}
        with self._connect_cache() as conn:
            for dt, no in keys:
                row = conn.execute(
                    "SELECT * FROM transport_schedule_cache WHERE trip_date = ? AND transport_no = ?",
                    (dt, no),
                ).fetchone()
                if row:
                    out[(dt, no)] = dict(row)
        return out

    @staticmethod
    def _init_schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS guests (
                guest_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                dept TEXT DEFAULT '',
                gender TEXT DEFAULT '',
                mobile TEXT DEFAULT '',
                id_card TEXT DEFAULT '',
                is_staff INTEGER DEFAULT 0,
                vip_level TEXT DEFAULT '',
                diet_note TEXT DEFAULT '',
                status TEXT DEFAULT 'active',
                review_state TEXT DEFAULT 'confirmed',
                source_note TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS trips (
                trip_id TEXT PRIMARY KEY,
                guest_id TEXT NOT NULL,
                direction TEXT NOT NULL,
                transport_no TEXT DEFAULT '',
                terminal TEXT DEFAULT '',
                eta TEXT DEFAULT '',
                status TEXT DEFAULT 'ontime',
                review_state TEXT DEFAULT 'confirmed',
                source_note TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS transfers (
                transfer_id TEXT PRIMARY KEY,
                direction TEXT NOT NULL,
                label TEXT DEFAULT '',
                vehicle_no TEXT DEFAULT '',
                driver_name TEXT DEFAULT '',
                driver_phone TEXT DEFAULT '',
                depart_time TEXT DEFAULT '',
                pickup_point TEXT DEFAULT '',
                capacity INTEGER DEFAULT 4,
                slots_json TEXT DEFAULT '[]',
                review_state TEXT DEFAULT 'confirmed',
                source_note TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS rooms (
                room_id TEXT PRIMARY KEY,
                hotel_name TEXT DEFAULT '',
                room_type TEXT DEFAULT '标间',
                room_no TEXT DEFAULT '',
                capacity INTEGER DEFAULT 2,
                check_in TEXT DEFAULT '',
                check_out TEXT DEFAULT '',
                slots_json TEXT DEFAULT '[]',
                late_arrival_note TEXT DEFAULT '',
                review_state TEXT DEFAULT 'confirmed',
                source_note TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS room_stays (
                stay_id TEXT PRIMARY KEY,
                guest_id TEXT NOT NULL,
                room_id TEXT NOT NULL,
                check_in TEXT NOT NULL,
                check_out TEXT NOT NULL,
                checked_in_days_json TEXT DEFAULT '[]',
                status TEXT DEFAULT 'planned',
                switched_from TEXT DEFAULT '',
                switched_to TEXT DEFAULT '',
                note TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS room_day_closes (
                close_date TEXT PRIMARY KEY,
                closed_at TEXT NOT NULL,
                summary_json TEXT DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS meals (
                meal_id TEXT PRIMARY KEY,
                meal_date TEXT DEFAULT '',
                meal_slot TEXT DEFAULT '晚餐',
                venue TEXT DEFAULT '',
                table_no TEXT DEFAULT '',
                capacity INTEGER DEFAULT 10,
                slots_json TEXT DEFAULT '[]',
                review_state TEXT DEFAULT 'confirmed',
                source_note TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            );
            """
        )
        # Idempotent schema migrations (v1.1.2 + v1.1.3)
        trip_cols = {r[1] for r in conn.execute("PRAGMA table_info(trips)").fetchall()}
        for col_name, col_def in (
            ("trip_date", "TEXT DEFAULT ''"),
            ("trip_time", "TEXT DEFAULT ''"),
            ("route", "TEXT DEFAULT ''"),
            ("remark", "TEXT DEFAULT ''"),
            ("raw_text", "TEXT DEFAULT ''"),
            ("parse_status", "TEXT DEFAULT 'clean'"),
            ("raw_hash", "TEXT DEFAULT ''"),
            ("legs_json", "TEXT DEFAULT '[]'"),
        ):
            if col_name not in trip_cols:
                conn.execute(f"ALTER TABLE trips ADD COLUMN {col_name} {col_def}")

        guest_cols = {r[1] for r in conn.execute("PRAGMA table_info(guests)").fetchall()}
        if "attendance_status" not in guest_cols:
            conn.execute("ALTER TABLE guests ADD COLUMN attendance_status TEXT DEFAULT 'confirmed'")
        if "assigned_hotel_id" not in guest_cols:
            conn.execute("ALTER TABLE guests ADD COLUMN assigned_hotel_id TEXT DEFAULT ''")
        if "extra_fields_json" not in guest_cols:
            conn.execute("ALTER TABLE guests ADD COLUMN extra_fields_json TEXT DEFAULT '{}'")
        if "assigned_hotel_from" not in guest_cols:
            conn.execute("ALTER TABLE guests ADD COLUMN assigned_hotel_from TEXT DEFAULT ''")
        if "inviter" not in guest_cols:
            conn.execute("ALTER TABLE guests ADD COLUMN inviter TEXT DEFAULT ''")
        if "inviter_phone" not in guest_cols:
            conn.execute("ALTER TABLE guests ADD COLUMN inviter_phone TEXT DEFAULT ''")
        if "room_pref_mode" not in guest_cols:
            conn.execute("ALTER TABLE guests ADD COLUMN room_pref_mode TEXT DEFAULT ''")
        if "room_group_id" not in guest_cols:
            conn.execute("ALTER TABLE guests ADD COLUMN room_group_id TEXT DEFAULT ''")
        if "room_type_pref" not in guest_cols:
            conn.execute("ALTER TABLE guests ADD COLUMN room_type_pref TEXT DEFAULT ''")

        room_cols = {r[1] for r in conn.execute("PRAGMA table_info(rooms)").fetchall()}
        for col_name, col_def in (
            ("extra_cap", "INTEGER DEFAULT 0"),
            ("locked", "INTEGER DEFAULT 0"),
            ("checked_in", "INTEGER DEFAULT 0"),
            ("hotel_id", "TEXT DEFAULT ''"),
            ("room_type_id", "TEXT DEFAULT ''"),
            ("unit_price", "REAL DEFAULT 0"),
        ):
            if col_name not in room_cols:
                conn.execute(f"ALTER TABLE rooms ADD COLUMN {col_name} {col_def}")

        meal_cols = {r[1] for r in conn.execute("PRAGMA table_info(meals)").fetchall()}
        for col_name, col_def in (
            ("is_main", "INTEGER DEFAULT 0"),
            ("locked", "INTEGER DEFAULT 0"),
            ("table_kind", "TEXT DEFAULT ''"),
            ("sort_order", "INTEGER DEFAULT 0"),
        ):
            if col_name not in meal_cols:
                conn.execute(f"ALTER TABLE meals ADD COLUMN {col_name} {col_def}")

        # Secondary indexes for high-frequency lookups & conflict scans
        conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_guests_id_card ON guests(id_card);
            CREATE INDEX IF NOT EXISTS idx_trips_guest_dir ON trips(guest_id, direction);
            CREATE INDEX IF NOT EXISTS idx_rooms_hotel_type ON rooms(hotel_id, room_type_id);
            CREATE INDEX IF NOT EXISTS idx_room_stays_room ON room_stays(room_id);
            CREATE INDEX IF NOT EXISTS idx_room_stays_guest ON room_stays(guest_id);
            CREATE INDEX IF NOT EXISTS idx_room_stays_dates ON room_stays(check_in, check_out);
            """
        )

    # ------------------------------------------------------------------
    # Customizable 3-color review palette
    # ------------------------------------------------------------------
    def get_colors(self, task_id: str) -> dict[str, str]:
        with self._connect(task_id) as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = 'review_colors'").fetchone()
            colors = dict(DEFAULT_REVIEW_COLORS)
            if row:
                try:
                    saved = json.loads(row["value"])
                    if isinstance(saved, dict):
                        for k in DEFAULT_REVIEW_COLORS:
                            v = str(saved.get(k) or "").strip()
                            if _HEX_COLOR_RE.fullmatch(v):
                                colors[k] = v
                except Exception:
                    pass
            return colors

    def set_colors(self, task_id: str, colors: dict[str, str]) -> dict[str, str]:
        merged = self.get_colors(task_id)
        for k in DEFAULT_REVIEW_COLORS:
            if k in (colors or {}):
                v = str(colors[k] or "").strip()
                if _HEX_COLOR_RE.fullmatch(v):
                    merged[k] = v
        with self._connect(task_id) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('review_colors', ?)",
                (json.dumps(merged, ensure_ascii=False),),
            )
        return merged

    # ------------------------------------------------------------------
    # Direct Guest Sync & Batch Excel Trip Import (No L1/L3 Stage Gate)
    # ------------------------------------------------------------------
    def _release_guest_unsealed_assignments_conn(self, conn: sqlite3.Connection, guest_id: str, now: str) -> tuple[int, int]:
        released_transfers = 0
        released_rooms = 0
        for tf in conn.execute("SELECT transfer_id, slots_json FROM transfers").fetchall():
            slots = _normalize_slots(tf["slots_json"])
            new_slots = [sl for sl in slots if not (sl["type"] == "guest" and sl["guest_id"] == guest_id)]
            if len(new_slots) != len(slots):
                conn.execute(
                    "UPDATE transfers SET slots_json = ?, updated_at = ? WHERE transfer_id = ?",
                    (json.dumps(new_slots, ensure_ascii=False), now, tf["transfer_id"]),
                )
                released_transfers += 1
        tf_ov = self._load_meta_json(conn, "transfer_guest_overrides", {})
        if isinstance(tf_ov, dict):
            rm_keys = [k for k in tf_ov if k.endswith(f"::{guest_id}")]
            if rm_keys:
                for k in rm_keys:
                    tf_ov.pop(k, None)
                self._save_meta_json(conn, "transfer_guest_overrides", tf_ov)
                released_transfers += len(rm_keys)
        affected_rids: set[str] = set()
        for st_row in conn.execute("SELECT * FROM room_stays WHERE guest_id = ?", (guest_id,)).fetchall():
            rm_closed = self._get_closed_days_for_room(conn, st_row["room_id"])
            days = _iter_iso_dates(st_row["check_in"], st_row["check_out"])
            try:
                checked_days = set(json.loads(st_row['checked_in_days_json'] or '[]'))
            except (ValueError, TypeError):
                checked_days = set()
            kept_closed = [d for d in days if d in rm_closed or (d in checked_days and d < date.today().isoformat())]
            affected_rids.add(st_row["room_id"])
            if not kept_closed:
                conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (st_row["stay_id"],))
            else:
                blocks = []
                for day in kept_closed:
                    if not blocks or _add_days_iso(blocks[-1][-1], 1) != day:
                        blocks.append([day])
                    else:
                        blocks[-1].append(day)
                new_in = blocks[0][0]
                new_out = _add_days_iso(blocks[0][-1], 1)
                conn.execute(
                    "UPDATE room_stays SET check_in = ?, check_out = ?, checked_in_days_json=?, updated_at = ? WHERE stay_id = ?",
                    (new_in, new_out, json.dumps(sorted(checked_days & set(blocks[0]))), now, st_row["stay_id"]),
                )
                for block in blocks[1:]:
                    retained = dict(st_row)
                    retained.update(stay_id=st_row['stay_id']+'_'+uuid.uuid4().hex[:6], check_in=block[0], check_out=_add_days_iso(block[-1],1), checked_in_days_json=json.dumps(sorted(checked_days & set(block))),updated_at=now)
                    columns = list(retained)
                    conn.execute('INSERT INTO room_stays ('+','.join(columns)+') VALUES ('+','.join('?' for _ in columns)+')', [retained[k] for k in columns])
        for rid_u in affected_rids:
            self._sync_room_slots_from_stays(conn, rid_u, now)
            released_rooms += 1
        for rm in conn.execute("SELECT room_id, slots_json FROM rooms").fetchall():
            if rm["room_id"] in affected_rids:
                continue
            slots = _normalize_slots(rm["slots_json"])
            new_slots = [sl for sl in slots if not (sl["type"] == "guest" and sl["guest_id"] == guest_id)]
            if len(new_slots) != len(slots):
                conn.execute(
                    "UPDATE rooms SET slots_json = ?, updated_at = ? WHERE room_id = ?",
                    (json.dumps(new_slots, ensure_ascii=False), now, rm["room_id"]),
                )
                released_rooms += 1
        return released_transfers, released_rooms

    @staticmethod
    def _is_summary_row_name(name: str) -> bool:
        s = re.sub(r"\s+", "", str(name or "")).strip("：:()（）[]【】")
        if not s:
            return True
        exact = {"合计", "总计", "小计", "汇总", "共计", "合计人数", "总人数", "人数统计", "人数合计", "统计", "备注", "说明"}
        if s in exact:
            return True
        if any(s.startswith(pfx) for pfx in ("合计", "总计", "小计", "共计", "总人数", "合计人数")):
            return True
        return False

    @staticmethod
    def _clean_extra_header(raw: Any) -> str:
        s = re.sub(r"\s+", " ", str(raw or "")).strip()
        return s

    @classmethod
    def _extract_master_extra_headers(cls, headers: list[str], core_mapped_headers: set[str]) -> list[tuple[str, str]]:
        """Return [(raw_header, clean_label), ...] for non-core custom columns from original master Excel."""
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for h in headers:
            if not h or h in core_mapped_headers:
                continue
            cl = cls._clean_extra_header(h)
            if not cl:
                continue
            # Skip pure index/serial columns and trip columns already synced into trips table
            if cl in {"序号", "编号", "No", "NO", "no", "#"}:
                continue
            if any(k in cl for k in ("去程时间", "去程日期", "去程航班", "返程时间", "返程日期", "返程航班", "抵达日期", "抵达航班", "离程日期")):
                continue
            if cl not in seen:
                seen.add(cl)
                out.append((h, cl))
        return out

    @classmethod
    def _build_master_import_columns(cls, headers: list[str]) -> list[dict[str, str]]:
        """Build ordered [{key, label}] mapping matching the exact header order of an imported master Excel.
        Only maps columns that sync_guests_from_master actually stores in fixed SQLite columns;
        all other columns (e.g. 职务, 社会职务, 重点安排环节, 备注) map directly to their extra_fields key.
        """
        if not headers:
            return []
        name_col = _find_col(headers, ("姓名", "名字"))
        dept_col = _find_col(headers, ("部门", "部局"))
        sex_col = _find_col(headers, ("性别",))
        inviter_phone_col = _find_col(headers, ("邀请人电话", "邀请人手机", "对接人电话", "联络人电话", "邀请人联系方式"))
        mob_candidates = [h for h in headers if h != inviter_phone_col and not any(k in h for k in ("邀请人", "对接人", "联络人"))]
        mob_col = _find_col(mob_candidates, ("手机", "电话", "联系方式")) or _find_col(headers, ("手机", "电话", "联系方式"))
        inviter_col = _find_col(
            [h for h in headers if h != inviter_phone_col and not any(k in h for k in ("电话", "手机"))],
            ("邀请人", "对接人", "联络人", "联系人", "接待人", "负责员工", "邀请方"),
        )
        id_col = _find_col(headers, ("身份证", "证件号"))
        _staff_exclude = ("身份证", "证件", "房型", "房间", "航班", "车次", "票", "餐")
        staff_candidates = [
            h for h in headers
            if h != id_col and not any(ex in h for ex in _staff_exclude)
        ]
        staff_col = (
            _find_col(staff_candidates, ("工作人员", "是否工作", "人员类型", "人员类别", "人员属性", "参会身份"))
            or _find_col(staff_candidates, ("身份", "角色", "类别", "类型", "性质"))
        )
        diet_col = _find_col(headers, ("忌口", "饮食", "用餐备注"))
        arr_date_col = _find_col(headers, ("去程日期", "抵达日期", "到达日期", "来程日期"))
        arr_flight_col = _find_col(headers, ("去程航班", "去程车次", "抵达航班", "来程航班", "去程班次"))
        arr_time_col = _find_col(headers, ("去程时间", "去程时刻", "抵达时间", "到达时间"))
        dep_date_col = _find_col(headers, ("返程日期", "离程日期", "回程日期", "离开日期"))
        dep_flight_col = _find_col(headers, ("返程航班", "返程车次", "回程航班", "返程班次", "离程航班"))
        dep_time_col = _find_col(headers, ("返程时间", "返程时刻", "回程时间", "离开时间"))

        direct_map: dict[str, str] = {}
        for raw_h, canon in (
            (name_col, "姓名"),
            (dept_col, "部门"),
            (sex_col, "性别"),
            (mob_col, "手机号"),
            (id_col, "身份证号"),
            (staff_col, "人员类型"),
            (inviter_col, "邀请人"),
            (inviter_phone_col, "邀请人电话"),
            (arr_date_col, "去程日期"),
            (arr_flight_col, "去程航班/车次"),
            (arr_time_col, "去程时间"),
            (dep_date_col, "返程日期"),
            (dep_flight_col, "返程航班/车次"),
            (dep_time_col, "返程时间"),
            (diet_col, "饮食禁忌/备注"),
        ):
            if raw_h and raw_h not in direct_map:
                direct_map[raw_h] = canon

        out: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for h in headers:
            cl = cls._clean_extra_header(h)
            if not cl:
                continue
            if cl in {"序号", "编号", "No", "NO", "no", "#"}:
                key = "__seq__"
            elif h in direct_map:
                key = direct_map[h]
            else:
                key = cl
            pair = (key, cl)
            if pair not in seen:
                seen.add(pair)
                out.append({"key": key, "label": cl})
        return out

    def ensure_master_import_columns(self, task_id: str, master_path: str | Path) -> list[dict[str, str]]:
        """Lazily extract and persist original master Excel header order (v2) if not yet recorded."""
        with self._connect(task_id) as conn:
            existing = self._load_meta_json(conn, "master_import_columns_v2", [])
            if isinstance(existing, list) and existing:
                return existing
        try:
            headers, _ = read_sheet_table(master_path)
        except Exception:
            headers = []
        cols = self._build_master_import_columns(headers)
        if cols:
            with self._connect(task_id) as conn:
                self._save_meta_json(conn, "master_import_columns_v2", cols)
        return cols

    @staticmethod
    def _parse_extra_fields(raw: Any) -> dict[str, str]:
        if isinstance(raw, dict):
            return {str(k).strip(): str(v).strip() for k, v in raw.items() if str(k).strip() and v is not None}
        if isinstance(raw, str) and raw.strip():
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict):
                    return {str(k).strip(): str(v).strip() for k, v in obj.items() if str(k).strip() and v is not None}
            except Exception:
                pass
        return {}

    def sync_guests_from_master(
        self,
        task_id: str,
        master_path: str | Path,
        master_version: int = 0,
        *,
        allow_mass_change: bool = False,
        mass_diff_threshold: int = 20,
    ) -> dict[str, Any]:
        headers, rows = read_sheet_table(master_path)
        if not headers:
            raise ValueError(f"未能从主表读取有效数据：{master_path}")

        name_col = _find_col(headers, ("姓名", "名字"))
        if not name_col:
            raise ValueError("主表中未找到「姓名」列，无法同步嘉宾主档。")
        dept_col = _find_col(headers, ("部门", "部局"))
        sex_col = _find_col(headers, ("性别",))
        inviter_phone_col = _find_col(headers, ("邀请人电话", "邀请人手机", "对接人电话", "联络人电话", "邀请人联系方式"))
        mob_candidates = [h for h in headers if h != inviter_phone_col and not any(k in h for k in ("邀请人", "对接人", "联络人"))]
        mob_col = _find_col(mob_candidates, ("手机", "电话", "联系方式")) or _find_col(headers, ("手机", "电话", "联系方式"))
        inviter_col = _find_col(
            [h for h in headers if h != inviter_phone_col and not any(k in h for k in ("电话", "手机"))],
            ("邀请人", "对接人", "联络人", "联系人", "接待人", "负责员工", "邀请方"),
        )
        id_col = _find_col(headers, ("身份证", "证件号"))
        # Exclude ID-card / room / ticket / meal columns so "身份" never hijacks "身份证号"!
        _staff_exclude = ("身份证", "证件", "房型", "房间", "航班", "车次", "票", "餐")
        staff_candidates = [
            h for h in headers
            if h != id_col and not any(ex in h for ex in _staff_exclude)
        ]
        staff_col = (
            _find_col(staff_candidates, ("工作人员", "是否工作", "人员类型", "人员类别", "人员属性", "参会身份"))
            or _find_col(staff_candidates, ("身份", "角色", "类别", "类型", "性质"))
        )
        diet_col = _find_col(headers, ("忌口", "饮食", "用餐备注"))
        core_mapped_headers = {
            c for c in (name_col, dept_col, sex_col, mob_col, id_col, staff_col, diet_col, inviter_col, inviter_phone_col)
            if c
        }
        extra_col_pairs = self._extract_master_extra_headers(headers, core_mapped_headers)
        extra_col_labels = [lbl for _, lbl in extra_col_pairs]
        import_col_specs = self._build_master_import_columns(headers)

        now = _now_iso()
        added = 0
        updated = 0
        skipped_locked = 0
        skipped_summary = 0
        master_guest_ids: list[str] = []
        master_guest_id_set: set[str] = set()
        master_row_count = 0

        parsed_rows: list[dict[str, Any]] = []
        for r in rows:
            nm = str(r.get(name_col, "")).strip()
            if not nm:
                continue
            if self._is_summary_row_name(nm):
                skipped_summary += 1
                continue
            master_row_count += 1
            dp = str(r.get(dept_col, "")).strip() if dept_col else ""
            sex = str(r.get(sex_col, "")).strip() if sex_col else ""
            mob = str(r.get(mob_col, "")).strip() if mob_col else ""
            idv = str(r.get(id_col, "")).strip() if id_col else ""
            staff_raw = str(r.get(staff_col, "")).strip() if staff_col else ""
            is_staff = 1 if (
                staff_raw in ("是", "1", "true", "True", "工")
                or any(k in staff_raw.lower() for k in ("工作", "领队", "带队", "员工", "staff", "组委", "会务", "内部", "陪同", "执行"))
            ) else 0
            diet = str(r.get(diet_col, "")).strip() if diet_col else ""
            inviter = str(r.get(inviter_col, "")).strip() if inviter_col else ""
            inviter_phone = str(r.get(inviter_phone_col, "")).strip() if inviter_phone_col else ""
            extra_map: dict[str, str] = {}
            for raw_h, clean_lbl in extra_col_pairs:
                val_x = str(r.get(raw_h, "")).strip()
                if val_x:
                    extra_map[clean_lbl] = val_x
            parsed_rows.append({
                "nm": nm, "dp": dp, "gid": "",
                "sex": sex, "mob": mob, "idv": idv, "is_staff": is_staff,
                "diet": diet, "inviter": inviter, "inviter_phone": inviter_phone,
                "extra": extra_map,
            })

        # Pre-flight mass-change guard (>20 diff) before mutating DB
        need_backup = False
        with self._connect(task_id) as pre_conn:
            all_existing_rows = pre_conn.execute(
                "SELECT guest_id, name, dept, id_card, status, attendance_status FROM guests"
            ).fetchall()
            existing_by_idcard: dict[str, str] = {}
            existing_by_nd: dict[tuple[str, str], str] = {}
            existing_by_name: dict[str, list[str]] = defaultdict(list)
            cur_confirmed_ids: set[str] = set()
            for r in all_existing_rows:
                g_id = str(r["guest_id"])
                g_idv = str(r["id_card"] or "").strip()
                g_nm = str(r["name"] or "").strip()
                g_dp = str(r["dept"] or "").strip()
                if g_idv:
                    existing_by_idcard[g_idv] = g_id
                if g_nm:
                    existing_by_nd.setdefault((g_nm, g_dp), g_id)
                    existing_by_name[g_nm].append(g_id)
                if str(r["status"] or "") == "active" and str(r["attendance_status"] or "confirmed") != "cancelled":
                    cur_confirmed_ids.add(g_id)

            def _resolve_existing_gid(nm_v: str, dp_v: str, idv_v: str) -> str:
                if len(idv_v) >= 10 and idv_v in existing_by_idcard:
                    return existing_by_idcard[idv_v]
                if (nm_v, dp_v) in existing_by_nd:
                    return existing_by_nd[(nm_v, dp_v)]
                if not dp_v and len(existing_by_name.get(nm_v, [])) == 1:
                    return existing_by_name[nm_v][0]
                return ""

            preview_gids: set[str] = set()
            seen_new_nd: dict[tuple[str, str], str] = {}
            for pr in parsed_rows:
                cand_gid = _resolve_existing_gid(pr["nm"], pr["dp"], pr["idv"])
                if not cand_gid:
                    nd_k = (pr["nm"], pr["dp"])
                    cand_gid = seen_new_nd.get(nd_k) or _make_guest_id()
                    seen_new_nd[nd_k] = cand_gid
                pr["gid"] = cand_gid
                preview_gids.add(cand_gid)
            online_authority_pre = self._load_meta_json(pre_conn, 'online_master_authority', {})
            preview_gids.difference_update(g for g,state in online_authority_pre.items() if state == 'archived')
            preview_gids.update(g for g,state in online_authority_pre.items() if state == 'active' and g in cur_confirmed_ids)
            would_remove = len([g for g in cur_confirmed_ids if g not in preview_gids])
            would_add = len([g for g in preview_gids if g not in cur_confirmed_ids])
            diff_count = abs(len(preview_gids) - len(cur_confirmed_ids))
            if cur_confirmed_ids and not allow_mass_change and (would_remove > mass_diff_threshold or diff_count > mass_diff_threshold):
                try:
                    cur_mtime_ns = int(Path(master_path).stat().st_mtime_ns)
                except Exception:
                    cur_mtime_ns = 0
                pending_payload = {
                    "current_count": len(cur_confirmed_ids),
                    "master_count": len(preview_gids),
                    "would_remove": would_remove,
                    "would_add": would_add,
                    "diff_count": diff_count,
                    "master_mtime_ns": cur_mtime_ns,
                    "master_name": Path(master_path).name,
                    "detected_at": now,
                }
                self._save_meta_json(pre_conn, "pending_mass_sync", pending_payload)
                self._save_meta_json(pre_conn, "last_sync_warning", "")
                return {
                    "blocked": True,
                    "reason": "mass_diff",
                    "pending_mass_sync": pending_payload,
                    "master_count": len(preview_gids),
                    "confirmed_guests": len(cur_confirmed_ids),
                }
            if would_remove > 0 or allow_mass_change:
                need_backup = True

        backup_path = ""
        if need_backup:
            backup_path = self.backup_db(task_id, reason="master_sync")

        with self._connect(task_id) as conn:
            if import_col_specs:
                self._save_meta_json(conn, "master_import_columns_v2", import_col_specs)
            if extra_col_labels:
                prev_ec = self._load_meta_json(conn, "master_extra_columns", [])
                merged_ec = list(extra_col_labels)
                for c_old in (prev_ec if isinstance(prev_ec, list) else []):
                    cs = str(c_old or "").strip()
                    if cs and cs not in merged_ec:
                        merged_ec.append(cs)
                self._save_meta_json(conn, "master_extra_columns", merged_ec)

            online_authority = self._load_meta_json(conn, 'online_master_authority', {})
            for pr in parsed_rows:
                nm = pr["nm"]
                dp = pr["dp"]
                gid = pr["gid"]
                sex = pr["sex"]
                mob = pr["mob"]
                idv = pr["idv"]
                is_staff = pr["is_staff"]
                diet = pr["diet"]
                inviter = pr["inviter"]
                inviter_phone = pr["inviter_phone"]
                extra_map = pr.get("extra") or {}

                cur = None
                if len(idv) >= 10:
                    cur = conn.execute(
                        "SELECT guest_id, review_state, status, id_card, extra_fields_json FROM guests WHERE id_card = ? AND id_card != ''",
                        (idv,),
                    ).fetchone()
                    if cur is not None:
                        gid = cur["guest_id"]
                if cur is None:
                    cur = conn.execute("SELECT guest_id, review_state, status, id_card, extra_fields_json FROM guests WHERE guest_id = ?", (gid,)).fetchone()
                if online_authority.get(gid) == 'archived':
                    # A stale uploaded workbook must never resurrect an explicit removal.
                    skipped_locked += 1
                    continue
                if cur is None:
                    conn.execute(
                        """
                        INSERT INTO guests(
                            guest_id, name, dept, gender, mobile, id_card,
                            is_staff, diet_note, inviter, inviter_phone, extra_fields_json, status, review_state, source_note, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', 'confirmed', '主表同步', ?)
                        """,
                        (gid, nm, dp, sex, mob, idv, is_staff, diet, inviter, inviter_phone, json.dumps(extra_map, ensure_ascii=False), now),
                    )
                    added += 1
                elif cur["review_state"] == "human_edited":
                    # Preserve human edits, but backfill empty id_card and empty extra fields non-destructively
                    cur_extra = self._parse_extra_fields(cur["extra_fields_json"])
                    extra_changed = False
                    for ek, ev in extra_map.items():
                        if ev and not cur_extra.get(ek):
                            cur_extra[ek] = ev
                            extra_changed = True
                    if len(idv) >= 10 and not str(cur["id_card"] or "").strip():
                        conn.execute(
                            "UPDATE guests SET status = 'active', id_card = ?, extra_fields_json = ?, updated_at = ? WHERE guest_id = ?",
                            (idv, json.dumps(cur_extra, ensure_ascii=False), now, gid),
                        )
                    elif extra_changed or cur["status"] != "active":
                        conn.execute(
                            "UPDATE guests SET status = 'active', extra_fields_json = ?, updated_at = ? WHERE guest_id = ?",
                            (json.dumps(cur_extra, ensure_ascii=False), now, gid),
                        )
                    skipped_locked += 1
                else:
                    cur_extra = self._parse_extra_fields(cur["extra_fields_json"])
                    cur_extra.update(extra_map)
                    conn.execute(
                        """
                        UPDATE guests
                        SET status = 'active',
                            name = CASE WHEN ? != '' THEN ? ELSE name END,
                            dept = CASE WHEN ? != '' THEN ? ELSE dept END,
                            gender = CASE WHEN ? != '' THEN ? ELSE gender END,
                            mobile = CASE WHEN ? != '' THEN ? ELSE mobile END,
                            id_card = CASE WHEN ? != '' THEN ? ELSE id_card END,
                            is_staff = CASE WHEN ? = 1 THEN ? ELSE is_staff END,
                            diet_note = CASE WHEN ? != '' THEN ? ELSE diet_note END,
                            inviter = CASE WHEN ? != '' THEN ? ELSE inviter END,
                            inviter_phone = CASE WHEN ? != '' THEN ? ELSE inviter_phone END,
                            extra_fields_json = ?,
                            updated_at = ?
                        WHERE guest_id = ?
                        """,
                        (nm, nm, dp, dp, sex, sex, mob, mob, idv, idv, 1 if staff_col else 0, is_staff, diet, diet, inviter, inviter, inviter_phone, inviter_phone, json.dumps(cur_extra, ensure_ascii=False), now, gid),
                    )
                    updated += 1
                if gid not in master_guest_id_set:
                    master_guest_id_set.add(gid)
                    master_guest_ids.append(gid)
            # SSOT: Auto-mark guests removed from master as cancelled (未成行), release unsealed stays/transfers, and flag sync alert
            sync_alerts = self._load_meta_json(conn, "master_sync_alerts", [])
            if not isinstance(sync_alerts, list):
                sync_alerts = []
            alerts_by_id = {str(a.get("id") or ""): a for a in sync_alerts if isinstance(a, dict) and a.get("id")}
            backfill_q = self._load_meta_json(conn, "master_backfill_queue", [])
            if not isinstance(backfill_q, list):
                backfill_q = []

            auto_cancelled = 0
            all_active_rows = conn.execute(
                "SELECT guest_id, name, dept, attendance_status FROM guests WHERE status = 'active'"
            ).fetchall()
            for g_row in all_active_rows:
                gid_cur = str(g_row["guest_id"])
                if online_authority.get(gid_cur) == 'active':
                    # Online CRUD is authoritative even if the original upload lacks this row.
                    continue
                rm_alert_id = f"msa_rm_{gid_cur}"
                if gid_cur in master_guest_id_set:
                    if rm_alert_id in alerts_by_id and not alerts_by_id[rm_alert_id].get("resolved"):
                        alerts_by_id[rm_alert_id]["resolved"] = True
                        alerts_by_id[rm_alert_id]["resolved_at"] = now
                        alerts_by_id[rm_alert_id]["resolve_note"] = "总表已恢复该人员"
                        if g_row["attendance_status"] == "cancelled":
                            conn.execute(
                                "UPDATE guests SET attendance_status = 'confirmed', updated_at = ? WHERE guest_id = ?",
                                (now, gid_cur),
                            )
                else:
                    if g_row["attendance_status"] != "cancelled":
                        conn.execute(
                            "UPDATE guests SET attendance_status = 'cancelled', updated_at = ? WHERE guest_id = ?",
                            (now, gid_cur),
                        )
                        rel_tf, rel_rm = self._release_guest_unsealed_assignments_conn(conn, gid_cur, now)
                        auto_cancelled += 1
                        alerts_by_id[rm_alert_id] = {
                            "id": rm_alert_id,
                            "kind": "master_removed",
                            "guest_id": gid_cur,
                            "name": str(g_row["name"] or ""),
                            "dept": str(g_row["dept"] or ""),
                            "summary": "总表已剔除，系统已自动标未成行并释放未封账房/车，请核实退票与备注",
                            "released_rooms": rel_rm,
                            "released_transfers": rel_tf,
                            "created_at": now,
                            "resolved": False,
                        }

            for bf in backfill_q:
                if isinstance(bf, dict) and not bf.get("resolved") and bf.get("kind") == "guest_cancelled":
                    if str(bf.get("guest_id") or "") not in master_guest_id_set:
                        bf["resolved"] = True
                        bf["resolved_at"] = now
                        bf["resolve_note"] = "总表已同步剔除，自动消项"

            self._save_meta_json(conn, "master_sync_alerts", list(alerts_by_id.values())[-200:])
            self._save_meta_json(conn, "master_backfill_queue", backfill_q[-200:])

            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('last_synced_at', ?)", (now,))
            total = conn.execute("SELECT COUNT(*) FROM guests WHERE status = 'active'").fetchone()[0]
            confirmed_total = conn.execute(
                "SELECT COUNT(*) FROM guests WHERE status = 'active' AND COALESCE(attendance_status, 'confirmed') != 'cancelled'"
            ).fetchone()[0]
            try:
                mtime_ns = Path(master_path).stat().st_mtime_ns
                self._save_meta_json(conn, "last_master_mtime_ns", int(mtime_ns))
            except Exception:
                pass
            self._save_meta_json(
                conn,
                "master_sync_baseline",
                {
                    "master_count": len(master_guest_ids),
                    "master_row_count": master_row_count,
                    "master_guest_ids": master_guest_ids,
                    "skipped_summary": skipped_summary,
                    "synced_at": now,
                },
            )
            self._save_meta_json(conn, "pending_mass_sync", None)
            self._save_meta_json(conn, "last_sync_warning", "")
            self._save_meta_json(conn, "synced_at", now)
            if int(master_version or 0) > 0:
                self._save_meta_json(conn, "synced_master_version", int(master_version))
        return {
            "blocked": False,
            "backup_path": backup_path,
            "added": added,
            "updated": updated,
            "auto_cancelled": auto_cancelled,
            "skipped_locked": skipped_locked,
            "skipped_summary": skipped_summary,
            "master_count": len(master_guest_ids),
            "total_guests": total,
            "confirmed_guests": confirmed_total,
            "orphan_count": max(0, confirmed_total - len(master_guest_ids)),
        }

    def import_trips_from_excel(self, task_id: str, excel_path: str | Path) -> dict[str, Any]:
        headers, rows = read_sheet_table(excel_path)
        if not headers:
            raise ValueError(f"未能读取行程表：{excel_path}")

        name_col = _find_col(headers, ("姓名", "名字"))
        if not name_col:
            raise ValueError("行程表缺少「姓名」列")
        dept_col = _find_col(headers, ("部门", "部局"))
        arr_no_col = _find_col(headers, ("去程航班", "来程航班", "去程车次", "航班号", "航班", "车次"))
        arr_eta_col = _find_col(headers, ("到达时间", "落地时间", "去程时间", "抵京时间", "抵达时间"))
        dep_no_col = _find_col(headers, ("返程航班", "回程航班", "返程车次"))
        dep_eta_col = _find_col(headers, ("返程时间", "出发时间", "离开时间", "回程时间"))
        term_col = _find_col(headers, ("航站楼", "车站", "机场"))

        items: list[dict[str, Any]] = []
        with self._connect(task_id) as conn:
            guest_rows = conn.execute("SELECT guest_id, name, dept FROM guests").fetchall()
        by_key = {r["guest_id"]: r["guest_id"] for r in guest_rows}
        by_nd = {(str(r["name"] or "").strip(), str(r["dept"] or "").strip()): r["guest_id"] for r in guest_rows}
        by_name: dict[str, list[str]] = defaultdict(list)
        for r in guest_rows:
            by_name[str(r["name"] or "").strip()].append(r["guest_id"])

        for r in rows:
            nm = str(r.get(name_col, "")).strip()
            if not nm:
                continue
            dp = str(r.get(dept_col, "")).strip() if dept_col else ""
            gid = by_nd.get((nm, dp), "")
            if not gid and len(by_name.get(nm, [])) == 1:
                gid = by_name[nm][0]
            if not gid:
                legacy_key = f"{dp}::{nm}" if dp else nm
                gid = by_key.get(legacy_key) or _make_guest_id()
            term = str(r.get(term_col, "")).strip() if term_col else ""

            arr_no = str(r.get(arr_no_col, "")).strip() if arr_no_col else ""
            arr_eta = str(r.get(arr_eta_col, "")).strip() if arr_eta_col else ""
            if arr_no or arr_eta:
                items.append({
                    "trip_id": f"trp_arr_{gid}",
                    "guest_id": gid,
                    "direction": "arrival",
                    "transport_no": arr_no,
                    "terminal": term,
                    "eta": arr_eta,
                    "source_note": f"批量导入：{Path(excel_path).name}",
                })
            dep_no = str(r.get(dep_no_col, "")).strip() if dep_no_col else ""
            dep_eta = str(r.get(dep_eta_col, "")).strip() if dep_eta_col else ""
            if dep_no or dep_eta:
                items.append({
                    "trip_id": f"trp_dep_{gid}",
                    "guest_id": gid,
                    "direction": "departure",
                    "transport_no": dep_no,
                    "terminal": term,
                    "eta": dep_eta,
                    "source_note": f"批量导入：{Path(excel_path).name}",
                })

        return self.upsert_items(task_id, "trips", items, actor="rule")

    # ------------------------------------------------------------------
    # Unified Upsert (Respects Human Yellow Lock & Marks AGY Blue)
    # ------------------------------------------------------------------
    def upsert_items(self, task_id, kind, items, *, actor='agent'):
        with self.transaction(task_id) as conn:
            before = self._room_guard_state(conn) if kind == 'rooms' else {}
            result = self._upsert_items_unchecked(task_id, kind, items, actor=actor)
            if kind == 'rooms':
                after = self._room_guard_state(conn)
                if any(k not in before or v[0] > before[k][0] for k,v in after.items()):
                    raise ValueError('房间变更未保存：会产生容量或同住冲突')
            if kind in {'meals','transfers'}:
                for row in conn.execute('SELECT capacity, slots_json FROM '+kind):
                    slots = _normalize_slots(row['slots_json'])
                    gids = [s['guest_id'] for s in slots if s.get('guest_id')]
                    if len(slots) > int(row['capacity']) or len(gids) != len(set(gids)):
                        raise ValueError('安排未保存：容量不足或人员重复')
            return result

    def _upsert_items_unchecked(
        self,
        task_id: str,
        kind: str,
        items: list[dict[str, Any]],
        *,
        actor: str = "agent",
    ) -> dict[str, Any]:
        """Upsert records into guests/trips/transfers/rooms/meals.

        actor='agent' -> marks `agent_pending` (blue) & skips existing `human_edited` (yellow).
        actor='rule'  -> marks `confirmed` & skips existing `human_edited` (yellow).
        actor='human' -> marks `human_edited` (yellow) & always overrides.
        """
        k = str(kind or "").strip().lower()
        if k not in {"guests", "trips", "transfers", "rooms", "meals"}:
            raise ValueError(f"不支持的台账类型：{kind}")
        state_val = "human_edited" if actor == "human" else ("agent_pending" if actor == "agent" else "confirmed")
        now = _now_iso()
        saved = 0
        skipped_locked: list[str] = []

        with self._connect(task_id) as conn:
            for item in items or []:
                if not isinstance(item, dict):
                    continue
                if k == "guests":
                    nm = str(item.get("name") or "").strip()
                    dp = str(item.get("dept") or "").strip()
                    gid = str(item.get("guest_id") or "").strip()
                    if not gid and nm:
                        hit = conn.execute(
                            "SELECT guest_id FROM guests WHERE name = ? AND dept = ?",
                            (nm, dp),
                        ).fetchone()
                        if hit:
                            gid = str(hit["guest_id"])
                        else:
                            gid = _make_guest_id()
                    if not gid:
                        continue
                    cur = conn.execute("SELECT review_state FROM guests WHERE guest_id = ?", (gid,)).fetchone()
                    if cur and cur["review_state"] == "human_edited" and actor != "human":
                        skipped_locked.append(gid)
                        continue
                    conn.execute(
                        """
                        INSERT INTO guests(guest_id, name, dept, gender, mobile, id_card, is_staff, vip_level, diet_note, inviter, inviter_phone, status, review_state, source_note, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(guest_id) DO UPDATE SET
                            name=COALESCE(NULLIF(excluded.name,''), guests.name),
                            dept=COALESCE(NULLIF(excluded.dept,''), guests.dept),
                            gender=COALESCE(NULLIF(excluded.gender,''), guests.gender),
                            mobile=COALESCE(NULLIF(excluded.mobile,''), guests.mobile),
                            id_card=COALESCE(NULLIF(excluded.id_card,''), guests.id_card),
                            vip_level=COALESCE(NULLIF(excluded.vip_level,''), guests.vip_level),
                            diet_note=COALESCE(NULLIF(excluded.diet_note,''), guests.diet_note),
                            inviter=COALESCE(NULLIF(excluded.inviter,''), guests.inviter),
                            inviter_phone=COALESCE(NULLIF(excluded.inviter_phone,''), guests.inviter_phone),
                            status=excluded.status,
                            review_state=excluded.review_state,
                            source_note=excluded.source_note,
                            updated_at=excluded.updated_at
                        """,
                        (
                            gid,
                            nm or gid.split("::")[-1],
                            dp,
                            str(item.get("gender") or "").strip(),
                            str(item.get("mobile") or "").strip(),
                            str(item.get("id_card") or "").strip(),
                            1 if item.get("is_staff") else 0,
                            str(item.get("vip_level") or "").strip(),
                            str(item.get("diet_note") or "").strip(),
                            str(item.get("inviter") or "").strip(),
                            str(item.get("inviter_phone") or "").strip(),
                            str(item.get("status") or "active").strip(),
                            state_val,
                            str(item.get("source_note") or "").strip(),
                            now,
                        ),
                    )
                    saved += 1

                elif k == "trips":
                    gid = str(item.get("guest_id") or "").strip()
                    direction = str(item.get("direction") or "arrival").strip().lower()
                    if direction not in ("arrival", "departure"):
                        direction = "departure" if "返" in direction or "离" in direction else "arrival"
                    tid = str(item.get("trip_id") or f"trp_{direction[:3]}_{gid}").strip()
                    if not gid:
                        continue
                    cur = conn.execute(
                        "SELECT review_state, transport_no, trip_date, legs_json FROM trips WHERE trip_id = ?",
                        (tid,),
                    ).fetchone()
                    if cur and cur["review_state"] == "human_edited" and actor != "human":
                        skipped_locked.append(tid)
                        continue
                    t_date, t_time, eta_val, route_val, remark_val = _normalize_trip_fields(item)
                    t_no_in = str(item.get("transport_no") or "").strip()
                    eff_t_no = t_no_in or (str(cur["transport_no"] or "").strip() if cur else "")
                    is_multi_sep = bool(t_date and re.search(r"[；;、,，]|\s+/\s+", t_date))
                    has_full_year = bool(t_date and re.match(r"^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}$", t_date))
                    if t_date and (is_multi_sep or has_full_year):
                        date_segs, _d_err = self._norm_import_dates_multi(t_date, "行程日期")
                    else:
                        date_segs = [t_date] if t_date else []
                    if len(date_segs) > 1:
                        primary_date_in = date_segs[0] if direction == "departure" else date_segs[-1]
                    elif len(date_segs) == 1:
                        primary_date_in = date_segs[0]
                    else:
                        primary_date_in = t_date
                    eff_t_date = primary_date_in or (str(cur["trip_date"] or "").strip() if cur else "")
                    prev_legs = _parse_legs_json(cur["legs_json"]) if cur else []
                    rebuilt_legs = _rebuild_legs_from_transport(eff_t_no, eff_t_date, direction, prev_legs=prev_legs)
                    if isinstance(item.get("legs"), list) and item["legs"]:
                        for idx_l, in_lg in enumerate(item["legs"]):
                            if idx_l < len(rebuilt_legs) and isinstance(in_lg, dict):
                                d_in = str(in_lg.get("date") or "").strip()
                                if d_in:
                                    rebuilt_legs[idx_l]["date"] = d_in
                    elif len(date_segs) > 1:
                        for idx_l, seg_d in enumerate(date_segs):
                            if idx_l < len(rebuilt_legs) and seg_d:
                                rebuilt_legs[idx_l]["date"] = seg_d
                        t_date = primary_date_in
                    elif len(date_segs) == 1 and rebuilt_legs:
                        if len(rebuilt_legs) == 1:
                            rebuilt_legs[0]["date"] = primary_date_in
                        elif cur is None or str(cur["trip_date"] or "").strip() != primary_date_in:
                            for lg_it in rebuilt_legs:
                                if lg_it.get("is_primary"):
                                    lg_it["date"] = primary_date_in
                        t_date = primary_date_in
                    if t_date or t_time:
                        eta_val = f"{t_date} {t_time}".strip()
                    legs_json_val = json.dumps(rebuilt_legs, ensure_ascii=False)
                    conn.execute(
                        """
                        INSERT INTO trips(
                            trip_id, guest_id, direction, transport_no, terminal, eta,
                            trip_date, trip_time, route, remark, parse_status, legs_json,
                            status, review_state, source_note, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'clean', ?, ?, ?, ?, ?)
                        ON CONFLICT(trip_id) DO UPDATE SET
                            transport_no=COALESCE(NULLIF(excluded.transport_no,''), trips.transport_no),
                            terminal=COALESCE(NULLIF(excluded.terminal,''), trips.terminal),
                            eta=COALESCE(NULLIF(excluded.eta,''), trips.eta),
                            trip_date=COALESCE(NULLIF(excluded.trip_date,''), trips.trip_date),
                            trip_time=COALESCE(NULLIF(excluded.trip_time,''), trips.trip_time),
                            route=COALESCE(NULLIF(excluded.route,''), trips.route),
                            remark=COALESCE(NULLIF(excluded.remark,''), trips.remark),
                            parse_status='clean',
                            legs_json=excluded.legs_json,
                            status=excluded.status,
                            review_state=excluded.review_state,
                            source_note=excluded.source_note,
                            updated_at=excluded.updated_at
                        """,
                        (
                            tid,
                            gid,
                            direction,
                            t_no_in,
                            str(item.get("terminal") or "").strip(),
                            eta_val,
                            t_date,
                            t_time,
                            route_val,
                            remark_val,
                            legs_json_val,
                            str(item.get("status") or "ontime").strip(),
                            state_val,
                            str(item.get("source_note") or "").strip(),
                            now,
                        ),
                    )
                    if actor == "human":
                        g_info = conn.execute("SELECT name, dept FROM guests WHERE guest_id = ?", (gid,)).fetchone()
                        g_nm = str((g_info["name"] if g_info else "") or gid)
                        g_dp = str((g_info["dept"] if g_info else "") or "")
                        dir_lbl = "返程" if direction == "departure" else "去程"
                        t_no_str = str(item.get("transport_no") or "").strip()
                        bf_q = self._load_meta_json(conn, "master_backfill_queue", [])
                        if not isinstance(bf_q, list):
                            bf_q = []
                        bf_id = f"bf_trp_{direction}_{gid}"
                        bf_q = [x for x in bf_q if not (isinstance(x, dict) and x.get("id") == bf_id)]
                        bf_q.append({
                            "id": bf_id,
                            "kind": "trip_edited",
                            "guest_id": gid,
                            "direction": direction,
                            "name": g_nm,
                            "dept": g_dp,
                            "target_date": t_date,
                            "target_no": t_no_str,
                            "target_time": t_time,
                            "summary": f"{g_nm}（{g_dp or '未填部门'}）{dir_lbl}已在行程表修改为 {t_date or '—'} {t_no_str or '—'} {t_time or ''}，建议回写总表",
                            "created_at": now,
                            "resolved": False,
                        })
                        self._save_meta_json(conn, "master_backfill_queue", bf_q[-200:])
                    saved += 1

                elif k == "transfers":
                    trid = str(item.get("transfer_id") or f"trf_{uuid.uuid4().hex[:8]}").strip()
                    cur = conn.execute("SELECT review_state FROM transfers WHERE transfer_id = ?", (trid,)).fetchone()
                    if cur and cur["review_state"] == "human_edited" and actor != "human":
                        skipped_locked.append(trid)
                        continue
                    slots = _normalize_slots(item.get("slots") if "slots" in item else item.get("guest_ids"))
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO transfers(
                            transfer_id, direction, label, vehicle_no, driver_name, driver_phone,
                            depart_time, pickup_point, capacity, slots_json, review_state, source_note, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            trid,
                            str(item.get("direction") or "pickup").strip(),
                            str(item.get("label") or "").strip(),
                            str(item.get("vehicle_no") or "").strip(),
                            str(item.get("driver_name") or "").strip(),
                            str(item.get("driver_phone") or "").strip(),
                            str(item.get("depart_time") or "").strip(),
                            str(item.get("pickup_point") or "").strip(),
                            max(1, int(item.get("capacity") or 4)),
                            json.dumps(slots, ensure_ascii=False),
                            state_val,
                            str(item.get("source_note") or "").strip(),
                            now,
                        ),
                    )
                    saved += 1

                elif k == "rooms":
                    rmid = str(item.get("room_id") or f"rm_{uuid.uuid4().hex[:8]}").strip()
                    cur = conn.execute("SELECT review_state FROM rooms WHERE room_id = ?", (rmid,)).fetchone()
                    if cur and cur["review_state"] == "human_edited" and actor != "human":
                        skipped_locked.append(rmid)
                        continue
                    rtype = str(item.get("room_type") or "标间").strip()
                    default_cap = 1 if any(x in rtype for x in ("大床", "单人", "套房")) else 2
                    slots = _normalize_slots(item.get("slots") if "slots" in item else item.get("guest_ids"))
                    conn.execute(
                        """
                        INSERT INTO rooms(
                            room_id, hotel_name, room_type, room_no, capacity, check_in, check_out,
                            slots_json, late_arrival_note, review_state, source_note, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(room_id) DO UPDATE SET
                            hotel_name=excluded.hotel_name,
                            room_type=excluded.room_type,
                            room_no=excluded.room_no,
                            capacity=excluded.capacity,
                            check_in=excluded.check_in,
                            check_out=excluded.check_out,
                            slots_json=excluded.slots_json,
                            late_arrival_note=excluded.late_arrival_note,
                            review_state=excluded.review_state,
                            source_note=excluded.source_note,
                            updated_at=excluded.updated_at
                        """,
                        (
                            rmid,
                            str(item.get("hotel_name") or "主酒店").strip(),
                            rtype,
                            str(item.get("room_no") or "").strip(),
                            max(1, int(item.get("capacity") or default_cap)),
                            str(item.get("check_in") or "").strip(),
                            str(item.get("check_out") or "").strip(),
                            json.dumps(slots, ensure_ascii=False),
                            str(item.get("late_arrival_note") or "").strip(),
                            state_val,
                            str(item.get("source_note") or "").strip(),
                            now,
                        ),
                    )
                    saved += 1

                elif k == "meals":
                    mlid = str(item.get("meal_id") or f"ml_{uuid.uuid4().hex[:8]}").strip()
                    cur = conn.execute("SELECT review_state FROM meals WHERE meal_id = ?", (mlid,)).fetchone()
                    if cur and cur["review_state"] == "human_edited" and actor != "human":
                        skipped_locked.append(mlid)
                        continue
                    slots = _normalize_slots(item.get("slots") if "slots" in item else item.get("guest_ids"))
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO meals(
                            meal_id, meal_date, meal_slot, venue, table_no, capacity,
                            slots_json, review_state, source_note, updated_at,
                            is_main, locked, table_kind, sort_order
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            mlid,
                            str(item.get("meal_date") or "").strip(),
                            str(item.get("meal_slot") or "晚餐").strip(),
                            str(item.get("venue") or "").strip(),
                            str(item.get("table_no") or "").strip(),
                            max(1, int(item.get("capacity") or 10)),
                            json.dumps(slots, ensure_ascii=False),
                            state_val,
                            str(item.get("source_note") or "").strip(),
                            now,
                            1 if item.get("is_main") else 0,
                            1 if item.get("locked") else 0,
                            str(item.get("table_kind") or ("main" if item.get("is_main") else "")).strip(),
                            int(item.get("sort_order") or 0),
                        ),
                    )
                    saved += 1

        conflicts = self.scan_conflicts(task_id)
        return {"kind": k, "saved": saved, "skipped_locked": skipped_locked, "conflicts_count": len(conflicts), "conflicts": conflicts}

    # ------------------------------------------------------------------
    # One-Click Approve Blue (agent_pending -> confirmed)
    # ------------------------------------------------------------------
    def set_trip_review_state(
        self,
        task_id: str,
        guest_id: str,
        direction: str,
        review_state: str,
    ) -> dict[str, Any]:
        gid = str(guest_id or "").strip()
        dir_norm = "departure" if str(direction or "").strip().lower() == "departure" else "arrival"
        state = str(review_state or "").strip().lower()
        if state not in {"confirmed", "human_edited"}:
            raise ValueError(f"无效的锁定状态：{review_state}")
        if not gid:
            raise ValueError("缺少 guest_id")
        now = _now_iso()
        with self._connect(task_id) as conn:
            cur = conn.execute(
                "SELECT trip_id FROM trips WHERE guest_id = ? AND direction = ?",
                (gid, dir_norm),
            ).fetchone()
            if not cur:
                raise ValueError("未找到对应的行程记录")
            conn.execute(
                "UPDATE trips SET review_state = ?, updated_at = ? WHERE trip_id = ?",
                (state, now, cur["trip_id"]),
            )
        return {"trip_id": cur["trip_id"], "guest_id": gid, "direction": dir_norm, "review_state": state}

    def approve_agent_changes(self, task_id: str, kinds: list[str] | None = None) -> dict[str, Any]:
        targets = [k for k in (kinds or ["guests", "trips", "transfers", "rooms", "meals"]) if k in {"guests", "trips", "transfers", "rooms", "meals"}]
        approved = 0
        now = _now_iso()
        with self._connect(task_id) as conn:
            for tbl in targets:
                cur = conn.execute(
                    f"UPDATE {tbl} SET review_state = 'confirmed', updated_at = ? WHERE review_state = 'agent_pending'",
                    (now,),
                )
                approved += cur.rowcount
        return {"approved": approved, "tables": targets}

    # ------------------------------------------------------------------
    # Deterministic Rough Allocation (Never Touches Human Yellow Locks!)
    # ------------------------------------------------------------------
    def auto_assign_rooms(
        self,
        task_id: str,
        *,
        hotel_name: str = "主酒店",
        room_type: str = "标间",
        capacity: int = 2,
    ) -> dict[str, Any]:
        now = _now_iso()
        cap = max(1, int(capacity or 2))
        created = 0
        assigned = 0

        with self._connect(task_id) as conn:
            guests = [dict(r) for r in conn.execute("SELECT * FROM guests WHERE status = 'active'").fetchall()]
            rooms = [dict(r) for r in conn.execute("SELECT * FROM rooms").fetchall()]
            already_placed: set[str] = set()
            for rm in rooms:
                for sl in _normalize_slots(rm["slots_json"]):
                    if sl["type"] == "guest":
                        already_placed.add(sl["guest_id"])

            unassigned = [g for g in guests if g["guest_id"] not in already_placed]
            # Group by (gender, dept) to keep same gender & same department together
            buckets: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
            for g in unassigned:
                buckets[(str(g.get("gender") or "未知"), str(g.get("dept") or ""))].append(g)

            for (gender, dept), grp in sorted(buckets.items()):
                for i in range(0, len(grp), cap):
                    chunk = grp[i : i + cap]
                    slots = [{"type": "guest", "guest_id": g["guest_id"]} for g in chunk]
                    rmid = f"rm_auto_{uuid.uuid4().hex[:8]}"
                    conn.execute(
                        """
                        INSERT INTO rooms(room_id, hotel_name, room_type, room_no, capacity, slots_json, review_state, source_note, updated_at)
                        VALUES (?, ?, ?, '', ?, ?, 'agent_pending', ?, ?)
                        """,
                        (rmid, hotel_name, room_type, cap, json.dumps(slots, ensure_ascii=False), f"规则粗排（{dept or '通用'}·{gender}）", now),
                    )
                    created += 1
                    assigned += len(chunk)

        return {"created_rooms": created, "assigned_guests": assigned}

    @staticmethod
    def _is_guest_vip(g: dict[str, Any]) -> bool:
        vl = str(g.get("vip_level") or "").strip().lower()
        if vl and vl not in ("0", "false", "no", "none", "普通", "否"):
            return True
        ef = g.get("extra_fields")
        if not isinstance(ef, dict):
            ef = LogisticsStore._parse_extra_fields(g.get("extra_fields_json"))
        for k, v in ef.items():
            ks = str(k or "").strip().lower()
            if "vip" in ks or "主桌" in ks or "重要" in ks or "贵宾" in ks:
                vs = str(v or "").strip().lower()
                if vs and vs not in ("0", "false", "no", "none", "否", "普通", "-"):
                    return True
        return False

    @staticmethod
    def _is_guest_halal(g: dict[str, Any]) -> bool:
        d = str(g.get("diet_note") or g.get("diet") or "").strip()
        return any(tok in d for tok in ("清真", "回民", "回族", "穆斯林", "不吃猪", "忌猪"))

    @staticmethod
    def _natural_meal_sort_key(ml: dict[str, Any]) -> tuple:
        tno = str(ml.get("table_no") or "")
        m_num = re.search(r"(\d+)", tno)
        num_val = int(m_num.group(1)) if m_num else 9999
        so = int(ml.get("sort_order") or 0)
        return (
            str(ml.get("meal_date") or ""),
            str(ml.get("meal_slot") or ""),
            so if so > 0 else 9999,
            num_val,
            tno,
        )

    @staticmethod
    def _is_default_numeric_table_no(tno: str) -> bool:
        return bool(re.match(r"^\d+号桌$", str(tno or "").strip()))

    def _renumber_default_tables(
        self,
        conn: sqlite3.Connection,
        meal_date: str,
        meal_slot: str,
        now: str,
    ) -> None:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM meals WHERE meal_date = ? AND meal_slot = ?",
                (meal_date, meal_slot),
            ).fetchall()
        ]
        if not rows:
            return
        rows.sort(key=self._natural_meal_sort_key)
        custom_names = {
            str(r.get("table_no") or "").strip()
            for r in rows
            if not self._is_default_numeric_table_no(str(r.get("table_no") or ""))
        }
        used_names = set(custom_names)
        seq = 1
        for idx, r in enumerate(rows, start=1):
            cur_no = str(r.get("table_no") or "").strip()
            new_no = cur_no
            if self._is_default_numeric_table_no(cur_no) or not cur_no:
                cand = f"{seq}号桌"
                while cand in used_names:
                    seq += 1
                    cand = f"{seq}号桌"
                new_no = cand
                used_names.add(new_no)
                seq += 1
            if new_no != cur_no or int(r.get("sort_order") or 0) != idx:
                conn.execute(
                    "UPDATE meals SET table_no = ?, sort_order = ?, updated_at = ? WHERE meal_id = ?",
                    (new_no, idx, now, r["meal_id"]),
                )

    def _load_external_pool(self, conn: sqlite3.Connection) -> dict[str, list[dict[str, str]]]:
        raw = self._load_meta_json(conn, "meal_external_pool", {})
        if not isinstance(raw, dict):
            return {}
        out: dict[str, list[dict[str, str]]] = {}
        for k, v in raw.items():
            if not isinstance(v, list):
                continue
            items: list[dict[str, str]] = []
            seen: set[str] = set()
            for it in v:
                if not isinstance(it, dict):
                    continue
                eid = str(it.get("id") or "").strip()
                nm = str(it.get("name") or it.get("label") or "").strip()
                if eid and nm and eid not in seen:
                    seen.add(eid)
                    items.append({"id": eid, "name": nm})
            out[str(k)] = items
        return out

    def auto_assign_meals(
        self,
        task_id: str,
        *,
        meal_date: str = "",
        meal_slot: str = "晚餐",
        table_capacity: int = 10,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = _now_iso()
        cfg = dict(config or {})
        std_cap = max(2, int(cfg.get("std_cap") or table_capacity or 10))
        staff_mode = str(cfg.get("staff_mode") or "with_dept").strip()  # with_dept | separate
        halal_sep = bool(cfg.get("halal_sep") if cfg.get("halal_sep") is not None else True)
        balanced_split = bool(cfg.get("balanced_split") if cfg.get("balanced_split") is not None else False)

        created = 0
        assigned = 0

        with self._connect(task_id) as conn:
            guests = [
                dict(r)
                for r in conn.execute("SELECT * FROM guests WHERE status = 'active'").fetchall()
                if str(r["attendance_status"] or "confirmed").strip().lower() != "cancelled"
            ]
            for g in guests:
                g["extra_fields"] = self._parse_extra_fields(g.get("extra_fields_json"))

            existing = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM meals WHERE meal_date = ? AND meal_slot = ?",
                    (meal_date, meal_slot),
                ).fetchall()
            ]
            existing.sort(key=self._natural_meal_sort_key)

            # v3: ONLY explicit locked == 1 tables are frozen; manually added unlocked tables are reused!
            locked_tables = [ml for ml in existing if int(ml.get("locked") or 0) == 1]
            unlocked_tables = [ml for ml in existing if int(ml.get("locked") or 0) != 1]

            already_seated: set[str] = set()
            for ml in locked_tables:
                for sl in _normalize_slots(ml["slots_json"]):
                    if sl["type"] == "guest":
                        already_seated.add(sl["guest_id"])

            eligible_ids: set[str] | None = None
            if _parse_iso_ymd(meal_date):
                m_trips = [dict(r) for r in conn.execute("SELECT * FROM trips").fetchall()]
                g_wins, _ = self._compute_guest_trip_windows(guests, m_trips, [])
                eligible_ids = {
                    gid for gid, w in g_wins.items()
                    if (not w.get("has_trip_dates")) or (w["check_in"] <= meal_date <= w["check_out"])
                }

            unseated = [
                g for g in guests
                if g["guest_id"] not in already_seated
                and (eligible_ids is None or g["guest_id"] in eligible_ids)
            ]

            # Prepare mutable working state for each unlocked table:
            # Keep any external placeholder slots in place; clear regular guests for fresh auto-assign.
            work_tables: list[dict[str, Any]] = []
            for ml in unlocked_tables:
                ph_slots = [sl for sl in _normalize_slots(ml["slots_json"]) if sl["type"] == "placeholder"]
                is_m = int(ml.get("is_main") or 0) == 1 or str(ml.get("table_kind") or "") == "main"
                is_h = str(ml.get("table_kind") or "") == "halal" or "清真" in str(ml.get("table_no") or "")
                work_tables.append({
                    "meal_id": ml["meal_id"],
                    "table_no": str(ml.get("table_no") or "").strip(),
                    "capacity": max(2, int(ml.get("capacity") or std_cap)),
                    "is_main": is_m,
                    "kind": "main" if is_m else ("halal" if is_h else "standard"),
                    "slots": list(ph_slots),
                    "is_new": False,
                    "sort_order": int(ml.get("sort_order") or 0),
                    "used": False,
                })

            max_sort = max((int(r.get("sort_order") or 0) for r in existing), default=0)

            def _make_new_table(*, kind_val: str = "standard", cap_val: int | None = None) -> dict[str, Any]:
                nonlocal max_sort, created
                max_sort += 1
                created += 1
                mlid = f"ml_auto_{uuid.uuid4().hex[:8]}"
                tno = f"{max_sort}号清真专桌" if kind_val == "halal" else f"{max_sort}号桌"
                tbl = {
                    "meal_id": mlid,
                    "table_no": tno,
                    "capacity": max(2, int(cap_val or std_cap)),
                    "is_main": False,
                    "kind": kind_val,
                    "slots": [],
                    "is_new": True,
                    "sort_order": max_sort,
                    "used": True,
                }
                work_tables.append(tbl)
                return tbl

            def _rem_cap(tbl: dict[str, Any]) -> int:
                return max(0, int(tbl["capacity"]) - len(tbl["slots"]))

            def _add_guests_to_table(tbl: dict[str, Any], gs: list[dict[str, Any]]) -> None:
                nonlocal assigned
                for g in gs:
                    tbl["slots"].append({"type": "guest", "guest_id": g["guest_id"]})
                    assigned += 1
                tbl["used"] = True

            # 1. Partition VIPs, Halal, Staff, Clients
            vips = [g for g in unseated if self._is_guest_vip(g)]
            vip_ids = {g["guest_id"] for g in vips}
            rest = [g for g in unseated if g["guest_id"] not in vip_ids]

            halal_guests: list[dict[str, Any]] = []
            if halal_sep:
                halal_guests = [g for g in rest if self._is_guest_halal(g)]
                halal_ids = {g["guest_id"] for g in halal_guests}
                rest = [g for g in rest if g["guest_id"] not in halal_ids]

            staff_sep_guests: list[dict[str, Any]] = []
            if staff_mode == "separate":
                staff_sep_guests = [g for g in rest if int(g.get("is_staff") or 0) == 1]
                staff_ids = {g["guest_id"] for g in staff_sep_guests}
                rest = [g for g in rest if g["guest_id"] not in staff_ids]

            # 2. VIPs ALWAYS seated first: fill existing main-marked tables, then allocate front tables (1号/2号/3号桌...)
            vip_queue = sorted(
                vips,
                key=lambda x: (str(x.get("dept") or "未分部门"), str(x.get("name") or "")),
            )
            main_work = [t for t in work_tables if t["is_main"]]
            for mt in main_work:
                if not vip_queue:
                    break
                rc = _rem_cap(mt)
                if rc > 0:
                    _add_guests_to_table(mt, vip_queue[:rc])
                    vip_queue = vip_queue[rc:]

            def _next_std_table_for_vip() -> dict[str, Any]:
                cand = next(
                    (t for t in work_tables if not t["is_main"] and t["kind"] == "standard" and not t["used"] and _rem_cap(t) > 0),
                    None,
                )
                if cand is not None:
                    return cand
                return _make_new_table(kind_val="standard", cap_val=std_cap)

            if vip_queue:
                if balanced_split and len(vip_queue) > std_cap:
                    v_cnt = (len(vip_queue) + std_cap - 1) // std_cap
                    v_base = len(vip_queue) // v_cnt
                    v_rem = len(vip_queue) % v_cnt
                    v_idx = 0
                    for k in range(v_cnt):
                        sz = v_base + (1 if k < v_rem else 0)
                        chunk = vip_queue[v_idx : v_idx + sz]
                        v_idx += sz
                        vtbl = _next_std_table_for_vip()
                        rc = _rem_cap(vtbl)
                        _add_guests_to_table(vtbl, chunk[:rc])
                else:
                    while vip_queue:
                        vtbl = _next_std_table_for_vip()
                        rc = _rem_cap(vtbl)
                        if rc <= 0:
                            break
                        _add_guests_to_table(vtbl, vip_queue[:rc])
                        vip_queue = vip_queue[rc:]

            # 3. Halal guests: reuse unlocked halal tables or empty standard tables, else create new
            if halal_guests:
                hq = list(halal_guests)
                for ht in [t for t in work_tables if t["kind"] == "halal" and not t["is_main"]]:
                    if not hq:
                        break
                    rc = _rem_cap(ht)
                    if rc > 0:
                        _add_guests_to_table(ht, hq[:rc])
                        hq = hq[rc:]
                while hq:
                    reusable = next(
                        (t for t in work_tables if not t["is_main"] and t["kind"] == "standard" and not t["used"] and len(t["slots"]) == 0),
                        None,
                    )
                    if reusable is not None:
                        reusable["kind"] = "halal"
                        if self._is_default_numeric_table_no(reusable["table_no"]):
                            reusable["table_no"] = f"{reusable['sort_order'] or 1}号清真专桌"
                        rc = _rem_cap(reusable)
                        _add_guests_to_table(reusable, hq[:rc])
                        hq = hq[rc:]
                    else:
                        nt = _make_new_table(kind_val="halal", cap_val=std_cap)
                        rc = _rem_cap(nt)
                        _add_guests_to_table(nt, hq[:rc])
                        hq = hq[rc:]

            # 4. Sort remaining guests by department size desc (VIPs -> clients -> staff within dept)
            by_dept: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for g in rest:
                by_dept[str(g.get("dept") or "未分部门")].append(g)

            for dept_key in by_dept:
                by_dept[dept_key].sort(
                    key=lambda x: (
                        0 if self._is_guest_vip(x) else 1,
                        1 if int(x.get("is_staff") or 0) == 1 else 0,
                        str(x.get("name") or ""),
                    )
                )

            ordered_depts = sorted(by_dept.items(), key=lambda kv: (-len(kv[1]), kv[0]))

            def _next_std_table() -> dict[str, Any]:
                cand = next(
                    (t for t in work_tables if not t["is_main"] and t["kind"] == "standard" and not t["used"] and _rem_cap(t) > 0),
                    None,
                )
                if cand is not None:
                    return cand
                return _make_new_table(kind_val="standard", cap_val=std_cap)

            if balanced_split:
                small_groups: list[list[dict[str, Any]]] = []
                for _dept, grp in ordered_depts:
                    if len(grp) > std_cap:
                        t_cnt = (len(grp) + std_cap - 1) // std_cap
                        base = len(grp) // t_cnt
                        rem = len(grp) % t_cnt
                        idx = 0
                        for k in range(t_cnt):
                            sz = base + (1 if k < rem else 0)
                            chunk = grp[idx : idx + sz]
                            idx += sz
                            tbl = _next_std_table()
                            rc = _rem_cap(tbl)
                            _add_guests_to_table(tbl, chunk[:rc])
                            if len(chunk) > rc:
                                small_groups.append(chunk[rc:])
                    else:
                        small_groups.append(grp)
                cur_buf: list[dict[str, Any]] = []
                for grp in sorted(small_groups, key=lambda x: -len(x)):
                    if cur_buf and len(cur_buf) + len(grp) > std_cap:
                        tbl = _next_std_table()
                        rc = _rem_cap(tbl)
                        _add_guests_to_table(tbl, cur_buf[:rc])
                        cur_buf = cur_buf[rc:]
                    cur_buf.extend(grp)
                    while len(cur_buf) >= std_cap:
                        tbl = _next_std_table()
                        rc = _rem_cap(tbl)
                        _add_guests_to_table(tbl, cur_buf[:rc])
                        cur_buf = cur_buf[rc:]
                while cur_buf:
                    tbl = _next_std_table()
                    rc = _rem_cap(tbl)
                    _add_guests_to_table(tbl, cur_buf[:rc])
                    cur_buf = cur_buf[rc:]
            else:
                # Tight full-pack mode: fill every available unlocked table completely before opening another!
                flat_queue: list[dict[str, Any]] = []
                for _dept, grp in ordered_depts:
                    flat_queue.extend(grp)
                # First pack into any existing unlocked non-main standard tables (and non-full ones)
                std_pool = [t for t in work_tables if not t["is_main"] and t["kind"] == "standard"]
                for tbl in std_pool:
                    if not flat_queue:
                        break
                    rc = _rem_cap(tbl)
                    if rc > 0:
                        _add_guests_to_table(tbl, flat_queue[:rc])
                        flat_queue = flat_queue[rc:]
                while flat_queue:
                    nt = _make_new_table(kind_val="standard", cap_val=std_cap)
                    rc = _rem_cap(nt)
                    _add_guests_to_table(nt, flat_queue[:rc])
                    flat_queue = flat_queue[rc:]

            # 5. Separate staff tables if configured
            if staff_sep_guests:
                sq = list(staff_sep_guests)
                for tbl in [t for t in work_tables if not t["is_main"] and t["kind"] == "standard" and not t["used"]]:
                    if not sq:
                        break
                    rc = _rem_cap(tbl)
                    if rc > 0:
                        _add_guests_to_table(tbl, sq[:rc])
                        sq = sq[rc:]
                while sq:
                    nt = _make_new_table(kind_val="standard", cap_val=std_cap)
                    rc = _rem_cap(nt)
                    _add_guests_to_table(nt, sq[:rc])
                    sq = sq[rc:]

            # Persist all updated / newly created unlocked tables
            guest_by_id = {g["guest_id"]: g for g in guests}
            used_tables_count = 0
            for tbl in work_tables:
                depts = list(
                    dict.fromkeys(
                        str((guest_by_id.get(s["guest_id"]) or {}).get("dept") or "未分部门")
                        for s in tbl["slots"]
                        if s["type"] == "guest" and s["guest_id"] in guest_by_id
                    )
                )
                note = f"规则粗排（{'/'.join(depts[:4]) or '空桌'}）"
                if tbl["slots"]:
                    used_tables_count += 1
                if tbl["is_new"]:
                    conn.execute(
                        """
                        INSERT INTO meals(
                            meal_id, meal_date, meal_slot, table_no, capacity,
                            slots_json, review_state, source_note, updated_at,
                            is_main, locked, table_kind, sort_order
                        ) VALUES (?, ?, ?, ?, ?, ?, 'agent_pending', ?, ?, ?, 0, ?, ?)
                        """,
                        (
                            tbl["meal_id"],
                            meal_date,
                            meal_slot,
                            tbl["table_no"],
                            tbl["capacity"],
                            json.dumps(tbl["slots"], ensure_ascii=False),
                            note,
                            now,
                            1 if tbl["is_main"] else 0,
                            tbl["kind"],
                            tbl["sort_order"],
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE meals
                        SET table_no = ?, slots_json = ?, table_kind = ?, source_note = ?, updated_at = ?
                        WHERE meal_id = ?
                        """,
                        (
                            tbl["table_no"],
                            json.dumps(tbl["slots"], ensure_ascii=False),
                            tbl["kind"],
                            note,
                            now,
                            tbl["meal_id"],
                        ),
                    )

            self._renumber_default_tables(conn, meal_date, meal_slot, now)

            # Save latest seating config for this date|slot
            cfg_key = f"{meal_date}|{meal_slot}"
            all_cfgs = self._load_meta_json(conn, "meal_seating_config", {})
            if not isinstance(all_cfgs, dict):
                all_cfgs = {}
            all_cfgs[cfg_key] = {
                "std_cap": std_cap,
                "staff_mode": staff_mode,
                "halal_sep": halal_sep,
                "balanced_split": balanced_split,
            }
            self._save_meta_json(conn, "meal_seating_config", all_cfgs)

        return {
            "created_tables": created,
            "used_tables": used_tables_count,
            "assigned_guests": assigned,
            "locked_kept": len(locked_tables),
        }

    def logistics_meal_action(
        self,
        task_id: str,
        action: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        act = str(action or "").strip().lower()
        p = dict(payload or {})
        now = _now_iso()

        if act == "save_calendar_day":
            day = str(p.get("date") or "").strip()
            if not day:
                raise ValueError("缺少日期")
            slots_in = p.get("slots") if isinstance(p.get("slots"), dict) else {}
            cleaned: dict[str, dict[str, Any]] = {}
            for sl_name in ("早餐", "午餐", "晚餐"):
                raw = slots_in.get(sl_name) if isinstance(slots_in.get(sl_name), dict) else {}
                mode = str(raw.get("mode") or ("酒店自助" if sl_name == "早餐" else "自行安排·事后报销")).strip()
                note = str(raw.get("note") or "").strip()
                need_seating = bool(raw.get("need_seating")) if mode == "统一桌餐" else False
                cleaned[sl_name] = {"mode": mode, "note": note, "need_seating": need_seating}
            with self._connect(task_id) as conn:
                cal = self._load_meta_json(conn, "meal_calendar", {})
                if not isinstance(cal, dict):
                    cal = {}
                cal[day] = cleaned
                self._save_meta_json(conn, "meal_calendar", cal)
                for sl_name, cfg_sl in cleaned.items():
                    if not cfg_sl.get("need_seating"):
                        conn.execute(
                            "DELETE FROM meals WHERE meal_date = ? AND meal_slot = ?",
                            (day, sl_name),
                        )
            return {"date": day, "slots": cleaned}

        if act == "auto_assign":
            meal_date = str(p.get("meal_date") or "").strip()
            meal_slot = str(p.get("meal_slot") or "晚餐").strip()
            cfg = p.get("config") if isinstance(p.get("config"), dict) else {}
            return self.auto_assign_meals(
                task_id,
                meal_date=meal_date,
                meal_slot=meal_slot,
                table_capacity=int(cfg.get("std_cap") or p.get("capacity") or 10),
                config=cfg,
            )

        if act == "add_table":
            meal_date = str(p.get("meal_date") or "").strip()
            meal_slot = str(p.get("meal_slot") or "晚餐").strip()
            is_main = 1 if p.get("is_main") else 0
            cap = max(2, int(p.get("capacity") or (12 if is_main else 10)))
            table_no = str(p.get("table_no") or "").strip()
            table_kind = str(p.get("table_kind") or ("main" if is_main else "standard")).strip()
            with self._connect(task_id) as conn:
                existing = conn.execute(
                    "SELECT table_no, sort_order FROM meals WHERE meal_date = ? AND meal_slot = ?",
                    (meal_date, meal_slot),
                ).fetchall()
                used = {str(r["table_no"] or "").strip() for r in existing}
                if not table_no:
                    seq = len(existing) + 1
                    while f"{seq}号桌" in used:
                        seq += 1
                    table_no = f"{seq}号桌"
                max_so = max((int(r["sort_order"] or 0) for r in existing), default=len(existing))
                mlid = f"ml_man_{uuid.uuid4().hex[:8]}"
                conn.execute(
                    """
                    INSERT INTO meals(
                        meal_id, meal_date, meal_slot, table_no, capacity,
                        slots_json, review_state, source_note, updated_at,
                        is_main, locked, table_kind, sort_order
                    ) VALUES (?, ?, ?, ?, ?, '[]', 'agent_pending', '人工新增空桌', ?, ?, 0, ?, ?)
                    """,
                    (mlid, meal_date, meal_slot, table_no, cap, now, is_main, table_kind, max_so + 1),
                )
                self._renumber_default_tables(conn, meal_date, meal_slot, now)
                row_after = conn.execute("SELECT table_no FROM meals WHERE meal_id = ?", (mlid,)).fetchone()
                final_no = row_after["table_no"] if row_after else table_no
            return {"meal_id": mlid, "table_no": final_no}

        if act == "update_table":
            mlid = str(p.get("meal_id") or "").strip()
            if not mlid:
                raise ValueError("缺少 meal_id")
            with self._connect(task_id) as conn:
                row = conn.execute("SELECT * FROM meals WHERE meal_id = ?", (mlid,)).fetchone()
                if not row:
                    raise KeyError("未找到该餐桌")
                table_no = str(p.get("table_no") if p.get("table_no") is not None else row["table_no"]).strip() or row["table_no"]
                capacity = max(2, int(p.get("capacity") if p.get("capacity") is not None else (row["capacity"] or 10)))
                is_main = (1 if p.get("is_main") else 0) if "is_main" in p else int(row["is_main"] or 0)
                locked = (1 if p.get("locked") else 0) if "locked" in p else int(row["locked"] or 0)
                table_kind = str(p.get("table_kind") if p.get("table_kind") is not None else (row["table_kind"] or "")).strip()
                if is_main:
                    table_kind = "main"
                elif table_kind == "main":
                    table_kind = "standard"
                conn.execute(
                    """
                    UPDATE meals
                    SET table_no = ?, capacity = ?, is_main = ?, locked = ?, table_kind = ?,
                        review_state = CASE WHEN ? = 1 THEN 'human_edited' ELSE review_state END,
                        updated_at = ?
                    WHERE meal_id = ?
                    """,
                    (table_no, capacity, is_main, locked, table_kind, locked, now, mlid),
                )
            return {"meal_id": mlid, "table_no": table_no, "capacity": capacity, "is_main": is_main, "locked": locked}

        if act == "delete_table":
            mlid = str(p.get("meal_id") or "").strip()
            if not mlid:
                raise ValueError("缺少 meal_id")
            with self._connect(task_id) as conn:
                row = conn.execute("SELECT * FROM meals WHERE meal_id = ?", (mlid,)).fetchone()
                if not row:
                    return {"deleted": mlid}
                m_date = str(row["meal_date"] or "")
                m_slot = str(row["meal_slot"] or "晚餐")
                # Return any external placeholder guests from this table back to the unseated external pool
                ph_slots = [sl for sl in _normalize_slots(row["slots_json"]) if sl["type"] == "placeholder" and sl.get("id")]
                if ph_slots:
                    pool = self._load_external_pool(conn)
                    k = f"{m_date}|{m_slot}"
                    lst = list(pool.get(k) or [])
                    seen = {x["id"] for x in lst}
                    for sl in ph_slots:
                        if sl["id"] not in seen:
                            lst.append({"id": sl["id"], "name": sl.get("label") or "外部占位"})
                            seen.add(sl["id"])
                    pool[k] = lst
                    self._save_meta_json(conn, "meal_external_pool", pool)
                conn.execute("DELETE FROM meals WHERE meal_id = ?", (mlid,))
                self._renumber_default_tables(conn, m_date, m_slot, now)
            return {"deleted": mlid}

        if act == "clean_empty_tables":
            meal_date = str(p.get("meal_date") or "").strip()
            meal_slot = str(p.get("meal_slot") or "晚餐").strip()
            removed = 0
            with self._connect(task_id) as conn:
                rows = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM meals WHERE meal_date = ? AND meal_slot = ?",
                        (meal_date, meal_slot),
                    ).fetchall()
                ]
                del_ids = [
                    r["meal_id"]
                    for r in rows
                    if int(r.get("locked") or 0) != 1 and len(_normalize_slots(r["slots_json"])) == 0
                ]
                if del_ids:
                    ph = ",".join("?" for _ in del_ids)
                    conn.execute(f"DELETE FROM meals WHERE meal_id IN ({ph})", del_ids)
                    removed = len(del_ids)
                    self._renumber_default_tables(conn, meal_date, meal_slot, now)
            return {"removed_count": removed}

        if act == "swap_tables":
            id_a = str(p.get("meal_id_a") or "").strip()
            id_b = str(p.get("meal_id_b") or "").strip()
            if not id_a or not id_b or id_a == id_b:
                raise ValueError("请选择两张不同的餐桌进行互换")
            with self._connect(task_id) as conn:
                ra = conn.execute("SELECT * FROM meals WHERE meal_id = ?", (id_a,)).fetchone()
                rb = conn.execute("SELECT * FROM meals WHERE meal_id = ?", (id_b,)).fetchone()
                if not ra or not rb:
                    raise KeyError("未找到要互换的餐桌")
                m_date = str(ra["meal_date"] or "")
                m_slot = str(ra["meal_slot"] or "晚餐")
                rows = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM meals WHERE meal_date = ? AND meal_slot = ?",
                        (m_date, m_slot),
                    ).fetchall()
                ]
                rows.sort(key=self._natural_meal_sort_key)
                order_ids = [r["meal_id"] for r in rows]
                if id_a not in order_ids or id_b not in order_ids:
                    raise ValueError("只能互换同一餐次内的餐桌")
                ia, ib = order_ids.index(id_a), order_ids.index(id_b)
                order_ids[ia], order_ids[ib] = order_ids[ib], order_ids[ia]
                for idx, mid in enumerate(order_ids, start=1):
                    conn.execute(
                        "UPDATE meals SET sort_order = ?, updated_at = ? WHERE meal_id = ?",
                        (idx, now, mid),
                    )
                self._renumber_default_tables(conn, m_date, m_slot, now)
            return {"swapped": [id_a, id_b]}

        if act == "add_external_guests":
            meal_date = str(p.get("meal_date") or "").strip()
            meal_slot = str(p.get("meal_slot") or "晚餐").strip()
            target_mlid = str(p.get("target_meal_id") or "").strip()
            raw_names = p.get("names")
            if isinstance(raw_names, str):
                name_list = [ln.strip() for ln in re.split(r"[\r\n]+", raw_names) if ln.strip()]
            elif isinstance(raw_names, list):
                name_list = [str(x or "").strip() for x in raw_names if str(x or "").strip()]
            else:
                name_list = []
            if not name_list:
                raise ValueError("请输入至少一个名单外人员姓名")
            created_items = [{"id": f"ext_{uuid.uuid4().hex[:8]}", "name": nm} for nm in name_list]
            with self._connect(task_id) as conn:
                if target_mlid:
                    trow = conn.execute("SELECT * FROM meals WHERE meal_id = ?", (target_mlid,)).fetchone()
                    if not trow:
                        raise KeyError("目标餐桌不存在")
                    tslots = _normalize_slots(trow["slots_json"])
                    for it in created_items:
                        tslots.append({"type": "placeholder", "id": it["id"], "label": it["name"]})
                    conn.execute(
                        "UPDATE meals SET slots_json = ?, updated_at = ? WHERE meal_id = ?",
                        (json.dumps(tslots, ensure_ascii=False), now, target_mlid),
                    )
                else:
                    pool = self._load_external_pool(conn)
                    k = f"{meal_date}|{meal_slot}"
                    lst = list(pool.get(k) or [])
                    lst.extend(created_items)
                    pool[k] = lst
                    self._save_meta_json(conn, "meal_external_pool", pool)
            return {"added": created_items, "added_count": len(created_items), "target_meal_id": target_mlid}

        if act == "delete_external_guests":
            ext_ids_in = p.get("ext_ids") if isinstance(p.get("ext_ids"), list) else []
            ext_ids = [str(x).strip() for x in ext_ids_in if str(x).strip()]
            single = str(p.get("ext_id") or "").strip()
            if single and single not in ext_ids:
                ext_ids.append(single)
            meal_date = str(p.get("meal_date") or "").strip()
            meal_slot = str(p.get("meal_slot") or "晚餐").strip()
            if not ext_ids:
                raise ValueError("缺少 ext_id")
            ext_set = set(ext_ids)
            removed = 0
            with self._connect(task_id) as conn:
                same_slot = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM meals WHERE meal_date = ? AND meal_slot = ?",
                        (meal_date, meal_slot),
                    ).fetchall()
                ]
                for ml in same_slot:
                    slots = _normalize_slots(ml["slots_json"])
                    new_slots = [s for s in slots if not (s.get("type") == "placeholder" and s.get("id") in ext_set)]
                    if len(new_slots) != len(slots):
                        removed += len(slots) - len(new_slots)
                        conn.execute(
                            "UPDATE meals SET slots_json = ?, updated_at = ? WHERE meal_id = ?",
                            (json.dumps(new_slots, ensure_ascii=False), now, ml["meal_id"]),
                        )
                pool = self._load_external_pool(conn)
                k = f"{meal_date}|{meal_slot}"
                if k in pool:
                    before = len(pool[k])
                    pool[k] = [x for x in pool[k] if x["id"] not in ext_set]
                    removed += before - len(pool[k])
                    self._save_meta_json(conn, "meal_external_pool", pool)
            return {"removed_count": removed}

        if act == "save_presets":
            raw_list = p.get("presets") if isinstance(p.get("presets"), list) else []
            cleaned_presets = []
            seen_p: set[str] = set()
            for item in raw_list:
                s = str(item or "").strip()
                if s and s not in seen_p:
                    seen_p.add(s)
                    cleaned_presets.append(s)
            if "统一桌餐" not in seen_p:
                cleaned_presets.append("统一桌餐")
            with self._connect(task_id) as conn:
                self._save_meta_json(conn, "meal_presets", cleaned_presets)
            return {"presets": cleaned_presets}

        if act == "move_guest":
            gids_in = p.get("guest_ids") if isinstance(p.get("guest_ids"), list) else []
            gids = [str(x).strip() for x in gids_in if str(x).strip()]
            single_gid = str(p.get("guest_id") or "").strip()
            if single_gid and single_gid not in gids:
                gids.append(single_gid)
            meal_date = str(p.get("meal_date") or "").strip()
            meal_slot = str(p.get("meal_slot") or "晚餐").strip()
            target_mlid = str(p.get("target_meal_id") or "").strip()
            if not gids:
                raise ValueError("缺少 guest_id")
            regular_ids = [x for x in gids if not x.startswith("ext_")]
            ext_ids = [x for x in gids if x.startswith("ext_")]
            reg_set = set(regular_ids)
            ext_set = set(ext_ids)
            ext_names: dict[str, str] = {}

            with self._connect(task_id) as conn:
                same_slot = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM meals WHERE meal_date = ? AND meal_slot = ?",
                        (meal_date, meal_slot),
                    ).fetchall()
                ]
                for ml in same_slot:
                    slots = _normalize_slots(ml["slots_json"])
                    new_slots = []
                    for s in slots:
                        if s.get("type") == "guest" and s.get("guest_id") in reg_set:
                            continue
                        if s.get("type") == "placeholder" and s.get("id") in ext_set:
                            ext_names[s["id"]] = s.get("label") or "外部占位"
                            continue
                        new_slots.append(s)
                    if len(new_slots) != len(slots):
                        conn.execute(
                            "UPDATE meals SET slots_json = ?, updated_at = ? WHERE meal_id = ?",
                            (json.dumps(new_slots, ensure_ascii=False), now, ml["meal_id"]),
                        )

                pool = self._load_external_pool(conn) if ext_ids else {}
                k = f"{meal_date}|{meal_slot}"
                if ext_ids:
                    kept_pool = []
                    for it in pool.get(k) or []:
                        if it["id"] in ext_set:
                            ext_names[it["id"]] = it["name"]
                        else:
                            kept_pool.append(it)
                    pool[k] = kept_pool

                if target_mlid:
                    trow = conn.execute("SELECT * FROM meals WHERE meal_id = ?", (target_mlid,)).fetchone()
                    if not trow:
                        raise KeyError("目标餐桌不存在")
                    tslots = _normalize_slots(trow["slots_json"])
                    existing_g = {s.get("guest_id") for s in tslots if s.get("type") == "guest"}
                    existing_e = {s.get("id") for s in tslots if s.get("type") == "placeholder" and s.get("id")}
                    for gid in regular_ids:
                        if gid not in existing_g:
                            tslots.append({"type": "guest", "guest_id": gid})
                            existing_g.add(gid)
                    for eid in ext_ids:
                        if eid not in existing_e:
                            tslots.append({"type": "placeholder", "id": eid, "label": ext_names.get(eid) or "外部占位"})
                            existing_e.add(eid)
                    conn.execute(
                        "UPDATE meals SET slots_json = ?, updated_at = ? WHERE meal_id = ?",
                        (json.dumps(tslots, ensure_ascii=False), now, target_mlid),
                    )
                elif ext_ids:
                    lst = list(pool.get(k) or [])
                    seen = {x["id"] for x in lst}
                    for eid in ext_ids:
                        if eid not in seen:
                            lst.append({"id": eid, "name": ext_names.get(eid) or "外部占位"})
                            seen.add(eid)
                    pool[k] = lst

                if ext_ids:
                    self._save_meta_json(conn, "meal_external_pool", pool)

            return {"guest_ids": gids, "moved_count": len(gids), "target_meal_id": target_mlid}

        if act == "toggle_guest_vip":
            gid = str(p.get("guest_id") or "").strip()
            if not gid:
                raise ValueError("缺少 guest_id")
            with self._connect(task_id) as conn:
                row = conn.execute("SELECT vip_level FROM guests WHERE guest_id = ?", (gid,)).fetchone()
                if not row:
                    raise KeyError("未找到该人员")
                cur_vip = str(row["vip_level"] or "").strip()
                next_vip = "" if cur_vip else "VIP"
                conn.execute(
                    "UPDATE guests SET vip_level = ?, updated_at = ? WHERE guest_id = ?",
                    (next_vip, now, gid),
                )
            return {"guest_id": gid, "vip_level": next_vip}

        raise ValueError(f"不支持的餐食操作：{act}")

    # ------------------------------------------------------------------
    # Deterministic 5-Rule Conflict Scanner (Red Alerts)
    # ------------------------------------------------------------------
    def scan_conflicts(self, task_id: str) -> list[dict[str, Any]]:
        alerts: list[dict[str, Any]] = []
        with self._connect(task_id) as conn:
            guests = {r["guest_id"]: dict(r) for r in conn.execute("SELECT * FROM guests WHERE status = 'active'").fetchall()}
            trips = [dict(r) for r in conn.execute("SELECT * FROM trips").fetchall()]
            transfers = [dict(r) for r in conn.execute("SELECT * FROM transfers").fetchall()]
            rooms = [dict(r) for r in conn.execute("SELECT * FROM rooms").fetchall()]
            meals = [dict(r) for r in conn.execute("SELECT * FROM meals").fetchall()]

        trips_by_guest: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for tr in trips:
            trips_by_guest[tr["guest_id"]].append(tr)

        # 1. Late arrivals (>=20:00) are operational reminders (hotel late check-in / dinner), NOT red conflicts.
        # Keep scan_conflicts strictly focused on true data/capacity/schedule contradictions.

        # 1b. Multi-leg connection timing conflicts (leg[i] arrival > leg[i+1] departure or gap < 30 min)
        for tr in trips:
            gid = str(tr.get("guest_id") or "").strip()
            g_obj = guests.get(gid)
            if not g_obj or str(g_obj.get("attendance_status") or "confirmed").strip().lower() == "cancelled":
                continue
            legs = _reconcile_trip_legs(tr)
            if len(legs) < 2:
                continue
            raw_time = str(tr.get("trip_time") or "").strip()
            t_segs = [x.strip() for x in re.split(r"[/；;]+", raw_time) if x.strip()] if raw_time else []
            if len(t_segs) < 2:
                continue
            leg_dts: list[tuple[str, datetime | None, datetime | None, str, str]] = []
            base_d = str(tr.get("trip_date") or "").strip()
            for idx_l, lg_item in enumerate(legs):
                seg_txt = t_segs[idx_l] if idx_l < len(t_segs) else ""
                lg_date = str(lg_item.get("date") or base_d or "").strip()[:10]
                m_pref = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\s+(.+)$", seg_txt)
                if m_pref:
                    lg_date = f"{m_pref.group(1)}-{int(m_pref.group(2)):02d}-{int(m_pref.group(3)):02d}"
                    seg_txt = m_pref.group(4).strip()
                d_obj = _parse_iso_ymd(lg_date)
                hhmms = re.findall(r"(\d{1,2})[:：](\d{2})", seg_txt)
                dep_dt = arr_dt = None
                dep_s = arr_s = ""
                if d_obj and hhmms:
                    dh, dm = int(hhmms[0][0]), int(hhmms[0][1])
                    if 0 <= dh <= 23 and 0 <= dm <= 59:
                        dep_dt = datetime(d_obj.year, d_obj.month, d_obj.day, dh, dm)
                        dep_s = f"{dh:02d}:{dm:02d}"
                    if len(hhmms) >= 2:
                        ah, am = int(hhmms[-1][0]), int(hhmms[-1][1])
                        if 0 <= ah <= 23 and 0 <= am <= 59:
                            off = _extract_leg_day_offset(seg_txt)
                            arr_d = d_obj + timedelta(days=off)
                            arr_dt = datetime(arr_d.year, arr_d.month, arr_d.day, ah, am)
                            arr_s = f"{ah:02d}:{am:02d}" + (f"(+{off})" if off > 0 else "")
                leg_dts.append((str(lg_item.get("code") or f"第{idx_l + 1}段"), dep_dt, arr_dt, dep_s, arr_s))
            gname = str(g_obj.get("name") or gid)
            dir_lbl = "返程" if tr.get("direction") == "departure" else "去程"
            for idx_l in range(len(leg_dts) - 1):
                c1, _d1, a1, _ds1, as1 = leg_dts[idx_l]
                c2, d2, _a2, ds2, _as2 = leg_dts[idx_l + 1]
                if a1 and d2:
                    gap_min = int((d2 - a1).total_seconds() // 60)
                    if gap_min < 0:
                        alerts.append({
                            "id": f"trip_leg_overlap_{tr['trip_id']}_{idx_l}",
                            "module": "trips",
                            "target_id": gid,
                            "severity": "conflict",
                            "desc": f"「{gname}」{dir_lbl}联程时间交叉冲突：{c1}({a1.strftime('%m-%d')} {as1}到) 晚于 {c2}({d2.strftime('%m-%d')} {ds2}出发)，请核对各段日期/时刻",
                        })

        # 2. Transfer capacity, time spread > 90min, or flight arriving after depart_time
        picked_guests: set[str] = set()
        for trf in transfers:
            slots = _normalize_slots(trf["slots_json"])
            if len(slots) > int(trf["capacity"]):
                alerts.append({
                    "id": f"trf_cap_{trf['transfer_id']}",
                    "module": "transfers",
                    "target_id": trf["transfer_id"],
                    "severity": "conflict",
                    "desc": f"车次「{trf['label'] or trf['transfer_id']}」超员（{len(slots)}/{trf['capacity']}）",
                })
            eta_dts: list[datetime] = []
            dep_dt = _parse_date_loose(trf.get("depart_time", ""))
            for sl in slots:
                if sl["type"] != "guest":
                    continue
                gid = sl["guest_id"]
                picked_guests.add(gid)
                for gt in trips_by_guest.get(gid, []):
                    if trf["direction"] == "pickup" and gt["direction"] == "arrival":
                        edt = _parse_arrival_dt(gt.get("eta", ""))
                        if edt:
                            eta_dts.append(edt)
                            if dep_dt and edt > dep_dt:
                                gname = guests.get(gid, {}).get("name", gid)
                                alerts.append({
                                    "id": f"trf_late_{trf['transfer_id']}_{gid}",
                                    "module": "transfers",
                                    "target_id": trf["transfer_id"],
                                    "severity": "conflict",
                                    "desc": f"「{gname}」落地时间（{gt.get('eta')}）晚于接机发车时间（{trf.get('depart_time')}）",
                                })
            if len(eta_dts) >= 2:
                span_min = int((max(eta_dts) - min(eta_dts)).total_seconds() // 60)
                if span_min > 90:
                    alerts.append({
                        "id": f"trf_span_{trf['transfer_id']}",
                        "module": "transfers",
                        "target_id": trf["transfer_id"],
                        "severity": "conflict",
                        "desc": f"车次「{trf['label'] or trf['transfer_id']}」同车嘉宾落地跨度达 {span_min} 分钟（超过 90 分钟）",
                    })

        # 3. Room over-capacity & mixed gender (timeline-aware via room_stays when present)
        with self._connect(task_id) as conn_st:
            raw_stays = [dict(r) for r in conn_st.execute("SELECT * FROM room_stays ORDER BY check_in, rowid").fetchall()]
            mixed_approvals_sc = self._load_meta_json(conn_st, "mixed_gender_approvals", {})
            if not isinstance(mixed_approvals_sc, dict):
                mixed_approvals_sc = {}
            hotels_cfg_sc = self._load_meta_json(conn_st, "hotels_config", [])
            if not isinstance(hotels_cfg_sc, list):
                hotels_cfg_sc = []
        roomed_guests: set[str] = set()
        for rm in rooms:
            for sl in _normalize_slots(rm["slots_json"]):
                if sl["type"] == "guest":
                    roomed_guests.add(sl["guest_id"])
        for st in raw_stays:
            roomed_guests.add(st["guest_id"])

        gtw_sc, tl_days_sc = self._compute_guest_trip_windows(list(guests.values()), trips, raw_stays)
        for hcf in self._scan_hotel_capacity_conflicts(hotels_cfg_sc, rooms, list(guests.values()), gtw_sc, tl_days_sc, stays=raw_stays):
            alerts.append({
                "id": hcf["conflict_id"],
                "module": "rooms",
                "target_id": hcf["hotel_id"],
                "severity": "conflict",
                "desc": hcf["desc"],
            })

        if raw_stays:
            stay_cfs = self._scan_stay_conflicts(rooms, raw_stays, list(guests.values()), tl_days_sc, mixed_approvals=mixed_approvals_sc)
            rm_by_id = {r["room_id"]: r for r in rooms}
            seen_alert_keys: set[tuple[str, str]] = set()
            for cf in stay_cfs:
                ckind = cf.get("kind") or ""
                rid = cf.get("room_id") or ""
                if (ckind, rid or cf.get("guest_id", "")) in seen_alert_keys:
                    continue
                seen_alert_keys.add((ckind, rid or cf.get("guest_id", "")))
                if ckind == "double_booked":
                    gname = (guests.get(cf.get("guest_id") or "") or {}).get("name") or cf.get("guest_id") or ""
                    alerts.append({
                        "id": f"rm_dup_{cf.get('guest_id')}_{cf.get('day')}",
                        "module": "rooms",
                        "target_id": cf.get("guest_id") or "",
                        "severity": "conflict",
                        "desc": f"「{gname}」在 {cf.get('day')} 晚同时被排入多间房，请核对调整",
                    })
                    continue
                rm_obj = rm_by_id.get(rid) or {}
                rm_label = f"{rm_obj.get('hotel_name', '')} {rm_obj.get('room_no') or rm_obj.get('room_type') or rid}".strip()
                if ckind == "overcap":
                    alerts.append({
                        "id": f"rm_cap_{rid}",
                        "module": "rooms",
                        "target_id": rid,
                        "severity": "conflict",
                        "desc": f"房间「{rm_label}」在 {cf.get('day')} 晚超员（{cf.get('count')}/{cf.get('cap')}）",
                    })
                elif ckind == "mixed_gender":
                    is_locked = bool(rm_obj.get("locked")) or rm_obj.get("review_state") == "human_edited"
                    if not is_locked:
                        alerts.append({
                            "id": f"rm_sex_{rid}",
                            "module": "rooms",
                            "target_id": rid,
                            "severity": "conflict",
                            "desc": f"房间「{rm_label}」在 {cf.get('day')} 晚存在异性合住，请人工核对调整",
                        })
                elif ckind == "paired_mismatch":
                    alerts.append({
                        "id": f"rm_pmis_{rid}",
                        "module": "rooms",
                        "target_id": rid,
                        "severity": "conflict",
                        "desc": str(cf.get("desc") or f"房间「{rm_label}」在 {cf.get('day')} 晚存在同住错配，请核对调整"),
                    })
                elif ckind == "paired_split":
                    alerts.append({
                        "id": f"rm_psplit_{rid}",
                        "module": "rooms",
                        "target_id": rid,
                        "severity": "conflict",
                        "desc": str(cf.get("desc") or f"房间「{rm_label}」在 {cf.get('day')} 晚有同住成员被拆散，请合并至同一房间"),
                    })
        else:
            for rm in rooms:
                slots = _normalize_slots(rm["slots_json"])
                rm_label = f"{rm['hotel_name']} {rm['room_no'] or rm['room_type']}".strip()
                max_cap = int(rm["capacity"]) + int(rm.get("extra_cap") or 0)
                if len(slots) > max_cap:
                    alerts.append({
                        "id": f"rm_cap_{rm['room_id']}",
                        "module": "rooms",
                        "target_id": rm["room_id"],
                        "severity": "conflict",
                        "desc": f"房间「{rm_label}」超员（{len(slots)}/{max_cap}，含占位）",
                    })
                genders: set[str] = set()
                for sl in slots:
                    if sl["type"] == "guest":
                        gid = sl["guest_id"]
                        gd = str(guests.get(gid, {}).get("gender") or "").strip()
                        if gd in ("男", "女"):
                            genders.add(gd)
                is_locked = bool(rm.get("locked")) or rm.get("review_state") == "human_edited"
                if len(genders) > 1 and not is_locked:
                    alerts.append({
                        "id": f"rm_sex_{rm['room_id']}",
                        "module": "rooms",
                        "target_id": rm["room_id"],
                        "severity": "conflict",
                        "desc": f"房间「{rm_label}」存在异性合住，请人工核对调整",
                    })

        # 3b. Cross-table linkage: cancelled guest still occupying transfer or room
        for gid, g in guests.items():
            if g.get("attendance_status") == "cancelled":
                occ_parts = []
                if gid in picked_guests:
                    occ_parts.append("接送机")
                if gid in roomed_guests:
                    occ_parts.append("住宿床位")
                if occ_parts:
                    alerts.append({
                        "id": f"cancel_occ_{gid}",
                        "module": "trips",
                        "target_id": gid,
                        "severity": "conflict",
                        "desc": f"「{g['name']}」已标为未成行，仍占用{'与'.join(occ_parts)}，请核实后一键释放",
                    })

        # 4. Meal over-capacity
        for ml in meals:
            slots = _normalize_slots(ml["slots_json"])
            if len(slots) > int(ml["capacity"]):
                alerts.append({
                    "id": f"ml_cap_{ml['meal_id']}",
                    "module": "meals",
                    "target_id": ml["meal_id"],
                    "severity": "conflict",
                    "desc": f"餐桌「{ml['meal_slot']} {ml['table_no']}」超员（{len(slots)}/{ml['capacity']}，含占位）",
                })

        return alerts

    # ------------------------------------------------------------------
    # v1.1.3: Read-only Master Column-Mapped Trip Sync, Flight Templates,
    # Cross-Table Attendance Linkage, and Multi-Hotel Room v2 Engine
    # ------------------------------------------------------------------
    def sync_trips_from_master(
        self,
        task_id: str,
        master_path: str | Path,
        column_map: dict[str, str] | None = None,
        *,
        start_at: str = "",
        due_at: str = "",
        task_title: str = "",
    ) -> dict[str, Any]:
        """Read-only extraction of raw flight columns from master Excel + Python regex pre-clean."""
        headers, rows = read_sheet_table(master_path)
        if not headers:
            raise ValueError(f"未能从主表读取有效数据：{master_path}")

        saved_map: dict[str, str] = {}
        with self._connect(task_id) as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = 'trip_column_map'").fetchone()
            if row:
                try:
                    saved_map = json.loads(row["value"]) or {}
                except Exception:
                    saved_map = {}

        effective_map = dict(saved_map)
        if isinstance(column_map, dict):
            for k in ("arr_time_col", "arr_no_col", "dep_time_col", "dep_no_col", "remark_col"):
                if k in column_map:
                    effective_map[k] = str(column_map[k] or "").strip().upper()

        def _resolve_header(map_key: str, keywords: tuple[str, ...]) -> tuple[str | None, str]:
            letter = str(effective_map.get(map_key) or "").strip().upper()
            if letter:
                idx = _col_letter_to_idx(letter)
                if idx is not None and 0 <= idx < len(headers):
                    return headers[idx], letter
            found = _find_col(headers, keywords)
            if found and found in headers:
                ci = headers.index(found)
                col_lt = ""
                n = ci + 1
                while n > 0:
                    n, rem = divmod(n - 1, 26)
                    col_lt = chr(65 + rem) + col_lt
                return found, col_lt
            return None, letter

        name_col = _find_col(headers, ("姓名", "名字"))
        if not name_col:
            raise ValueError("主表中未找到「姓名」列")
        dept_col = _find_col(headers, ("部门", "部局"))
        arr_time_h, arr_time_lt = _resolve_header("arr_time_col", ("去程时间", "到达时间", "落地时间", "来程时间", "去程日期", "抵达日期", "到达日期", "来程日期"))
        arr_no_h, arr_no_lt = _resolve_header("arr_no_col", ("去程航班", "去程车次", "来程航班", "航班号"))
        dep_time_h, dep_time_lt = _resolve_header("dep_time_col", ("返程时间", "回程时间", "离开时间", "返程日期", "离程日期", "回程日期", "离开日期"))
        dep_no_h, dep_no_lt = _resolve_header("dep_no_col", ("返程航班", "返程车次", "回程航班"))
        remark_h, remark_lt = _resolve_header("remark_col", ("备注", "说明", "行程备注"))

        resolved_map = {
            "arr_time_col": arr_time_lt,
            "arr_no_col": arr_no_lt,
            "dep_time_col": dep_time_lt,
            "dep_no_col": dep_no_lt,
            "remark_col": remark_lt,
        }

        sheet_date_samples: list[str] = []
        for r in rows:
            for h in (arr_time_h, arr_no_h, dep_time_h, dep_no_h):
                if h:
                    v = str(r.get(h, "")).strip()
                    if v:
                        sheet_date_samples.append(v)
        default_year = _infer_project_year(
            start_at=start_at,
            due_at=due_at,
            extra_texts=sheet_date_samples,
            task_title=task_title,
        )

        now = _now_iso()
        cleaned = 0
        pending_ticket = 0
        dirty = 0
        unchanged = 0
        skipped_locked = 0

        with self._connect(task_id) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('trip_column_map', ?)",
                (json.dumps(resolved_map, ensure_ascii=False),),
            )
            guest_rows = conn.execute("SELECT guest_id, name, dept FROM guests").fetchall()
            by_key = {r["guest_id"]: r["guest_id"] for r in guest_rows}
            by_nd = {(str(r["name"] or "").strip(), str(r["dept"] or "").strip()): r["guest_id"] for r in guest_rows}
            by_name: dict[str, list[str]] = defaultdict(list)
            for r in guest_rows:
                by_name[str(r["name"] or "").strip()].append(r["guest_id"])

            for r in rows:
                nm = str(r.get(name_col, "")).strip()
                if not nm or self._is_summary_row_name(nm):
                    continue
                dp = str(r.get(dept_col, "")).strip() if dept_col else ""
                gid = by_nd.get((nm, dp), "")
                if not gid and len(by_name.get(nm, [])) == 1:
                    gid = by_name[nm][0]
                if not gid:
                    legacy_key = f"{dp}::{nm}" if dp else nm
                    gid = by_key.get(legacy_key, "")
                if gid not in by_key:
                    continue
                if self._load_meta_json(conn, 'online_master_authority', {}).get(gid) == 'archived':
                    continue
                rk_raw = str(r.get(remark_h, "")).strip() if remark_h else ""

                for direction, t_h, n_h in (
                    ("arrival", arr_time_h, arr_no_h),
                    ("departure", dep_time_h, dep_no_h),
                ):
                    t_raw = str(r.get(t_h, "")).strip() if t_h else ""
                    n_raw = str(r.get(n_h, "")).strip() if n_h else ""
                    if not t_raw and not n_raw:
                        continue
                    trp_id = f"trp_{direction[:3]}_{gid}"
                    new_hash = _hash_raw_trip(t_raw, n_raw, rk_raw)
                    cur = conn.execute(
                        "SELECT review_state, raw_hash, trip_date, transport_no, trip_time, route, terminal FROM trips WHERE trip_id = ?",
                        (trp_id,),
                    ).fetchone()
                    if cur and cur["raw_hash"] and cur["raw_hash"] == new_hash:
                        unchanged += 1
                        continue
                    parsed = _parse_raw_trip_cell(
                        t_raw,
                        n_raw,
                        rk_raw,
                        direction=direction,
                        start_at=start_at,
                        due_at=due_at,
                        default_year=default_year,
                        task_title=task_title,
                    )
                    if parsed["parse_status"] == "empty":
                        continue

                    old_d = str(cur["trip_date"] or "").strip() if cur is not None else ""
                    old_n = str(cur["transport_no"] or "").strip() if cur is not None else ""
                    old_t = str(cur["trip_time"] or "").strip() if cur is not None else ""
                    old_route = str(cur["route"] or "").strip() if cur is not None else ""
                    old_term = str(cur["terminal"] or "").strip() if cur is not None else ""
                    new_d = str(parsed["trip_date"] or "").strip()
                    new_n = str(parsed["transport_no"] or "").strip()
                    new_t = str(parsed["trip_time"] or "").strip()
                    new_route = str(parsed["route"] or "").strip()

                    same_flight = (
                        cur is not None
                        and bool(old_d or old_n)
                        and old_d == new_d
                        and old_n.upper() == new_n.upper()
                    )
                    # Preserve Flight-Library enriched time/route when master Excel only has date + flight no
                    eff_time = new_t or (old_t if same_flight else "")
                    eff_route = new_route or (old_route if same_flight else "")
                    eff_term = new_route or (old_term if same_flight else "")
                    eta = f"{new_d} {eff_time}".strip()
                    legs_json = json.dumps(parsed.get("legs") or [], ensure_ascii=False)
                    conn.execute(
                        """
                        INSERT INTO trips(
                            trip_id, guest_id, direction, transport_no, terminal, eta,
                            trip_date, trip_time, route, remark, raw_text, parse_status, raw_hash, legs_json,
                            status, review_state, source_note, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ontime', 'confirmed', '原表规则预清洗', ?)
                        ON CONFLICT(trip_id) DO UPDATE SET
                            transport_no=excluded.transport_no,
                            terminal=excluded.terminal,
                            eta=excluded.eta,
                            trip_date=excluded.trip_date,
                            trip_time=excluded.trip_time,
                            route=excluded.route,
                            remark=excluded.remark,
                            raw_text=excluded.raw_text,
                            parse_status=excluded.parse_status,
                            raw_hash=excluded.raw_hash,
                            legs_json=excluded.legs_json,
                            updated_at=excluded.updated_at
                        """,
                        (
                            trp_id, gid, direction, new_n, eff_term, eta,
                            new_d, eff_time, eff_route, parsed["remark"],
                            parsed["raw_text"], parsed["parse_status"], new_hash, legs_json, now,
                        ),
                    )
                    if cur is not None:
                        date_changed = bool(old_d) and bool(new_d) and (old_d != new_d)
                        flight_changed = bool(old_n) and (old_n.upper() != new_n.upper())
                        time_changed = bool(old_t) and bool(new_t) and (old_t != new_t)
                        real_changed = date_changed or flight_changed or time_changed
                        sa_id = f"msa_chg_{trp_id}"
                        if real_changed:
                            dir_lbl = "返程" if direction == "departure" else "去程"
                            sa_list = self._load_meta_json(conn, "master_sync_alerts", [])
                            if not isinstance(sa_list, list):
                                sa_list = []
                            sa_list = [x for x in sa_list if not (isinstance(x, dict) and x.get("id") == sa_id)]
                            old_s = f"{old_d} {old_n} {old_t}".strip()
                            new_s = f"{new_d} {new_n} {eff_time}".strip()
                            sa_list.append({
                                "id": sa_id,
                                "kind": "master_trip_changed",
                                "guest_id": gid,
                                "direction": direction,
                                "name": nm,
                                "dept": dp,
                                "old_val": old_s,
                                "new_val": new_s,
                                "summary": f"总表{dir_lbl}已变更（{old_s} → {new_s}），已自动同步，请核实接送机/分房并补备注",
                                "created_at": now,
                                "resolved": False,
                            })
                            self._save_meta_json(conn, "master_sync_alerts", sa_list[-200:])
                        elif same_flight and not real_changed:
                            sa_list = self._load_meta_json(conn, "master_sync_alerts", [])
                            if isinstance(sa_list, list) and any(
                                isinstance(x, dict) and x.get("id") == sa_id and not x.get("resolved")
                                for x in sa_list
                            ):
                                for x in sa_list:
                                    if isinstance(x, dict) and x.get("id") == sa_id and not x.get("resolved"):
                                        x["resolved"] = True
                                        x["resolved_at"] = now
                                        x["resolve_note"] = "航班与日期一致，自动消误报"
                                self._save_meta_json(conn, "master_sync_alerts", sa_list[-200:])
                        bf_q = self._load_meta_json(conn, "master_backfill_queue", [])
                        if isinstance(bf_q, list) and bf_q:
                            bf_changed = False
                            for bf in bf_q:
                                if (
                                    isinstance(bf, dict)
                                    and not bf.get("resolved")
                                    and bf.get("kind") == "trip_edited"
                                    and bf.get("guest_id") == gid
                                    and bf.get("direction") == direction
                                ):
                                    if (
                                        (not bf.get("target_no") or bf.get("target_no") == new_n)
                                        and (not bf.get("target_date") or bf.get("target_date") == new_d)
                                    ):
                                        bf["resolved"] = True
                                        bf["resolved_at"] = now
                                        bf["resolve_note"] = "总表已同步更新，自动消项"
                                        bf_changed = True
                            if bf_changed:
                                self._save_meta_json(conn, "master_backfill_queue", bf_q[-200:])
                    if parsed["parse_status"] == "clean":
                        cleaned += 1
                    elif parsed["parse_status"] == "pending_ticket":
                        pending_ticket += 1
                    else:
                        dirty += 1

        return {
            "cleaned": cleaned,
            "pending_ticket": pending_ticket,
            "dirty": dirty,
            "unchanged": unchanged,
            "skipped_locked": skipped_locked,
            "column_map": resolved_map,
        }

    def apply_flight_templates(
        self,
        task_id: str,
        *,
        fetch_remote: bool = True,
        nocache: bool = False,
        start_at: str = "",
        due_at: str = "",
        task_title: str = "",
    ) -> dict[str, Any]:
        """Authoritative standardization pipeline:
        (0) Self-heal legacy dirty rows via regex extraction (date + flight/train code -> clean)
        (1) Authoritative lookup in local SQLite cache & remote CF Worker / 12306 -> uniformly standardize time & route
        (2) In-table same-flight template fallback only when remote source is unavailable or unmatched
        """
        now = _now_iso()
        healed_dirty = 0
        table_updated = 0
        cache_hits = 0
        worker_fetched = 0
        train_fetched = 0
        remote_updated = 0
        worker_error = ""
        unmatched_codes: list[str] = []

        worker_cfg = self.get_worker_config(include_secret=True)
        worker_url = worker_cfg.get("worker_url", "")
        worker_token = worker_cfg.get("worker_token", "")
        proxy_url = worker_cfg.get("proxy_url", "")
        enable_12306 = bool(worker_cfg.get("enable_12306", True))
        insecure_ssl = bool(worker_cfg.get("insecure_ssl", True))

        # Stage 0: Normalize ALL short dates (MM-DD -> YYYY-MM-DD) & self-heal legacy dirty rows
        normalized_dates = 0
        with self._connect(task_id) as conn:
            trips = [dict(r) for r in conn.execute("SELECT * FROM trips").fetchall()]
            default_year = _infer_project_year(
                start_at=start_at,
                due_at=due_at,
                extra_texts=[str(tr.get("trip_date") or "") for tr in trips]
                + [str(tr.get("raw_text") or "") for tr in trips],
                task_title=task_title,
            )
            for tr in trips:
                if tr.get("review_state") == "human_edited":
                    continue
                cur_no = str(tr.get("transport_no") or "").strip()
                cur_dt = str(tr.get("trip_date") or "").strip()
                cur_tm = str(tr.get("trip_time") or "").strip()
                cur_ps = str(tr.get("parse_status") or "").strip()
                raw_src = str(tr.get("raw_text") or tr.get("remark") or "").strip()

                norm_dt = _normalize_trip_date(
                    cur_dt,
                    start_at=start_at,
                    due_at=due_at,
                    default_year=default_year,
                ) or cur_dt

                existing_legs = _parse_legs_json(tr.get("legs_json"))
                needs_leg_heal = bool(raw_src) and (
                    not cur_no
                    or not existing_legs
                    or (" / " in cur_no and len(existing_legs) == 0)
                )
                if needs_leg_heal:
                    raw_has_date = bool(_DATE_YMD_RE.search(raw_src) or _DATE_MD_RE.search(raw_src))
                    parsed = _parse_raw_trip_cell(
                        "" if raw_has_date else norm_dt,
                        raw_src,
                        str(tr.get("remark") or ""),
                        direction=str(tr.get("direction") or "arrival"),
                        start_at=start_at,
                        due_at=due_at,
                        default_year=default_year,
                        task_title=task_title,
                    )
                    if parsed["transport_no"] and _is_self_travel_no(parsed["transport_no"]):
                        new_dt = parsed["trip_date"] or norm_dt
                        new_no = parsed["transport_no"]
                        new_tm = parsed.get("trip_time") or cur_tm
                        new_rt = parsed.get("route") or "自行安排"
                        new_eta = f"{new_dt} {new_tm}".strip() if new_dt else ""
                        conn.execute(
                            "UPDATE trips SET trip_date = ?, transport_no = ?, legs_json = '[]', trip_time = ?, route = ?, terminal = '', eta = ?, parse_status = 'clean', updated_at = ? WHERE trip_id = ?",
                            (new_dt, new_no, new_tm, new_rt, new_eta, now, tr["trip_id"]),
                        )
                        tr["trip_date"] = new_dt
                        tr["transport_no"] = new_no
                        tr["legs_json"] = "[]"
                        tr["trip_time"] = new_tm
                        tr["route"] = new_rt
                        tr["terminal"] = ""
                        tr["parse_status"] = "clean"
                        healed_dirty += 1
                        if new_dt != cur_dt:
                            normalized_dates += 1
                        continue
                    if parsed["transport_no"]:
                        new_legs = parsed.get("legs") or []
                        new_legs_json = json.dumps(new_legs, ensure_ascii=False)
                        distinct_leg_dates = {lg_item["date"] for lg_item in new_legs if lg_item.get("date")}
                        is_cross_day = len(distinct_leg_dates) > 1
                        if not cur_no or (is_cross_day and (parsed["trip_date"] != cur_dt or parsed["transport_no"] != cur_no)):
                            new_dt = parsed["trip_date"] or norm_dt
                            new_no = parsed["transport_no"]
                            new_eta = new_dt
                            conn.execute(
                                "UPDATE trips SET trip_date = ?, transport_no = ?, legs_json = ?, trip_time = '', route = '', terminal = '', eta = ?, parse_status = 'clean', updated_at = ? WHERE trip_id = ?",
                                (new_dt, new_no, new_legs_json, new_eta, now, tr["trip_id"]),
                            )
                            tr["trip_date"] = new_dt
                            tr["transport_no"] = new_no
                            tr["legs_json"] = new_legs_json
                            tr["trip_time"] = ""
                            tr["route"] = ""
                            tr["terminal"] = ""
                            tr["parse_status"] = "clean"
                            healed_dirty += 1
                            if new_dt != cur_dt:
                                normalized_dates += 1
                            continue
                        elif new_legs and not existing_legs:
                            conn.execute(
                                "UPDATE trips SET legs_json = ?, updated_at = ? WHERE trip_id = ?",
                                (new_legs_json, now, tr["trip_id"]),
                            )
                            tr["legs_json"] = new_legs_json

                dt_changed = bool(norm_dt and norm_dt != cur_dt)
                ps_changed = bool(cur_no and cur_ps == "dirty")
                if dt_changed or ps_changed:
                    new_ps = "clean" if cur_no else cur_ps
                    new_eta = f"{norm_dt} {cur_tm}".strip()
                    conn.execute(
                        "UPDATE trips SET trip_date = ?, eta = ?, parse_status = ?, updated_at = ? WHERE trip_id = ?",
                        (norm_dt, new_eta, new_ps, now, tr["trip_id"]),
                    )
                    tr["trip_date"] = norm_dt
                    tr["parse_status"] = new_ps
                    if dt_changed:
                        normalized_dates += 1
                    if ps_changed:
                        healed_dirty += 1

        # Stage 1: Collect ALL non-human_edited rows with (trip_date, transport_no) for authoritative standardization
        target_rows: list[tuple[dict[str, Any], str, list[tuple[str, str]]]] = []
        needed_keys: set[tuple[str, str]] = set()
        multi_leg_keys: set[tuple[str, str]] = set()
        key_kind: dict[tuple[str, str], str] = {}
        for tr in trips:
            if tr.get("review_state") == "human_edited" and not _trip_needs_schedule_fill(tr):
                continue
            dt = str(tr.get("trip_date") or "").strip()
            no = str(tr.get("transport_no") or "").strip()
            if not dt or not no:
                continue
            legs = _split_transport_codes(no)
            if not legs:
                continue
            target_rows.append((tr, dt, legs))
            for knd, cd in legs:
                needed_keys.add((dt, cd))
                key_kind[(dt, cd)] = knd
                if len(legs) > 1:
                    multi_leg_keys.add((dt, cd))

        # Only treat worker / 12306 / manual / agent entries as authoritative (never let messy table_template block Worker!)
        raw_cache_map: dict[tuple[str, str], dict[str, Any]] = {} if nocache else self._get_schedule_cache_map(needed_keys)
        auth_cache_map: dict[tuple[str, str], dict[str, Any]] = {
            k: v for k, v in raw_cache_map.items()
            if str(v.get("source") or "") != "table_template"
        }
        cache_hits = len(auth_cache_map)

        # Remote lookup for missing keys OR legacy multi-leg cache rows lacking segments_json
        missing_keys = [
            k for k in sorted(needed_keys)
            if k not in auth_cache_map
            or (k in multi_leg_keys and not str(auth_cache_map[k].get("segments_json") or "").strip())
        ]
        if fetch_remote and missing_keys:
            flight_items = [{"date": dt, "code": cd} for (dt, cd) in missing_keys if key_kind.get((dt, cd)) == "flight"]
            train_items = [(dt, cd) for (dt, cd) in missing_keys if key_kind.get((dt, cd)) == "train"]
            fetched_entries: list[dict[str, Any]] = []

            if flight_items and worker_url:
                try:
                    batch_res = _call_flight_worker_batch(
                        worker_url,
                        worker_token,
                        flight_items,
                        proxy_url=proxy_url,
                        nocache=nocache,
                        insecure_ssl=insecure_ssl,
                    )
                    for r in batch_res:
                        if r.get("ok"):
                            dt_r = str(r.get("date") or "").strip()
                            cd_r = str(r.get("code") or "").strip().upper()
                            dep_tm = str(r.get("dep_time") or "").strip()
                            arr_tm = str(r.get("arr_time") or "").strip()
                            dep_st = str(r.get("dep_station") or "").strip()
                            arr_st = str(r.get("arr_station") or "").strip()
                            entry = {
                                "trip_date": dt_r,
                                "transport_no": cd_r,
                                "transport_type": "flight",
                                "airline": str(r.get("airline") or ""),
                                "dep_time": dep_tm,
                                "arr_time": arr_tm,
                                "dep_station": dep_st,
                                "arr_station": arr_st,
                                "trip_time": _format_time_span(dep_tm, arr_tm, int(r.get("day_offset") or 0)),
                                "route": f"{dep_st}-{arr_st}" if dep_st and arr_st else (dep_st or arr_st),
                                "is_estimated": 1 if r.get("is_estimated") else 0,
                                "source": f"worker:{r.get('source') or 'flightstats'}",
                                "segments": r.get("segments") if isinstance(r.get("segments"), list) else [],
                                "segments_json": json.dumps(r.get("segments") if isinstance(r.get("segments"), list) else [], ensure_ascii=False),
                            }
                            fetched_entries.append(entry)
                            auth_cache_map[(dt_r, cd_r)] = entry
                            worker_fetched += 1
                except Exception as exc:
                    worker_error = str(exc)

            train_w_url = str(worker_cfg.get("train_worker_url") or "").strip()
            train_w_tok = str(worker_cfg.get("train_worker_token") or "").strip()
            if train_items and train_w_url:
                for dt_t, cd_t in train_items:
                    r_t = _call_train_worker_lookup(
                        train_w_url,
                        train_w_tok,
                        cd_t,
                        dt_t,
                        proxy_url=proxy_url,
                        insecure_ssl=insecure_ssl,
                    )
                    if r_t and not r_t.get("ok") and r_t.get("error") and not worker_error:
                        worker_error = f"12306 Worker: {r_t.get('error')}"
                    if r_t and r_t.get("ok"):
                        dep_tm = str(r_t.get("dep_time") or "").strip()
                        arr_tm = str(r_t.get("arr_time") or "").strip()
                        dep_st = str(r_t.get("dep_station") or "").strip()
                        arr_st = str(r_t.get("arr_station") or "").strip()
                        t_segs = _build_train_segments_from_stops(r_t.get("stops"))
                        entry = {
                            "trip_date": dt_t,
                            "transport_no": cd_t,
                            "transport_type": "train",
                            "airline": "铁路12306",
                            "dep_time": dep_tm,
                            "arr_time": arr_tm,
                            "dep_station": dep_st,
                            "arr_station": arr_st,
                            "trip_time": _format_time_span(dep_tm, arr_tm, int(r_t.get("day_offset") or 0)),
                            "route": f"{dep_st}-{arr_st}" if dep_st and arr_st else (dep_st or arr_st),
                            "is_estimated": 0,
                            "source": "12306",
                            "segments": t_segs,
                            "segments_json": json.dumps(t_segs, ensure_ascii=False),
                        }
                        fetched_entries.append(entry)
                        auth_cache_map[(dt_t, cd_t)] = entry
                        train_fetched += 1

            if fetched_entries:
                self._upsert_schedule_cache(fetched_entries)

        for dt_k, cd_k in missing_keys:
            if (dt_k, cd_k) not in auth_cache_map:
                unmatched_codes.append(f"{dt_k} {cd_k}")

        # Apply authoritative Worker / 12306 standard schedules uniformly (overwriting inconsistent raw time/route!)
        if target_rows and auth_cache_map:
            with self._connect(task_id) as conn:
                for tr, dt, legs in target_rows:
                    leg_times: list[str] = []
                    leg_routes: list[str] = []
                    all_hit = True
                    any_hit = False
                    any_est = False
                    is_multi = len(legs) > 1
                    raw_infos = [auth_cache_map.get((dt, cd)) for _, cd in legs]
                    resolved_legs = _resolve_connecting_legs(raw_infos)
                    for raw_info, picked in zip(raw_infos, resolved_legs):
                        if raw_info and picked:
                            any_hit = True
                            t_val = str(picked.get("trip_time") or "").strip()
                            r_val = str(picked.get("route") or "").strip()
                            leg_times.append(t_val or ("待查" if is_multi else ""))
                            leg_routes.append(r_val or ("待查" if is_multi else ""))
                            if raw_info.get("is_estimated"):
                                any_est = True
                        else:
                            all_hit = False
                            if is_multi:
                                leg_times.append("待查")
                                leg_routes.append("待查")
                    if not any_hit:
                        continue
                    cur_t = str(tr.get("trip_time") or "").strip()
                    cur_r = str(tr.get("route") or tr.get("terminal") or "").strip()
                    std_time = " / ".join(x for x in leg_times if x)
                    std_route = " / ".join(x for x in leg_routes if x)
                    is_human = tr.get("review_state") == "human_edited"
                    if is_human:
                        # Preserve valid manual time/route while allowing Worker to backfill blank, '待查', or pure-date values
                        t_needs = (not cur_t) or bool(_PURE_DATE_ONLY_RE.match(cur_t)) or ("待查" in cur_t)
                        r_needs = (not cur_r) or ("待查" in cur_r)
                        new_time = (std_time or "") if t_needs else cur_t
                        new_route = (std_route or "") if r_needs else cur_r
                    else:
                        # Authoritative overwrite: single-leg or multi-leg always preserves complete per-leg times & routes
                        new_time = std_time or cur_t
                        new_route = std_route or cur_r
                    cur_rk = str(tr.get("remark") or "").strip()
                    new_rk = cur_rk
                    if any_est and "参考时刻" not in cur_rk:
                        new_rk = f"{cur_rk} [参考时刻]".strip() if cur_rk else "[参考时刻]"
                    if new_time != cur_t or new_route != cur_r or new_rk != cur_rk or tr.get("parse_status") == "dirty":
                        new_eta = f"{dt} {new_time}".strip()
                        res = conn.execute(
                            "UPDATE trips SET trip_time = ?, route = ?, terminal = ?, eta = ?, remark = ?, parse_status = 'clean', updated_at = ? WHERE trip_id = ?",
                            (new_time, new_route, new_route, new_eta, new_rk, now, tr["trip_id"]),
                        )
                        if res.rowcount == 0:
                            continue
                        tr["trip_time"] = new_time
                        tr["route"] = new_route
                        tr["terminal"] = new_route
                        tr["parse_status"] = "clean"
                        remote_updated += 1

        # Stage 2: Fallback in-table template propagation ONLY for rows still lacking time/route
        templates: dict[tuple[str, str, str], dict[str, str]] = {}
        for tr in trips:
            no = str(tr.get("transport_no") or "").strip().upper()
            dt = str(tr.get("trip_date") or "").strip()
            if not no or not dt:
                continue
            slot = templates.setdefault((tr["direction"], dt, no), {"trip_time": "", "route": ""})
            t_val = str(tr.get("trip_time") or "").strip()
            r_val = str(tr.get("route") or tr.get("terminal") or "").strip()
            if t_val and not slot["trip_time"]:
                slot["trip_time"] = t_val
            if r_val and not slot["route"]:
                slot["route"] = r_val
        valid_templates = {k: v for k, v in templates.items() if v["trip_time"] or v["route"]}

        if valid_templates:
            with self._connect(task_id) as conn:
                for tr in trips:
                    if tr.get("review_state") == "human_edited" and not _trip_needs_schedule_fill(tr):
                        continue
                    no = str(tr.get("transport_no") or "").strip().upper()
                    dt = str(tr.get("trip_date") or "").strip()
                    tpl = valid_templates.get((tr["direction"], dt, no))
                    if not tpl:
                        continue
                    cur_t = str(tr.get("trip_time") or "").strip()
                    cur_r = str(tr.get("route") or tr.get("terminal") or "").strip()
                    if cur_t and cur_r:
                        continue
                    new_time = cur_t or tpl["trip_time"]
                    new_route = cur_r or tpl["route"]
                    if new_time != cur_t or new_route != cur_r:
                        new_eta = f"{dt} {new_time}".strip()
                        conn.execute(
                            "UPDATE trips SET trip_time = ?, route = ?, terminal = ?, eta = ?, updated_at = ? WHERE trip_id = ?",
                            (new_time, new_route, new_route, new_eta, now, tr["trip_id"]),
                        )
                        table_updated += 1

        return {
            "templates_found": len(valid_templates),
            "healed_dirty": healed_dirty,
            "normalized_dates": normalized_dates,
            "table_updated": table_updated,
            "cache_hits": cache_hits,
            "worker_fetched": worker_fetched,
            "train_fetched": train_fetched,
            "updated_count": healed_dirty + remote_updated + table_updated,
            "unmatched_codes": unmatched_codes[:20],
            "worker_configured": bool(worker_url),
            "worker_error": worker_error,
            "cache_count": self.get_worker_config(include_secret=False)["cache_count"],
        }

    def update_guest_attendance(
        self,
        task_id: str,
        guest_id: str,
        attendance_status: str,
        *,
        release_assignments: bool = False,
    ) -> dict[str, Any]:
        """Update guest attendance_status (`confirmed`|`delayed`|`cancelled`) and optionally release transfers & rooms."""
        st = str(attendance_status or "confirmed").strip().lower()
        if st not in ("confirmed", "delayed", "cancelled"):
            raise ValueError(f"不支持的参会状态：{attendance_status}")
        now = _now_iso()
        released_transfers = 0
        released_rooms = 0
        with self._connect(task_id) as conn:
            conn.execute(
                "UPDATE guests SET attendance_status = ?, updated_at = ? WHERE guest_id = ?",
                (st, now, guest_id),
            )
            if release_assignments:
                for tf in conn.execute("SELECT transfer_id, slots_json FROM transfers").fetchall():
                    slots = _normalize_slots(tf["slots_json"])
                    new_slots = [sl for sl in slots if not (sl["type"] == "guest" and sl["guest_id"] == guest_id)]
                    if len(new_slots) != len(slots):
                        conn.execute(
                            "UPDATE transfers SET slots_json = ?, updated_at = ? WHERE transfer_id = ?",
                            (json.dumps(new_slots, ensure_ascii=False), now, tf["transfer_id"]),
                        )
                        released_transfers += 1
                tf_ov = self._load_meta_json(conn, "transfer_guest_overrides", {})
                if isinstance(tf_ov, dict):
                    rm_keys = [k for k in tf_ov if k.endswith(f"::{guest_id}")]
                    if rm_keys:
                        for k in rm_keys:
                            tf_ov.pop(k, None)
                        self._save_meta_json(conn, "transfer_guest_overrides", tf_ov)
                        released_transfers += len(rm_keys)
                affected_rids: set[str] = set()
                for st_row in conn.execute(
                    "SELECT * FROM room_stays WHERE guest_id = ?",
                    (guest_id,),
                ).fetchall():
                    rm_closed = self._get_closed_days_for_room(conn, st_row["room_id"])
                    days = _iter_iso_dates(st_row["check_in"], st_row["check_out"])
                    kept_closed = [d for d in days if d in rm_closed]
                    affected_rids.add(st_row["room_id"])
                    if not kept_closed:
                        conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (st_row["stay_id"],))
                    else:
                        new_in = kept_closed[0]
                        new_out = _add_days_iso(kept_closed[-1], 1)
                        conn.execute(
                            "UPDATE room_stays SET check_in = ?, check_out = ?, updated_at = ? WHERE stay_id = ?",
                            (new_in, new_out, now, st_row["stay_id"]),
                        )
                for rid_u in affected_rids:
                    self._sync_room_slots_from_stays(conn, rid_u, now)
                    released_rooms += 1
                for rm in conn.execute("SELECT room_id, slots_json FROM rooms").fetchall():
                    if rm["room_id"] in affected_rids:
                        continue
                    slots = _normalize_slots(rm["slots_json"])
                    new_slots = [sl for sl in slots if not (sl["type"] == "guest" and sl["guest_id"] == guest_id)]
                    if len(new_slots) != len(slots):
                        conn.execute(
                            "UPDATE rooms SET slots_json = ?, updated_at = ? WHERE room_id = ?",
                            (json.dumps(new_slots, ensure_ascii=False), now, rm["room_id"]),
                        )
                        released_rooms += 1
            g_info = conn.execute("SELECT name, dept FROM guests WHERE guest_id = ?", (guest_id,)).fetchone()
            g_nm = str((g_info["name"] if g_info else "") or guest_id)
            g_dp = str((g_info["dept"] if g_info else "") or "")
            bf_q = self._load_meta_json(conn, "master_backfill_queue", [])
            if not isinstance(bf_q, list):
                bf_q = []
            bf_id = f"bf_att_{guest_id}"
            bf_q = [x for x in bf_q if not (isinstance(x, dict) and x.get("id") == bf_id)]
            if st in ("cancelled", "delayed"):
                lbl = "未成行" if st == "cancelled" else "晚到"
                sug = "建议从总表剔除或标注取消" if st == "cancelled" else "建议在总表备注晚到"
                bf_q.append({
                    "id": bf_id,
                    "kind": "guest_cancelled" if st == "cancelled" else "guest_delayed",
                    "guest_id": guest_id,
                    "name": g_nm,
                    "dept": g_dp,
                    "summary": f"{g_nm}（{g_dp or '未填部门'}）已在行程表标为「{lbl}」，{sug}",
                    "created_at": now,
                    "resolved": False,
                })
            self._save_meta_json(conn, "master_backfill_queue", bf_q[-200:])
        return {
            "guest_id": guest_id,
            "attendance_status": st,
            "released_transfers": released_transfers,
            "released_rooms": released_rooms,
        }

    def archive_orphan_guests(
        self,
        task_id: str,
        guest_ids: list[str],
    ) -> dict[str, Any]:
        """Archive guests no longer in master roster after verifying no sealed-day hotel stays exist."""
        target_ids = [str(g or "").strip() for g in (guest_ids or []) if str(g or "").strip()]
        if not target_ids:
            raise ValueError("请指定要归档清理的人员")
        now = _now_iso()
        archived: list[str] = []
        released_rooms = 0
        released_transfers = 0
        with self._connect(task_id) as conn:
            g_rows = {
                r["guest_id"]: dict(r)
                for r in conn.execute("SELECT guest_id, name, status FROM guests WHERE status = 'active'").fetchall()
            }
            valid_ids = [gid for gid in target_ids if gid in g_rows]
            if not valid_ids:
                raise ValueError("未找到可归档的在册人员")

            # Block archiving if any target guest occupies a sealed hotel day
            for gid in valid_ids:
                for st_row in conn.execute("SELECT room_id, check_in, check_out FROM room_stays WHERE guest_id = ?", (gid,)).fetchall():
                    rm_closed = self._get_closed_days_for_room(conn, st_row["room_id"])
                    if not rm_closed:
                        continue
                    sealed_hit = [d for d in _iter_iso_dates(st_row["check_in"], st_row["check_out"]) if d in rm_closed]
                    if sealed_hit:
                        gname = g_rows[gid].get("name") or gid
                        raise ValueError(f"「{gname}」在已封账日期（{sealed_hit[0]}）存在历史房态，不能直接归档移除，请先解封或仅标记未成行")

            # Create WAL-safe snapshot before destructive archive
            self.backup_db(task_id, reason="archive", conn=conn)
            affected_rids: set[str] = set()
            valid_set = set(valid_ids)
            for st_row in conn.execute("SELECT stay_id, room_id, guest_id FROM room_stays").fetchall():
                if st_row["guest_id"] in valid_set:
                    conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (st_row["stay_id"],))
                    affected_rids.add(st_row["room_id"])
            for rid_u in affected_rids:
                self._sync_room_slots_from_stays(conn, rid_u, now)
                released_rooms += 1

            for rm in conn.execute("SELECT room_id, slots_json FROM rooms").fetchall():
                if rm["room_id"] in affected_rids:
                    continue
                slots = _normalize_slots(rm["slots_json"])
                new_slots = [sl for sl in slots if not (sl["type"] == "guest" and sl["guest_id"] in valid_set)]
                if len(new_slots) != len(slots):
                    conn.execute(
                        "UPDATE rooms SET slots_json = ?, updated_at = ? WHERE room_id = ?",
                        (json.dumps(new_slots, ensure_ascii=False), now, rm["room_id"]),
                    )
                    released_rooms += 1

            for tf in conn.execute("SELECT transfer_id, slots_json FROM transfers").fetchall():
                slots = _normalize_slots(tf["slots_json"])
                new_slots = [sl for sl in slots if not (sl["type"] == "guest" and sl["guest_id"] in valid_set)]
                if len(new_slots) != len(slots):
                    conn.execute(
                        "UPDATE transfers SET slots_json = ?, updated_at = ? WHERE transfer_id = ?",
                        (json.dumps(new_slots, ensure_ascii=False), now, tf["transfer_id"]),
                    )
                    released_transfers += 1

            tf_ov = self._load_meta_json(conn, "transfer_guest_overrides", {})
            if isinstance(tf_ov, dict):
                rm_keys = [k for k in tf_ov if any(k.endswith(f"::{gid}") for gid in valid_set)]
                if rm_keys:
                    for k in rm_keys:
                        tf_ov.pop(k, None)
                    self._save_meta_json(conn, "transfer_guest_overrides", tf_ov)
                    released_transfers += len(rm_keys)

            for m_row in conn.execute("SELECT meal_id, slots_json FROM meals").fetchall():
                slots = _normalize_slots(m_row["slots_json"])
                new_slots = [sl for sl in slots if not (sl["type"] == "guest" and sl["guest_id"] in valid_set)]
                if len(new_slots) != len(slots):
                    conn.execute(
                        "UPDATE meals SET slots_json = ?, updated_at = ? WHERE meal_id = ?",
                        (json.dumps(new_slots, ensure_ascii=False), now, m_row["meal_id"]),
                    )

            for gid in valid_ids:
                conn.execute("UPDATE guests SET status = 'archived', updated_at = ? WHERE guest_id = ?", (now, gid))
                archived.append(gid)
            sync_alerts = self._load_meta_json(conn, "master_sync_alerts", [])
            if isinstance(sync_alerts, list) and sync_alerts:
                kept_alerts = [a for a in sync_alerts if str(a.get("guest_id") or "") not in valid_set]
                if len(kept_alerts) != len(sync_alerts):
                    self._save_meta_json(conn, "master_sync_alerts", kept_alerts)
            total_active = conn.execute("SELECT COUNT(*) FROM guests WHERE status = 'active'").fetchone()[0]
        return {
            "archived": archived,
            "archived_count": len(archived),
            "released_rooms": released_rooms,
            "released_transfers": released_transfers,
            "total_active": total_active,
        }

    def resolve_sync_alert(self, task_id: str, alert_id: str, *, note: str = "") -> dict[str, Any]:
        aid = str(alert_id or "").strip()
        if not aid:
            raise ValueError("缺少异常提醒 ID")
        now = _now_iso()
        note_s = str(note or "").strip()
        found = False
        with self._connect(task_id) as conn:
            alerts = self._load_meta_json(conn, "master_sync_alerts", [])
            if not isinstance(alerts, list):
                alerts = []
            for a in alerts:
                if isinstance(a, dict) and not a.get("resolved") and (aid == "__ALL__" or str(a.get("id") or "") == aid):
                    a["resolved"] = True
                    a["resolved_at"] = now
                    if note_s:
                        a["resolve_note"] = note_s
                        gid = str(a.get("guest_id") or "").strip()
                        direction = str(a.get("direction") or "arrival").strip()
                        if gid:
                            trp_row = conn.execute(
                                "SELECT trip_id, remark FROM trips WHERE guest_id = ? AND direction = ?",
                                (gid, direction),
                            ).fetchone()
                            if trp_row:
                                prev_rk = str(trp_row["remark"] or "").strip()
                                new_rk = f"{prev_rk}；{note_s}" if prev_rk else note_s
                                conn.execute(
                                    "UPDATE trips SET remark = ?, updated_at = ? WHERE trip_id = ?",
                                    (new_rk, now, trp_row["trip_id"]),
                                )
                    found = True
                    if aid != "__ALL__":
                        break
            if not found:
                raise ValueError("未找到对应的总表变更提醒")
            self._save_meta_json(conn, "master_sync_alerts", alerts)
        return {"resolved": True, "alert_id": aid}

    def resolve_backfill_item(self, task_id: str, item_id: str) -> dict[str, Any]:
        iid = str(item_id or "").strip()
        if not iid:
            raise ValueError("缺少待回写记录 ID")
        now = _now_iso()
        found = False
        with self._connect(task_id) as conn:
            bf_q = self._load_meta_json(conn, "master_backfill_queue", [])
            if not isinstance(bf_q, list):
                bf_q = []
            for b in bf_q:
                if isinstance(b, dict) and str(b.get("id") or "") == iid:
                    b["resolved"] = True
                    b["resolved_at"] = now
                    b["resolve_note"] = "总表负责人已手动确认"
                    found = True
                    break
            if not found:
                raise ValueError("未找到对应的待回写总表记录")
            self._save_meta_json(conn, "master_backfill_queue", bf_q)
        return {"resolved": True, "item_id": iid}

    def save_hotels_config(self, task_id, hotels_config, *, sync_rooms=True):
        with self.transaction(task_id) as conn:
            before = self._room_guard_state(conn)
            result = self._save_hotels_config_unchecked(task_id, hotels_config, sync_rooms=sync_rooms)
            after = self._room_guard_state(conn)
            if any(k not in before or value[0] > before[k][0] for k, value in after.items()):
                raise ValueError('酒店配置未保存：修改会造成房间容量或同住冲突')
            return result

    def _save_hotels_config_unchecked(
        self,
        task_id: str,
        hotels_config: list[dict[str, Any]],
        *,
        sync_rooms: bool = True,
    ) -> dict[str, Any]:
        """Persist multi-hotel room type quotas & pricing and reconcile SQLite rooms cleanly."""
        now = _now_iso()
        normalized: list[dict[str, Any]] = []
        valid_hotel_ids: set[str] = set()
        valid_type_ids: set[str] = set()
        for h_idx, h in enumerate(hotels_config or []):
            hid = str(h.get("id") or f"h_{uuid.uuid4().hex[:8]}").strip()
            hname = str(h.get("name") or f"酒店{h_idx + 1}").strip()
            valid_hotel_ids.add(hid)
            rtypes = []
            for t_idx, rt in enumerate(h.get("roomTypes") or []):
                rtid = str(rt.get("id") or f"{hid}_rt_{t_idx + 1}").strip()
                valid_type_ids.add(rtid)
                rtypes.append({
                    "id": rtid,
                    "name": str(rt.get("name") or "标间").strip(),
                    "cap": max(1, int(rt.get("cap") or 2)),
                    "count": max(1, int(rt.get("count") or 1)),
                    "unit_price": max(0.0, float(rt.get("unit_price") or 0)),
                    "order": int(rt.get("order") or (t_idx + 1)),
                })
            af = str(h.get("active_from") or "").strip()
            at = str(h.get("active_to") or "").strip()
            if af and not _parse_iso_ymd(af):
                af = ""
            if at and not _parse_iso_ymd(at):
                at = ""
            if af and at and af > at:
                af, at = at, af
            normalized.append({
                "id": hid,
                "name": hname,
                "billing_mode": str(h.get("billing_mode") or "room_nights"),
                "nights": max(1, int(h.get("nights") or 1)),
                "discount": max(0.1, min(1.0, float(h.get("discount") or 1.0))),
                "active_from": af,
                "active_to": at,
                "roomTypes": rtypes,
            })

        returned_guests = 0
        with self._connect(task_id) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('hotels_config', ?)",
                (json.dumps(normalized, ensure_ascii=False),),
            )
            if sync_rooms:
                global_closed, by_hotel_closed = self._get_all_closed_days_by_room(conn)
                # Migrate any legacy rooms (empty hotel_id) whose hotel_name still exists in normalized config
                name_to_hotel = {h["name"]: h for h in normalized}
                all_rooms = [dict(r) for r in conn.execute("SELECT * FROM rooms ORDER BY rowid").fetchall()]
                for rm in all_rooms:
                    closed_set = global_closed | by_hotel_closed.get(str(rm.get("hotel_id") or ""), set())
                    h_id = str(rm.get("hotel_id") or "").strip()
                    rt_id = str(rm.get("room_type_id") or "").strip()
                    if not h_id:
                        matched_h = name_to_hotel.get(str(rm.get("hotel_name") or "主酒店").strip())
                        if matched_h:
                            matched_rt = next((t for t in matched_h["roomTypes"] if t["name"] == rm.get("room_type")), None)
                            if matched_rt:
                                conn.execute(
                                    "UPDATE rooms SET hotel_id = ?, room_type_id = ?, updated_at = ? WHERE room_id = ?",
                                    (matched_h["id"], matched_rt["id"], now, rm["room_id"]),
                                )
                                continue
                        if self._room_has_closed_stay(conn, rm["room_id"], closed_set):
                            raise ValueError(f"房间 {rm.get('room_no') or rm['room_id']} 存在已封账历史入住记录，无法删除；请先解锁对应日期")
                        slots = _normalize_slots(rm["slots_json"])
                        returned_guests += sum(1 for sl in slots if sl["type"] == "guest")
                        conn.execute("DELETE FROM room_stays WHERE room_id = ?", (rm["room_id"],))
                        conn.execute("DELETE FROM rooms WHERE room_id = ?", (rm["room_id"],))
                        continue
                    if (h_id not in valid_hotel_ids) or (rt_id and rt_id not in valid_type_ids):
                        if self._room_has_closed_stay(conn, rm["room_id"], closed_set):
                            raise ValueError(f"房间 {rm.get('hotel_name', '')} {rm.get('room_no') or rm['room_id']} 存在已封账历史入住记录，无法删除；请先解锁对应日期")
                        slots = _normalize_slots(rm["slots_json"])
                        returned_guests += sum(1 for sl in slots if sl["type"] == "guest")
                        conn.execute("DELETE FROM room_stays WHERE room_id = ?", (rm["room_id"],))
                        conn.execute("DELETE FROM rooms WHERE room_id = ?", (rm["room_id"],))

                # Clear assigned_hotel_id for guests whose assigned hotel was deleted
                if valid_hotel_ids:
                    placeholders = ",".join("?" for _ in valid_hotel_ids)
                    conn.execute(
                        f"UPDATE guests SET assigned_hotel_id = '', updated_at = ? WHERE COALESCE(assigned_hotel_id, '') != '' AND assigned_hotel_id NOT IN ({placeholders})",
                        (now, *sorted(valid_hotel_ids)),
                    )
                else:
                    conn.execute("UPDATE guests SET assigned_hotel_id = '', updated_at = ? WHERE COALESCE(assigned_hotel_id, '') != ''", (now,))

                for h in normalized:
                    hid = h["id"]
                    hname = h["name"]
                    closed_set = self._get_closed_days_for_hotel(conn, hid)
                    for t_idx, rt in enumerate(h["roomTypes"]):
                        rtid = rt["id"]
                        existing = [
                            dict(r)
                            for r in conn.execute(
                                "SELECT * FROM rooms WHERE hotel_id = ? AND room_type_id = ? ORDER BY rowid",
                                (hid, rtid),
                            ).fetchall()
                        ]
                        for ex in existing:
                            conn.execute(
                                "UPDATE rooms SET hotel_name = ?, room_type = ?, capacity = ?, unit_price = ?, updated_at = ? WHERE room_id = ?",
                                (hname, rt["name"], rt["cap"], rt["unit_price"], now, ex["room_id"]),
                            )
                        target_cnt = rt["count"]
                        if target_cnt > len(existing):
                            for k in range(1, target_cnt - len(existing) + 1):
                                seq = len(existing) + k
                                rid = f"{rtid}_r_{uuid.uuid4().hex[:6]}"
                                rno = f"{(t_idx + 1) * 100 + seq}"
                                conn.execute(
                                    """
                                    INSERT INTO rooms(
                                        room_id, hotel_id, room_type_id, hotel_name, room_type, room_no,
                                        capacity, extra_cap, locked, checked_in, unit_price, slots_json,
                                        review_state, source_note, updated_at
                                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, 0, ?, '[]', 'confirmed', '酒店配置', ?)
                                    """,
                                    (rid, hid, rtid, hname, rt["name"], rno, rt["cap"], rt["unit_price"], now),
                                )
                        elif target_cnt < len(existing):
                            to_remove = len(existing) - target_cnt
                            parsed_ex = [(ex, _normalize_slots(ex["slots_json"])) for ex in existing]
                            candidates = (
                                [ex for ex, sl in reversed(parsed_ex) if len(sl) == 0 and not ex.get("locked")]
                                + [ex for ex, sl in reversed(parsed_ex) if len(sl) == 0 and ex.get("locked")]
                                + [ex for ex, sl in reversed(parsed_ex) if len(sl) > 0]
                            )
                            removable = [c for c in candidates if not self._room_has_closed_stay(conn, c["room_id"], closed_set)]
                            if len(removable) < to_remove:
                                raise ValueError(f"房型「{rt['name']}」部分房间已有封账历史入住记录，无法缩减至 {target_cnt} 间")
                            for cand in removable[:to_remove]:
                                sls = _normalize_slots(cand["slots_json"])
                                returned_guests += sum(1 for sl in sls if sl["type"] == "guest")
                                conn.execute("DELETE FROM room_stays WHERE room_id = ?", (cand["room_id"],))
                                conn.execute("DELETE FROM rooms WHERE room_id = ?", (cand["room_id"],))

        return {"hotels_count": len(normalized), "returned_guests": returned_guests}

    # ------------------------------------------------------------------
    # Dynamic Timeline Stays & Day-Close Helpers (v1.1.21)
    # ------------------------------------------------------------------
    @staticmethod
    def _compute_guest_trip_windows(
        guests: list[dict[str, Any]],
        trips: list[dict[str, Any]],
        stays: list[dict[str, Any]],
    ) -> tuple[dict[str, dict[str, Any]], list[str]]:
        arr_by_guest: dict[str, list[str]] = {}
        dep_by_guest: dict[str, list[str]] = {}
        all_dates: list[str] = []
        for tr in trips:
            gid = str(tr.get("guest_id") or "").strip()
            eff_td, _ = _effective_trip_date(tr)
            if not gid or not _parse_iso_ymd(eff_td):
                continue
            all_dates.append(eff_td)
            if tr.get("direction") == "departure":
                dep_by_guest.setdefault(gid, []).append(eff_td)
            else:
                arr_by_guest.setdefault(gid, []).append(eff_td)
        for st in stays:
            if _parse_iso_ymd(str(st.get("check_in") or "")):
                all_dates.append(str(st["check_in"]))
            if _parse_iso_ymd(str(st.get("check_out") or "")):
                all_dates.append(str(st["check_out"]))

        if all_dates:
            min_d = min(all_dates)
            max_d = max(all_dates)
            if max_d <= min_d:
                max_d = _add_days_iso(min_d, 2)
        else:
            today_s = date.today().isoformat()
            min_d = today_s
            max_d = _add_days_iso(today_s, 3)

        windows: dict[str, dict[str, Any]] = {}
        for g in guests:
            gid = g["guest_id"]
            arrs = sorted(arr_by_guest.get(gid) or [])
            deps = sorted(dep_by_guest.get(gid) or [])
            has_trip = bool(arrs or deps)
            if arrs and deps:
                ci = arrs[0]
                co = deps[-1]
                if co <= ci:
                    co = _add_days_iso(ci, 1)
            elif arrs:
                ci = arrs[0]
                co = max(_add_days_iso(ci, 1), max_d) if max_d > ci else _add_days_iso(ci, 1)
            elif deps:
                co = deps[-1]
                ci = min(_add_days_iso(co, -1), min_d) if min_d < co else _add_days_iso(co, -1)
            else:
                ci = min_d
                co = max_d if max_d > min_d else _add_days_iso(min_d, 1)
            nights = len(_iter_iso_dates(ci, co))
            windows[gid] = {
                "check_in": ci,
                "check_out": co,
                "nights": max(1, nights),
                "has_trip_dates": has_trip,
            }

        # Build timeline_days covering earliest check_in through latest night (check_out - 1)
        all_ci = [w["check_in"] for w in windows.values() if _parse_iso_ymd(w["check_in"])]
        all_co = [w["check_out"] for w in windows.values() if _parse_iso_ymd(w["check_out"])]
        for st in stays:
            if _parse_iso_ymd(str(st.get("check_in") or "")):
                all_ci.append(str(st["check_in"]))
            if _parse_iso_ymd(str(st.get("check_out") or "")):
                all_co.append(str(st["check_out"]))
        span_start = min(all_ci) if all_ci else min_d
        span_end = max(all_co) if all_co else max_d
        if span_end <= span_start:
            span_end = _add_days_iso(span_start, 2)
        timeline_days = _iter_iso_dates(span_start, span_end, max_days=45)
        if not timeline_days:
            timeline_days = [span_start]
        return windows, timeline_days

    @staticmethod
    def _sync_room_slots_from_stays(conn: sqlite3.Connection, room_id: str, now: str) -> None:
        rm = conn.execute("SELECT slots_json FROM rooms WHERE room_id = ?", (room_id,)).fetchone()
        if not rm:
            return
        old_slots = _normalize_slots(rm["slots_json"])
        placeholders = [sl for sl in old_slots if sl["type"] == "placeholder"]
        stay_rows = conn.execute(
            "SELECT DISTINCT guest_id FROM room_stays WHERE room_id = ? ORDER BY check_in, rowid",
            (room_id,),
        ).fetchall()
        new_slots = [{"type": "guest", "guest_id": r["guest_id"]} for r in stay_rows] + placeholders
        conn.execute(
            "UPDATE rooms SET slots_json = ?, updated_at = ? WHERE room_id = ?",
            (json.dumps(new_slots, ensure_ascii=False), now, room_id),
        )

    @classmethod
    def _ensure_stays_hydrated(
        cls,
        conn: sqlite3.Connection,
        guests: list[dict[str, Any]],
        trips: list[dict[str, Any]],
        rooms: list[dict[str, Any]],
        now: str,
    ) -> list[dict[str, Any]]:
        stays = [dict(r) for r in conn.execute("SELECT * FROM room_stays ORDER BY check_in, rowid").fetchall()]
        existing_pairs = {(s["room_id"], s["guest_id"]) for s in stays}
        windows, _ = cls._compute_guest_trip_windows(guests, trips, stays)
        valid_rids = {r["room_id"] for r in rooms}
        # Clean orphaned stays whose room was deleted
        orphan_ids = [s["stay_id"] for s in stays if s["room_id"] not in valid_rids]
        if orphan_ids:
            for sid in orphan_ids:
                conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (sid,))
            stays = [s for s in stays if s["room_id"] in valid_rids]

        inserted = False
        for rm in rooms:
            rid = rm["room_id"]
            slots = _normalize_slots(rm.get("slots_json") if "slots_json" in rm else rm.get("slots", []))
            rm_checked = bool(int(rm.get("checked_in") or 0))
            for sl in slots:
                if sl["type"] != "guest":
                    continue
                gid = sl["guest_id"]
                if (rid, gid) in existing_pairs:
                    continue
                w = windows.get(gid)
                if not w:
                    today_s = date.today().isoformat()
                    ci, co = today_s, _add_days_iso(today_s, 1)
                else:
                    ci, co = w["check_in"], w["check_out"]
                days = _iter_iso_dates(ci, co)
                ci_days = days if rm_checked else []
                sid = f"stay_{rid}_{gid}_{uuid.uuid4().hex[:6]}"
                conn.execute(
                    """
                    INSERT INTO room_stays(
                        stay_id, guest_id, room_id, check_in, check_out,
                        checked_in_days_json, status, switched_from, switched_to, note, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, '', '', '', ?)
                    """,
                    (
                        sid, gid, rid, ci, co,
                        json.dumps(ci_days, ensure_ascii=False),
                        "checked_in" if rm_checked else "planned",
                        now,
                    ),
                )
                existing_pairs.add((rid, gid))
                inserted = True
        if inserted:
            stays = [dict(r) for r in conn.execute("SELECT * FROM room_stays ORDER BY check_in, rowid").fetchall()]
        # Auto-heal legacy consecutive same-room stays & dangling switched_from/switched_to labels
        guest_map_heal = {g["guest_id"]: g for g in guests}
        rm_map_heal = {r["room_id"]: r for r in rooms}
        by_guest_check: dict[str, list[dict[str, Any]]] = {}
        for s in stays:
            by_guest_check.setdefault(s["guest_id"], []).append(s)
        healed = False
        for gid_c, g_stays in by_guest_check.items():
            needs_heal = False
            if len(g_stays) == 1:
                st0 = g_stays[0]
                g0 = guest_map_heal.get(gid_c) or {}
                rm0_hid = str((rm_map_heal.get(st0["room_id"]) or {}).get("hotel_id") or "").strip()
                g0_hid = str(g0.get("assigned_hotel_id") or "").strip()
                has_pending_hotel_switch = bool(st0.get("switched_to")) and bool(g0_hid) and bool(rm0_hid) and g0_hid != rm0_hid
                if (st0.get("switched_from") or "") or ((st0.get("switched_to") or "") and not has_pending_hotel_switch):
                    needs_heal = True
            else:
                g_sorted = sorted(g_stays, key=lambda x: (x["check_in"], x["check_out"]))
                for i_c in range(len(g_sorted) - 1):
                    a_s, b_s = g_sorted[i_c], g_sorted[i_c + 1]
                    if a_s["room_id"] == b_s["room_id"] and a_s["check_out"] >= b_s["check_in"]:
                        needs_heal = True
                        break
                if not needs_heal:
                    for i_c, st_c in enumerate(g_sorted):
                        prev_c = g_sorted[i_c - 1] if i_c > 0 else None
                        next_c = g_sorted[i_c + 1] if i_c + 1 < len(g_sorted) else None
                        if (st_c.get("switched_from") or "") and not (prev_c and prev_c["room_id"] != st_c["room_id"] and prev_c["check_out"] == st_c["check_in"]):
                            needs_heal = True
                            break
                        if (st_c.get("switched_to") or "") and not (next_c and next_c["room_id"] != st_c["room_id"] and st_c["check_out"] == next_c["check_in"]):
                            needs_heal = True
                            break
            if needs_heal and cls._merge_adjacent_stays(conn, gid_c, now) > 0:
                healed = True
        if healed:
            stays = [dict(r) for r in conn.execute("SELECT * FROM room_stays ORDER BY check_in, rowid").fetchall()]
        # Backfill assigned_hotel_id for legacy guests who already have stays, and clean stale hotel ids
        rm_to_hid = {r["room_id"]: str(r.get("hotel_id") or "") for r in rooms}
        valid_hids = {hid for hid in rm_to_hid.values() if hid}
        cfg_h_row = conn.execute("SELECT value FROM meta WHERE key = 'hotels_config'").fetchone()
        if cfg_h_row and cfg_h_row["value"]:
            try:
                for hc in json.loads(cfg_h_row["value"]):
                    if hc.get("id"):
                        valid_hids.add(str(hc["id"]))
            except Exception:
                pass
        latest_hid_by_guest: dict[str, str] = {}
        for st_bf in sorted(stays, key=lambda x: (x["check_out"], x["check_in"])):
            h_bf = rm_to_hid.get(st_bf["room_id"], "")
            if h_bf:
                latest_hid_by_guest[st_bf["guest_id"]] = h_bf
        for g_bf in guests:
            gid_bf = g_bf["guest_id"]
            cur_hid = str(g_bf.get("assigned_hotel_id") or "").strip()
            if cur_hid and valid_hids and cur_hid not in valid_hids:
                conn.execute("UPDATE guests SET assigned_hotel_id = '', updated_at = ? WHERE guest_id = ?", (now, gid_bf))
                g_bf["assigned_hotel_id"] = ""
                cur_hid = ""
            if not cur_hid and gid_bf in latest_hid_by_guest:
                bf_hid = latest_hid_by_guest[gid_bf]
                conn.execute("UPDATE guests SET assigned_hotel_id = ?, updated_at = ? WHERE guest_id = ?", (bf_hid, now, gid_bf))
                g_bf["assigned_hotel_id"] = bf_hid

        for s in stays:
            try:
                parsed = json.loads(s.get("checked_in_days_json") or "[]")
                s["checked_in_days"] = parsed if isinstance(parsed, list) else []
            except Exception:
                s["checked_in_days"] = []
        return stays

    @staticmethod
    def _mixed_pair_key(room_id: str, guest_ids: list[str]) -> str:
        return f"{room_id}|{','.join(sorted(set(str(x) for x in guest_ids if x)))}"

    @classmethod
    def _prune_mixed_gender_approvals(
        cls,
        approvals: dict[str, Any],
        rooms: list[dict[str, Any]],
        stays: list[dict[str, Any]],
        guests: list[dict[str, Any]],
        timeline_days: list[str],
    ) -> tuple[dict[str, Any], bool]:
        """Auto-remove any mixed-gender approval whose guests are no longer overlapping in that room."""
        if not approvals or not isinstance(approvals, dict):
            return {}, False
        guest_map = {g["guest_id"]: g for g in guests}
        stays_by_room: dict[str, list[dict[str, Any]]] = {}
        for st in stays:
            stays_by_room.setdefault(st["room_id"], []).append(st)
        active_mixed_keys: set[str] = set()
        for rm in rooms:
            rid = rm["room_id"]
            rm_stays = stays_by_room.get(rid) or []
            if not rm_stays:
                continue
            for day in timeline_days:
                active = [s for s in rm_stays if s["check_in"] <= day < s["check_out"]]
                if len(active) < 2:
                    continue
                genders = {
                    str((guest_map.get(s["guest_id"]) or {}).get("gender") or "").strip()
                    for s in active
                }
                genders.discard("")
                if len(genders) > 1:
                    active_mixed_keys.add(cls._mixed_pair_key(rid, [s["guest_id"] for s in active]))
        pruned = {k: v for k, v in approvals.items() if k in active_mixed_keys}
        return pruned, (len(pruned) != len(approvals))

    @staticmethod
    def _scan_hotel_capacity_conflicts(
        hotels_config: list[dict[str, Any]],
        rooms: list[dict[str, Any]],
        guests: list[dict[str, Any]],
        guest_trip_windows: dict[str, dict[str, str]],
        timeline_days: list[str],
        stays: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Detect when assigned guests in a hotel exceed total available beds (remind staff to book more rooms)."""
        stays = list(stays or [])
        active_guests = [g for g in guests if g.get("attendance_status") != "cancelled"]
        hotels = list(hotels_config) if hotels_config else []
        if not hotels and rooms:
            seen_h: dict[str, dict[str, Any]] = {}
            for r in rooms:
                hid = str(r.get("hotel_id") or r.get("hotel_name") or "主酒店")
                if hid not in seen_h:
                    seen_h[hid] = {"id": hid, "name": r.get("hotel_name") or hid}
            hotels = list(seen_h.values())

        conflicts: list[dict[str, Any]] = []
        for h in hotels:
            hid = str(h.get("id") or "").strip()
            hname = str(h.get("name") or hid or "主酒店").strip()
            if not hid:
                continue
            h_rooms = [
                r for r in rooms
                if (str(r.get("hotel_id") or "").strip() == hid)
                or (not str(r.get("hotel_id") or "").strip() and (r.get("hotel_name") or "主酒店") == hname)
            ]
            total_beds = sum(int(r.get("capacity") or 2) + int(r.get("extra_cap") or 0) for r in h_rooms)
            h_room_ids = {r["room_id"] for r in h_rooms}
            h_guests = [g for g in active_guests if str(g.get("assigned_hotel_id") or "").strip() == hid]
            h_stay_gids = {st["guest_id"] for st in stays if st.get("room_id") in h_room_ids}
            if not h_guests and not h_stay_gids:
                continue

            af = str(h.get("active_from") or "").strip()
            at = str(h.get("active_to") or "").strip()
            eval_days = [
                d for d in timeline_days
                if (not af or d >= af) and (not at or d <= at)
            ] or list(timeline_days)

            active_gid_set = {g["guest_id"] for g in active_guests}
            stays_by_g_oc: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for st_oc in stays:
                if st_oc.get("guest_id") in active_gid_set:
                    stays_by_g_oc[st_oc["guest_id"]].append(st_oc)

            peak_day = ""
            peak_count = 0
            overflow_days: list[str] = []
            if eval_days:
                for day in eval_days:
                    day_gids: set[str] = set()
                    # 1. Guests with an active stay in this hotel on `day`
                    for gid_s, g_st_list in stays_by_g_oc.items():
                        if any(st["room_id"] in h_room_ids and st["check_in"] <= day < st["check_out"] for st in g_st_list):
                            day_gids.add(gid_s)
                    # 2. Guests assigned to this hotel (respecting assigned_hotel_from) who have NO stay anywhere on `day`
                    for g in h_guests:
                        gid_g = g["guest_id"]
                        if gid_g in day_gids:
                            continue
                        g_from = str(g.get("assigned_hotel_from") or "").strip()
                        if g_from and day < g_from:
                            continue
                        w = guest_trip_windows.get(gid_g)
                        if w and not (w.get("check_in", "") <= day < w.get("check_out", "")):
                            continue
                        if any(st["check_in"] <= day < st["check_out"] for st in stays_by_g_oc.get(gid_g, [])):
                            continue
                        day_gids.add(gid_g)
                    cnt = len(day_gids)
                    if cnt > peak_count:
                        peak_count = cnt
                        peak_day = day
                    if cnt > total_beds:
                        overflow_days.append(day)
            else:
                peak_count = len(h_guests)

            if peak_count > total_beds:
                shortage = peak_count - total_beds
                conflicts.append({
                    "conflict_id": f"hotel_cap_{hid}",
                    "kind": "hotel_overcap",
                    "hotel_id": hid,
                    "hotel_name": hname,
                    "day": peak_day,
                    "cap": total_beds,
                    "count": peak_count,
                    "shortage": shortage,
                    "assigned_total": len(h_guests),
                    "overflow_days": overflow_days,
                    "desc": f"酒店「{hname}」床位不足：{peak_day or '当前'}峰值已分 {peak_count} 人 > 现有 {total_beds} 床（缺 {shortage} 床），请加订房间",
                })
        return conflicts

    @staticmethod
    def _scan_stay_conflicts(
        rooms: list[dict[str, Any]],
        stays: list[dict[str, Any]],
        guests: list[dict[str, Any]],
        timeline_days: list[str],
        mixed_approvals: dict[str, Any] | None = None,
        trip_windows: dict[str, dict[str, str]] | None = None,
    ) -> list[dict[str, Any]]:
        guest_map = {g["guest_id"]: g for g in guests}
        paired_groups: dict[str, list[dict[str, Any]]] = {}
        for g in guests:
            if str(g.get("status") or "active") != "active" or g.get("attendance_status") == "cancelled":
                continue
            rgid = str(g.get("room_group_id") or "").strip()
            if rgid and str(g.get("room_pref_mode") or "").strip() == "paired":
                paired_groups.setdefault(rgid, []).append(g)
        paired_groups = {k: v for k, v in paired_groups.items() if len(v) >= 2}
        guest_paired_grp: dict[str, str] = {
            m["guest_id"]: k for k, v in paired_groups.items() for m in v
        }
        mismatch_room_days: set[tuple[str, str]] = set()
        stays_by_room: dict[str, list[dict[str, Any]]] = {}
        for st in stays:
            stays_by_room.setdefault(st["room_id"], []).append(st)
        conflicts: list[dict[str, Any]] = []
        for rm in rooms:
            rid = rm["room_id"]
            rm_stays = stays_by_room.get(rid) or []
            if not rm_stays:
                continue
            for day in timeline_days:
                active = [s for s in rm_stays if s["check_in"] <= day < s["check_out"]]
                if not active:
                    continue
                active_guests = [guest_map.get(s["guest_id"]) or {} for s in active]
                max_cap = _effective_room_capacity(rm, active_guests)
                if len(active) > max_cap:
                    conflicts.append({
                        "conflict_id": f"{rid}_{day}_overcap",
                        "kind": "overcap",
                        "room_id": rid,
                        "hotel_id": rm.get("hotel_id") or "",
                        "hotel_name": rm.get("hotel_name") or "",
                        "room_no": rm.get("room_no") or rid,
                        "day": day,
                        "cap": max_cap,
                        "count": len(active),
                        "stay_ids": [s["stay_id"] for s in active],
                        "guest_ids": [s["guest_id"] for s in active],
                    })
                else:
                    genders = {
                        str((guest_map.get(s["guest_id"]) or {}).get("gender") or "").strip()
                        for s in active
                    }
                    genders.discard("")
                    if len(genders) > 1:
                        grp_ids_day = {
                            str((guest_map.get(s["guest_id"]) or {}).get("room_group_id") or "").strip()
                            for s in active
                        }
                        same_bound_group = len(grp_ids_day) == 1 and "" not in grp_ids_day
                        pair_key = LogisticsStore._mixed_pair_key(rid, [s["guest_id"] for s in active])
                        approval = (mixed_approvals or {}).get(pair_key) or {}
                        in_scope = same_bound_group or (approval and (not approval.get('check_in') or approval['check_in'] <= day) and (not approval.get('check_out') or day < approval['check_out']))
                        if not in_scope:
                            conflicts.append({
                                "conflict_id": f"{rid}_{day}_gender",
                                "kind": "mixed_gender",
                                "room_id": rid,
                                "pair_key": pair_key,
                                "hotel_id": rm.get("hotel_id") or "",
                                "hotel_name": rm.get("hotel_name") or "",
                                "room_no": rm.get("room_no") or rid,
                                "day": day,
                                "cap": max_cap,
                                "count": len(active),
                                "stay_ids": [s["stay_id"] for s in active],
                                "guest_ids": [s["guest_id"] for s in active],
                            })
                if len(active) >= 2:
                    rm_paired_grps = {
                        guest_paired_grp[s["guest_id"]]
                        for s in active
                        if s["guest_id"] in guest_paired_grp
                    }
                    if rm_paired_grps:
                        single_grp = next(iter(rm_paired_grps)) if len(rm_paired_grps) == 1 else ""
                        all_same_grp = bool(single_grp) and all(
                            guest_paired_grp.get(s["guest_id"]) == single_grp for s in active
                        )
                        if not all_same_grp:
                            mismatch_room_days.add((rid, day))
                            rm_no_lbl = rm.get("room_no") or rid
                            paired_parts: list[str] = []
                            for pg_id in sorted(rm_paired_grps):
                                in_names = [
                                    str((guest_map.get(s["guest_id"]) or {}).get("name") or s["guest_id"])
                                    for s in active
                                    if guest_paired_grp.get(s["guest_id"]) == pg_id
                                ]
                                all_m_names = [
                                    str(m.get("name") or m["guest_id"])
                                    for m in paired_groups.get(pg_id, [])
                                ]
                                mates = [nm for nm in all_m_names if nm not in in_names]
                                if mates:
                                    paired_parts.append(f"{'、'.join(in_names)}(绑定{'、'.join(mates)})")
                                else:
                                    paired_parts.append(f"{'、'.join(in_names)}(同住组)")
                            unpaired_names = [
                                str((guest_map.get(s["guest_id"]) or {}).get("name") or s["guest_id"])
                                for s in active
                                if s["guest_id"] not in guest_paired_grp
                            ]
                            if unpaired_names:
                                p_desc = f"房间 {rm_no_lbl} 在 {day} 晚同住错配：{'；'.join(paired_parts)} 与非同组人员 {'、'.join(unpaired_names)} 混住"
                            else:
                                p_desc = f"房间 {rm_no_lbl} 在 {day} 晚同住错配：多个同住组 {'；'.join(paired_parts)} 混住"
                            conflicts.append({
                                "conflict_id": f"{rid}_{day}_paired_mismatch",
                                "kind": "paired_mismatch",
                                "room_id": rid,
                                "hotel_id": rm.get("hotel_id") or "",
                                "hotel_name": rm.get("hotel_name") or "",
                                "room_no": rm_no_lbl,
                                "day": day,
                                "cap": max_cap,
                                "count": len(active),
                                "stay_ids": [s["stay_id"] for s in active],
                                "guest_ids": [s["guest_id"] for s in active],
                                "desc": p_desc,
                            })
        # Also detect double-booked guests (same guest occupying 2+ rooms on the same night)
        stays_by_guest: dict[str, list[dict[str, Any]]] = {}
        for st in stays:
            stays_by_guest.setdefault(st["guest_id"], []).append(st)
        rm_map = {r["room_id"]: r for r in rooms}
        for gid, g_stays in stays_by_guest.items():
            if len(g_stays) < 2:
                continue
            for day in timeline_days:
                hit = [s for s in g_stays if s["check_in"] <= day < s["check_out"]]
                if len(hit) > 1:
                    first_rm = rm_map.get(hit[0]["room_id"]) or {}
                    conflicts.append({
                        "conflict_id": f"dup_{gid}_{day}",
                        "kind": "double_booked",
                        "guest_id": gid,
                        "room_id": hit[0]["room_id"],
                        "hotel_id": first_rm.get("hotel_id") or "",
                        "hotel_name": first_rm.get("hotel_name") or "",
                        "room_no": " / ".join(str((rm_map.get(s["room_id"]) or {}).get("room_no") or s["room_id"]) for s in hit),
                        "day": day,
                        "cap": 1,
                        "count": len(hit),
                        "stay_ids": [s["stay_id"] for s in hit],
                        "guest_ids": [gid],
                    })
                    break
        # Detect paired groups split across different rooms on overlapping nights
        for pg_id, members in sorted(paired_groups.items()):
            m_ids = [m["guest_id"] for m in members]
            m_names = [str(m.get("name") or m["guest_id"]) for m in members]
            for day in timeline_days:
                grp_day_stays = [
                    st for mg in m_ids
                    for st in (stays_by_guest.get(mg) or [])
                    if st["check_in"] <= day < st["check_out"]
                ]
                distinct_rids = sorted({st["room_id"] for st in grp_day_stays})
                if len(distinct_rids) >= 2:
                    anchor_rid = next(
                        (r_id for r_id in distinct_rids if (r_id, day) not in mismatch_room_days),
                        distinct_rids[0],
                    )
                    anchor_rm = rm_map.get(anchor_rid) or {}
                    room_parts: list[str] = []
                    for r_id in distinct_rids:
                        rm_o = rm_map.get(r_id) or {}
                        r_lbl = rm_o.get("room_no") or r_id
                        nms = [
                            str((guest_map.get(st["guest_id"]) or {}).get("name") or st["guest_id"])
                            for st in grp_day_stays
                            if st["room_id"] == r_id
                        ]
                        room_parts.append(f"{r_lbl}({'、'.join(nms)})")
                    conflicts.append({
                        "conflict_id": f"psplit_{pg_id}_{day}",
                        "kind": "paired_split",
                        "room_id": anchor_rid,
                        "hotel_id": anchor_rm.get("hotel_id") or "",
                        "hotel_name": anchor_rm.get("hotel_name") or "",
                        "room_no": anchor_rm.get("room_no") or anchor_rid,
                        "day": day,
                        "cap": 1,
                        "count": len(distinct_rids),
                        "stay_ids": [st["stay_id"] for st in grp_day_stays],
                        "guest_ids": sorted({st["guest_id"] for st in grp_day_stays}),
                        "desc": f"同住组（{'、'.join(m_names)}）在 {day} 晚被拆散至多间房：{'；'.join(room_parts)}",
                    })
        # Detect stays outside guest's trip_windows (time/date mismatch) and hotel mismatch
        if trip_windows:
            for st in stays:
                gid = st["guest_id"]
                g = guest_map.get(gid)
                if not g or g.get("attendance_status") == "cancelled":
                    continue
                w = trip_windows.get(gid)
                if not w:
                    continue
                w_in = str(w.get("check_in") or "").strip()
                w_out = str(w.get("check_out") or "").strip()
                if not w_in or not w_out:
                    continue
                mismatch_days = [
                    day for day in timeline_days
                    if st["check_in"] <= day < st["check_out"] and (day < w_in or day >= w_out)
                ]
                if mismatch_days:
                    rm = rm_map.get(st["room_id"]) or {}
                    conflicts.append({
                        "conflict_id": f"trip_{st['stay_id']}_{mismatch_days[0]}",
                        "kind": "trip_mismatch",
                        "guest_id": gid,
                        "room_id": st["room_id"],
                        "hotel_id": rm.get("hotel_id") or "",
                        "hotel_name": rm.get("hotel_name") or "",
                        "room_no": rm.get("room_no") or st["room_id"],
                        "day": mismatch_days[0],
                        "mismatch_days": mismatch_days,
                        "trip_check_in": w_in,
                        "trip_check_out": w_out,
                        "stay_check_in": st["check_in"],
                        "stay_check_out": st["check_out"],
                        "cap": 1,
                        "count": len(mismatch_days),
                        "stay_ids": [st["stay_id"]],
                        "guest_ids": [gid],
                    })
        stays_by_g_hm: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for st_x in stays:
            stays_by_g_hm[st_x["guest_id"]].append(st_x)

        for st in stays:
            gid = st["guest_id"]
            g = guest_map.get(gid)
            if not g or g.get("attendance_status") == "cancelled":
                continue
            rm = rm_map.get(st["room_id"]) or {}
            g_hid = str(g.get("assigned_hotel_id") or "").strip()
            g_from = str(g.get("assigned_hotel_from") or "").strip()
            rm_hid = str(rm.get("hotel_id") or "").strip()
            if g_hid and rm_hid and g_hid != rm_hid:
                # 1. Explicitly marked as mid-trip hotel switch segment
                if str(st.get("switched_to") or "").strip():
                    continue
                # 2. Clean non-overlapping multi-hotel timeline (guest also has a stay in g_hid on other dates)
                peer_in_target = [
                    os for os in stays_by_g_hm.get(gid, [])
                    if os["stay_id"] != st["stay_id"]
                    and str((rm_map.get(os["room_id"]) or {}).get("hotel_id") or "").strip() == g_hid
                ]
                if peer_in_target and all(os["check_in"] >= st["check_out"] or os["check_out"] <= st["check_in"] for os in peer_in_target):
                    continue
                # 3. Legacy pre-patch truncated stay: stay ends strictly before guest's trip check_out (split for mid-trip switch)
                w_g = (trip_windows or {}).get(gid) or {}
                w_out_g = str(w_g.get("check_out") or "").strip()
                if not g_from and w_out_g and _parse_iso_ymd(w_out_g) and st["check_out"] < w_out_g:
                    continue
                # 4. Only flag nights on/after assigned_hotel_from (nights before switch date legitimately belong to prior hotel)
                hit_days = [
                    d for d in timeline_days
                    if st["check_in"] <= d < st["check_out"]
                    and (not g_from or d >= g_from)
                ]
                if hit_days:
                    conflicts.append({
                        "conflict_id": f"hmis_{st['stay_id']}",
                        "kind": "hotel_mismatch",
                        "guest_id": gid,
                        "room_id": st["room_id"],
                        "hotel_id": rm_hid,
                        "expected_hotel_id": g_hid,
                        "hotel_name": rm.get("hotel_name") or "",
                        "room_no": rm.get("room_no") or st["room_id"],
                        "day": hit_days[0],
                        "cap": 1,
                        "count": len(hit_days),
                        "stay_ids": [st["stay_id"]],
                        "guest_ids": [gid],
                    })
        return conflicts

    def _get_closed_days_for_hotel(self, conn: sqlite3.Connection, hotel_id: str = "") -> set[str]:
        global_closed = {str(r["close_date"]) for r in conn.execute("SELECT close_date FROM room_day_closes").fetchall()}
        hid = str(hotel_id or "").strip()
        if not hid:
            return global_closed
        cbh = self._load_meta_json(conn, "closed_days_by_hotel", {})
        if isinstance(cbh, dict):
            return global_closed | {str(d) for d in (cbh.get(hid) or []) if str(d).strip()}
        return global_closed

    def _get_closed_days_for_room(self, conn: sqlite3.Connection, room_id: str) -> set[str]:
        rm = conn.execute("SELECT hotel_id FROM rooms WHERE room_id = ?", (room_id,)).fetchone()
        hid = str((rm["hotel_id"] if rm else "") or "").strip()
        return self._get_closed_days_for_hotel(conn, hid)

    def _get_all_closed_days_by_room(self, conn: sqlite3.Connection) -> tuple[set[str], dict[str, set[str]]]:
        global_closed = {str(r["close_date"]) for r in conn.execute("SELECT close_date FROM room_day_closes").fetchall()}
        cbh = self._load_meta_json(conn, "closed_days_by_hotel", {})
        by_hotel: dict[str, set[str]] = {}
        if isinstance(cbh, dict):
            for k, v in cbh.items():
                by_hotel[str(k)] = {str(d) for d in (v or []) if str(d).strip()}
        return global_closed, by_hotel

    @staticmethod
    def _room_has_closed_stay(conn: sqlite3.Connection, room_id: str, closed_set: set[str]) -> bool:
        if not closed_set:
            return False
        for st in conn.execute("SELECT check_in, check_out FROM room_stays WHERE room_id = ?", (room_id,)).fetchall():
            for d in _iter_iso_dates(st["check_in"], st["check_out"]):
                if d in closed_set:
                    return True
        return False

    @classmethod
    def _merge_adjacent_stays(cls, conn: sqlite3.Connection, guest_id: str, now: str) -> int:
        """Merge consecutive or overlapping stays of the same guest in the exact same room."""
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM room_stays WHERE guest_id = ? ORDER BY check_in, check_out, rowid",
                (guest_id,),
            ).fetchall()
        ]
        if not rows:
            return 0
        if len(rows) == 1:
            only = rows[0]
            if (only.get("switched_from") or "") or (only.get("switched_to") or ""):
                conn.execute(
                    "UPDATE room_stays SET switched_from = '', switched_to = '', updated_at = ? WHERE stay_id = ?",
                    (now, only["stay_id"]),
                )
                return 1
            return 0
        merged_count = 0
        touched_rids: set[str] = set()
        kept: list[dict[str, Any]] = [rows[0]]
        for cur in rows[1:]:
            prev = kept[-1]
            if prev["room_id"] == cur["room_id"] and prev["check_out"] >= cur["check_in"]:
                new_co = max(prev["check_out"], cur["check_out"])
                try:
                    p_ci = json.loads(prev.get("checked_in_days_json") or "[]")
                except Exception:
                    p_ci = []
                try:
                    c_ci = json.loads(cur.get("checked_in_days_json") or "[]")
                except Exception:
                    c_ci = []
                merged_ci = sorted({d for d in (p_ci + c_ci) if prev["check_in"] <= d < new_co})
                new_sw_to = cur.get("switched_to") or ""
                new_status = "checked_in" if merged_ci else (prev.get("status") or cur.get("status") or "planned")
                conn.execute(
                    "UPDATE room_stays SET check_out = ?, checked_in_days_json = ?, status = ?, switched_to = ?, updated_at = ? WHERE stay_id = ?",
                    (new_co, json.dumps(merged_ci, ensure_ascii=False), new_status, new_sw_to, now, prev["stay_id"]),
                )
                conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (cur["stay_id"],))
                prev["check_out"] = new_co
                prev["checked_in_days_json"] = json.dumps(merged_ci, ensure_ascii=False)
                prev["switched_to"] = new_sw_to
                prev["status"] = new_status
                touched_rids.add(prev["room_id"])
                merged_count += 1
            else:
                kept.append(cur)
        # Reconcile switched_from / switched_to so same-room or dangling labels are cleared
        for idx_k, st_k in enumerate(kept):
            prev_k = kept[idx_k - 1] if idx_k > 0 else None
            next_k = kept[idx_k + 1] if idx_k + 1 < len(kept) else None
            has_real_from = bool(prev_k and prev_k["room_id"] != st_k["room_id"] and prev_k["check_out"] == st_k["check_in"])
            has_real_to = bool(next_k and next_k["room_id"] != st_k["room_id"] and st_k["check_out"] == next_k["check_in"])
            cur_from = st_k.get("switched_from") or ""
            cur_to = st_k.get("switched_to") or ""
            new_from = cur_from if has_real_from else ""
            new_to = cur_to if has_real_to else ""
            if new_from != cur_from or new_to != cur_to:
                conn.execute(
                    "UPDATE room_stays SET switched_from = ?, switched_to = ?, updated_at = ? WHERE stay_id = ?",
                    (new_from, new_to, now, st_k["stay_id"]),
                )
                st_k["switched_from"] = new_from
                st_k["switched_to"] = new_to
                merged_count += 1
        for rid_t in touched_rids:
            cls._sync_room_slots_from_stays(conn, rid_t, now)
        return merged_count

    @classmethod
    def _move_guest_stay_from_day(
        cls,
        conn: sqlite3.Connection,
        guest_id: str,
        target_room_id: str,
        from_day: str,
        default_ci: str,
        default_co: str,
        closed_set: set[str],
        now: str,
        *,
        check_cap: bool = True,
        check_lock: bool = False,
    ) -> dict[str, Any]:
        rm = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (target_room_id,)).fetchone()
        if not rm:
            raise ValueError("目标房间不存在")
        if check_lock and int(rm["locked"] or 0):
            raise ValueError(f"房间 {rm['room_no'] or target_room_id} 已锁定，请先解锁后再排入")

        existing = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM room_stays WHERE guest_id = ? ORDER BY check_in, rowid",
                (guest_id,),
            ).fetchall()
        ]
        eff_day = from_day if _parse_iso_ymd(from_day) else ""
        if eff_day and eff_day in closed_set:
            raise ValueError(f"{eff_day} 已封账锁定，不可调整该日及之后排房；请先解锁重审")

        affected: list[dict[str, Any]] = []
        if eff_day:
            for st in existing:
                if st["check_out"] > eff_day:
                    affected.append(st)
        else:
            affected = list(existing)

        if eff_day and any(st["room_id"] == target_room_id and st["check_in"] <= eff_day < st["check_out"] for st in existing):
            return {"status": "already_in_room", "room_id": target_room_id, "guest_id": guest_id}
        if not eff_day and any(st["room_id"] == target_room_id for st in existing) and len(existing) == 1:
            return {"status": "already_in_room", "room_id": target_room_id, "guest_id": guest_id}

        carried_ci_days: list[str] = []
        switched_from_lbl = ""
        if affected:
            for st in affected:
                cut_start = max(st["check_in"], eff_day) if eff_day else st["check_in"]
                hit_closed = [d for d in _iter_iso_dates(cut_start, st["check_out"]) if d in closed_set]
                if hit_closed:
                    raise ValueError(f"已封账日期 {', '.join(hit_closed[:3])} 不可调房，请先解锁重审")
            first_st = affected[0]
            new_ci = max(first_st["check_in"], eff_day) if eff_day else first_st["check_in"]
            new_co = max(st["check_out"] for st in affected)
            if new_co <= new_ci:
                new_co = _add_days_iso(new_ci, 1)
            src_rm = conn.execute("SELECT hotel_name, room_no FROM rooms WHERE room_id = ?", (first_st["room_id"],)).fetchone()
            if src_rm and first_st["room_id"] != target_room_id and eff_day and first_st["check_in"] < eff_day:
                switched_from_lbl = f"{(src_rm['hotel_name'] or '')[:4]} {src_rm['room_no'] or first_st['room_id']}".strip()
        else:
            new_ci = default_ci
            new_co = default_co
            if not _parse_iso_ymd(new_ci) or not _parse_iso_ymd(new_co) or new_co <= new_ci:
                raise ValueError("入住或退房日期无效")
            full_days = _iter_iso_dates(new_ci, new_co)
            covered_days = {
                d
                for st in existing
                for d in _iter_iso_dates(st["check_in"], st["check_out"])
            }
            if eff_day and new_ci < eff_day < new_co and any(d in closed_set or d in covered_days for d in full_days if d < eff_day):
                new_ci = eff_day
            open_days = [d for d in _iter_iso_dates(new_ci, new_co) if d not in covered_days]
            if not open_days:
                return {"status": "already_in_room", "room_id": target_room_id, "guest_id": guest_id}
            blocks: list[list[str]] = []
            for d in open_days:
                if not blocks or _add_days_iso(blocks[-1][-1], 1) != d:
                    blocks.append([d])
                else:
                    blocks[-1].append(d)
            chosen_block = next((b for b in blocks if eff_day and eff_day in b), blocks[0])
            new_ci = chosen_block[0]
            new_co = _add_days_iso(chosen_block[-1], 1)
            hit_closed = [d for d in _iter_iso_dates(new_ci, new_co) if d in closed_set]
            if hit_closed:
                raise ValueError(f"日期 {', '.join(hit_closed[:3])} 已封账锁定，如需补录请先解锁重审")

        if check_cap:
            max_cap = int(rm["capacity"] or 2) + int(rm["extra_cap"] or 0)
            ph_cnt = sum(1 for sl in _normalize_slots(rm["slots_json"]) if sl["type"] == "placeholder")
            tgt_stays = [
                dict(r)
                for r in conn.execute("SELECT * FROM room_stays WHERE room_id = ? AND guest_id != ?", (target_room_id, guest_id)).fetchall()
            ]
            in_g_row = conn.execute("SELECT name, room_pref_mode, room_group_id FROM guests WHERE guest_id = ?", (guest_id,)).fetchone()
            in_g_dict = {
                "name": str(in_g_row["name"] or guest_id) if in_g_row else guest_id,
                "room_pref_mode": str(in_g_row["room_pref_mode"] or "").strip() if in_g_row else "",
                "room_group_id": str(in_g_row["room_group_id"] or "").strip() if in_g_row else "",
            }
            in_solo = in_g_dict["room_pref_mode"] == "solo"
            in_name = in_g_dict["name"]
            occ_gids = {s["guest_id"] for s in tgt_stays}
            occ_meta: dict[str, dict[str, str]] = {}
            if occ_gids:
                ph_q = ",".join("?" for _ in occ_gids)
                for gr in conn.execute(f"SELECT guest_id, name, room_pref_mode, room_group_id FROM guests WHERE guest_id IN ({ph_q})", tuple(occ_gids)).fetchall():
                    occ_meta[gr["guest_id"]] = {
                        "name": str(gr["name"] or gr["guest_id"]),
                        "mode": str(gr["room_pref_mode"] or "").strip(),
                        "room_pref_mode": str(gr["room_pref_mode"] or "").strip(),
                        "room_group_id": str(gr["room_group_id"] or "").strip(),
                    }
            in_paired_gid = (
                in_g_dict["room_group_id"]
                if in_g_dict["room_pref_mode"] == "paired" and in_g_dict["room_group_id"]
                else ""
            )
            check_grp_ids = {
                om["room_group_id"]
                for om in occ_meta.values()
                if om.get("mode") == "paired" and om.get("room_group_id")
            }
            if in_paired_gid:
                check_grp_ids.add(in_paired_gid)
            group_members_map: dict[str, list[dict[str, str]]] = {}
            if check_grp_ids:
                g_ph = ",".join("?" for _ in check_grp_ids)
                for mr in conn.execute(
                    f"SELECT guest_id, name, room_group_id FROM guests WHERE status = 'active' AND attendance_status != 'cancelled' AND room_pref_mode = 'paired' AND room_group_id IN ({g_ph})",
                    tuple(check_grp_ids),
                ).fetchall():
                    group_members_map.setdefault(str(mr["room_group_id"]), []).append(
                        {"guest_id": str(mr["guest_id"]), "name": str(mr["name"] or mr["guest_id"])}
                    )
            rm_dict = dict(rm)
            rm_label_cap = rm["room_no"] or target_room_id
            for d in _iter_iso_dates(new_ci, new_co):
                day_stays = [s for s in tgt_stays if s["check_in"] <= d < s["check_out"]]
                for s_occ in day_stays:
                    om = occ_meta.get(s_occ["guest_id"]) or {}
                    if om.get("mode") == "solo":
                        raise ValueError(f"房间 {rm_label_cap} 在 {d} 已被「{om.get('name') or s_occ['guest_id']}」设为单住独享，无法拼入其他人")
                if in_solo and (day_stays or ph_cnt > 0):
                    raise ValueError(f"「{in_name}」已设为必须单住，无法排入 {d} 已有占用的房间 {rm_label_cap}")
                for s_occ in day_stays:
                    om = occ_meta.get(s_occ["guest_id"]) or {}
                    occ_paired_gid = (
                        om.get("room_group_id", "")
                        if om.get("mode") == "paired" and om.get("room_group_id")
                        else ""
                    )
                    if occ_paired_gid and in_paired_gid != occ_paired_gid:
                        partners = [
                            m["name"]
                            for m in group_members_map.get(occ_paired_gid, [])
                            if m["guest_id"] != s_occ["guest_id"]
                        ]
                        p_lbl = f"（已绑定与 {'、'.join(partners)} 同住）" if partners else "（已绑定同住组）"
                        raise ValueError(
                            f"房间 {rm_label_cap} 在 {d} 晚已有同住成员「{om.get('name') or s_occ['guest_id']}」{p_lbl}，"
                            f"无法拼入非同组人员「{in_name}」，请先调房或解除绑定"
                        )
                    if in_paired_gid and occ_paired_gid != in_paired_gid:
                        partners = [
                            m["name"]
                            for m in group_members_map.get(in_paired_gid, [])
                            if m["guest_id"] != guest_id
                        ]
                        p_lbl = f"与「{'、'.join(partners)}」" if partners else "同住组"
                        raise ValueError(
                            f"「{in_name}」已绑定{p_lbl}同住，无法拼入 {d} 晚已有非同组人员「{om.get('name') or s_occ['guest_id']}」的房间 {rm_label_cap}，"
                            f"请先将对方移出或解除绑定"
                        )
                day_guest_rows = [in_g_dict] + [occ_meta.get(s_occ["guest_id"], {}) for s_occ in day_stays]
                eff_cap = _effective_room_capacity(rm_dict, day_guest_rows)
                occ = len(day_stays) + ph_cnt
                if occ >= eff_cap:
                    if int(rm_dict.get("capacity") or 2) == 1 and "大床" in str(rm_dict.get("room_type") or "") and len(day_guest_rows) >= 2:
                        raise ValueError(f"房间 {rm['room_no'] or target_room_id} 为大床房，在 {d} 晚仅允许已绑定同住偏好的人员同住（当前有效上限 {eff_cap}）")
                    raise ValueError(f"房间 {rm['room_no'] or target_room_id} 在 {d} 晚已满（{occ}/{eff_cap}），如需加床请选中房间后加床")

        touched_rids: set[str] = {target_room_id}
        tgt_lbl = f"{(rm['hotel_name'] or '')[:4]} {rm['room_no'] or target_room_id}".strip()
        for st in affected:
            touched_rids.add(st["room_id"])
            try:
                old_ci = json.loads(st["checked_in_days_json"] or "[]")
            except Exception:
                old_ci = []
            if eff_day and st["check_in"] < eff_day:
                kept_ci = [d for d in old_ci if d < eff_day]
                carried_ci_days.extend([d for d in old_ci if d >= eff_day])
                conn.execute(
                    "UPDATE room_stays SET check_out = ?, checked_in_days_json = ?, switched_to = ?, updated_at = ? WHERE stay_id = ?",
                    (eff_day, json.dumps(kept_ci, ensure_ascii=False), tgt_lbl if st["room_id"] != target_room_id else (st.get("switched_to") or ""), now, st["stay_id"]),
                )
            else:
                carried_ci_days.extend([d for d in old_ci if new_ci <= d < new_co])
                conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (st["stay_id"],))

        ci_sorted = sorted(set(d for d in carried_ci_days if new_ci <= d < new_co))
        sid = f"stay_{target_room_id}_{guest_id}_{uuid.uuid4().hex[:6]}"
        conn.execute(
            "INSERT INTO room_stays(stay_id, guest_id, room_id, check_in, check_out, checked_in_days_json, status, switched_from, switched_to, note, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', '', ?)",
            (
                sid, guest_id, target_room_id, new_ci, new_co,
                json.dumps(ci_sorted, ensure_ascii=False),
                "checked_in" if ci_sorted else "planned",
                switched_from_lbl,
                now,
            ),
        )
        cls._merge_adjacent_stays(conn, guest_id, now)
        for rid_t in touched_rids:
            cls._sync_room_slots_from_stays(conn, rid_t, now)
        return {
            "status": "ok",
            "stay_id": sid,
            "room_id": target_room_id,
            "room_no": rm["room_no"] or target_room_id,
            "check_in": new_ci,
            "check_out": new_co,
            "moved_from_other": bool(affected),
        }

    def room_action(self, task_id: str, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """All entry points share an atomic before/after capacity and overlap guard."""
        with self.transaction(task_id) as conn:
            before = self._room_guard_state(conn)
            result = self._room_action_unchecked(task_id, action, payload)
            after = self._room_guard_state(conn)
            introduced = [x for k, x in after.items() if k not in before or x[0] > before[k][0]]
            if introduced:
                raise ValueError("分房未保存：" + introduced[0][1])
            return result

    def _room_guard_state(self, conn: sqlite3.Connection) -> dict[str, tuple[int, str]]:
        rooms = [dict(r) for r in conn.execute("SELECT * FROM rooms")]
        stays = [dict(r) for r in conn.execute("SELECT * FROM room_stays WHERE status != 'cancelled'")]
        guests = [dict(r) for r in conn.execute("SELECT * FROM guests")]
        days = sorted({d for s in stays for d in _iter_iso_dates(s['check_in'], s['check_out'], max_days=366)})
        approvals = self._load_meta_json(conn, "mixed_gender_approvals", {})
        conflicts = self._scan_stay_conflicts(rooms, stays, guests, days, mixed_approvals=approvals)
        out = {}
        for c in conflicts:
            if c.get("kind") in {"overcap", "double_booked", "mixed_gender"}:
                key = str(c['conflict_id'])
                out[key] = (int(c.get('count') or 1), f"{c.get('room_no', '')} {c.get('day', '')} {c['kind']}")
        # Legacy slot-only rooms must also obey capacity (placeholders reserve beds).
        guest_map = {str(g.get("guest_id") or ""): g for g in guests}
        for rm in rooms:
            slots = _normalize_slots(rm['slots_json'])
            base_cap = int(rm['capacity'] or 2) + int(rm['extra_cap'] or 0)
            if len(slots) > base_cap and not any(s['room_id'] == rm['room_id'] for s in stays):
                out[f"slots_{rm['room_id']}"] = (len(slots), f"房间 {rm['room_no']} 超出容量")
            ph = sum(s['type'] == 'placeholder' for s in slots)
            for day in days:
                day_stays = [s for s in stays if s['room_id'] == rm['room_id'] and s['check_in'] <= day < s['check_out']]
                if not day_stays and ph == 0:
                    continue
                day_guests = [guest_map.get(str(s.get("guest_id") or ""), {}) for s in day_stays]
                eff_cap = _effective_room_capacity(rm, day_guests)
                used = len(day_stays) + ph
                if used > eff_cap:
                    out[f"capacity_{rm['room_id']}_{day}"] = (used, f"房间 {rm['room_no']} 在 {day} 已满（{used}/{eff_cap}）")
        return out

    def _room_action_unchecked(self, task_id: str, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Atomic interactive room actions for the v2 accommodation canvas."""
        act = str(action or "").strip().lower()
        data = payload or {}
        now = _now_iso()

        def _read_undo_stack(conn: sqlite3.Connection) -> list[list[dict[str, Any]]]:
            row = conn.execute("SELECT value FROM meta WHERE key = 'room_undo_stack'").fetchone()
            if not row or not row["value"]:
                return []
            try:
                val = json.loads(row["value"])
                return val if isinstance(val, list) else []
            except Exception:
                return []

        def _push_undo_snapshot(conn: sqlite3.Connection) -> None:
            snap = {
                "rooms": [dict(r) for r in conn.execute("SELECT * FROM rooms ORDER BY rowid").fetchall()],
                "stays": [dict(r) for r in conn.execute("SELECT * FROM room_stays ORDER BY rowid").fetchall()],
                "closes": [dict(r) for r in conn.execute("SELECT * FROM room_day_closes ORDER BY close_date").fetchall()],
                "closes_by_hotel": self._load_meta_json(conn, "closed_days_by_hotel", {}),
            }
            stack = _read_undo_stack(conn)
            stack.append(snap)
            if len(stack) > 15:
                stack = stack[-15:]
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('room_undo_stack', ?)",
                (json.dumps(stack, ensure_ascii=False),),
            )

        with self._connect(task_id) as conn:
            if act == "undo":
                stack = _read_undo_stack(conn)
                if not stack:
                    return {"status": "empty", "remaining": 0}
                prev_snap = stack.pop()
                prev_rooms = prev_snap["rooms"] if isinstance(prev_snap, dict) else prev_snap
                prev_stays = prev_snap.get("stays") if isinstance(prev_snap, dict) else None
                prev_closes = prev_snap.get("closes") if isinstance(prev_snap, dict) else None
                conn.execute("DELETE FROM rooms")
                if prev_stays is not None:
                    conn.execute("DELETE FROM room_stays")
                    for st in prev_stays:
                        conn.execute(
                            """
                            INSERT INTO room_stays(
                                stay_id, guest_id, room_id, check_in, check_out,
                                checked_in_days_json, status, switched_from, switched_to, note, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                st.get("stay_id"), st.get("guest_id"), st.get("room_id"),
                                st.get("check_in"), st.get("check_out"),
                                st.get("checked_in_days_json") or "[]",
                                st.get("status") or "planned",
                                st.get("switched_from") or "",
                                st.get("switched_to") or "",
                                st.get("note") or "",
                                st.get("updated_at") or now,
                            ),
                        )
                if prev_closes is not None:
                    conn.execute("DELETE FROM room_day_closes")
                    for cl in prev_closes:
                        conn.execute(
                            "INSERT INTO room_day_closes(close_date, closed_at, summary_json) VALUES (?, ?, ?)",
                            (cl.get("close_date"), cl.get("closed_at") or now, cl.get("summary_json") or "{}"),
                        )
                if isinstance(prev_snap, dict) and "closes_by_hotel" in prev_snap:
                    self._save_meta_json(conn, "closed_days_by_hotel", prev_snap.get("closes_by_hotel") or {})
                for rm in prev_rooms:
                    conn.execute(
                        """
                        INSERT INTO rooms(
                            room_id, hotel_id, room_type_id, hotel_name, room_type, room_no,
                            capacity, extra_cap, locked, checked_in, unit_price, slots_json,
                            review_state, source_note, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            rm.get("room_id"),
                            rm.get("hotel_id", ""),
                            rm.get("room_type_id", ""),
                            rm.get("hotel_name", "主酒店"),
                            rm.get("room_type", "标间"),
                            rm.get("room_no", ""),
                            int(rm.get("capacity") or 2),
                            int(rm.get("extra_cap") or 0),
                            int(rm.get("locked") or 0),
                            int(rm.get("checked_in") or 0),
                            float(rm.get("unit_price") or 0),
                            rm.get("slots_json") or "[]",
                            rm.get("review_state") or "confirmed",
                            rm.get("source_note") or "",
                            rm.get("updated_at") or now,
                        ),
                    )
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES ('room_undo_stack', ?)",
                    (json.dumps(stack, ensure_ascii=False),),
                )
                return {"status": "undone", "remaining": len(stack)}

            if act == "swap_guests":
                src_gid = str(data.get("source_guest_id") or "").strip()
                tgt_gid = str(data.get("target_guest_id") or "").strip()
                tgt_rid = str(data.get("target_room_id") or "").strip()
                day = str(data.get("day") or data.get("from_day") or "").strip()
                if not src_gid or not tgt_gid:
                    raise ValueError("缺少交换人员 ID")
                if src_gid == tgt_gid:
                    return {"status": "noop"}
                rm_a_id = str(data.get("room_a") or "").strip()
                rm_b_id = str(data.get("room_b") or "").strip()
                closed_set = self._get_closed_days_for_room(conn, rm_a_id) | self._get_closed_days_for_room(conn, rm_b_id)
                if day and day in closed_set:
                    raise ValueError(f"{day} 已封账锁定，不可互换；请先解锁重审")
                guests_all = [dict(r) for r in conn.execute("SELECT * FROM guests WHERE status = 'active'").fetchall()]
                trips_all = [dict(r) for r in conn.execute("SELECT * FROM trips").fetchall()]
                rooms_all = [dict(r) for r in conn.execute("SELECT * FROM rooms ORDER BY rowid").fetchall()]
                rm_map = {r["room_id"]: r for r in rooms_all}
                stays_all = self._ensure_stays_hydrated(conn, guests_all, trips_all, rooms_all, now)
                windows, _ = self._compute_guest_trip_windows(guests_all, trips_all, stays_all)

                def _find_stay(gid_q: str, rid_q: str = "") -> dict[str, Any] | None:
                    cands = [s for s in stays_all if s["guest_id"] == gid_q and (not rid_q or s["room_id"] == rid_q)]
                    if not cands:
                        return None
                    if day and _parse_iso_ymd(day):
                        hit = next((s for s in cands if s["check_in"] <= day < s["check_out"]), None)
                        if hit:
                            return hit
                        after = [s for s in cands if s["check_out"] > day]
                        if after:
                            return after[0]
                    return cands[0]

                tgt_st = _find_stay(tgt_gid, tgt_rid)
                if not tgt_st:
                    raise ValueError("目标人员不在房间内，无法互换")
                src_st = _find_stay(src_gid)
                eff_day = day if _parse_iso_ymd(day) else tgt_st["check_in"]

                # Guard closed days using actual DB room_ids for both sides from eff_day onward
                closed_set = self._get_closed_days_for_room(conn, tgt_st["room_id"])
                if src_st:
                    closed_set |= self._get_closed_days_for_room(conn, src_st["room_id"])
                if day and day in closed_set:
                    raise ValueError(f"{day} 已封账锁定，不可互换；请先解锁重审")
                tgt_cut_start = max(tgt_st["check_in"], eff_day)
                tgt_hit_closed = [d for d in _iter_iso_dates(tgt_cut_start, tgt_st["check_out"]) if d in closed_set]
                if tgt_hit_closed:
                    raise ValueError(f"目标住段包含已封账日期 {', '.join(tgt_hit_closed[:3])}，不可互换")
                if src_st:
                    src_cut_start = max(src_st["check_in"], eff_day)
                    src_hit_closed = [d for d in _iter_iso_dates(src_cut_start, src_st["check_out"]) if d in closed_set]
                    if src_hit_closed:
                        raise ValueError(f"原住段包含已封账日期 {', '.join(src_hit_closed[:3])}，不可互换")

                _push_undo_snapshot(conn)
                tgt_rm = rm_map.get(tgt_st["room_id"]) or {"room_id": tgt_st["room_id"], "room_no": tgt_st["room_id"], "hotel_name": ""}
                if src_st and src_st["room_id"] == tgt_st["room_id"]:
                    # Same room: reorder slots_json only
                    sls = _normalize_slots(tgt_rm["slots_json"])
                    i1 = next((i for i, sl in enumerate(sls) if sl["type"] == "guest" and sl["guest_id"] == src_gid), -1)
                    i2 = next((i for i, sl in enumerate(sls) if sl["type"] == "guest" and sl["guest_id"] == tgt_gid), -1)
                    if i1 >= 0 and i2 >= 0:
                        sls[i1], sls[i2] = sls[i2], sls[i1]
                        conn.execute("UPDATE rooms SET slots_json = ?, updated_at = ? WHERE room_id = ?", (json.dumps(sls, ensure_ascii=False), now, tgt_st["room_id"]))
                    return {"status": "swapped", "mode": "same_room"}

                def _relocate_stay_from(st_obj: dict[str, Any], new_rid: str, cut_day: str) -> None:
                    old_rid = st_obj["room_id"]
                    old_rm = rm_map.get(old_rid) or {}
                    new_rm = rm_map.get(new_rid) or {}
                    old_lbl = f"{(old_rm.get('hotel_name') or '')[:4]} {old_rm.get('room_no') or old_rid}".strip()
                    new_lbl = f"{(new_rm.get('hotel_name') or '')[:4]} {new_rm.get('room_no') or new_rid}".strip()
                    try:
                        ci_days = json.loads(st_obj.get("checked_in_days_json") or "[]")
                    except Exception:
                        ci_days = []
                    if cut_day and st_obj["check_in"] < cut_day < st_obj["check_out"]:
                        first_ci = [d for d in ci_days if d < cut_day]
                        second_ci = [d for d in ci_days if d >= cut_day]
                        conn.execute(
                            "UPDATE room_stays SET check_out = ?, checked_in_days_json = ?, switched_to = ?, updated_at = ? WHERE stay_id = ?",
                            (cut_day, json.dumps(first_ci, ensure_ascii=False), new_lbl, now, st_obj["stay_id"]),
                        )
                        new_sid = f"stay_{new_rid}_{st_obj['guest_id']}_{uuid.uuid4().hex[:6]}"
                        conn.execute(
                            "INSERT INTO room_stays(stay_id, guest_id, room_id, check_in, check_out, checked_in_days_json, status, switched_from, switched_to, note, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                new_sid, st_obj["guest_id"], new_rid, cut_day, st_obj["check_out"],
                                json.dumps(second_ci, ensure_ascii=False),
                                "checked_in" if second_ci else "planned",
                                old_lbl, st_obj.get("switched_to") or "", st_obj.get("note") or "", now,
                            ),
                        )
                    else:
                        conn.execute(
                            "UPDATE room_stays SET room_id = ?, updated_at = ? WHERE stay_id = ?",
                            (new_rid, now, st_obj["stay_id"]),
                        )

                if src_st:
                    src_rm = rm_map.get(src_st["room_id"]) or {"room_id": src_st["room_id"], "room_no": src_st["room_id"], "hotel_name": ""}
                    _relocate_stay_from(src_st, tgt_st["room_id"], eff_day)
                    _relocate_stay_from(tgt_st, src_st["room_id"], eff_day)
                    self._merge_adjacent_stays(conn, src_gid, now)
                    self._merge_adjacent_stays(conn, tgt_gid, now)
                    self._sync_room_slots_from_stays(conn, src_st["room_id"], now)
                    self._sync_room_slots_from_stays(conn, tgt_st["room_id"], now)
                    return {
                        "status": "swapped",
                        "mode": "room_to_room",
                        "from_day": eff_day,
                        "from_room": src_rm.get("room_no") or src_st["room_id"],
                        "to_room": tgt_rm.get("room_no") or tgt_st["room_id"],
                    }

                # Pool -> Room replacement: return tgt_st from eff_day onward to pool, place src_gid into tgt_st.room_id
                try:
                    tgt_ci_days = json.loads(tgt_st.get("checked_in_days_json") or "[]")
                except Exception:
                    tgt_ci_days = []
                if eff_day and tgt_st["check_in"] < eff_day < tgt_st["check_out"]:
                    kept_ci = [d for d in tgt_ci_days if d < eff_day]
                    conn.execute(
                        "UPDATE room_stays SET check_out = ?, checked_in_days_json = ?, updated_at = ? WHERE stay_id = ?",
                        (eff_day, json.dumps(kept_ci, ensure_ascii=False), now, tgt_st["stay_id"]),
                    )
                else:
                    conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (tgt_st["stay_id"],))
                w_src = windows.get(src_gid) or {"check_in": eff_day or date.today().isoformat(), "check_out": _add_days_iso(eff_day or date.today().isoformat(), 1)}
                self._move_guest_stay_from_day(
                    conn, src_gid, tgt_st["room_id"], eff_day, w_src["check_in"], w_src["check_out"], closed_set, now, check_cap=False
                )
                return {
                    "status": "swapped",
                    "mode": "pool_to_room",
                    "from_day": eff_day,
                    "to_room": tgt_rm.get("room_no") or tgt_st["room_id"],
                }

            if act in (
                "place_guest", "remove_slot", "remove_guest_from_all", "add_placeholder",
                "extra_bed", "reduce_bed", "toggle_lock", "toggle_checkin",
                "delete_room", "add_room", "clear_unlocked", "rough_assign", "repack_room_type", "batch_set_lock", "batch_checkin", "batch_delete", "transfer_guest_hotel",
                "place_guest_stay", "update_stay_dates", "split_stay", "remove_stay",
                "toggle_stay_day_checkin", "resolve_stay_conflict", "close_day", "reopen_day", "set_room_pref",
            ):
                _push_undo_snapshot(conn)

            def _room_matches_pref(rt_name: str, pref_val: str) -> bool:
                p = str(pref_val or "").strip()
                if not p:
                    return True
                rt = str(rt_name or "").strip().lower()
                pl = p.lower()
                if not rt:
                    return False
                if pl == rt or pl in rt or rt in pl:
                    return True
                if p == "大床":
                    return any(k in rt for k in ("大床", "king", "queen", "单间", "单人"))
                if p == "标间":
                    return any(k in rt for k in ("标", "双床", "twin", "标准"))
                if p == "套房":
                    return any(k in rt for k in ("套", "suite", "行政", "总统"))
                return False

            if act == "set_room_pref":
                raw_gids = [str(x).strip() for x in (data.get("guest_ids") or []) if str(x).strip()]
                single_gid = str(data.get("guest_id") or "").strip()
                if single_gid and single_gid not in raw_gids:
                    raw_gids.insert(0, single_gid)
                partner_ids = [str(x).strip() for x in (data.get("partner_ids") or []) if str(x).strip()]
                if not raw_gids:
                    raise ValueError("缺少目标人员 guest_id")
                mode_raw = data.get("mode")
                mode = str(mode_raw).strip().lower() if mode_raw is not None else None
                unbind = bool(data.get("unbind"))
                has_type_pref = "room_type_pref" in data and data.get("room_type_pref") is not None
                type_pref = str(data.get("room_type_pref") or "").strip() if has_type_pref else None

                def _dissolve_if_singleton(old_gid: str) -> None:
                    if not old_gid:
                        return
                    rem = conn.execute(
                        "SELECT guest_id FROM guests WHERE status = 'active' AND COALESCE(attendance_status, 'confirmed') != 'cancelled' AND room_group_id = ?",
                        (old_gid,),
                    ).fetchall()
                    if len(rem) <= 1:
                        conn.execute(
                            "UPDATE guests SET room_group_id = '', room_pref_mode = CASE WHEN room_pref_mode = 'paired' THEN '' ELSE room_pref_mode END, updated_at = ? WHERE room_group_id = ?",
                            (now, old_gid),
                        )

                if mode == "solo":
                    affected_old_groups: set[str] = set()
                    for g_id in raw_gids:
                        # Block setting solo if currently sharing a room with someone else on any night
                        g_stays = conn.execute("SELECT room_id, check_in, check_out FROM room_stays WHERE guest_id = ?", (g_id,)).fetchall()
                        for gs in g_stays:
                            others = conn.execute(
                                "SELECT guest_id FROM room_stays WHERE room_id = ? AND guest_id != ? AND check_in < ? AND check_out > ?",
                                (gs["room_id"], g_id, gs["check_out"], gs["check_in"]),
                            ).fetchall()
                            if others:
                                gn = conn.execute("SELECT name FROM guests WHERE guest_id = ?", (g_id,)).fetchone()
                                raise ValueError(f"「{(gn['name'] if gn else g_id)}」当前正与他人合住，请先移出房间再设为必须单住")
                        row = conn.execute("SELECT room_group_id FROM guests WHERE guest_id = ?", (g_id,)).fetchone()
                        if row and str(row["room_group_id"] or "").strip():
                            affected_old_groups.add(str(row["room_group_id"]).strip())
                        if has_type_pref:
                            conn.execute(
                                "UPDATE guests SET room_pref_mode = 'solo', room_group_id = '', room_type_pref = ?, updated_at = ? WHERE guest_id = ?",
                                (type_pref, now, g_id),
                            )
                        else:
                            conn.execute(
                                "UPDATE guests SET room_pref_mode = 'solo', room_group_id = '', updated_at = ? WHERE guest_id = ?",
                                (now, g_id),
                            )
                    for og in affected_old_groups:
                        _dissolve_if_singleton(og)
                    return {"status": "ok", "mode": "solo", "guest_ids": raw_gids, "room_type_pref": type_pref}

                if unbind or mode in ("default", "normal", ""):
                    affected_old_groups = set()
                    for g_id in raw_gids:
                        row = conn.execute("SELECT room_group_id FROM guests WHERE guest_id = ?", (g_id,)).fetchone()
                        if row and str(row["room_group_id"] or "").strip():
                            affected_old_groups.add(str(row["room_group_id"]).strip())
                    if unbind:
                        for og in affected_old_groups:
                            conn.execute(
                                "UPDATE guests SET room_group_id = '', room_pref_mode = CASE WHEN room_pref_mode = 'paired' THEN '' ELSE room_pref_mode END, updated_at = ? WHERE room_group_id = ?",
                                (now, og),
                            )
                    if mode in ("default", "normal", "") or has_type_pref:
                        for g_id in raw_gids:
                            if has_type_pref:
                                conn.execute(
                                    "UPDATE guests SET room_pref_mode = '', room_group_id = '', room_type_pref = ?, updated_at = ? WHERE guest_id = ?",
                                    (type_pref, now, g_id),
                                )
                            else:
                                conn.execute(
                                    "UPDATE guests SET room_pref_mode = '', room_group_id = '', updated_at = ? WHERE guest_id = ?",
                                    (now, g_id),
                                )
                    for og in affected_old_groups:
                        _dissolve_if_singleton(og)
                    return {"status": "ok", "mode": "default", "guest_ids": raw_gids, "room_type_pref": type_pref}

                if mode == "paired":
                    members = list(dict.fromkeys(raw_gids + partner_ids))
                    if len(members) < 2:
                        raise ValueError("绑定同住至少需要选择 2 位人员")
                    # Check existing group / align hotel to first member with assigned_hotel_id
                    old_groups: set[str] = set()
                    target_hid = ""
                    inherited_pref = ""
                    for m_id in members:
                        mrow = conn.execute("SELECT assigned_hotel_id, room_group_id, room_type_pref FROM guests WHERE guest_id = ?", (m_id,)).fetchone()
                        if not mrow:
                            raise ValueError(f"未找到人员 {m_id}")
                        if str(mrow["room_group_id"] or "").strip():
                            old_groups.add(str(mrow["room_group_id"]).strip())
                        if not target_hid and str(mrow["assigned_hotel_id"] or "").strip():
                            target_hid = str(mrow["assigned_hotel_id"]).strip()
                        if not inherited_pref and str(mrow["room_type_pref"] or "").strip():
                            inherited_pref = str(mrow["room_type_pref"]).strip()
                    new_grp_id = f"rg_{uuid.uuid4().hex[:8]}"
                    eff_pref = type_pref if has_type_pref else inherited_pref
                    for m_id in members:
                        conn.execute(
                            "UPDATE guests SET room_pref_mode = 'paired', room_group_id = ?, room_type_pref = ?, assigned_hotel_id = CASE WHEN ? != '' THEN ? ELSE assigned_hotel_id END, updated_at = ? WHERE guest_id = ?",
                            (new_grp_id, eff_pref, target_hid, target_hid, now, m_id),
                        )
                    for og in old_groups:
                        _dissolve_if_singleton(og)
                    warnings: list[str] = []
                    m_ph = ",".join("?" for _ in members)
                    m_set = set(members)
                    m_name_map = {
                        str(r["guest_id"]): str(r["name"] or r["guest_id"])
                        for r in conn.execute(f"SELECT guest_id, name FROM guests WHERE guest_id IN ({m_ph})", tuple(members)).fetchall()
                    }
                    m_stays = [
                        dict(r)
                        for r in conn.execute(
                            f"""
                            SELECT s.stay_id, s.guest_id, s.room_id, s.check_in, s.check_out,
                                   rm.hotel_name, rm.room_no
                            FROM room_stays s
                            JOIN rooms rm ON rm.room_id = s.room_id
                            WHERE s.status != 'cancelled' AND s.guest_id IN ({m_ph})
                            """,
                            tuple(members),
                        ).fetchall()
                    ]
                    seen_out_warn: set[tuple[str, str]] = set()
                    for st_m in m_stays:
                        other_rows = conn.execute(
                            """
                            SELECT s.guest_id, g.name
                            FROM room_stays s
                            LEFT JOIN guests g ON g.guest_id = s.guest_id
                            WHERE s.room_id = ? AND s.status != 'cancelled'
                              AND s.guest_id NOT IN ({m_ph})
                              AND s.check_in < ? AND s.check_out > ?
                            """.format(m_ph=m_ph),
                            (st_m["room_id"], *members, st_m["check_out"], st_m["check_in"]),
                        ).fetchall()
                        if other_rows:
                            wkey = (st_m["guest_id"], st_m["room_id"])
                            if wkey in seen_out_warn:
                                continue
                            seen_out_warn.add(wkey)
                            out_names = sorted({str(orow["name"] or orow["guest_id"]) for orow in other_rows})
                            rno_lbl = f"{st_m.get('hotel_name') or ''} {st_m.get('room_no') or st_m['room_id']}".strip()
                            warnings.append(
                                f"「{m_name_map.get(st_m['guest_id'], st_m['guest_id'])}」目前在 {rno_lbl}"
                                f"（{str(st_m['check_in'])[5:]}~{str(st_m['check_out'])[5:]}）仍与非同住人「{'、'.join(out_names)}」同住，请及时调整房间"
                            )
                    split_labels: set[str] = set()
                    for i_a in range(len(m_stays)):
                        for i_b in range(i_a + 1, len(m_stays)):
                            sa, sb = m_stays[i_a], m_stays[i_b]
                            if sa["guest_id"] == sb["guest_id"] or sa["room_id"] == sb["room_id"]:
                                continue
                            if sa["check_in"] < sb["check_out"] and sa["check_out"] > sb["check_in"]:
                                split_labels.add(f"{m_name_map.get(sa['guest_id'], sa['guest_id'])}在{sa.get('room_no') or sa['room_id']}")
                                split_labels.add(f"{m_name_map.get(sb['guest_id'], sb['guest_id'])}在{sb.get('room_no') or sb['room_id']}")
                    if split_labels:
                        warnings.append(f"同住成员当前分居不同房间（{'、'.join(sorted(split_labels))}），请及时合并至同一房间")
                    return {
                        "status": "ok",
                        "mode": "paired",
                        "room_group_id": new_grp_id,
                        "guest_ids": members,
                        "room_type_pref": eff_pref,
                        "warnings": warnings,
                    }

                # Mode omitted -> only update room_type_pref (propagated to whole group if member is paired)
                if has_type_pref:
                    expanded = set(raw_gids)
                    for g_id in list(expanded):
                        row = conn.execute("SELECT room_group_id FROM guests WHERE guest_id = ?", (g_id,)).fetchone()
                        if row and str(row["room_group_id"] or "").strip():
                            for gm in conn.execute("SELECT guest_id FROM guests WHERE status = 'active' AND room_group_id = ?", (row["room_group_id"],)).fetchall():
                                expanded.add(gm["guest_id"])
                    for g_id in expanded:
                        conn.execute("UPDATE guests SET room_type_pref = ?, updated_at = ? WHERE guest_id = ?", (type_pref, now, g_id))
                    return {"status": "ok", "guest_ids": sorted(expanded), "room_type_pref": type_pref}
                return {"status": "noop"}

            if act == "place_guest":
                gid = str(data.get("guest_id") or "").strip()
                rid = str(data.get("room_id") or "").strip()
                from_day = str(data.get("from_day") or data.get("day") or "").strip()
                if not gid or not rid:
                    raise ValueError("缺少人员或目标房间 ID")
                guests_all = [dict(r) for r in conn.execute("SELECT * FROM guests WHERE status = 'active'").fetchall()]
                trips_all = [dict(r) for r in conn.execute("SELECT * FROM trips").fetchall()]
                rooms_all = [dict(r) for r in conn.execute("SELECT * FROM rooms").fetchall()]
                stays_all = self._ensure_stays_hydrated(conn, guests_all, trips_all, rooms_all, now)
                windows, _ = self._compute_guest_trip_windows(guests_all, trips_all, stays_all)
                g_by_id = {g["guest_id"]: g for g in guests_all}
                target_g = g_by_id.get(gid) or {}
                grp_id = str(target_g.get("room_group_id") or "").strip()
                move_gids = [g["guest_id"] for g in guests_all if grp_id and str(g.get("room_group_id") or "").strip() == grp_id] if grp_id else [gid]
                if gid not in move_gids:
                    move_gids.insert(0, gid)
                closed_set = self._get_closed_days_for_room(conn, rid)
                rm_obj = next((r for r in rooms_all if r["room_id"] == rid), None)
                if not rm_obj:
                    raise ValueError("目标房间不存在")
                # Atomic pre-check for paired group capacity & solo lock before mutating any stay
                if len(move_gids) > 1:
                    max_cap = int(rm_obj["capacity"] or 2) + int(rm_obj.get("extra_cap") or 0)
                    ph_cnt = sum(1 for sl in _normalize_slots(rm_obj["slots_json"]) if sl["type"] == "placeholder")
                    move_set = set(move_gids)
                    other_stays = [s for s in stays_all if s["room_id"] == rid and s["guest_id"] not in move_set]
                    all_ci = min((windows.get(mg) or {}).get("check_in") or date.today().isoformat() for mg in move_gids)
                    all_co = max((windows.get(mg) or {}).get("check_out") or _add_days_iso(date.today().isoformat(), 1) for mg in move_gids)
                    eff_ci = from_day if (_parse_iso_ymd(from_day) and all_ci < from_day < all_co) else all_ci
                    names_s = "、".join((g_by_id.get(mg) or {}).get("name") or mg for mg in move_gids)
                    for d_chk in _iter_iso_dates(eff_ci, all_co):
                        day_others = [s for s in other_stays if s["check_in"] <= d_chk < s["check_out"]]
                        for s_o in day_others:
                            og = g_by_id.get(s_o["guest_id"]) or {}
                            if str(og.get("room_pref_mode") or "").strip() == "solo":
                                raise ValueError(f"房间 {rm_obj.get('room_no') or rid} 在 {d_chk} 已被「{og.get('name') or s_o['guest_id']}」设为单住独享，无法拼入")
                        needed = sum(1 for mg in move_gids if ((windows.get(mg) or {}).get("check_in") or eff_ci) <= d_chk < ((windows.get(mg) or {}).get("check_out") or all_co))
                        remain_beds = max_cap - (len(day_others) + ph_cnt)
                        if needed > remain_beds:
                            raise ValueError(f"同住组（{names_s}）需 {needed} 个床位，房间 {rm_obj.get('room_no') or rid} 在 {d_chk} 仅剩 {max(0, remain_beds)} 床，已拦截防止拆散")
                last_res: dict[str, Any] = {}
                moved_count = 0
                for mg in move_gids:
                    w = windows.get(mg) or {"check_in": date.today().isoformat(), "check_out": _add_days_iso(date.today().isoformat(), 1)}
                    r_one = self._move_guest_stay_from_day(
                        conn, mg, rid, from_day, w["check_in"], w["check_out"], closed_set, now, check_cap=True
                    )
                    if r_one.get("status") != "already_in_room":
                        moved_count += 1
                    last_res = r_one
                if moved_count == 0:
                    return {"status": "already_in_room"}
                pref_val = str(target_g.get("room_type_pref") or "").strip()
                soft_warn = ""
                if pref_val and not _room_matches_pref(str(rm_obj.get("room_type") or ""), pref_val):
                    soft_warn = f"该人员偏好「{pref_val}」，当前排入的是「{rm_obj.get('room_type') or '其他房型'}」（已放行，可按需调整）"
                return {
                    "status": "placed",
                    "room_id": rid,
                    "guest_id": gid,
                    "moved_guest_ids": move_gids,
                    "stay_id": last_res.get("stay_id"),
                    "soft_pref_warning": soft_warn,
                }

            if act == "remove_slot":
                rid = str(data.get("room_id") or "").strip()
                pidx_raw = data.get("placeholder_index")
                idx = int(data.get("slot_index", -1))
                rm = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (rid,)).fetchone()
                if rm:
                    slots = _normalize_slots(rm["slots_json"])
                    if pidx_raw is not None:
                        pidx = int(pidx_raw)
                        ph_positions = [i for i, sl in enumerate(slots) if sl["type"] == "placeholder"]
                        if 0 <= pidx < len(ph_positions):
                            slots.pop(ph_positions[pidx])
                            conn.execute(
                                "UPDATE rooms SET slots_json = ?, updated_at = ? WHERE room_id = ?",
                                (json.dumps(slots, ensure_ascii=False), now, rid),
                            )
                    elif 0 <= idx < len(slots):
                        removed_sl = slots.pop(idx)
                        conn.execute(
                            "UPDATE rooms SET slots_json = ?, updated_at = ? WHERE room_id = ?",
                            (json.dumps(slots, ensure_ascii=False), now, rid),
                        )
                        if removed_sl.get("type") == "guest" and removed_sl.get("guest_id"):
                            closed_set = self._get_closed_days_for_room(conn, rid)
                            for st in conn.execute("SELECT * FROM room_stays WHERE room_id = ? AND guest_id = ?", (rid, removed_sl["guest_id"])).fetchall():
                                kept_closed = [d for d in _iter_iso_dates(st["check_in"], st["check_out"]) if d in closed_set]
                                if not kept_closed:
                                    conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (st["stay_id"],))
                                else:
                                    conn.execute(
                                        "UPDATE room_stays SET check_in = ?, check_out = ?, updated_at = ? WHERE stay_id = ?",
                                        (kept_closed[0], _add_days_iso(kept_closed[-1], 1), now, st["stay_id"]),
                                    )
                            self._sync_room_slots_from_stays(conn, rid, now)
                return {"status": "removed"}

            if act == "remove_guest_from_all":
                gid = str(data.get("guest_id") or "").strip()
                rm_gids = [gid] if gid else []
                if gid and not data.get("single_only"):
                    gr_row = conn.execute("SELECT room_group_id FROM guests WHERE guest_id = ?", (gid,)).fetchone()
                    rg = str(gr_row["room_group_id"] or "").strip() if gr_row else ""
                    if rg:
                        rm_gids = [r["guest_id"] for r in conn.execute("SELECT guest_id FROM guests WHERE status = 'active' AND room_group_id = ?", (rg,)).fetchall()] or [gid]
                touched_rids: set[str] = set()
                ph_rm = ",".join("?" for _ in rm_gids) if rm_gids else "''"
                for st in (conn.execute(f"SELECT * FROM room_stays WHERE guest_id IN ({ph_rm})", tuple(rm_gids)).fetchall() if rm_gids else []):
                    closed_set = self._get_closed_days_for_room(conn, st["room_id"])
                    touched_rids.add(st["room_id"])
                    days_list = _iter_iso_dates(st["check_in"], st["check_out"])
                    kept_closed = [d for d in days_list if d in closed_set]
                    if not kept_closed:
                        conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (st["stay_id"],))
                    else:
                        conn.execute(
                            "UPDATE room_stays SET check_in = ?, check_out = ?, updated_at = ? WHERE stay_id = ?",
                            (kept_closed[0], _add_days_iso(kept_closed[-1], 1), now, st["stay_id"]),
                        )
                rm_gid_set = set(rm_gids)
                for other in conn.execute("SELECT room_id, slots_json FROM rooms").fetchall():
                    oslots = _normalize_slots(other["slots_json"])
                    filtered = [sl for sl in oslots if not (sl["type"] == "guest" and sl["guest_id"] in rm_gid_set)]
                    if len(filtered) != len(oslots):
                        conn.execute(
                            "UPDATE rooms SET slots_json = ?, updated_at = ? WHERE room_id = ?",
                            (json.dumps(filtered, ensure_ascii=False), now, other["room_id"]),
                        )
                for rid in touched_rids:
                    self._sync_room_slots_from_stays(conn, rid, now)
                return {"status": "returned_to_pool"}

            if act == "batch_set_lock":
                rids = [str(x).strip() for x in (data.get("room_ids") or []) if str(x).strip()]
                lock_val = 1 if data.get("locked", True) else 0
                updated = 0
                for rid_item in rids:
                    cur = conn.execute("UPDATE rooms SET locked = ?, updated_at = ? WHERE room_id = ?", (lock_val, now, rid_item))
                    updated += cur.rowcount
                return {"status": "ok", "updated": updated, "locked": bool(lock_val)}

            if act == "batch_checkin":
                rids = [str(x).strip() for x in (data.get("room_ids") or []) if str(x).strip()]
                ci_val = 1 if data.get("checked_in", True) else 0
                day = str(data.get("day") or "").strip()
                if day:
                    for rid_chk in rids:
                        if day in self._get_closed_days_for_room(conn, rid_chk):
                            raise ValueError(f"{day} 已封账锁定，不可修改入住状态")
                updated = 0
                for rid_item in rids:
                    cur = conn.execute("UPDATE rooms SET checked_in = ?, updated_at = ? WHERE room_id = ?", (ci_val, now, rid_item))
                    updated += cur.rowcount
                    if day and _parse_iso_ymd(day):
                        day_stays = conn.execute(
                            "SELECT * FROM room_stays WHERE room_id = ? AND check_in <= ? AND check_out > ?",
                            (rid_item, day, day),
                        ).fetchall()
                        for st in day_stays:
                            try:
                                ci_set = set(json.loads(st["checked_in_days_json"] or "[]"))
                            except Exception:
                                ci_set = set()
                            if ci_val:
                                ci_set.add(day)
                            else:
                                ci_set.discard(day)
                            ci_sorted = sorted(ci_set)
                            conn.execute(
                                "UPDATE room_stays SET checked_in_days_json = ?, status = ?, updated_at = ? WHERE stay_id = ?",
                                (json.dumps(ci_sorted, ensure_ascii=False), "checked_in" if ci_sorted else "planned", now, st["stay_id"]),
                            )
                return {"status": "ok", "updated": updated, "checked_in": bool(ci_val), "day": day}

            if act == "batch_delete":
                rids = [str(x).strip() for x in (data.get("room_ids") or []) if str(x).strip()]
                for rid_item in rids:
                    closed_set = self._get_closed_days_for_room(conn, rid_item)
                    if self._room_has_closed_stay(conn, rid_item, closed_set):
                        rm_hit = conn.execute("SELECT room_no FROM rooms WHERE room_id = ?", (rid_item,)).fetchone()
                        raise ValueError(f"房间 {(rm_hit['room_no'] if rm_hit else rid_item)} 含已封账历史入住记录，无法删除；请先解锁对应日期")
                deleted = 0
                for rid_item in rids:
                    conn.execute("DELETE FROM room_stays WHERE room_id = ?", (rid_item,))
                    cur = conn.execute("DELETE FROM rooms WHERE room_id = ?", (rid_item,))
                    deleted += cur.rowcount
                return {"status": "ok", "deleted": deleted}

            if act == "toggle_lock":
                rid = str(data.get("room_id") or "").strip()
                rm = conn.execute("SELECT locked FROM rooms WHERE room_id = ?", (rid,)).fetchone()
                if rm:
                    nxt = 0 if int(rm["locked"] or 0) else 1
                    conn.execute("UPDATE rooms SET locked = ?, updated_at = ? WHERE room_id = ?", (nxt, now, rid))
                    return {"status": "ok", "locked": bool(nxt)}
                return {"status": "not_found"}

            if act == "toggle_checkin":
                rid = str(data.get("room_id") or "").strip()
                day = str(data.get("day") or "").strip()
                closed_set = self._get_closed_days_for_room(conn, rid)
                if day and day in closed_set:
                    raise ValueError(f"{day} 已封账锁定，不可修改入住状态")
                rm = conn.execute("SELECT checked_in FROM rooms WHERE room_id = ?", (rid,)).fetchone()
                if rm:
                    if day and _parse_iso_ymd(day):
                        day_stays = conn.execute(
                            "SELECT * FROM room_stays WHERE room_id = ? AND check_in <= ? AND check_out > ?",
                            (rid, day, day),
                        ).fetchall()
                        if day_stays:
                            all_checked = all(day in (json.loads(st["checked_in_days_json"] or "[]") or []) for st in day_stays)
                            nxt = 0 if all_checked else 1
                            for st in day_stays:
                                try:
                                    ci_set = set(json.loads(st["checked_in_days_json"] or "[]"))
                                except Exception:
                                    ci_set = set()
                                if nxt:
                                    ci_set.add(day)
                                else:
                                    ci_set.discard(day)
                                ci_sorted = sorted(ci_set)
                                conn.execute(
                                    "UPDATE room_stays SET checked_in_days_json = ?, status = ?, updated_at = ? WHERE stay_id = ?",
                                    (json.dumps(ci_sorted, ensure_ascii=False), "checked_in" if ci_sorted else "planned", now, st["stay_id"]),
                                )
                            conn.execute("UPDATE rooms SET checked_in = ?, updated_at = ? WHERE room_id = ?", (nxt, now, rid))
                            return {"status": "ok", "checked_in": bool(nxt), "day": day}
                    nxt = 0 if int(rm["checked_in"] or 0) else 1
                    conn.execute("UPDATE rooms SET checked_in = ?, updated_at = ? WHERE room_id = ?", (nxt, now, rid))
                    return {"status": "ok", "checked_in": bool(nxt)}
                return {"status": "not_found"}

            if act == "add_placeholder":
                rid = str(data.get("room_id") or "").strip()
                label = str(data.get("label") or "单住占位").strip()
                rm = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (rid,)).fetchone()
                if not rm:
                    raise ValueError("房间不存在")
                slots = _normalize_slots(rm["slots_json"])
                max_cap = int(rm["capacity"]) + int(rm["extra_cap"] or 0)
                ph_cnt = sum(1 for sl in slots if sl["type"] == "placeholder")
                rm_stays = [dict(r) for r in conn.execute("SELECT check_in, check_out FROM room_stays WHERE room_id = ?", (rid,)).fetchall()]
                if rm_stays:
                    all_d = sorted({d for s in rm_stays for d in _iter_iso_dates(s["check_in"], s["check_out"])})
                    peak = max((sum(1 for s in rm_stays if s["check_in"] <= d < s["check_out"]) for d in all_d), default=0)
                    cur_occ = peak + ph_cnt
                else:
                    cur_occ = len(slots)
                if cur_occ >= max_cap:
                    raise ValueError("该房间床位已满，无法再设占位")
                slots.append({"type": "placeholder", "label": label})
                conn.execute(
                    "UPDATE rooms SET slots_json = ?, locked = 1, updated_at = ? WHERE room_id = ?",
                    (json.dumps(slots, ensure_ascii=False), now, rid),
                )
                return {"status": "ok", "locked": True}

            if act == "extra_bed":
                rid = str(data.get("room_id") or "").strip()
                rm = conn.execute("SELECT extra_cap FROM rooms WHERE room_id = ?", (rid,)).fetchone()
                if rm:
                    nxt = int(rm["extra_cap"] or 0) + 1
                    conn.execute("UPDATE rooms SET extra_cap = ?, locked = 1, updated_at = ? WHERE room_id = ?", (nxt, now, rid))
                    return {"status": "ok", "extra_cap": nxt}
                return {"status": "not_found"}

            if act == "reduce_bed":
                rid = str(data.get("room_id") or "").strip()
                rm = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (rid,)).fetchone()
                if rm and int(rm["extra_cap"] or 0) > 0:
                    slots = _normalize_slots(rm["slots_json"])
                    next_max = int(rm["capacity"]) + int(rm["extra_cap"]) - 1
                    ph_cnt = sum(1 for sl in slots if sl["type"] == "placeholder")
                    rm_stays = [dict(r) for r in conn.execute("SELECT check_in, check_out FROM room_stays WHERE room_id = ?", (rid,)).fetchall()]
                    if rm_stays:
                        all_d = sorted({d for s in rm_stays for d in _iter_iso_dates(s["check_in"], s["check_out"])})
                        peak = max((sum(1 for s in rm_stays if s["check_in"] <= d < s["check_out"]) for d in all_d), default=0)
                        cur_occ = peak + ph_cnt
                    else:
                        cur_occ = len(slots)
                    if cur_occ > next_max:
                        raise ValueError("请先移出多余人员或占位再减少床位")
                    new_extra = int(rm["extra_cap"]) - 1
                    conn.execute(
                        "UPDATE rooms SET extra_cap = ?, updated_at = ? WHERE room_id = ?",
                        (new_extra, now, rid),
                    )
                    return {"status": "ok", "room_no": rm["room_no"] or rid, "max_cap": next_max, "extra_cap": new_extra}
                return {"status": "noop"}

            if act == "rename_room":
                rid = str(data.get("room_id") or "").strip()
                rno = str(data.get("room_no") or "").strip()
                if rid and rno:
                    conn.execute("UPDATE rooms SET room_no = ?, updated_at = ? WHERE room_id = ?", (rno, now, rid))
                return {"status": "ok"}

            if act == "add_one_room":
                hid = str(data.get("hotel_id") or "").strip()
                rtid = str(data.get("room_type_id") or "").strip()
                hname = str(data.get("hotel_name") or "").strip()
                rtname = str(data.get("room_type") or "标间").strip()
                cap = max(1, int(data.get("capacity") or 2))
                uprice = max(0.0, float(data.get("unit_price") or 0))
                cnt = conn.execute(
                    "SELECT COUNT(*) FROM rooms WHERE hotel_id = ? AND room_type_id = ?",
                    (hid, rtid),
                ).fetchone()[0]
                rid = f"{rtid}_r_{uuid.uuid4().hex[:6]}"
                rno = f"{rtname[:1]}{cnt + 1}"
                conn.execute(
                    """
                    INSERT INTO rooms(
                        room_id, hotel_id, room_type_id, hotel_name, room_type, room_no,
                        capacity, extra_cap, locked, checked_in, unit_price, slots_json,
                        review_state, source_note, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, 0, ?, '[]', 'confirmed', '新增房间', ?)
                    """,
                    (rid, hid, rtid, hname, rtname, rno, cap, uprice, now),
                )
                return {"status": "ok", "room_id": rid}

            if act == "delete_room":
                rid = str(data.get("room_id") or "").strip()
                closed_set = self._get_closed_days_for_room(conn, rid)
                if self._room_has_closed_stay(conn, rid, closed_set):
                    rm_hit = conn.execute("SELECT room_no FROM rooms WHERE room_id = ?", (rid,)).fetchone()
                    raise ValueError(f"房间 {(rm_hit['room_no'] if rm_hit else rid)} 含已封账历史入住记录，无法删除；请先解锁对应日期")
                conn.execute("DELETE FROM room_stays WHERE room_id = ?", (rid,))
                conn.execute("DELETE FROM rooms WHERE room_id = ?", (rid,))
                return {"status": "deleted"}

            if act == "clear_unlocked":
                hid = str(data.get("hotel_id") or "").strip()
                day = str(data.get("day") or "").strip()
                closed_set = self._get_closed_days_for_hotel(conn, hid)
                if day and day in closed_set:
                    raise ValueError(f"{day} 已封账锁定，不可清空；请先解锁重审")
                guests_all = [dict(r) for r in conn.execute("SELECT * FROM guests WHERE status = 'active'").fetchall()]
                trips_all = [dict(r) for r in conn.execute("SELECT * FROM trips").fetchall()]
                rooms_all = [dict(r) for r in conn.execute("SELECT * FROM rooms").fetchall()]
                self._ensure_stays_hydrated(conn, guests_all, trips_all, rooms_all, now)
                if hid:
                    rows_rm = conn.execute("SELECT room_id, slots_json FROM rooms WHERE hotel_id = ? AND COALESCE(locked, 0) = 0", (hid,)).fetchall()
                else:
                    rows_rm = conn.execute("SELECT room_id, slots_json FROM rooms WHERE COALESCE(locked, 0) = 0").fetchall()
                cleared = 0
                for r in rows_rm:
                    rid = r["room_id"]
                    room_changed = False
                    if day and _parse_iso_ymd(day):
                        next_d = _add_days_iso(day, 1)
                        day_stays = conn.execute(
                            "SELECT * FROM room_stays WHERE room_id = ? AND check_in <= ? AND check_out > ?",
                            (rid, day, day),
                        ).fetchall()
                        for st in day_stays:
                            room_changed = True
                            ci, co = st["check_in"], st["check_out"]
                            try:
                                ci_days = [d for d in (json.loads(st["checked_in_days_json"] or "[]") or []) if d != day]
                            except Exception:
                                ci_days = []
                            if ci == day and co == next_d:
                                conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (st["stay_id"],))
                            elif ci == day:
                                conn.execute(
                                    "UPDATE room_stays SET check_in = ?, checked_in_days_json = ?, updated_at = ? WHERE stay_id = ?",
                                    (next_d, json.dumps([d for d in ci_days if d >= next_d], ensure_ascii=False), now, st["stay_id"]),
                                )
                            elif co == next_d:
                                conn.execute(
                                    "UPDATE room_stays SET check_out = ?, checked_in_days_json = ?, updated_at = ? WHERE stay_id = ?",
                                    (day, json.dumps([d for d in ci_days if d < day], ensure_ascii=False), now, st["stay_id"]),
                                )
                            else:
                                # Split middle day out: keep [ci, day) and [next_d, co)
                                conn.execute(
                                    "UPDATE room_stays SET check_out = ?, checked_in_days_json = ?, updated_at = ? WHERE stay_id = ?",
                                    (day, json.dumps([d for d in ci_days if d < day], ensure_ascii=False), now, st["stay_id"]),
                                )
                                new_sid = f"stay_{rid}_{st['guest_id']}_{uuid.uuid4().hex[:6]}"
                                conn.execute(
                                    """
                                    INSERT INTO room_stays(
                                        stay_id, guest_id, room_id, check_in, check_out,
                                        checked_in_days_json, status, switched_from, switched_to, note, updated_at
                                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                    """,
                                    (
                                        new_sid, st["guest_id"], rid, next_d, co,
                                        json.dumps([d for d in ci_days if d >= next_d], ensure_ascii=False),
                                        st["status"] or "planned",
                                        st["switched_from"] or "", st["switched_to"] or "", st["note"] or "", now,
                                    ),
                                )
                        old_slots = _normalize_slots(r["slots_json"])
                        if any(sl["type"] == "placeholder" for sl in old_slots):
                            room_changed = True
                            conn.execute("UPDATE rooms SET slots_json = '[]', updated_at = ? WHERE room_id = ?", (now, rid))
                        if room_changed:
                            self._sync_room_slots_from_stays(conn, rid, now)
                            cleared += 1
                    else:
                        rm_stays = conn.execute("SELECT * FROM room_stays WHERE room_id = ?", (rid,)).fetchall()
                        for st in rm_stays:
                            days_list = _iter_iso_dates(st["check_in"], st["check_out"])
                            kept_closed = [d for d in days_list if d in closed_set]
                            if len(kept_closed) < len(days_list):
                                room_changed = True
                                if not kept_closed:
                                    conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (st["stay_id"],))
                                else:
                                    conn.execute(
                                        "UPDATE room_stays SET check_in = ?, check_out = ?, updated_at = ? WHERE stay_id = ?",
                                        (kept_closed[0], _add_days_iso(kept_closed[-1], 1), now, st["stay_id"]),
                                    )
                        if _normalize_slots(r["slots_json"]):
                            room_changed = True
                            conn.execute("UPDATE rooms SET slots_json = '[]', checked_in = 0, updated_at = ? WHERE room_id = ?", (now, rid))
                        if room_changed:
                            self._sync_room_slots_from_stays(conn, rid, now)
                            cleared += 1
                return {"status": "ok", "cleared": cleared, "day": day}

            if act == "assign_guests_hotel":
                hid = str(data.get("hotel_id") or "").strip()
                gids_raw = [str(x).strip() for x in (data.get("guest_ids") or []) if str(x).strip()]
                if not gids_raw:
                    return {"status": "ok", "updated": 0}
                # Automatically include paired room_group_id teammates so bound pairs never split across hotels
                gids_set: list[str] = list(dict.fromkeys(gids_raw))
                for gid_chk in list(gids_set):
                    gr_r = conn.execute("SELECT room_group_id FROM guests WHERE guest_id = ?", (gid_chk,)).fetchone()
                    rg = str(gr_r["room_group_id"] or "").strip() if gr_r else ""
                    if rg:
                        for gm in conn.execute("SELECT guest_id FROM guests WHERE status = 'active' AND room_group_id = ?", (rg,)).fetchall():
                            if gm["guest_id"] not in gids_set:
                                gids_set.append(gm["guest_id"])
                gids = gids_set
                all_rms = {r["room_id"]: dict(r) for r in conn.execute("SELECT room_id, hotel_id FROM rooms").fetchall()}
                touched_rids: set[str] = set()
                for gid_a in gids:
                    kept_until = ""
                    for st_a in conn.execute("SELECT * FROM room_stays WHERE guest_id = ?", (gid_a,)).fetchall():
                        rm_a = all_rms.get(st_a["room_id"]) or {}
                        rm_hid = str(rm_a.get("hotel_id") or "").strip()
                        if rm_hid and (not hid or rm_hid != hid):
                            rm_closed = self._get_closed_days_for_hotel(conn, rm_hid)
                            st_days = _iter_iso_dates(st_a["check_in"], st_a["check_out"])
                            kept_c = [d for d in st_days if d in rm_closed]
                            touched_rids.add(st_a["room_id"])
                            if not kept_c:
                                conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (st_a["stay_id"],))
                            else:
                                next_d = _add_days_iso(kept_c[-1], 1)
                                if not kept_until or next_d > kept_until:
                                    kept_until = next_d
                                conn.execute(
                                    "UPDATE room_stays SET check_out = ?, updated_at = ? WHERE stay_id = ?",
                                    (next_d, now, st_a["stay_id"]),
                                )
                    conn.execute(
                        "UPDATE guests SET assigned_hotel_id = ?, assigned_hotel_from = ?, updated_at = ? WHERE guest_id = ?",
                        (hid, kept_until, now, gid_a),
                    )
                for rid_t in touched_rids:
                    self._sync_room_slots_from_stays(conn, rid_t, now)
                return {"status": "ok", "updated": len(gids), "hotel_id": hid}

            if act == "transfer_guest_hotel":
                gid_t = str(data.get("guest_id") or "").strip()
                target_hid = str(data.get("hotel_id") or "").strip()
                from_day = str(data.get("from_day") or "").strip()
                if not gid_t:
                    raise ValueError("缺少 guest_id")
                global_closed_t, by_hotel_closed_t = self._get_all_closed_days_by_room(conn)
                all_rooms = [dict(r) for r in conn.execute("SELECT * FROM rooms ORDER BY rowid").fetchall()]
                rm_by_id = {r["room_id"]: r for r in all_rooms}
                # Resolve target hotel name for switched_to label
                target_hname = ""
                cfg_row = conn.execute("SELECT value FROM meta WHERE key = 'hotels_config'").fetchone()
                if cfg_row and cfg_row["value"]:
                    try:
                        for hc in json.loads(cfg_row["value"]):
                            if str(hc.get("id") or "") == target_hid:
                                target_hname = str(hc.get("name") or "").strip()
                                break
                    except Exception:
                        pass
                if not target_hname:
                    for rm_x in all_rooms:
                        if str(rm_x.get("hotel_id") or "") == target_hid:
                            target_hname = str(rm_x.get("hotel_name") or "").strip()
                            break

                # Expand bound room_group_id teammates so paired guests transfer together
                transfer_gids = [gid_t]
                g_row_t = conn.execute("SELECT room_group_id FROM guests WHERE guest_id = ?", (gid_t,)).fetchone()
                grp_t = str((g_row_t["room_group_id"] if g_row_t else "") or "").strip()
                if grp_t:
                    tm_rows = conn.execute(
                        "SELECT guest_id FROM guests WHERE room_group_id = ? AND status = 'active'",
                        (grp_t,),
                    ).fetchall()
                    for tr in tm_rows:
                        tgid = str(tr["guest_id"] or "").strip()
                        if tgid and tgid not in transfer_gids:
                            transfer_gids.append(tgid)

                ph_t = ",".join("?" for _ in transfer_gids)
                g_stays = [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT * FROM room_stays WHERE guest_id IN ({ph_t}) ORDER BY check_in, rowid",
                        tuple(transfer_gids),
                    ).fetchall()
                ]
                eff_day = from_day if (from_day and _parse_iso_ymd(from_day)) else ""
                affected_stays = []
                for st in g_stays:
                    st_rm = rm_by_id.get(st["room_id"]) or {}
                    st_hid = str(st_rm.get("hotel_id") or "")
                    if target_hid and st_hid == target_hid:
                        continue
                    if not eff_day or st["check_out"] > eff_day:
                        affected_stays.append(st)

                # Guard: cannot cut/delete stays on sealed days
                if affected_stays:
                    for st in affected_stays:
                        st_rm_t = rm_by_id.get(st["room_id"]) or {}
                        st_hid_t = str(st_rm_t.get("hotel_id") or "")
                        st_closed_t = global_closed_t | by_hotel_closed_t.get(st_hid_t, set())
                        cut_start = max(st["check_in"], eff_day) if eff_day else st["check_in"]
                        for d_chk in _iter_iso_dates(cut_start, st["check_out"]):
                            if d_chk in st_closed_t:
                                raise ValueError(f"{d_chk} 已封账锁定，无法从该日起换店；请切到次日再换店或先解锁")

                touched_rids: set[str] = set()
                cut_count = 0
                has_prior_by_gid: dict[str, bool] = {}
                for st_p in g_stays:
                    st_p_hid = str((rm_by_id.get(st_p["room_id"]) or {}).get("hotel_id") or "")
                    if target_hid and st_p_hid != target_hid and eff_day and st_p["check_in"] < eff_day:
                        has_prior_by_gid[st_p["guest_id"]] = True
                for st in affected_stays:
                    touched_rids.add(st["room_id"])
                    if eff_day and st["check_in"] < eff_day < st["check_out"]:
                        try:
                            old_ci = json.loads(st.get("checked_in_days_json") or "[]")
                        except Exception:
                            old_ci = []
                        kept_ci = [d for d in old_ci if d < eff_day]
                        conn.execute(
                            "UPDATE room_stays SET check_out = ?, checked_in_days_json = ?, switched_to = ?, updated_at = ? WHERE stay_id = ?",
                            (eff_day, json.dumps(kept_ci, ensure_ascii=False), target_hname or target_hid, now, st["stay_id"]),
                        )
                        cut_count += 1
                    else:
                        conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (st["stay_id"],))
                        cut_count += 1

                for rid_t in touched_rids:
                    self._sync_room_slots_from_stays(conn, rid_t, now)
                for tgid in transfer_gids:
                    switch_from_val = eff_day if (eff_day and has_prior_by_gid.get(tgid)) else ""
                    conn.execute(
                        "UPDATE guests SET assigned_hotel_id = ?, assigned_hotel_from = ?, updated_at = ? WHERE guest_id = ?",
                        (target_hid, switch_from_val, now, tgid),
                    )
                return {
                    "status": "ok",
                    "guest_id": gid_t,
                    "moved_guest_ids": transfer_gids,
                    "hotel_id": target_hid,
                    "hotel_name": target_hname,
                    "mode": "transfer" if cut_count > 0 else "assign",
                    "from_day": eff_day,
                    "cut_stays": cut_count,
                }

            if act == "rough_assign":
                hid = str(data.get("hotel_id") or "").strip()
                day_filter = str(data.get("day") or "").strip()
                scope_gids = {str(x).strip() for x in (data.get("guest_ids") or []) if str(x).strip()}
                closed_set = self._get_closed_days_for_hotel(conn, hid)
                if day_filter and day_filter in closed_set:
                    raise ValueError(f"{day_filter} 已封账锁定，不可粗排；请先解锁重审")

                # Respect target hotel's configured active date window (if any)
                h_active_from = ""
                h_active_to = ""
                h_cfg_name = ""
                if hid:
                    cfg_row = conn.execute("SELECT value FROM meta WHERE key = 'hotels_config'").fetchone()
                    if cfg_row and cfg_row["value"]:
                        try:
                            for hc in json.loads(cfg_row["value"]):
                                if hc.get("id") == hid:
                                    h_active_from = str(hc.get("active_from") or "").strip()
                                    h_active_to = str(hc.get("active_to") or "").strip()
                                    h_cfg_name = str(hc.get("name") or "").strip()
                                    break
                        except Exception:
                            pass
                if day_filter and _parse_iso_ymd(day_filter):
                    if (h_active_from and day_filter < h_active_from) or (h_active_to and day_filter > h_active_to):
                        raise ValueError(f"{day_filter} 不在「{h_cfg_name or '当前酒店'}」的启用日期范围内，已跳过粗排")

                guests = [dict(r) for r in conn.execute("SELECT * FROM guests WHERE status = 'active' AND COALESCE(attendance_status, 'confirmed') != 'cancelled'").fetchall()]
                trips_all = [dict(r) for r in conn.execute("SELECT * FROM trips").fetchall()]
                all_rooms = [dict(r) for r in conn.execute("SELECT * FROM rooms ORDER BY rowid").fetchall()]
                stays_all = self._ensure_stays_hydrated(conn, guests, trips_all, all_rooms, now)
                windows, _ = self._compute_guest_trip_windows(guests, trips_all, stays_all)
                g_map = {g["guest_id"]: g for g in guests}

                # Expand scope_gids with all active teammates sharing the same room_group_id so bound pairs are never split
                all_group_members: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for g in guests:
                    rg_all = str(g.get("room_group_id") or "").strip()
                    if rg_all:
                        all_group_members[rg_all].append(g)
                if scope_gids:
                    scope_rgs = {
                        str((g_map.get(gid_s) or {}).get("room_group_id") or "").strip()
                        for gid_s in scope_gids
                    }
                    scope_rgs.discard("")
                    for rg_s in scope_rgs:
                        for mate in all_group_members.get(rg_s, []):
                            scope_gids.add(mate["guest_id"])

                stays_by_guest: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for st in stays_all:
                    stays_by_guest[st["guest_id"]].append(st)

                # Compute each candidate's unscheduled unclosed interval [ci, co)
                cand_intervals: dict[str, tuple[str, str]] = {}
                unassigned: list[dict[str, Any]] = []
                for g in guests:
                    gid = g["guest_id"]
                    if scope_gids and gid not in scope_gids:
                        continue
                    w = windows.get(gid) or {"check_in": date.today().isoformat(), "check_out": _add_days_iso(date.today().isoformat(), 1)}
                    g_stays = stays_by_guest.get(gid) or []
                    g_from_r = str(g.get("assigned_hotel_from") or "").strip()
                    if day_filter and _parse_iso_ymd(day_filter):
                        if not (w["check_in"] <= day_filter < w["check_out"]):
                            continue
                        if g_from_r and day_filter < g_from_r:
                            continue
                        if any(st["check_in"] <= day_filter < st["check_out"] for st in g_stays):
                            continue
                    # Determine contiguous unclosed, uncovered segment (preferring from day_filter if earlier days are closed/covered)
                    trip_days = _iter_iso_dates(w["check_in"], w["check_out"])
                    covered_days = {
                        d
                        for st in g_stays
                        for d in _iter_iso_dates(st["check_in"], st["check_out"])
                    }
                    open_days = [
                        d for d in trip_days
                        if d not in closed_set
                        and d not in covered_days
                        and (not g_from_r or d >= g_from_r)
                        and (not h_active_from or d >= h_active_from)
                        and (not h_active_to or d <= h_active_to)
                    ]
                    if not open_days:
                        continue
                    # Take the contiguous block containing day_filter (if specified), else first contiguous block
                    blocks: list[list[str]] = []
                    for d in open_days:
                        if not blocks or _add_days_iso(blocks[-1][-1], 1) != d:
                            blocks.append([d])
                        else:
                            blocks[-1].append(d)
                    chosen_block = next((b for b in blocks if day_filter and day_filter in b), blocks[0])
                    cand_intervals[gid] = (chosen_block[0], _add_days_iso(chosen_block[-1], 1))
                    unassigned.append(g)

                if not unassigned:
                    return {"status": "ok", "placed": 0}

                def _is_hotel_match(rm: dict[str, Any]) -> bool:
                    if not hid:
                        return True
                    if rm.get("hotel_id"):
                        return rm["hotel_id"] == hid
                    return hid == f"legacy_{rm.get('hotel_name') or '主酒店'}"

                target_rooms: list[dict[str, Any]] = []
                # Track per-room intervals: list of (check_in, check_out, gender, dept, is_staff, exclusive_lock, room_group_id)
                room_occ: dict[str, list[tuple[str, str, str, str, int, bool, str]]] = {}
                stays_by_room: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for st in stays_all:
                    stays_by_room[st["room_id"]].append(st)

                for rm in all_rooms:
                    if not _is_hotel_match(rm) or int(rm.get("locked") or 0):
                        continue
                    sls = _normalize_slots(rm["slots_json"])
                    if any(sl["type"] == "placeholder" for sl in sls):
                        continue
                    target_rooms.append(rm)
                    occ_list: list[tuple[str, str, str, str, int, bool, str]] = []
                    for st in stays_by_room.get(rm["room_id"], []):
                        og = g_map.get(st["guest_id"]) or {}
                        og_rg = str(og.get("room_group_id") or "").strip()
                        excl = str(og.get("room_pref_mode") or "").strip() == "solo" or bool(og_rg)
                        occ_list.append((
                            st["check_in"],
                            st["check_out"],
                            _norm_gender_bucket(og.get("gender")),
                            str(og.get("dept") or ""),
                            int(og.get("is_staff") or 0),
                            excl,
                            og_rg,
                        ))
                    room_occ[rm["room_id"]] = occ_list

                def _can_fit_interval(
                    rm: dict[str, Any],
                    ci: str,
                    co: str,
                    sex: str,
                    *,
                    allow_any_gender: bool = False,
                    require_empty: bool = False,
                    allow_group_id: str = "",
                ) -> tuple[bool, int, set[str], set[int]]:
                    max_cap = int(rm["capacity"] or 2) + int(rm.get("extra_cap") or 0)
                    occs = room_occ[rm["room_id"]]
                    max_overlap = 0
                    ov_depts: set[str] = set()
                    ov_staffs: set[int] = set()
                    for d in _iter_iso_dates(ci, co):
                        day_hits = [o for o in occs if o[0] <= d < o[1]]
                        if require_empty and day_hits:
                            return (False, 0, set(), set())
                        if allow_group_id:
                            if any(o[6] != allow_group_id for o in day_hits):
                                return (False, 0, set(), set())
                        else:
                            if any(o[5] for o in day_hits):
                                return (False, 0, set(), set())
                        if len(day_hits) >= max_cap:
                            return (False, 0, set(), set())
                        if not allow_any_gender and any(o[2] != sex for o in day_hits):
                            return (False, 0, set(), set())
                        if len(day_hits) > max_overlap:
                            max_overlap = len(day_hits)
                        for o in day_hits:
                            ov_depts.add(o[3])
                            ov_staffs.add(o[4])
                    return (True, max_overlap, ov_depts, ov_staffs)

                placed = 0
                touched_rids: set[str] = set()

                def _assign_guest_to_room(g_obj: dict[str, Any], rm_obj: dict[str, Any]) -> None:
                    nonlocal placed
                    gid_x = g_obj["guest_id"]
                    ci_x, co_x = cand_intervals[gid_x]
                    rid_x = rm_obj["room_id"]
                    sid_x = f"stay_{rid_x}_{gid_x}_{uuid.uuid4().hex[:6]}"
                    conn.execute(
                        "INSERT INTO room_stays(stay_id, guest_id, room_id, check_in, check_out, checked_in_days_json, status, switched_from, switched_to, note, updated_at) VALUES (?, ?, ?, ?, ?, '[]', 'planned', '', '', '', ?)",
                        (sid_x, gid_x, rid_x, ci_x, co_x, now),
                    )
                    rg_x = str(g_obj.get("room_group_id") or "").strip()
                    excl_x = str(g_obj.get("room_pref_mode") or "").strip() == "solo" or bool(rg_x)
                    room_occ[rid_x].append((
                        ci_x, co_x,
                        _norm_gender_bucket(g_obj.get("gender")),
                        str(g_obj.get("dept") or ""),
                        int(g_obj.get("is_staff") or 0),
                        excl_x,
                        rg_x,
                    ))
                    stays_by_guest[gid_x].append({
                        "stay_id": sid_x,
                        "guest_id": gid_x,
                        "room_id": rid_x,
                        "check_in": ci_x,
                        "check_out": co_x,
                    })
                    if hid and not str(g_obj.get("assigned_hotel_id") or "").strip():
                        conn.execute("UPDATE guests SET assigned_hotel_id = ?, updated_at = ? WHERE guest_id = ?", (hid, now, gid_x))
                        g_obj["assigned_hotel_id"] = hid
                    touched_rids.add(rid_x)
                    placed += 1

                remaining = list(unassigned)
                continued = 0
                target_rm_by_id = {rm["room_id"]: rm for rm in target_rooms}

                # Step 0 (P1): Inherit exact same room from adjacent stay (check_out == ci preferred, else check_in == co)
                for g in list(remaining):
                    gid_c = g["guest_id"]
                    ci_c, co_c = cand_intervals[gid_c]
                    g_sex = _norm_gender_bucket(g.get("gender"))
                    g_rg = str(g.get("room_group_id") or "").strip()
                    g_st_list = stays_by_guest.get(gid_c) or []
                    adj_rids: list[str] = []
                    for st_adj in g_st_list:
                        if st_adj["room_id"] in target_rm_by_id and st_adj["check_out"] == ci_c:
                            adj_rids.append(st_adj["room_id"])
                    for st_adj in g_st_list:
                        if st_adj["room_id"] in target_rm_by_id and st_adj["check_in"] == co_c and st_adj["room_id"] not in adj_rids:
                            adj_rids.append(st_adj["room_id"])
                    for adj_rid in adj_rids:
                        rm_adj = target_rm_by_id[adj_rid]
                        ok_adj, _, _, _ = _can_fit_interval(
                            rm_adj, ci_c, co_c, g_sex,
                            allow_any_gender=bool(g_rg),
                            allow_group_id=g_rg,
                        )
                        if ok_adj:
                            _assign_guest_to_room(g, rm_adj)
                            self._merge_adjacent_stays(conn, gid_c, now)
                            remaining.remove(g)
                            continued += 1
                            break

                # Step 0.5: Pre-bound paired groups (同住) — highest priority, ignore gender, match room_type_pref first.
                # Works whether all members are pending together, a teammate is already seated, or arrival days are staggered.
                bound_groups_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for g in list(remaining):
                    rg = str(g.get("room_group_id") or "").strip()
                    if rg:
                        bound_groups_map[rg].append(g)

                def _group_pref(rg_key: str, fallback_members: list[dict[str, Any]]) -> str:
                    for m in (all_group_members.get(rg_key) or fallback_members):
                        pf = str(m.get("room_type_pref") or "").strip()
                        if pf:
                            return pf
                    return ""

                for rg, grp_members in sorted(
                    bound_groups_map.items(),
                    key=lambda kv: (0 if _group_pref(kv[0], kv[1]) else 1, kv[0]),
                ):
                    full_members = all_group_members.get(rg) or grp_members
                    full_size = max(len(full_members), len(grp_members))
                    pref_g = _group_pref(rg, grp_members)

                    # 0.5a: Prefer joining an existing room already occupied by any bound teammate in this group
                    mate_rids: list[str] = []
                    for fm in full_members:
                        for st_m in stays_by_guest.get(fm["guest_id"], []):
                            rid_m = st_m["room_id"]
                            if rid_m in target_rm_by_id and rid_m not in mate_rids:
                                mate_rids.append(rid_m)
                    joined_rm = None
                    for m_rid in mate_rids:
                        rm_m = target_rm_by_id[m_rid]
                        max_cap_m = int(rm_m["capacity"] or 2) + int(rm_m.get("extra_cap") or 0)
                        if max_cap_m < full_size:
                            continue
                        # Verify all pending members can fit into rm_m together without exceeding capacity or mixing strangers
                        sim_ok = True
                        temp_added: list[tuple[str, str, str, str, int, bool, str]] = []
                        for m in grp_members:
                            ci_m, co_m = cand_intervals[m["guest_id"]]
                            ok_m, _, _, _ = _can_fit_interval(rm_m, ci_m, co_m, "", allow_any_gender=True, allow_group_id=rg)
                            if not ok_m:
                                sim_ok = False
                                break
                            ent = (ci_m, co_m, _norm_gender_bucket(m.get("gender")), str(m.get("dept") or ""), int(m.get("is_staff") or 0), True, rg)
                            room_occ[m_rid].append(ent)
                            temp_added.append(ent)
                        for ent in temp_added:
                            room_occ[m_rid].remove(ent)
                        if sim_ok:
                            joined_rm = rm_m
                            break
                    if joined_rm is not None:
                        for m in grp_members:
                            _assign_guest_to_room(m, joined_rm)
                            if m in remaining:
                                remaining.remove(m)
                        continue

                    # 0.5b: Otherwise allocate a dedicated empty room sized for the full bound group (strictly matching pref_g if set)
                    ci_all = min(cand_intervals[m["guest_id"]][0] for m in grp_members)
                    co_all = max(cand_intervals[m["guest_id"]][1] for m in grp_members)
                    cand_rms = [
                        rm for rm in target_rooms
                        if (int(rm["capacity"] or 2) + int(rm.get("extra_cap") or 0)) >= full_size
                        and (not pref_g or _room_matches_pref(str(rm.get("room_type") or ""), pref_g))
                    ]
                    cand_rms.sort(key=lambda rm: str(rm.get("room_no") or ""))
                    hit_rm = None
                    for rm in cand_rms:
                        ok_g, ov_g, _, _ = _can_fit_interval(rm, ci_all, co_all, "", allow_any_gender=True, require_empty=True)
                        if ok_g and ov_g == 0:
                            hit_rm = rm
                            break
                    if hit_rm:
                        for m in grp_members:
                            _assign_guest_to_room(m, hit_rm)
                            if m in remaining:
                                remaining.remove(m)

                # Step 0.6: Pre-bound solo guests (必须单住) — empty room only, strictly matching room_type_pref if set
                solo_cands = [g for g in list(remaining) if str(g.get("room_pref_mode") or "").strip() == "solo"]
                solo_cands.sort(key=lambda g: (0 if str(g.get("room_type_pref") or "").strip() else 1, cand_intervals[g["guest_id"]][0], g.get("name") or ""))
                for g_solo in solo_cands:
                    ci_s, co_s = cand_intervals[g_solo["guest_id"]]
                    pref_s = str(g_solo.get("room_type_pref") or "").strip()
                    cand_rms = [
                        rm for rm in target_rooms
                        if not pref_s or _room_matches_pref(str(rm.get("room_type") or ""), pref_s)
                    ]
                    cand_rms.sort(key=lambda rm: (
                        0 if int(rm["capacity"] or 2) == 1 else 1,
                        str(rm.get("room_no") or ""),
                    ))
                    for rm in cand_rms:
                        ok_s, ov_s, _, _ = _can_fit_interval(rm, ci_s, co_s, _norm_gender_bucket(g_solo.get("gender")), require_empty=True)
                        if ok_s and ov_s == 0:
                            _assign_guest_to_room(g_solo, rm)
                            if g_solo in remaining:
                                remaining.remove(g_solo)
                            break

                # Step 0.7: Guests with explicit room_type_pref (e.g. 大床 / 套房 / 标间 / custom room type) without solo/paired
                # Strictly match their requested room type; never overflow them into a mismatched room type (e.g. 大床 -> 标间).
                typed_cands = [
                    g for g in list(remaining)
                    if str(g.get("room_pref_mode") or "").strip() != "solo"
                    and not str(g.get("room_group_id") or "").strip()
                    and str(g.get("room_type_pref") or "").strip()
                ]
                typed_cands.sort(key=lambda g: (cand_intervals[g["guest_id"]][0], g.get("dept") or "", g.get("name") or ""))
                for g_typed in typed_cands:
                    if g_typed not in remaining:
                        continue
                    pref_t = str(g_typed.get("room_type_pref") or "").strip()
                    ci_t, co_t = cand_intervals[g_typed["guest_id"]]
                    sex_t = _norm_gender_bucket(g_typed.get("gender"))
                    matched_rms = [
                        rm for rm in target_rooms
                        if _room_matches_pref(str(rm.get("room_type") or ""), pref_t)
                    ]
                    if not matched_rms:
                        continue
                    is_single_bed_pref = pref_t in ("大床", "套房") or any(k in pref_t.lower() for k in ("大床", "king", "queen", "单间", "单人", "套", "suite"))
                    chosen_rm = None
                    if not is_single_bed_pref:
                        # Twin/shared room-type preference: try topping up same-gender partially occupied matching room first
                        for rm in matched_rms:
                            max_cap_t = int(rm["capacity"] or 2) + int(rm.get("extra_cap") or 0)
                            if max_cap_t < 2 or not room_occ[rm["room_id"]]:
                                continue
                            ok_t, ov_t, _, _ = _can_fit_interval(rm, ci_t, co_t, sex_t)
                            if ok_t and ov_t > 0:
                                chosen_rm = rm
                                break
                    if chosen_rm is None:
                        ordered_rms = sorted(
                            matched_rms,
                            key=lambda rm: (
                                0 if (is_single_bed_pref and int(rm["capacity"] or 2) == 1) else 1,
                                str(rm.get("room_no") or ""),
                            ),
                        )
                        for rm in ordered_rms:
                            ok_t, ov_t, _, _ = _can_fit_interval(rm, ci_t, co_t, sex_t, require_empty=True)
                            if ok_t and ov_t == 0:
                                chosen_rm = rm
                                break
                    if chosen_rm is not None:
                        _assign_guest_to_room(g_typed, chosen_rm)
                        if g_typed in remaining:
                            remaining.remove(g_typed)

                # Remove any unplaced solo/paired/explicit-room-type guests from normal gender-pooling
                # so they are NEVER mixed with strangers or overflowed into a mismatched room type.
                remaining = [
                    g for g in remaining
                    if str(g.get("room_pref_mode") or "").strip() != "solo"
                    and not str(g.get("room_group_id") or "").strip()
                    and not str(g.get("room_type_pref") or "").strip()
                ]

                # Step 1: Top up partially-occupied rooms (overlapping interval, same gender)
                for rm in target_rooms:
                    max_cap = int(rm["capacity"] or 2) + int(rm.get("extra_cap") or 0)
                    if max_cap < 2 or not room_occ[rm["room_id"]]:
                        continue
                    while True:
                        scored_cands = []
                        for g in remaining:
                            g_sex = _norm_gender_bucket(g.get("gender"))
                            ci_g, co_g = cand_intervals[g["guest_id"]]
                            ok, ov_cnt, ov_depts, ov_staffs = _can_fit_interval(rm, ci_g, co_g, g_sex)
                            if ok and ov_cnt > 0:
                                g_dept = str(g.get("dept") or "")
                                g_staff = int(g.get("is_staff") or 0)
                                pri = (
                                    0 if (g_dept in ov_depts and g_staff in ov_staffs) else
                                    1 if (g_dept in ov_depts) else
                                    2 if (g_staff in ov_staffs) else 3,
                                    g_dept,
                                    g.get("name") or "",
                                )
                                scored_cands.append((pri, g))
                        if not scored_cands:
                            break
                        scored_cands.sort(key=lambda x: x[0])
                        pick = scored_cands[0][1]
                        _assign_guest_to_room(pick, rm)
                        remaining.remove(pick)

                # Step 2: Strict gender -> dept -> (client+client / staff+staff) -> dept mix -> cross-dept mix
                def _build_gender_groups(pool: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
                    by_dept_role: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
                    depts_set: set[str] = set()
                    for g in sorted(pool, key=lambda x: (cand_intervals[x["guest_id"]][0], x.get("dept") or "", int(x.get("is_staff") or 0), x.get("name") or "")):
                        dp = g.get("dept") or ""
                        depts_set.add(dp)
                        by_dept_role[(dp, int(g.get("is_staff") or 0))].append(g)

                    pairs: list[list[dict[str, Any]]] = []
                    cross_dept_singles: list[dict[str, Any]] = []
                    for dp in sorted(depts_set):
                        dept_singles: list[dict[str, Any]] = []
                        for role_flag in (0, 1):
                            grp = by_dept_role.get((dp, role_flag), [])
                            idx = 0
                            while idx + 1 < len(grp):
                                pairs.append([grp[idx], grp[idx + 1]])
                                idx += 2
                            if idx < len(grp):
                                dept_singles.append(grp[idx])
                        if len(dept_singles) == 2:
                            pairs.append(dept_singles)
                        elif len(dept_singles) == 1:
                            cross_dept_singles.append(dept_singles[0])

                    idx = 0
                    while idx + 1 < len(cross_dept_singles):
                        pairs.append([cross_dept_singles[idx], cross_dept_singles[idx + 1]])
                        idx += 2
                    if idx < len(cross_dept_singles):
                        pairs.append([cross_dept_singles[idx]])
                    return pairs

                males = [g for g in remaining if g.get("gender") == "男"]
                females = [g for g in remaining if g.get("gender") != "男"]
                all_groups = _build_gender_groups(males) + _build_gender_groups(females)

                def _single_room_priority(rm: dict[str, Any]) -> tuple[int, float, str]:
                    rt = str(rm.get("room_type") or "")
                    is_suite = 1 if ("套" in rt or "suite" in rt.lower() or "总统" in rt or "行政" in rt) else 0
                    price = float(rm.get("unit_price") or 0)
                    return (is_suite, price if price > 0 else 999999.0, str(rm.get("room_no") or rm.get("room_id") or ""))

                twin_rooms = [rm for rm in target_rooms if int(rm["capacity"] or 2) >= 2]
                single_rooms = sorted(
                    [rm for rm in target_rooms if int(rm["capacity"] or 2) == 1],
                    key=_single_room_priority,
                )

                pair_groups = [g for g in all_groups if len(g) == 2]
                single_groups = [g for g in all_groups if len(g) == 1]

                def _find_room_for_pair(g1: dict[str, Any], g2: dict[str, Any]) -> dict[str, Any] | None:
                    sex = _norm_gender_bucket(g1.get("gender"))
                    ci1, co1 = cand_intervals[g1["guest_id"]]
                    ci2, co2 = cand_intervals[g2["guest_id"]]
                    ci_all, co_all = min(ci1, ci2), max(co1, co2)
                    for rm in twin_rooms:
                        ok, ov_cnt, _, _ = _can_fit_interval(rm, ci_all, co_all, sex)
                        if ok and ov_cnt == 0:
                            return rm
                    return None

                def _find_room_for_single(g1: dict[str, Any]) -> dict[str, Any] | None:
                    sex = _norm_gender_bucket(g1.get("gender"))
                    ci1, co1 = cand_intervals[g1["guest_id"]]
                    # Prefer twin room with 0 overlap on interval, then single room with 0 overlap, then any fitting twin
                    for rm in twin_rooms:
                        ok, ov_cnt, _, _ = _can_fit_interval(rm, ci1, co1, sex)
                        if ok and ov_cnt == 0:
                            return rm
                    for rm in single_rooms:
                        ok, ov_cnt, _, _ = _can_fit_interval(rm, ci1, co1, sex)
                        if ok and ov_cnt == 0:
                            return rm
                    for rm in twin_rooms:
                        ok, _, _, _ = _can_fit_interval(rm, ci1, co1, sex)
                        if ok:
                            return rm
                    return None

                for grp in pair_groups:
                    rm_hit = _find_room_for_pair(grp[0], grp[1])
                    if rm_hit:
                        _assign_guest_to_room(grp[0], rm_hit)
                        _assign_guest_to_room(grp[1], rm_hit)
                    else:
                        for g in grp:
                            rm_s = _find_room_for_single(g)
                            if rm_s:
                                _assign_guest_to_room(g, rm_s)

                for grp in single_groups:
                    rm_s = _find_room_for_single(grp[0])
                    if rm_s:
                        _assign_guest_to_room(grp[0], rm_s)

                placed_gids = set()
                # Track placed guest ids by checking newly inserted stays or remaining
                locked_skipped = sum(1 for rm in all_rooms if _is_hotel_match(rm) and int(rm.get("locked") or 0))
                rem_cnt = max(0, len(unassigned) - placed)
                gender_blocked = 0
                if rem_cnt > 0:
                    # Check how many unplaced guests could have fit by capacity alone, but were blocked strictly by opposite gender
                    placed_now = {
                        r["guest_id"]
                        for r in conn.execute("SELECT DISTINCT guest_id FROM room_stays").fetchall()
                    }
                    for g in unassigned:
                        gid_u = g["guest_id"]
                        ci_u, co_u = cand_intervals[gid_u]
                        # If guest is still missing on ci_u
                        still_missing = not conn.execute(
                            "SELECT 1 FROM room_stays WHERE guest_id = ? AND check_in <= ? AND ? < check_out",
                            (gid_u, ci_u, ci_u),
                        ).fetchone()
                        if not still_missing:
                            continue
                        g_sex = _norm_gender_bucket(g.get("gender"))
                        has_cap_only = False
                        for rm in target_rooms:
                            max_cap = int(rm["capacity"] or 2) + int(rm.get("extra_cap") or 0)
                            occs = room_occ[rm["room_id"]]
                            cap_ok = True
                            opp_sex = False
                            for d in _iter_iso_dates(ci_u, co_u):
                                hits = [o for o in occs if o[0] <= d < o[1]]
                                if len(hits) >= max_cap:
                                    cap_ok = False
                                    break
                                if any(o[2] != g_sex for o in hits):
                                    opp_sex = True
                            if cap_ok and opp_sex:
                                has_cap_only = True
                                break
                        if has_cap_only:
                            gender_blocked += 1

                for rid_t in touched_rids:
                    self._sync_room_slots_from_stays(conn, rid_t, now)
                return {
                    "status": "ok",
                    "placed": placed, "continued": continued,
                    "remaining": rem_cnt,
                    "gender_blocked": gender_blocked,
                    "locked_skipped": locked_skipped,
                }

            if act == "repack_room_type":
                hid = str(data.get("hotel_id") or "").strip()
                rtid = str(data.get("room_type_id") or "").strip()
                rt_name = str(data.get("room_type") or "").strip()
                closed_set = self._get_closed_days_for_hotel(conn, hid)

                guests = [dict(r) for r in conn.execute("SELECT * FROM guests WHERE status = 'active' AND COALESCE(attendance_status, 'confirmed') != 'cancelled'").fetchall()]
                trips_all = [dict(r) for r in conn.execute("SELECT * FROM trips").fetchall()]
                all_rooms = [dict(r) for r in conn.execute("SELECT * FROM rooms ORDER BY rowid").fetchall()]
                stays_all = self._ensure_stays_hydrated(conn, guests, trips_all, all_rooms, now)
                g_map = {g["guest_id"]: g for g in guests}

                def _match_band(rm: dict[str, Any]) -> bool:
                    if hid:
                        if rm.get("hotel_id"):
                            if rm["hotel_id"] != hid:
                                return False
                        elif hid != f"legacy_{rm.get('hotel_name') or '主酒店'}":
                            return False
                    if rtid and rm.get("room_type_id"):
                        return rm["room_type_id"] == rtid
                    if rt_name:
                        return str(rm.get("room_type") or "") == rt_name
                    return False

                eligible_rooms: list[dict[str, Any]] = []
                for rm in all_rooms:
                    if not _match_band(rm):
                        continue
                    if int(rm.get("locked") or 0):
                        continue
                    max_cap = int(rm.get("capacity") or 2) + int(rm.get("extra_cap") or 0)
                    if max_cap < 2:
                        continue
                    sls = _normalize_slots(rm["slots_json"])
                    if any(sl["type"] == "placeholder" for sl in sls):
                        continue
                    eligible_rooms.append(rm)

                if len(eligible_rooms) < 2:
                    return {"status": "ok", "repacked_stays": 0, "freed_rooms": 0}

                elig_ids = {rm["room_id"] for rm in eligible_rooms}
                stays_in_band = [st for st in stays_all if st["room_id"] in elig_ids]
                used_before = len({st["room_id"] for st in stays_in_band})

                pinned_by_room: dict[str, list[dict[str, Any]]] = defaultdict(list)
                movable_stays: list[dict[str, Any]] = []
                for st in stays_in_band:
                    og = g_map.get(st["guest_id"]) or {}
                    is_protected_pref = str(og.get("room_pref_mode") or "").strip() == "solo" or bool(str(og.get("room_group_id") or "").strip())
                    st_days = _iter_iso_dates(st["check_in"], st["check_out"])
                    if is_protected_pref or any(d in closed_set for d in st_days):
                        pinned_by_room[st["room_id"]].append(st)
                    else:
                        movable_stays.append(st)

                if not movable_stays:
                    return {"status": "ok", "repacked_stays": 0, "freed_rooms": 0}

                # Track room occupancy tuples: (check_in, check_out, sex, dept, is_staff, exclusive_lock)
                room_occ: dict[str, list[tuple[str, str, str, str, int, bool]]] = {}
                for rm in eligible_rooms:
                    occ_l = []
                    for st in pinned_by_room.get(rm["room_id"], []):
                        og = g_map.get(st["guest_id"]) or {}
                        excl_p = str(og.get("room_pref_mode") or "").strip() == "solo" or bool(str(og.get("room_group_id") or "").strip())
                        occ_l.append((
                            st["check_in"], st["check_out"],
                            _norm_gender_bucket(og.get("gender")),
                            str(og.get("dept") or ""),
                            int(og.get("is_staff") or 0),
                            excl_p,
                        ))
                    room_occ[rm["room_id"]] = occ_l

                def _can_fit_repack(rm: dict[str, Any], ci: str, co: str, sex: str) -> tuple[bool, int, set[str], set[int]]:
                    max_cap = int(rm["capacity"] or 2) + int(rm.get("extra_cap") or 0)
                    occs = room_occ[rm["room_id"]]
                    max_ov = 0
                    ov_depts: set[str] = set()
                    ov_staffs: set[int] = set()
                    for d in _iter_iso_dates(ci, co):
                        hits = [o for o in occs if o[0] <= d < o[1]]
                        if any(o[5] for o in hits):
                            return (False, 0, set(), set())
                        if len(hits) >= max_cap:
                            return (False, 0, set(), set())
                        if any(o[2] != sex for o in hits):
                            return (False, 0, set(), set())
                        if len(hits) > max_ov:
                            max_ov = len(hits)
                        for o in hits:
                            ov_depts.add(o[3])
                            ov_staffs.add(o[4])
                    return (True, max_ov, ov_depts, ov_staffs)

                # Sort movable stays: longest duration first, then gender, dept, role, check_in
                def _stay_sort_key(st: dict[str, Any]) -> tuple:
                    og = g_map.get(st["guest_id"]) or {}
                    nights_cnt = len(_iter_iso_dates(st["check_in"], st["check_out"]))
                    return (
                        0 if og.get("gender") == "男" else 1,
                        str(og.get("dept") or ""),
                        int(og.get("is_staff") or 0),
                        -nights_cnt,
                        st["check_in"],
                        str(og.get("name") or ""),
                    )

                movable_stays.sort(key=_stay_sort_key)
                # Pack tightly: always prefer rooms that ALREADY have occupants (highest match score) before opening an empty room
                new_assignment: dict[str, str] = {}
                for st in movable_stays:
                    og = g_map.get(st["guest_id"]) or {}
                    g_sex = _norm_gender_bucket(og.get("gender"))
                    g_dept = str(og.get("dept") or "")
                    g_staff = int(og.get("is_staff") or 0)
                    best_rm = None
                    best_score = None
                    for idx_r, rm in enumerate(eligible_rooms):
                        ok, ov_cnt, ov_depts, ov_staffs = _can_fit_repack(rm, st["check_in"], st["check_out"], g_sex)
                        if not ok:
                            continue
                        has_any = len(room_occ[rm["room_id"]]) > 0
                        # Priority: (0 if already occupied else 1, dept+role match, dept match, role match, keep original room tie-break, room order)
                        if has_any and ov_cnt > 0:
                            match_tier = (
                                0 if (g_dept in ov_depts and g_staff in ov_staffs) else
                                1 if (g_dept in ov_depts) else
                                2 if (g_staff in ov_staffs) else 3
                            )
                            occ_tier = 0
                        elif has_any:
                            # Cross-date reuse in an already-used room
                            match_tier = 4
                            occ_tier = 1
                        else:
                            match_tier = 5
                            occ_tier = 2
                        same_orig = 0 if rm["room_id"] == st["room_id"] else 1
                        sc = (occ_tier, match_tier, same_orig, idx_r)
                        if best_score is None or sc < best_score:
                            best_score = sc
                            best_rm = rm
                    if best_rm is None:
                        best_rm = next((r for r in eligible_rooms if r["room_id"] == st["room_id"]), eligible_rooms[0])
                    new_assignment[st["stay_id"]] = best_rm["room_id"]
                    room_occ[best_rm["room_id"]].append((st["check_in"], st["check_out"], g_sex, g_dept, g_staff, False))

                moved_cnt = 0
                moved_guests: set[str] = set()
                for st in movable_stays:
                    tgt_rid = new_assignment[st["stay_id"]]
                    if tgt_rid != st["room_id"]:
                        conn.execute(
                            "UPDATE room_stays SET room_id = ?, updated_at = ? WHERE stay_id = ?",
                            (tgt_rid, now, st["stay_id"]),
                        )
                        moved_cnt += 1
                        moved_guests.add(st["guest_id"])

                for gid_m in moved_guests:
                    self._merge_adjacent_stays(conn, gid_m, now)
                for rm in eligible_rooms:
                    self._sync_room_slots_from_stays(conn, rm["room_id"], now)

                used_after = sum(1 for rm in eligible_rooms if len(room_occ[rm["room_id"]]) > 0)
                freed_rooms = max(0, used_before - used_after)
                return {
                    "status": "ok",
                    "repacked_stays": moved_cnt,
                    "freed_rooms": freed_rooms,
                    "used_before": used_before,
                    "used_after": used_after,
                }

            # --- v1.1.21 Timeline Stay & Day-Close Actions ---
            if act == "place_guest_stay":
                gid = str(data.get("guest_id") or "").strip()
                rid = str(data.get("room_id") or "").strip()
                from_day = str(data.get("from_day") or data.get("day") or "").strip()
                if not gid or not rid:
                    raise ValueError("缺少人员或目标房间 ID")
                guests_all = [dict(r) for r in conn.execute("SELECT * FROM guests WHERE status = 'active'").fetchall()]
                guest_by_id = {g["guest_id"]: g for g in guests_all}
                trips_all = [dict(r) for r in conn.execute("SELECT * FROM trips").fetchall()]
                rooms_all = [dict(r) for r in conn.execute("SELECT * FROM rooms").fetchall()]
                room_by_id = {r["room_id"]: r for r in rooms_all}
                stays_all = self._ensure_stays_hydrated(conn, guests_all, trips_all, rooms_all, now)
                windows, _ = self._compute_guest_trip_windows(guests_all, trips_all, stays_all)
                closed_set = self._get_closed_days_for_room(conn, rid)

                # Expand paired room_group_id teammates to move as one atomic unit
                g_main = guest_by_id.get(gid) or {}
                grp_id = str(g_main.get("room_group_id") or "").strip()
                move_gids = [gid]
                if grp_id:
                    for gx in guests_all:
                        gx_id = gx["guest_id"]
                        if gx_id != gid and str(gx.get("room_group_id") or "").strip() == grp_id:
                            move_gids.append(gx_id)

                # Pre-check capacity for the entire paired group before mutating any stay
                rm_obj = room_by_id.get(rid)
                if not rm_obj:
                    raise ValueError("目标房间不存在")
                if len(move_gids) > 1:
                    if int(rm_obj.get("locked") or 0):
                        raise ValueError("该房间已锁定，请先解锁再调整")
                    max_cap = int(rm_obj.get("capacity") or 2) + int(rm_obj.get("extra_cap") or 0)
                    ph_cnt = sum(1 for sl in _normalize_slots(rm_obj.get("slots_json") or "[]") if sl["type"] == "placeholder")
                    existing_other = [
                        dict(r) for r in conn.execute(
                            "SELECT * FROM room_stays WHERE room_id = ?", (rid,)
                        ).fetchall()
                        if r["guest_id"] not in move_gids
                    ]
                    move_windows = {}
                    for mgid in move_gids:
                        mw = windows.get(mgid) or {"check_in": date.today().isoformat(), "check_out": _add_days_iso(date.today().isoformat(), 1)}
                        mci = str(data.get("check_in") or mw["check_in"]).strip() if mgid == gid else mw["check_in"]
                        mco = str(data.get("check_out") or mw["check_out"]).strip() if mgid == gid else mw["check_out"]
                        eff_s = max(mci, from_day) if (from_day and _parse_iso_ymd(from_day) and from_day < mco) else mci
                        move_windows[mgid] = (mci, mco, eff_s)
                    all_chk_days = sorted({d for (_, mco, eff_s) in move_windows.values() for d in _iter_iso_dates(eff_s, mco)})
                    all_rel_gids = list(dict.fromkeys(list(move_gids) + [s["guest_id"] for s in existing_other]))
                    g_pref_map: dict[str, dict[str, str]] = {}
                    if all_rel_gids:
                        ph_g = ",".join("?" for _ in all_rel_gids)
                        for gr in conn.execute(
                            f"SELECT guest_id, room_pref_mode, room_group_id FROM guests WHERE guest_id IN ({ph_g})",
                            tuple(all_rel_gids),
                        ).fetchall():
                            g_pref_map[gr["guest_id"]] = {
                                "room_pref_mode": str(gr["room_pref_mode"] or "").strip(),
                                "room_group_id": str(gr["room_group_id"] or "").strip(),
                            }
                    for d in all_chk_days:
                        occ_other_ids = [s["guest_id"] for s in existing_other if s["check_in"] <= d < s["check_out"]]
                        occ_grp_ids = [mgid for mgid, (_, mco, eff_s) in move_windows.items() if eff_s <= d < mco]
                        day_rows = [g_pref_map.get(x, {}) for x in (occ_other_ids + occ_grp_ids)]
                        eff_cap = _effective_room_capacity(rm_obj, day_rows)
                        if len(occ_other_ids) + len(occ_grp_ids) + ph_cnt > eff_cap:
                            raise ValueError(
                                f"同住组共 {len(move_gids)} 人，目标房 {rm_obj.get('room_no') or rid} 在 {d} 剩余床位不足（上限 {eff_cap} 床）"
                            )

                last_res = {}
                for mgid in move_gids:
                    mw = windows.get(mgid) or {"check_in": date.today().isoformat(), "check_out": _add_days_iso(date.today().isoformat(), 1)}
                    mci = str(data.get("check_in") or mw["check_in"]).strip() if mgid == gid else mw["check_in"]
                    mco = str(data.get("check_out") or mw["check_out"]).strip() if mgid == gid else mw["check_out"]
                    last_res = self._move_guest_stay_from_day(
                        conn, mgid, rid, from_day, mci, mco, closed_set, now, check_cap=True, check_lock=True
                    )

                # Soft room-type preference mismatch warning (never hard-blocks manual drop)
                soft_warnings = []
                rm_type_str = str(rm_obj.get("room_type") or "").strip()
                def _rt_matches(pref: str, actual: str) -> bool:
                    if not pref or not actual:
                        return True
                    if pref in actual or actual in pref:
                        return True
                    if pref == "标间" and ("双床" in actual or "标准" in actual):
                        return True
                    if pref == "大床" and ("大床" in actual or "单间" in actual):
                        return True
                    if pref == "套房" and ("套" in actual):
                        return True
                    return False

                for mgid in move_gids:
                    mg = guest_by_id.get(mgid) or {}
                    pref_rt = str(mg.get("room_type_pref") or "").strip()
                    if pref_rt and rm_type_str and not _rt_matches(pref_rt, rm_type_str):
                        soft_warnings.append(f"{mg.get('name') or mgid} 偏好「{pref_rt}」（当前房型：{rm_type_str}）")
                last_res["moved_guest_ids"] = move_gids
                if soft_warnings:
                    last_res["soft_pref_warning"] = "；".join(soft_warnings)
                return last_res

            if act == "update_stay_dates":
                sid = str(data.get("stay_id") or "").strip()
                ci = str(data.get("check_in") or "").strip()
                co = str(data.get("check_out") or "").strip()
                st = conn.execute("SELECT * FROM room_stays WHERE stay_id = ?", (sid,)).fetchone()
                if not st:
                    raise ValueError("入住段不存在")
                if not _parse_iso_ymd(ci) or not _parse_iso_ymd(co) or co <= ci:
                    raise ValueError("退房日期必须晚于入住日期")
                closed_set = self._get_closed_days_for_room(conn, st["room_id"])
                old_days = set(_iter_iso_dates(st["check_in"], st["check_out"]))
                new_days = set(_iter_iso_dates(ci, co))
                changed_closed = sorted((old_days ^ new_days) & closed_set)
                if changed_closed:
                    raise ValueError(f"已封账日期 {', '.join(changed_closed[:3])} 不可修改，请先解锁重审")
                conn.execute(
                    "UPDATE room_stays SET check_in = ?, check_out = ?, updated_at = ? WHERE stay_id = ?",
                    (ci, co, now, sid),
                )
                self._merge_adjacent_stays(conn, st["guest_id"], now)
                return {"status": "ok", "stay_id": sid}

            if act == "split_stay":
                sid = str(data.get("stay_id") or "").strip()
                split_day = str(data.get("split_date") or "").strip()
                target_rid = str(data.get("target_room_id") or "").strip()
                st = conn.execute("SELECT * FROM room_stays WHERE stay_id = ?", (sid,)).fetchone()
                if not st:
                    raise ValueError("入住段不存在")
                tgt_rm = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (target_rid,)).fetchone()
                if not tgt_rm:
                    raise ValueError("目标房间不存在")
                if not (st["check_in"] < split_day < st["check_out"]):
                    raise ValueError("拆段日期必须在入住与退房日期之间")
                closed_set = self._get_closed_days_for_room(conn, st["room_id"]) | self._get_closed_days_for_room(conn, target_rid)
                second_days = _iter_iso_dates(split_day, st["check_out"])
                hit_closed = [d for d in second_days if d in closed_set]
                if hit_closed:
                    raise ValueError(f"已封账日期 {', '.join(hit_closed[:3])} 不可拆段调整")
                src_rm = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (st["room_id"],)).fetchone()
                src_lbl = f"{(src_rm['hotel_name'] or '')[:4]} {src_rm['room_no'] or st['room_id']}".strip() if src_rm else st["room_id"]
                tgt_lbl = f"{(tgt_rm['hotel_name'] or '')[:4]} {tgt_rm['room_no'] or target_rid}".strip()
                orig_out = st["check_out"]
                try:
                    ci_days = json.loads(st["checked_in_days_json"] or "[]")
                except Exception:
                    ci_days = []
                first_ci = [d for d in ci_days if d < split_day]
                second_ci = [d for d in ci_days if d >= split_day]
                conn.execute(
                    "UPDATE room_stays SET check_out = ?, checked_in_days_json = ?, switched_to = ?, updated_at = ? WHERE stay_id = ?",
                    (split_day, json.dumps(first_ci, ensure_ascii=False), tgt_lbl, now, sid),
                )
                new_sid = f"stay_{target_rid}_{st['guest_id']}_{uuid.uuid4().hex[:6]}"
                conn.execute(
                    """
                    INSERT INTO room_stays(
                        stay_id, guest_id, room_id, check_in, check_out,
                        checked_in_days_json, status, switched_from, switched_to, note, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_sid, st["guest_id"], target_rid, split_day, orig_out,
                        json.dumps(second_ci, ensure_ascii=False),
                        st["status"] or "planned",
                        src_lbl, st["switched_to"] or "", st["note"] or "", now,
                    ),
                )
                self._merge_adjacent_stays(conn, st["guest_id"], now)
                self._sync_room_slots_from_stays(conn, st["room_id"], now)
                self._sync_room_slots_from_stays(conn, target_rid, now)
                return {"status": "split", "stay_id": sid, "new_stay_id": new_sid}

            if act == "remove_stay":
                sid = str(data.get("stay_id") or "").strip()
                st = conn.execute("SELECT * FROM room_stays WHERE stay_id = ?", (sid,)).fetchone()
                if not st:
                    return {"status": "noop"}
                target_stays = [dict(st)]
                if not data.get("single_only"):
                    gr_row = conn.execute("SELECT room_group_id FROM guests WHERE guest_id = ?", (st["guest_id"],)).fetchone()
                    rg = str(gr_row["room_group_id"] or "").strip() if gr_row else ""
                    if rg:
                        mate_ids = [r["guest_id"] for r in conn.execute("SELECT guest_id FROM guests WHERE status = 'active' AND room_group_id = ? AND guest_id != ?", (rg, st["guest_id"])).fetchall()]
                        if mate_ids:
                            ph_m = ",".join("?" for _ in mate_ids)
                            for mst in conn.execute(f"SELECT * FROM room_stays WHERE room_id = ? AND guest_id IN ({ph_m})", (st["room_id"], *mate_ids)).fetchall():
                                target_stays.append(dict(mst))
                closed_set = self._get_closed_days_for_room(conn, st["room_id"])
                total_kept = 0
                for tst in target_stays:
                    days = _iter_iso_dates(tst["check_in"], tst["check_out"])
                    kept_closed = [d for d in days if d in closed_set]
                    total_kept += len(kept_closed)
                    if not kept_closed:
                        conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (tst["stay_id"],))
                    else:
                        conn.execute(
                            "UPDATE room_stays SET check_in = ?, check_out = ?, updated_at = ? WHERE stay_id = ?",
                            (kept_closed[0], _add_days_iso(kept_closed[-1], 1), now, tst["stay_id"]),
                        )
                self._sync_room_slots_from_stays(conn, st["room_id"], now)
                return {"status": "removed", "removed_count": len(target_stays), "preserved_closed_nights": total_kept}

            if act == "align_stay_to_trip":
                sid = str(data.get("stay_id") or "").strip()
                st = conn.execute("SELECT * FROM room_stays WHERE stay_id = ?", (sid,)).fetchone()
                if not st:
                    return {"status": "noop"}
                target_ci = str(data.get("check_in") or "").strip()
                target_co = str(data.get("check_out") or "").strip()
                if not target_ci or not target_co or target_ci >= target_co:
                    raise ValueError("缺少有效的行程起止日期")
                _push_undo_snapshot(conn)
                rm_row = conn.execute("SELECT hotel_id, hotel_name FROM rooms WHERE room_id = ?", (st["room_id"],)).fetchone()
                rm_hid = str((rm_row["hotel_id"] if rm_row else "") or "")
                global_closed = {str(r["close_date"]) for r in conn.execute("SELECT close_date FROM room_day_closes").fetchall()}
                by_hotel = self._load_meta_json(conn, "closed_days_by_hotel", {})
                hotel_closed = set(by_hotel.get(rm_hid) or []) if isinstance(by_hotel, dict) and rm_hid else set()
                closed_set = global_closed | hotel_closed
                cur_days = _iter_iso_dates(st["check_in"], st["check_out"])
                target_days = set(_iter_iso_dates(target_ci, target_co))
                kept_days = sorted({d for d in cur_days if (d in target_days) or (d in closed_set)})
                if not kept_days:
                    conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (sid,))
                    self._sync_room_slots_from_stays(conn, st["room_id"], now)
                    return {"status": "removed"}
                new_ci = kept_days[0]
                new_co = _add_days_iso(kept_days[-1], 1)
                conn.execute(
                    "UPDATE room_stays SET check_in = ?, check_out = ?, updated_at = ? WHERE stay_id = ?",
                    (new_ci, new_co, now, sid),
                )
                self._sync_room_slots_from_stays(conn, st["room_id"], now)
                return {"status": "aligned", "check_in": new_ci, "check_out": new_co}

            if act == "toggle_stay_day_checkin":
                sid = str(data.get("stay_id") or "").strip()
                day = str(data.get("day") or "").strip()
                st = conn.execute("SELECT * FROM room_stays WHERE stay_id = ?", (sid,)).fetchone()
                if not st:
                    raise ValueError("入住段不存在")
                if not (st["check_in"] <= day < st["check_out"]):
                    raise ValueError("指定日期不在该入住段内")
                if day in self._get_closed_days_for_room(conn, st["room_id"]):
                    raise ValueError(f"{day} 已封账锁定，请先解锁重审")
                try:
                    ci_days = set(json.loads(st["checked_in_days_json"] or "[]"))
                except Exception:
                    ci_days = set()
                if day in ci_days:
                    ci_days.remove(day)
                    checked = False
                else:
                    ci_days.add(day)
                    checked = True
                ci_sorted = sorted(ci_days)
                conn.execute(
                    "UPDATE room_stays SET checked_in_days_json = ?, status = ?, updated_at = ? WHERE stay_id = ?",
                    (json.dumps(ci_sorted, ensure_ascii=False), "checked_in" if ci_sorted else "planned", now, sid),
                )
                return {"status": "ok", "checked_in": checked, "day": day}

            if act == "resolve_stay_conflict":
                mode = str(data.get("mode") or "").strip()
                if mode == "approve_mixed_gender":
                    rid = str(data.get("room_id") or "").strip()
                    c_day = str(data.get("conflict_day") or "").strip()
                    note = str(data.get("note") or "").strip() or "夫妻/家属同住已确认"
                    rm = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (rid,)).fetchone()
                    if not rm:
                        raise ValueError("房间不存在")
                    raw_gids = data.get("guest_ids") if isinstance(data.get("guest_ids"), list) else []
                    gids = [str(x).strip() for x in raw_gids if str(x).strip()]
                    if not gids and c_day:
                        rows_st = conn.execute(
                            "SELECT guest_id FROM room_stays WHERE room_id = ? AND check_in <= ? AND ? < check_out",
                            (rid, c_day, c_day),
                        ).fetchall()
                        gids = [str(r["guest_id"]) for r in rows_st]
                    if len(set(gids)) < 2:
                        raise ValueError("当前房间不足两位同住人，无需确认")
                    sorted_gids = sorted(set(gids))
                    pair_stays = conn.execute(
                        f"SELECT check_in,check_out FROM room_stays WHERE room_id=? AND guest_id IN ({','.join('?' for _ in sorted_gids)})",
                        (rid, *sorted_gids),
                    ).fetchall()
                    scoped_in = max((s['check_in'] for s in pair_stays), default='')
                    scoped_out = min((s['check_out'] for s in pair_stays), default='')
                    if not scoped_in or scoped_in >= scoped_out:
                        raise ValueError('没有共同住宿日期，无法批准同住例外')
                    g_rows = conn.execute(
                        f"SELECT guest_id, name FROM guests WHERE guest_id IN ({','.join('?' for _ in sorted_gids)})",
                        tuple(sorted_gids),
                    ).fetchall()
                    gname_map = {str(r["guest_id"]): str(r["name"] or r["guest_id"]) for r in g_rows}
                    pair_key = self._mixed_pair_key(rid, sorted_gids)
                    approvals = self._load_meta_json(conn, "mixed_gender_approvals", {})
                    if not isinstance(approvals, dict):
                        approvals = {}
                    approvals[pair_key] = {
                        "pair_key": pair_key,
                        "room_id": rid,
                        "room_no": rm["room_no"] or rid,
                        "hotel_name": rm["hotel_name"] or "",
                        "guest_ids": sorted_gids,
                        "guest_names": [gname_map.get(g, g) for g in sorted_gids],
                        "check_in": scoped_in,
                        "check_out": scoped_out,
                        "note": note,
                        "approved_at": now,
                    }
                    self._save_meta_json(conn, "mixed_gender_approvals", approvals)
                    return {"status": "resolved", "mode": "approve_mixed_gender", "pair_key": pair_key, "note": note}
                if mode == "extra_bed":
                    rid = str(data.get("room_id") or "").strip()
                    rm = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (rid,)).fetchone()
                    if not rm:
                        raise ValueError("房间不存在")
                    conn.execute(
                        "UPDATE rooms SET extra_cap = COALESCE(extra_cap, 0) + 1, updated_at = ? WHERE room_id = ?",
                        (now, rid),
                    )
                    return {"status": "resolved", "mode": "extra_bed"}
                if mode == "move_whole":
                    sid = str(data.get("stay_id") or "").strip()
                    tgt_rid = str(data.get("target_room_id") or "").strip()
                    st = conn.execute("SELECT * FROM room_stays WHERE stay_id = ?", (sid,)).fetchone()
                    if not st:
                        raise ValueError("入住段不存在")
                    closed_set = self._get_closed_days_for_room(conn, st["room_id"]) | self._get_closed_days_for_room(conn, tgt_rid)
                    hit_closed = [d for d in _iter_iso_dates(st["check_in"], st["check_out"]) if d in closed_set]
                    if hit_closed:
                        raise ValueError(f"已封账日期 {', '.join(hit_closed[:3])} 不可整体迁移，请改用拆段或先解锁重审")
                    old_rid = st["room_id"]
                    conn.execute("UPDATE room_stays SET room_id = ?, updated_at = ? WHERE stay_id = ?", (tgt_rid, now, sid))
                    self._merge_adjacent_stays(conn, st["guest_id"], now)
                    self._sync_room_slots_from_stays(conn, old_rid, now)
                    self._sync_room_slots_from_stays(conn, tgt_rid, now)
                    return {"status": "resolved", "mode": "move_whole"}
                if mode == "split_night":
                    sid = str(data.get("stay_id") or "").strip()
                    c_day = str(data.get("conflict_day") or "").strip()
                    tgt_rid = str(data.get("target_room_id") or "").strip()
                    st = conn.execute("SELECT * FROM room_stays WHERE stay_id = ?", (sid,)).fetchone()
                    if not st:
                        raise ValueError("入住段不存在")
                    if c_day and c_day >= st["check_out"]:
                        raise ValueError(f"拆分日期 {c_day} 必须早于退房日期 {st['check_out']}")
                    closed_set = self._get_closed_days_for_room(conn, st["room_id"]) | self._get_closed_days_for_room(conn, tgt_rid)
                    cut_s = max(st["check_in"], c_day) if c_day else st["check_in"]
                    hit_closed = [d for d in _iter_iso_dates(cut_s, st["check_out"]) if d in closed_set]
                    if hit_closed:
                        raise ValueError(f"已封账日期 {', '.join(hit_closed[:3])} 不可拆段调整，请先解锁重审")
                    if c_day <= st["check_in"]:
                        old_rid = st["room_id"]
                        conn.execute("UPDATE room_stays SET room_id = ?, updated_at = ? WHERE stay_id = ?", (tgt_rid, now, sid))
                        self._sync_room_slots_from_stays(conn, old_rid, now)
                        self._sync_room_slots_from_stays(conn, tgt_rid, now)
                    else:
                        orig_out = st["check_out"]
                        tgt_rm = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (tgt_rid,)).fetchone()
                        src_rm = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (st["room_id"],)).fetchone()
                        tgt_lbl = f"{(tgt_rm['room_no'] if tgt_rm else tgt_rid)}房"
                        src_lbl = f"{(src_rm['room_no'] if src_rm else st['room_id'])}房"
                        conn.execute(
                            "UPDATE room_stays SET check_out = ?, switched_to = ?, updated_at = ? WHERE stay_id = ?",
                            (c_day, tgt_lbl, now, sid),
                        )
                        new_sid = f"stay_{tgt_rid}_{st['guest_id']}_{uuid.uuid4().hex[:6]}"
                        conn.execute(
                            """
                            INSERT INTO room_stays(
                                stay_id, guest_id, room_id, check_in, check_out,
                                checked_in_days_json, status, switched_from, switched_to, note, updated_at
                            ) VALUES (?, ?, ?, ?, ?, '[]', 'planned', ?, '', '', ?)
                            """,
                            (new_sid, st["guest_id"], tgt_rid, c_day, orig_out, src_lbl, now),
                        )
                        self._sync_room_slots_from_stays(conn, st["room_id"], now)
                        self._sync_room_slots_from_stays(conn, tgt_rid, now)
                    self._merge_adjacent_stays(conn, st["guest_id"], now)
                    return {"status": "resolved", "mode": "split_night"}
                raise ValueError(f"不支持的冲突解决模式：{mode}")

            if act == "close_day":
                c_day = str(data.get("day") or "").strip()
                if not _parse_iso_ymd(c_day):
                    raise ValueError("缺少有效的封账日期")
                c_hid = str(data.get("hotel_id") or "").strip()
                resolutions = data.get("resolutions") if isinstance(data.get("resolutions"), dict) else {}
                force = bool(data.get("force", False))
                guests_all = [dict(r) for r in conn.execute("SELECT * FROM guests WHERE status = 'active'").fetchall()]
                trips_all = [dict(r) for r in conn.execute("SELECT * FROM trips").fetchall()]
                rooms_all = [dict(r) for r in conn.execute("SELECT * FROM rooms").fetchall()]
                stays_all = self._ensure_stays_hydrated(conn, guests_all, trips_all, rooms_all, now)
                guest_map = {g["guest_id"]: g for g in guests_all}
                room_map = {r["room_id"]: r for r in rooms_all}
                target_rids = {
                    r["room_id"] for r in rooms_all
                    if not c_hid or str(r.get("hotel_id") or "") == c_hid or str(r.get("hotel_name") or "") == c_hid
                }

                # Apply resolutions first if provided
                for sid, res_act in resolutions.items():
                    st = next((x for x in stays_all if x["stay_id"] == sid), None)
                    if not st:
                        continue
                    if res_act == "checkin":
                        ci_set = set(st.get("checked_in_days") or [])
                        ci_set.add(c_day)
                        conn.execute(
                            "UPDATE room_stays SET checked_in_days_json = ?, status = 'checked_in', updated_at = ? WHERE stay_id = ?",
                            (json.dumps(sorted(ci_set), ensure_ascii=False), now, sid),
                        )
                    elif res_act == "defer_next_day":
                        next_d = _add_days_iso(c_day, 1)
                        ci_prev = [d for d in (st.get("checked_in_days") or []) if d < c_day]
                        ci_after = [d for d in (st.get("checked_in_days") or []) if d >= next_d]
                        if st["check_in"] < c_day:
                            # Preserve historical nights [check_in, c_day) untouched; skip c_day and continue from next_d
                            conn.execute(
                                "UPDATE room_stays SET check_out = ?, checked_in_days_json = ?, updated_at = ? WHERE stay_id = ?",
                                (c_day, json.dumps(ci_prev, ensure_ascii=False), now, sid),
                            )
                            if next_d < st["check_out"]:
                                new_sid = f"stay_{st['room_id']}_{st['guest_id']}_{uuid.uuid4().hex[:6]}"
                                conn.execute(
                                    "INSERT INTO room_stays(stay_id, guest_id, room_id, check_in, check_out, checked_in_days_json, status, switched_from, switched_to, note, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                    (
                                        new_sid, st["guest_id"], st["room_id"], next_d, st["check_out"],
                                        json.dumps(ci_after, ensure_ascii=False),
                                        "checked_in" if ci_after else "planned",
                                        st.get("switched_from") or "", st.get("switched_to") or "", st.get("note") or "", now,
                                    ),
                                )
                        elif next_d < st["check_out"]:
                            conn.execute(
                                "UPDATE room_stays SET check_in = ?, checked_in_days_json = ?, updated_at = ? WHERE stay_id = ?",
                                (next_d, json.dumps(ci_after, ensure_ascii=False), now, sid),
                            )
                        else:
                            conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (sid,))
                            self._sync_room_slots_from_stays(conn, st["room_id"], now)
                    elif res_act == "release":
                        if st["check_in"] < c_day:
                            ci_prev = [d for d in (st.get("checked_in_days") or []) if d < c_day]
                            conn.execute(
                                "UPDATE room_stays SET check_out = ?, checked_in_days_json = ?, updated_at = ? WHERE stay_id = ?",
                                (c_day, json.dumps(ci_prev, ensure_ascii=False), now, sid),
                            )
                        else:
                            conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (sid,))
                        self._sync_room_slots_from_stays(conn, st["room_id"], now)

                # Re-read stays on c_day (scoped to hotel if c_hid given)
                stays_now = [
                    dict(r) for r in conn.execute("SELECT * FROM room_stays WHERE check_in <= ? AND check_out > ?", (c_day, c_day)).fetchall()
                    if not c_hid or r["room_id"] in target_rids
                ]
                unconfirmed = []
                for st in stays_now:
                    try:
                        ci_days = json.loads(st.get("checked_in_days_json") or "[]")
                    except Exception:
                        ci_days = []
                    if c_day not in ci_days:
                        g = guest_map.get(st["guest_id"]) or {}
                        rm = room_map.get(st["room_id"]) or {}
                        unconfirmed.append({
                            "stay_id": st["stay_id"],
                            "guest_id": st["guest_id"],
                            "name": g.get("name") or st["guest_id"],
                            "dept": g.get("dept") or "",
                            "room_id": st["room_id"],
                            "room_no": rm.get("room_no") or st["room_id"],
                            "hotel_name": rm.get("hotel_name") or "",
                        })
                if unconfirmed and not force:
                    return {"status": "needs_audit", "day": c_day, "hotel_id": c_hid, "unconfirmed": unconfirmed}

                summary = {"checked_in_guests": len(stays_now) - len(unconfirmed), "total_guests": len(stays_now)}
                if c_hid:
                    cbh = self._load_meta_json(conn, "closed_days_by_hotel", {})
                    if not isinstance(cbh, dict):
                        cbh = {}
                    cur_days = set(cbh.get(c_hid) or [])
                    cur_days.add(c_day)
                    cbh[c_hid] = sorted(cur_days)
                    self._save_meta_json(conn, "closed_days_by_hotel", cbh)
                else:
                    conn.execute(
                        "INSERT OR REPLACE INTO room_day_closes(close_date, closed_at, summary_json) VALUES (?, ?, ?)",
                        (c_day, now, json.dumps(summary, ensure_ascii=False)),
                    )
                return {"status": "closed", "day": c_day, "hotel_id": c_hid, "summary": summary}

            if act == "reopen_day":
                c_day = str(data.get("day") or "").strip()
                c_hid = str(data.get("hotel_id") or "").strip()
                if c_hid:
                    cbh = self._load_meta_json(conn, "closed_days_by_hotel", {})
                    if isinstance(cbh, dict) and c_hid in cbh:
                        cbh[c_hid] = [d for d in (cbh.get(c_hid) or []) if d != c_day]
                        self._save_meta_json(conn, "closed_days_by_hotel", cbh)
                    else:
                        conn.execute("DELETE FROM room_day_closes WHERE close_date = ?", (c_day,))
                else:
                    conn.execute("DELETE FROM room_day_closes WHERE close_date = ?", (c_day,))
                return {"status": "reopened", "day": c_day, "hotel_id": c_hid}

        raise ValueError(f"未知房间操作：{action}")

    def _load_meta_json(self, conn: sqlite3.Connection, key: str, default: Any) -> Any:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        if not row or not row["value"]:
            return default
        try:
            val = json.loads(row["value"])
            return val if val is not None else default
        except Exception:
            return default

    def _save_meta_json(self, conn: sqlite3.Connection, key: str, value: Any) -> None:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    def transfer_action(self, task_id: str, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Manage fleet vehicles, block-level transfer plans, and per-guest transfer overrides."""
        data = payload or {}
        act = str(action or "").strip()
        now = _now_iso()

        with self._connect(task_id) as conn:
            if act == "save_fleet":
                raw_fleet = data.get("fleet") if isinstance(data.get("fleet"), list) else []
                clean: list[dict[str, Any]] = []
                for idx, item in enumerate(raw_fleet):
                    if not isinstance(item, dict):
                        continue
                    name = str(item.get("name") or "").strip()
                    if not name:
                        continue
                    vid = str(item.get("id") or f"veh_{uuid.uuid4().hex[:6]}").strip()
                    try:
                        seats = max(1, min(99, int(item.get("seats") or 45)))
                    except Exception:
                        seats = 45
                    clean.append({
                        "id": vid,
                        "name": name,
                        "seats": seats,
                        "plate": str(item.get("plate") or "").strip(),
                        "driver": str(item.get("driver") or "").strip(),
                        "phone": str(item.get("phone") or "").strip(),
                    })
                self._save_meta_json(conn, "transfer_fleet", clean)
                return {"status": "saved", "count": len(clean)}

            if act == "add_vehicle":
                fleet = self._load_meta_json(conn, "transfer_fleet", [])
                if not isinstance(fleet, list):
                    fleet = []
                name = str(data.get("name") or "").strip()
                if not name:
                    raise ValueError("请输入车辆名称（如 1号大巴）")
                try:
                    seats = max(1, min(99, int(data.get("seats") or 45)))
                except Exception:
                    seats = 45
                veh = {
                    "id": str(data.get("id") or f"veh_{uuid.uuid4().hex[:6]}").strip(),
                    "name": name,
                    "seats": seats,
                    "plate": str(data.get("plate") or "").strip(),
                    "driver": str(data.get("driver") or "").strip(),
                    "phone": str(data.get("phone") or "").strip(),
                }
                fleet.append(veh)
                self._save_meta_json(conn, "transfer_fleet", fleet)
                return {"status": "added", "vehicle": veh, "count": len(fleet)}

            if act == "update_vehicle":
                vid = str(data.get("id") or "").strip()
                if not vid:
                    raise ValueError("缺少车辆标识 id")
                fleet = self._load_meta_json(conn, "transfer_fleet", [])
                if not isinstance(fleet, list):
                    fleet = []
                name = str(data.get("name") or "").strip()
                if not name:
                    raise ValueError("请输入车辆名称（如 1号大巴）")
                try:
                    seats = max(1, min(99, int(data.get("seats") or 45)))
                except Exception:
                    seats = 45
                updated_veh = None
                for v in fleet:
                    if isinstance(v, dict) and str(v.get("id") or "") == vid:
                        v["name"] = name
                        v["seats"] = seats
                        v["plate"] = str(data.get("plate") or "").strip()
                        v["driver"] = str(data.get("driver") or "").strip()
                        v["phone"] = str(data.get("phone") or "").strip()
                        updated_veh = v
                        break
                if updated_veh is None:
                    raise ValueError("未找到要修改的车辆")
                self._save_meta_json(conn, "transfer_fleet", fleet)
                return {"status": "updated", "vehicle": updated_veh, "count": len(fleet)}

            if act == "delete_vehicle":
                vid = str(data.get("id") or "").strip()
                fleet = self._load_meta_json(conn, "transfer_fleet", [])
                if not isinstance(fleet, list):
                    fleet = []
                next_fleet = [v for v in fleet if str(v.get("id") or "") != vid]
                self._save_meta_json(conn, "transfer_fleet", next_fleet)
                plans = self._load_meta_json(conn, "transfer_plans", {})
                affected_blocks: list[str] = []
                if isinstance(plans, dict):
                    changed = False
                    for bid, pl in plans.items():
                        if isinstance(pl, dict) and isinstance(pl.get("bus_ids"), list) and vid in pl["bus_ids"]:
                            pl["bus_ids"] = [x for x in pl["bus_ids"] if x != vid]
                            affected_blocks.append(bid)
                            changed = True
                    if changed:
                        self._save_meta_json(conn, "transfer_plans", plans)
                return {"status": "deleted", "id": vid, "count": len(next_fleet), "affected_blocks": affected_blocks}

            if act == "save_block_plan":
                bid = str(data.get("block_id") or "").strip()
                if not bid:
                    raise ValueError("缺少批次标识 block_id")
                plans = self._load_meta_json(conn, "transfer_plans", {})
                if not isinstance(plans, dict):
                    plans = {}
                if data.get("clear"):
                    plans.pop(bid, None)
                    self._save_meta_json(conn, "transfer_plans", plans)
                    return {"status": "cleared", "block_id": bid}
                mode = str(data.get("mode") or "bus").strip()
                if mode not in ("bus", "car", "self", "host"):
                    mode = "bus"
                bus_ids = [str(x).strip() for x in (data.get("bus_ids") or []) if str(x).strip()]
                plans[bid] = {
                    "mode": mode,
                    "bus_ids": bus_ids if mode == "bus" else [],
                    "custom_vehicle": str(data.get("custom_vehicle") or "").strip(),
                    "depart_time": str(data.get("depart_time") or "").strip(),
                    "leader": str(data.get("leader") or "").strip(),
                    "note": str(data.get("note") or "").strip(),
                    "updated_at": now,
                }
                self._save_meta_json(conn, "transfer_plans", plans)
                return {"status": "saved", "block_id": bid, "plan": plans[bid]}

            if act == "set_guest_override":
                bid = str(data.get("block_id") or "").strip()
                gid = str(data.get("guest_id") or "").strip()
                if not bid or not gid:
                    raise ValueError("缺少批次或人员标识")
                overrides = self._load_meta_json(conn, "transfer_guest_overrides", {})
                if not isinstance(overrides, dict):
                    overrides = {}
                key = f"{bid}::{gid}"
                mode = str(data.get("mode") or "").strip()
                note = str(data.get("note") or "").strip()
                if not mode or mode == "follow":
                    overrides.pop(key, None)
                else:
                    if mode not in ("bus", "car", "self", "host"):
                        mode = "self"
                    overrides[key] = {"mode": mode, "note": note, "updated_at": now}
                self._save_meta_json(conn, "transfer_guest_overrides", overrides)
                return {"status": "saved", "key": key}

            if act == "batch_guest_override":
                items = data.get("items") if isinstance(data.get("items"), list) else []
                overrides = self._load_meta_json(conn, "transfer_guest_overrides", {})
                if not isinstance(overrides, dict):
                    overrides = {}
                updated = 0
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    bid = str(it.get("block_id") or "").strip()
                    gid = str(it.get("guest_id") or "").strip()
                    if not bid or not gid:
                        continue
                    key = f"{bid}::{gid}"
                    mode = str(it.get("mode") or "").strip()
                    note = str(it.get("note") or "").strip()
                    if not mode or mode == "follow":
                        overrides.pop(key, None)
                    else:
                        if mode not in ("bus", "car", "self", "host"):
                            mode = "self"
                        overrides[key] = {"mode": mode, "note": note, "updated_at": now}
                    updated += 1
                self._save_meta_json(conn, "transfer_guest_overrides", overrides)
                return {"status": "saved", "updated": updated}

        raise ValueError(f"未知接送机操作：{action}")

    def report_action(self, task_id: str, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Cross-module field exception reporting (submit / resolve / dismiss)."""
        data = payload or {}
        act = str(action or "").strip()
        now = _now_iso()
        with self._connect(task_id) as conn:
            reports = self._load_meta_json(conn, "field_reports", [])
            if not isinstance(reports, list):
                reports = []
            if act == "submit":
                gid = str(data.get("guest_id") or "").strip()
                gname = str(data.get("guest_name") or "").strip()
                dept = str(data.get("dept") or "").strip()
                if gid and not gname:
                    row = conn.execute("SELECT name, dept FROM guests WHERE guest_id = ?", (gid,)).fetchone()
                    if row:
                        gname = str(row["name"] or "")
                        dept = str(row["dept"] or "")
                cat = str(data.get("category") or "other").strip()
                if cat not in ("cancelled", "flight_change", "hotel_change", "other"):
                    cat = "other"
                note = str(data.get("note") or "").strip()
                if not gname and not note:
                    raise ValueError("请选择人员或填写异动说明")
                item = {
                    "id": f"rpt_{uuid.uuid4().hex[:8]}",
                    "guest_id": gid,
                    "guest_name": gname or "未指定人员",
                    "dept": dept,
                    "source_tab": str(data.get("source_tab") or "transfers").strip(),
                    "category": cat,
                    "note": note,
                    "reporter": str(data.get("reporter") or "管理员").strip(),
                    "created_at": now,
                    "status": "pending",
                    "resolved_at": "",
                    "resolved_by": "",
                }
                reports.insert(0, item)
                self._save_meta_json(conn, "field_reports", reports[:200])
                return {"status": "submitted", "report": item}

            if act in ("resolve", "dismiss"):
                rid = str(data.get("id") or "").strip()
                target = next((r for r in reports if isinstance(r, dict) and r.get("id") == rid), None)
                if not target:
                    raise ValueError("未找到该条异动记录")
                target["status"] = "resolved" if act == "resolve" else "dismissed"
                target["resolved_at"] = now
                target["resolved_by"] = str(data.get("actor") or "管理员").strip()
                self._save_meta_json(conn, "field_reports", reports)
                apply_cancel = bool(data.get("apply_cancel")) and act == "resolve" and target.get("guest_id")
        if act == "resolve" and bool(data.get("apply_cancel")) and target and target.get("guest_id"):
            self.update_guest_attendance(task_id, target["guest_id"], "cancelled", release_assignments=False)
            return {"status": "resolved_and_cancelled", "id": rid}
        if act in ("resolve", "dismiss"):
            return {"status": target["status"], "id": rid}
        raise ValueError(f"未知异动操作：{action}")

    # ------------------------------------------------------------------
    # Board Snapshot & Excel Exports
    # ------------------------------------------------------------------
    def get_board(self, task_id: str, view: str = "overview") -> dict[str, Any]:
        colors = self.get_colors(task_id)
        trip_column_map: dict[str, str] = {}
        hotels_config: list[dict[str, Any]] = []
        with self._connect(task_id) as conn:
            guests = [dict(r) for r in conn.execute("SELECT * FROM guests WHERE status = 'active' ORDER BY dept, name").fetchall()]
            for g_row in guests:
                g_row["extra_fields"] = self._parse_extra_fields(g_row.get("extra_fields_json"))
            master_extra_columns = self._load_meta_json(conn, "master_extra_columns", [])
            if not isinstance(master_extra_columns, list):
                master_extra_columns = []
            master_extra_columns = order_master_extra_columns(master_extra_columns)
            raw_import_cols = self._load_meta_json(conn, "master_import_columns_v2", [])
            master_import_columns: list[dict[str, str]] = []
            if isinstance(raw_import_cols, list):
                for item in raw_import_cols:
                    if isinstance(item, dict) and str(item.get("key") or "").strip():
                        k_s = str(item.get("key") or "").strip()
                        l_s = str(item.get("label") or k_s).strip()
                        master_import_columns.append({"key": k_s, "label": l_s})
            trips = [dict(r) for r in conn.execute("SELECT * FROM trips ORDER BY trip_date, trip_time, eta, guest_id").fetchall()]
            for tr in trips:
                td, tt, ev, rt, rk = _normalize_trip_fields(tr)
                tr["trip_date"] = td
                tr["trip_time"] = tt
                tr["eta"] = ev
                tr["route"] = rt
                tr["remark"] = rk
                tr["legs"] = _reconcile_trip_legs(tr)
            transfers = [dict(r) for r in conn.execute("SELECT * FROM transfers ORDER BY depart_time, label").fetchall()]
            rooms = [dict(r) for r in conn.execute("SELECT * FROM rooms ORDER BY rowid").fetchall()]
            meals = [dict(r) for r in conn.execute("SELECT * FROM meals").fetchall()]
            meals.sort(key=self._natural_meal_sort_key)
            meal_calendar = self._load_meta_json(conn, "meal_calendar", {})
            if not isinstance(meal_calendar, dict):
                meal_calendar = {}
            meal_seating_config = self._load_meta_json(conn, "meal_seating_config", {})
            if not isinstance(meal_seating_config, dict):
                meal_seating_config = {}
            meal_presets = self._load_meta_json(conn, "meal_presets", None)
            if not isinstance(meal_presets, list) or not meal_presets:
                meal_presets = ["酒店自助", "自行安排·事后报销", "工作餐/简餐", "外出聚餐", "统一桌餐"]
            meal_external_pool = self._load_external_pool(conn)
            m_col = conn.execute("SELECT value FROM meta WHERE key = 'trip_column_map'").fetchone()
            if m_col:
                try:
                    trip_column_map = json.loads(m_col["value"]) or {}
                except Exception:
                    trip_column_map = {}
            m_hc = conn.execute("SELECT value FROM meta WHERE key = 'hotels_config'").fetchone()
            if m_hc:
                try:
                    hotels_config = json.loads(m_hc["value"]) or []
                except Exception:
                    hotels_config = []
            room_undo_depth = 0
            m_ud = conn.execute("SELECT value FROM meta WHERE key = 'room_undo_stack'").fetchone()
            if m_ud and m_ud["value"]:
                try:
                    ud_list = json.loads(m_ud["value"])
                    room_undo_depth = len(ud_list) if isinstance(ud_list, list) else 0
                except Exception:
                    room_undo_depth = 0
            transfer_fleet = self._load_meta_json(conn, "transfer_fleet", [])
            if not isinstance(transfer_fleet, list):
                transfer_fleet = []
            transfer_plans = self._load_meta_json(conn, "transfer_plans", {})
            if not isinstance(transfer_plans, dict):
                transfer_plans = {}
            transfer_guest_overrides = self._load_meta_json(conn, "transfer_guest_overrides", {})
            if not isinstance(transfer_guest_overrides, dict):
                transfer_guest_overrides = {}

        for col_list in (transfers, rooms, meals):
            for item in col_list:
                item["slots"] = _normalize_slots(item.pop("slots_json", "[]"))

        conflicts = self.scan_conflicts(task_id)
        blue_count = sum(
            1
            for lst in (guests, trips, transfers, rooms, meals)
            for x in lst
            if x.get("review_state") == "agent_pending"
        )
        yellow_count = sum(
            1
            for lst in (guests, trips, transfers, rooms, meals)
            for x in lst
            if x.get("review_state") == "human_edited"
        )
        active_guests = [g for g in guests if g.get("attendance_status") != "cancelled"]
        active_gids = {g["guest_id"] for g in active_guests}
        arr_set = {t["guest_id"] for t in trips if t["direction"] == "arrival" and t.get("transport_no") and t["guest_id"] in active_gids}
        roomed_set = {sl["guest_id"] for rm in rooms for sl in rm["slots"] if sl["type"] == "guest" and sl["guest_id"] in active_gids}
        picked_set = {sl["guest_id"] for tf in transfers for sl in tf["slots"] if sl["type"] == "guest" and sl["guest_id"] in active_gids}
        tf_assigned_arr: set[str] = set(picked_set)
        tf_assigned_dep: set[str] = {
            sl["guest_id"] for tf in transfers if tf.get("direction") == "dropoff"
            for sl in tf["slots"] if sl["type"] == "guest" and sl["guest_id"] in active_gids
        }
        tf_plans_dict = transfer_plans if isinstance(transfer_plans, dict) else {}
        tf_ov_dict = transfer_guest_overrides if isinstance(transfer_guest_overrides, dict) else {}
        for tr in trips:
            gid_tr = tr.get("guest_id")
            if gid_tr not in active_gids:
                continue
            day_t, code_t, _et, st_t = _extract_transfer_leg_info(tr)
            if not day_t:
                continue
            dir_t = "departure" if tr.get("direction") == "departure" else "arrival"
            bid_t = f"{day_t}|{dir_t}|{st_t}|{code_t}"
            ov_t = tf_ov_dict.get(f"{bid_t}::{gid_tr}")
            pl_t = tf_plans_dict.get(bid_t)
            is_asgn = bool(isinstance(ov_t, dict) and ov_t.get("mode"))
            if not is_asgn and isinstance(pl_t, dict):
                m_t = str(pl_t.get("mode") or "")
                if m_t in ("self", "host", "car"):
                    is_asgn = True
                elif m_t == "bus" and (pl_t.get("bus_ids") or str(pl_t.get("custom_vehicle") or "").strip()):
                    is_asgn = True
            elif not is_asgn and _is_self_travel_no(str(tr.get("transport_no") or "")):
                is_asgn = True
            if is_asgn:
                if dir_t == "departure":
                    tf_assigned_dep.add(gid_tr)
                else:
                    tf_assigned_arr.add(gid_tr)
        picked_set |= tf_assigned_arr

        cancelled_occupied = []
        for g in guests:
            if g.get("attendance_status") == "cancelled":
                gid = g["guest_id"]
                t_lbls = [tf.get("label") or tf["transfer_id"] for tf in transfers if any(s["type"] == "guest" and s["guest_id"] == gid for s in tf["slots"])]
                for ov_k, ov_v in tf_ov_dict.items():
                    if ov_k.endswith(f"::{gid}") and isinstance(ov_v, dict) and ov_v.get("mode"):
                        b_part = ov_k.split("::")[0].split("|")
                        t_lbls.append(f"{b_part[-1] if b_part else '接送'}({ov_v.get('mode')})")
                r_lbls = [f"{rm.get('hotel_name', '')} {rm.get('room_no') or rm['room_id']}".strip() for rm in rooms if any(s["type"] == "guest" and s["guest_id"] == gid for s in rm["slots"])]
                if t_lbls or r_lbls:
                    cancelled_occupied.append({
                        "guest_id": gid,
                        "name": g["name"],
                        "dept": g.get("dept") or "",
                        "transfers": t_lbls,
                        "rooms": r_lbls,
                    })

        dirty_trips = [tr for tr in trips if tr.get("parse_status") == "dirty" and tr.get("raw_text") and not str(tr.get("transport_no") or "").strip()]
        dirty_arr = sum(1 for tr in dirty_trips if tr.get("direction") != "departure")
        dirty_dep = sum(1 for tr in dirty_trips if tr.get("direction") == "departure")
        l1_ready = sum(1 for g in guests if g.get("name") and g.get("dept"))
        l1_pct = round(l1_ready * 100 / len(guests)) if guests else 0
        l2_id_ready = sum(1 for g in active_guests if len(str(g.get("id_card") or "").strip()) >= 10)
        l2_full_ready = sum(
            1 for g in active_guests
            if len(str(g.get("id_card") or "").strip()) >= 10 and g.get("gender") and g.get("mobile")
        )
        l2_id_pct = round(l2_id_ready * 100 / len(active_guests)) if active_guests else 0
        l2_pct = round(l2_full_ready * 100 / len(active_guests)) if active_guests else 0
        l3_trips_pct = round(len(arr_set) * 100 / len(active_guests)) if active_guests else 0
        l3_rooms_pct = round(len(roomed_set) * 100 / len(active_guests)) if active_guests else 0
        l3_pct = round((l3_trips_pct + l3_rooms_pct) / 2) if active_guests else 0
        trips_blue = sum(1 for x in (*trips, *transfers) if x.get("review_state") == "agent_pending")
        rooms_blue = sum(1 for x in rooms if x.get("review_state") == "agent_pending")
        meals_blue = sum(1 for x in meals if x.get("review_state") == "agent_pending")
        trips_cf = sum(1 for c in conflicts if c.get("module") in ("trips", "transfers"))
        rooms_cf = sum(1 for c in conflicts if c.get("module") == "rooms")
        meals_cf = sum(1 for c in conflicts if c.get("module") == "meals")

        with self._connect(task_id) as conn:
            room_stays = self._ensure_stays_hydrated(conn, guests, trips, rooms, _now_iso())
            closed_days = sorted(
                str(r["close_date"])
                for r in conn.execute("SELECT close_date FROM room_day_closes ORDER BY close_date").fetchall()
            )
            closed_days_by_hotel = self._load_meta_json(conn, "closed_days_by_hotel", {})
            if not isinstance(closed_days_by_hotel, dict):
                closed_days_by_hotel = {}
            field_reports = self._load_meta_json(conn, "field_reports", [])
            if not isinstance(field_reports, list):
                field_reports = []
            synced_master_version = self._load_meta_json(conn, "synced_master_version", 0)
            synced_at = self._load_meta_json(conn, "synced_at", "")
            master_baseline = self._load_meta_json(conn, "master_sync_baseline", None)
            raw_sync_alerts = self._load_meta_json(conn, "master_sync_alerts", [])
            if not isinstance(raw_sync_alerts, list):
                raw_sync_alerts = []
            raw_backfill_q = self._load_meta_json(conn, "master_backfill_queue", [])
            if not isinstance(raw_backfill_q, list):
                raw_backfill_q = []
            raw_mixed_approvals = self._load_meta_json(conn, "mixed_gender_approvals", {})
            if not isinstance(raw_mixed_approvals, dict):
                raw_mixed_approvals = {}
            pending_mass_sync = self._load_meta_json(conn, "pending_mass_sync", None)
            if not isinstance(pending_mass_sync, dict):
                pending_mass_sync = None
            last_sync_warning = self._load_meta_json(conn, "last_sync_warning", "")
            guest_trip_windows, timeline_days = self._compute_guest_trip_windows(guests, trips, room_stays)
            mixed_gender_approvals, approvals_changed = self._prune_mixed_gender_approvals(
                raw_mixed_approvals, rooms, room_stays, guests, timeline_days
            )
            if approvals_changed:
                self._save_meta_json(conn, "mixed_gender_approvals", mixed_gender_approvals)
        stay_conflicts = self._scan_stay_conflicts(
            rooms, room_stays, guests, timeline_days, mixed_approvals=mixed_gender_approvals, trip_windows=guest_trip_windows
        )
        hotel_cap_conflicts = self._scan_hotel_capacity_conflicts(
            hotels_config, rooms, guests, guest_trip_windows, timeline_days, stays=room_stays
        )
        closed_set = set(closed_days)
        hotel_night_stats: dict[str, dict[str, int]] = {}
        for rm in rooms:
            hid = str(rm.get("hotel_id") or rm.get("hotel_name") or "主酒店")
            st_box = hotel_night_stats.setdefault(hid, {"closed_room_nights": 0, "planned_room_nights": 0, "total_room_nights": 0})
            rm_stays = [s for s in room_stays if s["room_id"] == rm["room_id"]]
            if not rm_stays:
                continue
            h_closed_set = closed_set | set(closed_days_by_hotel.get(hid) or [])
            for day in timeline_days:
                if any(s["check_in"] <= day < s["check_out"] for s in rm_stays):
                    st_box["total_room_nights"] += 1
                    if day in h_closed_set:
                        st_box["closed_room_nights"] += 1
                    else:
                        st_box["planned_room_nights"] += 1

        master_reconcile: dict[str, Any] = {
            "has_baseline": False,
            "master_count": 0,
            "master_row_count": 0,
            "active_count": len(guests),
            "confirmed_count": len(active_guests),
            "diff": 0,
            "orphan_guests": [],
            "duplicate_names": [],
            "has_mismatch": False,
            "synced_at": str(synced_at or ""),
        }
        # Detect duplicate names among active guests
        by_name_active: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for g in guests:
            nm_k = str(g.get("name") or "").strip()
            if nm_k:
                by_name_active[nm_k].append(g)
        dup_names_list = [
            {
                "name": nm_k,
                "count": len(gl),
                "depts": [str(x.get("dept") or "") for x in gl],
                "guest_ids": [str(x.get("guest_id") or "") for x in gl],
            }
            for nm_k, gl in by_name_active.items()
            if len(gl) > 1
        ]
        master_reconcile["duplicate_names"] = dup_names_list

        if isinstance(master_baseline, dict) and isinstance(master_baseline.get("master_guest_ids"), list):
            m_ids = [str(x) for x in master_baseline.get("master_guest_ids") or [] if str(x)]
            m_id_set = set(m_ids)
            m_count = int(master_baseline.get("master_count") or len(m_ids))
            m_row_count = int(master_baseline.get("master_row_count") or m_count)
            room_by_id_map = {str(rm["room_id"]): rm for rm in rooms}
            stays_by_gid: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for s in room_stays:
                stays_by_gid[str(s.get("guest_id") or "")].append(s)
            tf_gids_all = set(tf_assigned_arr) | set(tf_assigned_dep)
            for tf in transfers:
                for sl in (tf.get("slots") or []):
                    if sl.get("type") == "guest" and sl.get("guest_id"):
                        tf_gids_all.add(str(sl["guest_id"]))
            orphans: list[dict[str, Any]] = []
            for g in guests:
                gid = str(g.get("guest_id") or "")
                if gid in m_id_set:
                    continue
                g_stays = stays_by_gid.get(gid, [])
                has_room = bool(g_stays) or (gid in roomed_set)
                has_sealed = False
                for st_item in g_stays:
                    rm_obj = room_by_id_map.get(str(st_item.get("room_id") or ""))
                    hid = str((rm_obj or {}).get("hotel_id") or (rm_obj or {}).get("hotel_name") or "主酒店")
                    h_closed = closed_set | set(closed_days_by_hotel.get(hid) or [])
                    if h_closed and any(d in h_closed for d in _iter_iso_dates(st_item["check_in"], st_item["check_out"])):
                        has_sealed = True
                        break
                nm_k = str(g.get("name") or "").strip()
                possible_renames = [
                    {"guest_id": str(x.get("guest_id") or ""), "name": str(x.get("name") or ""), "dept": str(x.get("dept") or "")}
                    for x in by_name_active.get(nm_k, [])
                    if str(x.get("guest_id") or "") in m_id_set
                ]
                orphans.append({
                    "guest_id": gid,
                    "name": nm_k,
                    "dept": str(g.get("dept") or ""),
                    "attendance_status": str(g.get("attendance_status") or "confirmed"),
                    "source_note": str(g.get("source_note") or ""),
                    "has_room": has_room,
                    "has_sealed_room": has_sealed,
                    "has_transfer": gid in tf_gids_all,
                    "possible_rename_to": possible_renames,
                })
            active_non_cancelled_orphans = [o for o in orphans if o.get("attendance_status") != "cancelled"]
            diff_val = len(active_guests) - m_count
            master_reconcile.update({
                "has_baseline": True,
                "master_count": m_count,
                "master_row_count": m_row_count,
                "diff": diff_val,
                "orphan_guests": orphans,
                "active_orphan_count": len(active_non_cancelled_orphans),
                "has_mismatch": bool(diff_val != 0 or len(active_non_cancelled_orphans) > 0),
                "synced_at": str(master_baseline.get("synced_at") or synced_at or ""),
            })
        pending_sync_alerts = [a for a in raw_sync_alerts if isinstance(a, dict) and not a.get("resolved")]
        pending_backfill_queue = [b for b in raw_backfill_q if isinstance(b, dict) and not b.get("resolved")]
        for sa in pending_sync_alerts:
            conflicts.append({
                "conflict_id": str(sa.get("id") or ""),
                "kind": str(sa.get("kind") or "master_sync"),
                "target_id": str(sa.get("guest_id") or ""),
                "desc": str(sa.get("summary") or "总表变更待核实"),
            })
            trips_cf += 1

        return {
            "view": view,
            "colors": colors,
            "trip_column_map": trip_column_map,
            "worker_config": self.get_worker_config(include_secret=False),
            "hotels_config": hotels_config,
            "room_undo_depth": room_undo_depth,
            "cancelled_occupied": cancelled_occupied,
            "dirty_trips_count": len(dirty_trips),
            "dirty_arrival_count": dirty_arr,
            "dirty_departure_count": dirty_dep,
            "completeness": {"l1_pct": l1_pct, "l2_pct": l2_pct, "l2_id_pct": l2_id_pct, "l3_pct": l3_pct, "l3_trips_pct": l3_trips_pct, "l3_rooms_pct": l3_rooms_pct},
            "counts": {
                "total_guests": len(guests),
                "active_guests": len(active_guests),
                "with_arrival_trip": len(arr_set),
                "missing_trip": max(0, len(active_guests) - len(arr_set)),
                "unassigned_pickup": max(0, len(arr_set - picked_set)),
                "unassigned_room": max(0, len(active_guests) - len(roomed_set)),
                "rooms_count": len(rooms),
                "rooms_checked_in": sum(1 for rm in rooms if int(rm.get("checked_in") or 0)),
                "meals_count": len(meals),
                "blue_pending": blue_count,
                "yellow_locked": yellow_count,
                "red_conflicts": len(conflicts),
                "trips_blue_pending": trips_blue,
                "rooms_blue_pending": rooms_blue,
                "meals_blue_pending": meals_blue,
                "trips_conflicts": trips_cf,
                "rooms_conflicts": rooms_cf,
                "meals_conflicts": meals_cf,
            },
            "room_stays": room_stays,
            "closed_days": closed_days,
            "closed_days_by_hotel": closed_days_by_hotel,
            "transfer_assigned_gids": {"arrival": sorted(tf_assigned_arr), "departure": sorted(tf_assigned_dep)},
            "field_reports": field_reports,
            "synced_master_version": int(synced_master_version or 0),
            "master_reconcile": master_reconcile,
            "master_sync_alerts": pending_sync_alerts,
            "master_backfill_queue": pending_backfill_queue,
            "pending_mass_sync": pending_mass_sync,
            "last_sync_warning": str(last_sync_warning or ""),
            "synced_at": str(synced_at or ""),
            "timeline_days": timeline_days,
            "guest_trip_windows": guest_trip_windows,
            "stay_conflicts": stay_conflicts,
            "mixed_gender_approvals": mixed_gender_approvals,
            "hotel_cap_conflicts": hotel_cap_conflicts,
            "hotel_night_stats": hotel_night_stats,
            "master_extra_columns": master_extra_columns,
            "master_import_columns": master_import_columns,
            "guests": guests,
            "trips": trips,
            "transfers": transfers,
            "transfer_fleet": transfer_fleet,
            "transfer_plans": transfer_plans,
            "transfer_guest_overrides": transfer_guest_overrides,
            "rooms": rooms,
            "meals": meals,
            "meal_calendar": meal_calendar,
            "meal_seating_config": meal_seating_config,
            "meal_presets": meal_presets,
            "meal_external_pool": meal_external_pool,
            "conflicts": conflicts,
        }

    def export_excel(self, task_id: str, out_dir: Path, kind: str = "all", *, allowed_hotel_ids: list[str] | None = None) -> list[str]:
        board = self.get_board(task_id)
        guest_map = {g["guest_id"]: g for g in board["guests"]}
        out_dir.mkdir(parents=True, exist_ok=True)
        exported: list[str] = []

        if kind == "trips":
            arr_map = {t["guest_id"]: t for t in board["trips"] if t["direction"] == "arrival"}
            dep_map = {t["guest_id"]: t for t in board["trips"] if t["direction"] == "departure"}
            st_lbl = {"confirmed": "正常", "delayed": "改签/晚到", "cancelled": "未成行"}
            rows = [["关联键(身份证/姓名)", "姓名", "部门", "身份证号", "参会状态", "去程日期", "去程航班/车次", "去程时间", "去程出发-到达", "返程日期", "返程航班/车次", "返程时间", "返程出发-到达", "备注"]]
            for g in board["guests"]:
                if str(g.get("attendance_status") or "confirmed").strip().lower() == "cancelled":
                    continue
                gid = g["guest_id"]
                at = arr_map.get(gid, {})
                dt = dep_map.get(gid, {})
                link_key = str(g.get("id_card") or "").strip() or g["name"]
                rows.append([
                    link_key,
                    g["name"],
                    g.get("dept") or "",
                    g.get("id_card") or "",
                    st_lbl.get(g.get("attendance_status") or "confirmed", "正常"),
                    at.get("trip_date") or "",
                    at.get("transport_no") or "",
                    at.get("trip_time") or "",
                    at.get("route") or "",
                    dt.get("trip_date") or "",
                    dt.get("transport_no") or "",
                    dt.get("trip_time") or "",
                    dt.get("route") or "",
                    at.get("remark") or dt.get("remark") or "",
                ])
            p = out_dir / "行程与接送汇总表.xlsx"
            _write_xlsx_table(p, "行程与接送", rows)
            exported.append(str(p))

        if kind in ("all", "transfers"):
            tf_plans = board.get("transfer_plans") or {}
            tf_overrides = board.get("transfer_guest_overrides") or {}
            tf_fleet = board.get("transfer_fleet") or []
            fleet_map = {str(v.get("id") or ""): v for v in tf_fleet if isinstance(v, dict)}
            active_gids = {g["guest_id"] for g in board["guests"] if g.get("attendance_status") != "cancelled"}
            dated_trips = [
                tr for tr in board["trips"]
                if tr.get("guest_id") in active_gids and str(tr.get("trip_date") or "").strip()
            ]
            p = out_dir / "接送机派车单.xlsx"
            if dated_trips or tf_plans:
                mode_lbl = {"bus": "大巴批次", "car": "单独派车", "self": "自行安排", "host": "交由邀请人"}
                blocks_map: dict[str, dict[str, Any]] = {}
                for tr in dated_trips:
                    day, code, eff_time, station = _extract_transfer_leg_info(tr)
                    if not day:
                        continue
                    direction = "departure" if tr.get("direction") == "departure" else "arrival"
                    bid = f"{day}|{direction}|{station}|{code}"
                    blk = blocks_map.setdefault(bid, {
                        "block_id": bid,
                        "day": day,
                        "direction": direction,
                        "station": station,
                        "code": code,
                        "time": eff_time,
                        "guest_ids": [],
                    })
                    if not blk["time"] and eff_time:
                        blk["time"] = eff_time
                    if tr["guest_id"] not in blk["guest_ids"]:
                        blk["guest_ids"].append(tr["guest_id"])

                room_hotel_by_id = {str(rm.get("room_id") or ""): str(rm.get("hotel_name") or "").strip() for rm in (board.get("rooms") or []) if isinstance(rm, dict)}
                guest_stays_map: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
                for st in (board.get("room_stays") or []):
                    if not isinstance(st, dict):
                        continue
                    gid_st = str(st.get("guest_id") or "")
                    hname = room_hotel_by_id.get(str(st.get("room_id") or ""), "")
                    if gid_st and hname:
                        guest_stays_map[gid_st].append((str(st.get("check_in") or ""), str(st.get("check_out") or ""), hname))
                guest_slot_hotel: dict[str, str] = {}
                for rm in (board.get("rooms") or []):
                    if not isinstance(rm, dict):
                        continue
                    hname = str(rm.get("hotel_name") or "").strip()
                    for sl in (rm.get("slots") or []):
                        if isinstance(sl, dict) and sl.get("type") == "guest" and sl.get("guest_id") and hname:
                            guest_slot_hotel.setdefault(str(sl["guest_id"]), hname)

                def _guest_hotel_for_dir(gid_x: str, direction_x: str) -> str:
                    stays_x = guest_stays_map.get(gid_x)
                    if stays_x:
                        ordered = sorted(stays_x, key=lambda t: t[0] if direction_x == "arrival" else t[1])
                        return ordered[0][2] if direction_x == "arrival" else ordered[-1][2]
                    if gid_x in guest_slot_hotel:
                        return guest_slot_hotel[gid_x]
                    gx = guest_map.get(gid_x) or {}
                    return str(gx.get("hotel_name") or gx.get("hotel") or "").strip() or "未分店"

                batch_rows = [["日期", "方向", "站点/机场", "航班/车次", "时刻", "总人数", "随车人数", "安排方式", "大巴/车辆", "司机及电话", "核定座位", "发车时间", "跟车人", "涉及酒店", "备注", "随车人员名单(含手机/酒店)"]]
                scatter_rows = [["日期", "方向", "站点/机场", "航班/车次", "姓名", "本人手机", "部门", "身份", "入住酒店", "邀请人", "邀请人电话", "归类原因", "处理方式", "备注"]]
                for blk in sorted(blocks_map.values(), key=lambda x: (x["day"], 0 if x["direction"] == "arrival" else 1, x["time"] or "99:99", x["station"], x["code"])):
                    bid = blk["block_id"]
                    pl = tf_plans.get(bid) if isinstance(tf_plans.get(bid), dict) else {}
                    mode = str(pl.get("mode") or "")
                    bus_ids = pl.get("bus_ids") if isinstance(pl.get("bus_ids"), list) else []
                    bus_objs = [fleet_map[x] for x in bus_ids if x in fleet_map]
                    seats_sum = sum(int(v.get("seats") or 0) for v in bus_objs)
                    veh_parts = [f"{v.get('name', '')}({v.get('plate', '')})" if v.get("plate") else str(v.get("name", "")) for v in bus_objs]
                    if pl.get("custom_vehicle"):
                        veh_parts.append(str(pl["custom_vehicle"]))
                    driver_parts = [
                        " ".join(x for x in [str(v.get("driver") or "").strip(), str(v.get("phone") or "").strip()] if x)
                        for v in bus_objs
                    ]
                    driver_parts = [x for x in driver_parts if x]
                    riders = []
                    hotel_counts: dict[str, int] = defaultdict(int)
                    for gid in blk["guest_ids"]:
                        ov = tf_overrides.get(f"{bid}::{gid}")
                        g = guest_map.get(gid) or {}
                        role_s = "员工" if int(g.get("is_staff") or 0) == 1 else "客户"
                        h_lbl = _guest_hotel_for_dir(gid, blk["direction"])
                        mob_s = str(g.get("mobile") or "").strip()
                        if isinstance(ov, dict) and ov.get("mode"):
                            scatter_rows.append([
                                blk["day"],
                                "接机" if blk["direction"] == "arrival" else "送机",
                                blk["station"],
                                blk["code"],
                                g.get("name") or gid,
                                mob_s,
                                g.get("dept") or "",
                                role_s,
                                h_lbl,
                                g.get("inviter") or "",
                                g.get("inviter_phone") or "",
                                "批次内例外",
                                mode_lbl.get(ov.get("mode"), ov.get("mode")),
                                ov.get("note") or "",
                            ])
                        else:
                            hotel_counts[h_lbl] += 1
                            extra = "/".join(x for x in [mob_s, h_lbl if h_lbl != "未分店" else ""] if x)
                            riders.append(f"{g.get('name') or gid}({extra})" if extra else (g.get("name") or gid))
                    if mode in ("car", "self", "host") or (len(blk["guest_ids"]) < 6 and mode != "bus"):
                        for gid in blk["guest_ids"]:
                            if f"{bid}::{gid}" in tf_overrides:
                                continue
                            g = guest_map.get(gid) or {}
                            role_s = "员工" if int(g.get("is_staff") or 0) == 1 else "客户"
                            h_lbl = _guest_hotel_for_dir(gid, blk["direction"])
                            scatter_rows.append([
                                blk["day"],
                                "接机" if blk["direction"] == "arrival" else "送机",
                                blk["station"],
                                blk["code"],
                                g.get("name") or gid,
                                str(g.get("mobile") or "").strip(),
                                g.get("dept") or "",
                                role_s,
                                h_lbl,
                                g.get("inviter") or "",
                                g.get("inviter_phone") or "",
                                "零散小批次" if len(blk["guest_ids"]) < 6 else "非大巴批次",
                                mode_lbl.get(mode, "待安排") if mode else "待安排",
                                pl.get("note") or "",
                            ])
                    hotel_summary = "、".join(f"{h}({c}人)" for h, c in sorted(hotel_counts.items(), key=lambda kv: (-kv[1], kv[0])))
                    batch_rows.append([
                        blk["day"],
                        "接机" if blk["direction"] == "arrival" else "送机",
                        blk["station"],
                        blk["code"],
                        blk["time"],
                        str(len(blk["guest_ids"])),
                        str(len(riders)),
                        mode_lbl.get(mode, "待安排") if mode else "待安排",
                        "、".join(veh_parts),
                        "、".join(driver_parts),
                        str(seats_sum) if seats_sum else "",
                        pl.get("depart_time") or "",
                        pl.get("leader") or "",
                        hotel_summary,
                        pl.get("note") or "",
                        "、".join(riders),
                    ])
                _write_xlsx_sheets(p, [("大巴批次派车单", batch_rows), ("零散及特殊接送明细表", scatter_rows)])
            else:
                rows = [["方向", "车次", "发车时间", "上车点", "司机", "电话", "座位", "乘车人（含占位）"]]
                for tf in board["transfers"]:
                    names = [
                        guest_map.get(sl["guest_id"], {}).get("name", sl["guest_id"])
                        if sl["type"] == "guest"
                        else f"[{sl['label']}]"
                        for sl in tf["slots"]
                    ]
                    rows.append([
                        "接机" if tf["direction"] == "pickup" else "送机",
                        tf["label"] or tf["transfer_id"],
                        tf["depart_time"],
                        tf["pickup_point"],
                        tf["driver_name"],
                        tf["driver_phone"],
                        f"{len(tf['slots'])}/{tf['capacity']}",
                        "、".join(names),
                    ])
                _write_xlsx_table(p, "接送机派车单", rows)
            exported.append(str(p))

        if kind in ("all", "rooms"):
            stays = board.get("room_stays") or []
            stays_by_room: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for st in stays:
                stays_by_room[st["room_id"]].append(st)
            rows = [["酒店", "房型", "房号", "核定床位", "入住人（含占位）", "性别", "部门", "入住日期", "退房日期", "晚数", "已确认入住晚数", "锁定", "参考单价", "换房/备注"]]
            allowed_hset = {str(x).strip() for x in (allowed_hotel_ids or []) if str(x).strip()}
            for rm in board["rooms"]:
                if allowed_hset and str(rm.get("hotel_id") or "").strip() not in allowed_hset:
                    continue
                max_cap = int(rm["capacity"]) + int(rm.get("extra_cap") or 0)
                uprice_s = str(rm.get("unit_price") or "") if float(rm.get("unit_price") or 0) > 0 else ""
                lock_s = "已锁定" if int(rm.get("locked") or 0) else ""
                rm_stays = sorted(stays_by_room.get(rm["room_id"], []), key=lambda x: (x.get("check_in") or "", x.get("guest_id") or ""))
                placeholders = [sl for sl in rm["slots"] if sl["type"] == "placeholder"]
                if not rm_stays and not placeholders:
                    rows.append([rm["hotel_name"], rm["room_type"], rm["room_no"], str(max_cap), "（空房）", "", "", "", "", "", "", lock_s, uprice_s, rm["late_arrival_note"] or rm["source_note"]])
                    continue
                for st in rm_stays:
                    g = guest_map.get(st["guest_id"]) or {}
                    nights = len(_iter_iso_dates(st["check_in"], st["check_out"]))
                    ci_cnt = len(st.get("checked_in_days") or [])
                    sw_parts = []
                    if st.get("switched_from"):
                        sw_parts.append(f"自 {st['switched_from']} 换入")
                    if st.get("switched_to"):
                        sw_parts.append(f"后续换至 {st['switched_to']}")
                    if st.get("note"):
                        sw_parts.append(st["note"])
                    rows.append([
                        rm["hotel_name"],
                        rm["room_type"],
                        rm["room_no"],
                        str(max_cap),
                        g.get("name") or st["guest_id"],
                        g.get("gender") or "",
                        g.get("dept") or "",
                        st["check_in"],
                        st["check_out"],
                        str(nights),
                        f"{ci_cnt}/{nights}",
                        lock_s,
                        uprice_s,
                        "；".join(sw_parts) or rm["late_arrival_note"] or rm["source_note"],
                    ])
                for ph in placeholders:
                    rows.append([rm["hotel_name"], rm["room_type"], rm["room_no"], str(max_cap), f"[{ph.get('label') or '单住占位'}]", "", "", "", "", "", "", lock_s, uprice_s, "单住占位"])
            p = out_dir / "住宿分房表.xlsx"
            _write_xlsx_table(p, "住宿分房表", rows)
            exported.append(str(p))

        if kind in ("all", "meals"):
            rows = [["日期", "餐次", "地点", "桌号", "占用", "就餐人（含预留空位）", "忌口汇总"]]
            for ml in board["meals"]:
                names = []
                diets = []
                for sl in ml["slots"]:
                    if sl["type"] == "guest":
                        g = guest_map.get(sl["guest_id"], {})
                        names.append(g.get("name", sl["guest_id"]))
                        if g.get("diet_note"):
                            diets.append(f"{g.get('name', '')}:{g['diet_note']}")
                    else:
                        names.append(f"[{sl['label']}]")
                rows.append([
                    ml["meal_date"],
                    ml["meal_slot"],
                    ml["venue"],
                    ml["table_no"],
                    f"{len(ml['slots'])}/{ml['capacity']}",
                    "、".join(names),
                    "；".join(diets),
                ])
            p = out_dir / "用餐排桌表.xlsx"
            _write_xlsx_table(p, "用餐排桌表", rows)
            exported.append(str(p))

        return exported

    # === v1.6.3 Authoritative Master Guest Upsert & Strict-Validated Sheet Import ===

    @staticmethod
    def _norm_import_gender(val: Any) -> tuple[str, str]:
        s = str(val or "").strip()
        if not s or s in {"-", "—", "/"}:
            return "", ""
        if s in {"男", "M", "m", "male", "Male", "先生"}:
            return "男", ""
        if s in {"女", "F", "f", "female", "Female", "女士"}:
            return "女", ""
        return "", f"性别值无效「{s}」（仅允许 男 / 女 / 留空）"

    @staticmethod
    def _norm_import_date(val: Any, col_label: str) -> tuple[str, str]:
        if val is None:
            return "", ""
        if hasattr(val, "strftime"):
            try:
                return val.strftime("%Y-%m-%d"), ""
            except Exception:
                pass
        s = str(val).strip()
        if not s or s in {"-", "—", "/", "待定"}:
            return "", ""
        s_clean = s.split(" ")[0].replace("/", "-").replace(".", "-").replace("年", "-").replace("月", "-").replace("日", "")
        m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", s_clean)
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 2000 <= y <= 2100:
                try:
                    return date(y, mo, d).isoformat(), ''
                except ValueError:
                    pass
        m2 = re.match(r"^(\d{1,2})-(\d{1,2})$", s_clean)
        if m2:
            mo, d = int(m2.group(1)), int(m2.group(2))
            if 1 <= mo <= 12 and 1 <= d <= 31:
                yr = datetime.now().year
                return f"{yr:04d}-{mo:02d}-{d:02d}", ""
        return "", f"{col_label}格式无效「{s}」（应为 YYYY-MM-DD，如 2026-12-24）"

    @staticmethod
    def _norm_import_attendance(val: Any) -> tuple[str, str]:
        s = str(val or "").strip()
        if not s or s in {"-", "—"}:
            return "", ""
        sl = s.lower()
        if sl in {"confirmed", "active", "normal", "正常", "正常出席", "确认", "已确认", "成行", "有效"}:
            return "confirmed", ""
        if sl in {"cancelled", "canceled", "未成行", "取消", "已取消", "不参加", "退团"}:
            return "cancelled", ""
        return "", f"出席状态无效「{s}」（仅允许 正常出席 / 未成行）"

    @staticmethod
    def _norm_import_staff(val: Any) -> tuple[int | None, str]:
        if val is None:
            return None, ""
        s = str(val).strip()
        if not s or s in {"-", "—"}:
            return None, ""
        sl = s.lower()
        if sl in {"1", "true", "yes", "是", "员工", "工作人员", "内部", "内部员工"}:
            return 1, ""
        if sl in {"0", "false", "no", "否", "客户", "嘉宾", "外部", "外部嘉宾"}:
            return 0, ""
        return None, f"人员类型无效「{s}」（仅允许 员工 / 嘉宾 / 是 / 否）"

    @staticmethod
    def _norm_import_mobile(val: Any) -> tuple[str, str]:
        if val is None:
            return "", ""
        if isinstance(val, float) and val.is_integer():
            s = str(int(val))
        else:
            s = str(val).strip()
        if not s or s in {"-", "—", "待补", "/"}:
            return "", ""
        if re.search(r"[\u4e00-\u9fff]", s):
            return "", f"手机号格式异常「{s}」（不能包含汉字）"
        cleaned = re.sub(r"[\s\-()（）]+", "", s)
        if not re.match(r"^\+?\d{7,15}$", cleaned):
            return "", f"手机号格式异常「{s}」（应为 7~15 位数字）"
        return cleaned, ""

    def _rewrite_guest_ids_conn(self, conn: sqlite3.Connection, mapping: dict[str, str]) -> dict[str, int]:
        """Atomically rewrite guest_ids across all tables and meta JSON entries within an active transaction."""
        clean_map = {str(k).strip(): str(v).strip() for k, v in (mapping or {}).items() if k and v and k != v}
        if not clean_map:
            return {"guests": 0, "trips": 0, "room_stays": 0, "rooms": 0, "meals": 0, "transfers": 0}

        counts = {"guests": 0, "trips": 0, "room_stays": 0, "rooms": 0, "meals": 0, "transfers": 0}
        now = _now_iso()

        # 1. guests table
        for old_gid, new_gid in clean_map.items():
            cur = conn.execute("UPDATE guests SET guest_id = ?, updated_at = ? WHERE guest_id = ?", (new_gid, now, old_gid))
            counts["guests"] += cur.rowcount

        # 2. trips table (both guest_id and embedded trip_id)
        for tr in conn.execute("SELECT trip_id, guest_id, direction FROM trips").fetchall():
            old_gid = str(tr["guest_id"] or "")
            new_gid = clean_map.get(old_gid)
            if not new_gid:
                continue
            old_tid = str(tr["trip_id"] or "")
            prefix = "dep" if str(tr["direction"] or "") == "departure" else "arr"
            new_tid = old_tid.replace(old_gid, new_gid) if old_gid in old_tid else f"trp_{prefix}_{new_gid}"
            if new_tid == old_tid:
                conn.execute("UPDATE trips SET guest_id = ? WHERE trip_id = ?", (new_gid, old_tid))
            else:
                conn.execute("UPDATE trips SET trip_id = ?, guest_id = ? WHERE trip_id = ?", (new_tid, new_gid, old_tid))
            counts["trips"] += 1

        # 3. room_stays table (both guest_id and embedded stay_id)
        for st in conn.execute("SELECT stay_id, guest_id FROM room_stays").fetchall():
            old_gid = str(st["guest_id"] or "")
            new_gid = clean_map.get(old_gid)
            if not new_gid:
                continue
            old_sid = str(st["stay_id"] or "")
            new_sid = old_sid.replace(old_gid, new_gid) if old_gid in old_sid else old_sid
            if new_sid == old_sid:
                conn.execute("UPDATE room_stays SET guest_id = ? WHERE stay_id = ?", (new_gid, old_sid))
            else:
                conn.execute("UPDATE room_stays SET stay_id = ?, guest_id = ? WHERE stay_id = ?", (new_sid, new_gid, old_sid))
            counts["room_stays"] += 1

        # 4. rooms / meals / transfers slots_json
        for tbl, id_col in (("rooms", "room_id"), ("meals", "meal_id"), ("transfers", "transfer_id")):
            for row in conn.execute(f"SELECT {id_col}, slots_json FROM {tbl}").fetchall():
                slots = _normalize_slots(row["slots_json"])
                changed = False
                for sl in slots:
                    if sl.get("type") == "guest" and sl.get("guest_id") in clean_map:
                        sl["guest_id"] = clean_map[sl["guest_id"]]
                        changed = True
                if changed:
                    conn.execute(
                        f"UPDATE {tbl} SET slots_json = ? WHERE {id_col} = ?",
                        (json.dumps(slots, ensure_ascii=False), row[id_col]),
                    )
                    counts[tbl] += 1

        # 5. meta JSON keys referencing guest_id
        tf_ov = self._load_meta_json(conn, "transfer_guest_overrides", {})
        if isinstance(tf_ov, dict) and tf_ov:
            new_ov: dict[str, Any] = {}
            ov_changed = False
            for k, v in tf_ov.items():
                ks = str(k)
                replaced_k = ks
                if "::" in ks:
                    idx_sep = ks.find("::")
                    head, tail = ks[:idx_sep], ks[idx_sep + 2:]
                    if tail in clean_map:
                        replaced_k = f"{head}::{clean_map[tail]}"
                        ov_changed = True
                new_ov[replaced_k] = v
            if ov_changed:
                self._save_meta_json(conn, "transfer_guest_overrides", new_ov)

        mg_ap = self._load_meta_json(conn, "mixed_gender_approvals", {})
        if isinstance(mg_ap, dict) and mg_ap:
            new_mg: dict[str, Any] = {}
            mg_changed = False
            for k, v in mg_ap.items():
                ks = str(k)
                if "|" in ks:
                    rm_part, g_part = ks.split("|", 1)
                    g_items = [x.strip() for x in g_part.split(",") if x.strip()]
                    mapped_g = [clean_map.get(x, x) for x in g_items]
                    if mapped_g != g_items:
                        mg_changed = True
                    new_k = f"{rm_part}|{','.join(sorted(mapped_g))}"
                    new_mg[new_k] = v
                else:
                    new_mg[ks] = v
            if mg_changed:
                self._save_meta_json(conn, "mixed_gender_approvals", new_mg)

        baseline = self._load_meta_json(conn, "master_sync_baseline", None)
        if isinstance(baseline, dict) and isinstance(baseline.get("master_guest_ids"), list):
            old_ids = baseline["master_guest_ids"]
            new_ids = [clean_map.get(str(x), str(x)) for x in old_ids]
            if new_ids != old_ids:
                baseline["master_guest_ids"] = new_ids
                self._save_meta_json(conn, "master_sync_baseline", baseline)

        auth_map = self._load_meta_json(conn, "online_master_authority", {})
        if isinstance(auth_map, dict) and auth_map:
            new_auth = {clean_map.get(str(k), str(k)): v for k, v in auth_map.items()}
            if new_auth != auth_map:
                self._save_meta_json(conn, "online_master_authority", new_auth)

        for list_key in ("master_backfill_queue", "master_sync_alerts"):
            lst = self._load_meta_json(conn, list_key, [])
            if isinstance(lst, list) and lst:
                l_changed = False
                for item in lst:
                    if isinstance(item, dict) and str(item.get("guest_id") or "") in clean_map:
                        item["guest_id"] = clean_map[str(item["guest_id"])]
                        l_changed = True
                if l_changed:
                    self._save_meta_json(conn, list_key, lst)

        # Clear room undo stack so undoing cannot resurrect old legacy guest_ids
        self._save_meta_json(conn, "room_undo_stack", [])
        return counts

    def migrate_legacy_guest_ids(self, task_id: str) -> dict[str, Any]:
        """Atomically migrate all legacy non-opaque guest_ids in a project DB to `gst_<10 hex>`."""
        with self.transaction(task_id) as conn:
            rows = conn.execute("SELECT guest_id FROM guests ORDER BY rowid ASC").fetchall()
            used = {str(r["guest_id"]) for r in rows}
            mapping: dict[str, str] = {}
            for r in rows:
                old_gid = str(r["guest_id"] or "").strip()
                if not old_gid or _is_opaque_guest_id(old_gid):
                    continue
                new_gid = _make_guest_id()
                while new_gid in used:
                    new_gid = _make_guest_id()
                used.add(new_gid)
                mapping[old_gid] = new_gid
            if not mapping:
                return {"migrated": 0, "counts": {}, "mapping_count": 0}
            counts = self._rewrite_guest_ids_conn(conn, mapping)
            return {"migrated": len(mapping), "counts": counts, "mapping_count": len(mapping)}

    def upsert_master_guest(
        self,
        task_id: str,
        payload: dict[str, Any],
        *,
        actor: str = "汇总表权威维护",
        origin: str = "human",
        allow_new_extra_cols: bool = True,
    ) -> dict[str, Any]:
        """Partial updates never clear fields that the caller did not supply."""
        with self.transaction(task_id) as conn:
            incoming = dict(payload)
            req_gid = str(incoming.get("guest_id") or "").strip()
            old = None
            if req_gid:
                old = conn.execute("SELECT * FROM guests WHERE guest_id = ?", (req_gid,)).fetchone()
            if old is None:
                in_idv = str(incoming.get("id_card") or "").strip()
                if len(in_idv) >= 10:
                    old = conn.execute(
                        "SELECT * FROM guests WHERE id_card = ? AND id_card != ''",
                        (in_idv,),
                    ).fetchone()
            if old is None:
                in_nm = str(incoming.get("name") or "").strip()
                in_dp = str(incoming.get("dept") or "").strip()
                if in_nm:
                    old = conn.execute(
                        "SELECT * FROM guests WHERE name = ? AND dept = ?",
                        (in_nm, in_dp),
                    ).fetchone()
            gid = str(old["guest_id"]) if old else (req_gid or _make_guest_id())
            # If a legacy human-readable guest_id is renamed/replaced in place, migrate it to an opaque ID cleanly
            if old is not None and not _is_opaque_guest_id(gid):
                new_nm = str(incoming.get("name") or old["name"] or "").strip()
                new_dp = str(incoming.get("dept") or old["dept"] or "").strip()
                if new_nm != str(old["name"] or "").strip() or new_dp != str(old["dept"] or "").strip():
                    new_gid = _make_guest_id()
                    while conn.execute("SELECT 1 FROM guests WHERE guest_id = ?", (new_gid,)).fetchone():
                        new_gid = _make_guest_id()
                    self._rewrite_guest_ids_conn(conn, {gid: new_gid})
                    gid = new_gid
                    old = conn.execute("SELECT * FROM guests WHERE guest_id = ?", (gid,)).fetchone()
                    incoming["guest_id"] = gid
            merged = dict(old) if old else {}
            if old:
                merged["guest_id"] = gid
                for tr in conn.execute("SELECT * FROM trips WHERE guest_id = ?", (gid,)):
                    prefix = "dep" if tr["direction"] == "departure" else "arr"
                    for key, column in {"date": "trip_date", "flight": "transport_no", "time": "trip_time", "route": "route", "remark": "remark"}.items():
                        merged[f"{prefix}_{key}"] = tr[column]
            merged.update(incoming)
            merged["guest_id"] = gid
            result = self._upsert_master_guest(
                task_id,
                merged,
                actor=actor,
                origin=origin,
                allow_new_extra_cols=allow_new_extra_cols,
            )
            return result

    @classmethod
    def _norm_import_dates_multi(cls, val: Any, col_label: str) -> tuple[list[str], str]:
        if val is None:
            return [], ""
        if hasattr(val, "strftime"):
            d, err = cls._norm_import_date(val, col_label)
            return ([d] if d else []), err
        raw = str(val).strip()
        if not raw or raw in {"-", "—", "/", "待定"}:
            return [], ""
        # Single date in YYYY/MM/DD or MM/DD form must NOT be split by '/'
        if re.match(r"^(?:\d{4}[-/.])?\d{1,2}[-/.]\d{1,2}$", raw):
            d, err = cls._norm_import_date(raw, col_label)
            return ([d] if d else []), err
        if re.search(r"[；;、,，]|\s+/\s+", raw):
            segs = [x.strip() for x in re.split(r"\s*[；;、,，]+\s*|\s+/\s+", raw) if x.strip()]
            if len(segs) > 1:
                out: list[str] = []
                for seg in segs:
                    d, err = cls._norm_import_date(seg, col_label)
                    if err:
                        return [], err
                    if d:
                        out.append(d)
                return out, ""
        d, err = cls._norm_import_date(raw, col_label)
        return ([d] if d else []), err

    def _upsert_master_guest(
        self,
        task_id: str,
        payload: dict[str, Any],
        *,
        actor: str = "汇总表权威维护",
        origin: str = "human",
        allow_new_extra_cols: bool = True,
    ) -> dict[str, Any]:
        """Authoritative single-guest upsert from Master table: writes guests + arrival/departure trips directly."""
        if not isinstance(payload, dict):
            raise ValueError("参数无效")
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValueError("姓名不能为空")
        dept = str(payload.get("dept") or "").strip()
        gender, g_err = self._norm_import_gender(payload.get("gender"))
        if g_err:
            raise ValueError(g_err)
        mobile, m_err = self._norm_import_mobile(payload.get("mobile"))
        if m_err:
            raise ValueError(m_err)
        id_card = str(payload.get("id_card") or "").strip()
        vip_level = str(payload.get("vip_level") or "").strip()
        diet_note = str(payload.get("diet_note") or "").strip()
        inviter = str(payload.get("inviter") or "").strip()
        inviter_phone = str(payload.get("inviter_phone") or "").strip()
        source_note = str(payload.get("source_note") or "").strip()

        staff_val, st_err = self._norm_import_staff(payload.get("is_staff"))
        if st_err:
            raise ValueError(st_err)
        att_val, att_err = self._norm_import_attendance(payload.get("attendance_status"))
        if att_err:
            raise ValueError(att_err)
        attendance_status = att_val or "confirmed"

        arr_dates, ad_err = self._norm_import_dates_multi(payload.get("arr_date"), "去程日期")
        if ad_err:
            raise ValueError(ad_err)
        arr_date = arr_dates[-1] if arr_dates else ""
        dep_dates, dd_err = self._norm_import_dates_multi(payload.get("dep_date"), "返程日期")
        if dd_err:
            raise ValueError(dd_err)
        dep_date = dep_dates[0] if dep_dates else ""
        arr_flight = _normalize_transport_no(payload.get("arr_flight"))
        arr_time = str(payload.get("arr_time") or "").strip()
        arr_route = str(payload.get("arr_route") or "").strip()
        arr_remark = str(payload.get("arr_remark") or "").strip()
        dep_flight = _normalize_transport_no(payload.get("dep_flight"))
        dep_time = str(payload.get("dep_time") or "").strip()
        dep_route = str(payload.get("dep_route") or "").strip()
        dep_remark = str(payload.get("dep_remark") or "").strip()

        now = _now_iso()
        req_gid = str(payload.get("guest_id") or "").strip()

        with self._connect(task_id) as conn:
            existing = None
            if req_gid:
                existing = conn.execute("SELECT * FROM guests WHERE guest_id = ?", (req_gid,)).fetchone()
            if existing is None and len(id_card) >= 10:
                existing = conn.execute("SELECT * FROM guests WHERE id_card = ? AND id_card != ''", (id_card,)).fetchone()
            if existing is None:
                existing = conn.execute("SELECT * FROM guests WHERE name = ? AND dept = ?", (name, dept)).fetchone()
            gid = str(existing["guest_id"]) if existing else (req_gid or _make_guest_id())
            is_new = existing is None
            eff_staff = (staff_val if staff_val is not None else (int(existing["is_staff"] or 0) if existing else 0))
            eff_note = source_note or (str(existing["source_note"] or "") if existing else actor)
            cur_extra = self._parse_extra_fields(existing["extra_fields_json"]) if existing else {}
            in_extra = payload.get("extra_fields")
            if isinstance(in_extra, dict):
                is_agent_write = str(origin or "").strip().lower() == "agent"
                prev_ec = self._load_meta_json(conn, "master_extra_columns", [])
                merged_ec = order_master_extra_columns(prev_ec if isinstance(prev_ec, list) else [])
                allowed_extra_set = set(merged_ec) | set(STANDARD_TICKET_EXTRA_COLS)
                non_empty_keys: list[str] = []
                for ek, ev in in_extra.items():
                    ek_s = self._clean_extra_header(ek)
                    if not ek_s:
                        continue
                    ev_s = str(ev or "").strip()
                    if ev_s:
                        if is_agent_write and ek_s in DEPRECATED_TICKET_EXTRA_KEYS:
                            raise ValueError(
                                f"禁止写入笼统旧票务列「{ek_s}」，请改用标准 6 列：{' / '.join(STANDARD_TICKET_EXTRA_COLS)}"
                            )
                        if is_agent_write and ek_s in DUPLICATE_CORE_EXTRA_KEYS:
                            continue
                        if is_agent_write and (not allow_new_extra_cols) and ek_s not in allowed_extra_set:
                            allowed_preview = "、".join(order_master_extra_columns(list(allowed_extra_set)))
                            raise ValueError(
                                f"当前项目已锁定表头，禁止 AI 新建扩展列「{ek_s}」。允许写入的扩展列：{allowed_preview}（如需新增列请在项目设置中开启「允许 AI 自动新增扩展列」）"
                            )
                        cur_extra[ek_s] = ev_s
                        non_empty_keys.append(ek_s)
                    else:
                        cur_extra.pop(ek_s, None)
                if non_empty_keys:
                    changed_ec = False
                    for nk in non_empty_keys:
                        if nk not in merged_ec and nk not in DUPLICATE_CORE_EXTRA_KEYS and nk not in DEPRECATED_TICKET_EXTRA_KEYS:
                            merged_ec.append(nk)
                            changed_ec = True
                    if changed_ec:
                        self._save_meta_json(conn, "master_extra_columns", order_master_extra_columns(merged_ec))
            # Auto-deduplicate redundant extra keys once standard mobile / id_card is populated
            if mobile or (existing and str(existing["mobile"] or "").strip()):
                for dup_k in ("手机号", "手机", "手机号码", "电话", "联系电话"):
                    cur_extra.pop(dup_k, None)
            if id_card or (existing and str(existing["id_card"] or "").strip()):
                for dup_k in ("身份证号", "身份证", "证件号", "证件号码"):
                    cur_extra.pop(dup_k, None)

            conn.execute(
                """
                INSERT INTO guests(
                    guest_id, name, dept, gender, mobile, id_card, is_staff, vip_level,
                    diet_note, inviter, inviter_phone, extra_fields_json, status, attendance_status,
                    review_state, source_note, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, 'human_edited', ?, ?)
                ON CONFLICT(guest_id) DO UPDATE SET
                    name=excluded.name,
                    dept=excluded.dept,
                    gender=excluded.gender,
                    mobile=excluded.mobile,
                    id_card=excluded.id_card,
                    is_staff=excluded.is_staff,
                    vip_level=excluded.vip_level,
                    diet_note=excluded.diet_note,
                    inviter=excluded.inviter,
                    inviter_phone=excluded.inviter_phone,
                    extra_fields_json=excluded.extra_fields_json,
                    attendance_status=excluded.attendance_status,
                    review_state='human_edited',
                    source_note=excluded.source_note,
                    updated_at=excluded.updated_at
                """,
                (
                    gid, name, dept, gender, mobile, id_card, eff_staff, vip_level,
                    diet_note, inviter, inviter_phone, json.dumps(cur_extra, ensure_ascii=False),
                    attendance_status, eff_note, now,
                ),
            )

            # Upsert arrival / departure trips when any trip field was provided in payload
            for direction, prefix, d_val, d_list, f_val, t_val, r_val, rk_val in (
                ("arrival", "arr", arr_date, arr_dates, arr_flight, arr_time, arr_route, arr_remark),
                ("departure", "dep", dep_date, dep_dates, dep_flight, dep_time, dep_route, dep_remark),
            ):
                has_keys = any(f"{prefix}_{k}" in payload for k in ("date", "flight", "time", "route", "remark"))
                if not has_keys:
                    continue
                trp_id = f"trp_{prefix}_{gid}"
                cur_t = conn.execute("SELECT * FROM trips WHERE guest_id = ? AND direction = ?", (gid, direction)).fetchone()
                is_agent_origin = str(origin or "").strip().lower() == "agent"
                if not (d_val or f_val or t_val or r_val or rk_val):
                    if cur_t is not None:
                        clear_state = "confirmed" if is_agent_origin else "human_edited"
                        conn.execute(
                            """
                            UPDATE trips SET transport_no='', trip_date='', trip_time='', eta='', route='', remark='',
                                parse_status='empty', review_state=?, source_note=?, updated_at=?
                            WHERE trip_id=?
                            """,
                            (clear_state, actor, now, cur_t["trip_id"]),
                        )
                else:
                    eff_tid = cur_t["trip_id"] if cur_t else trp_id
                    eta = f"{d_val} {t_val}".strip() if (d_val or t_val) else ""
                    p_status = "clean" if f_val else "empty"
                    if f_val:
                        prev_legs = _parse_legs_json(cur_t["legs_json"]) if cur_t else []
                        rebuilt_legs = _rebuild_legs_from_transport(f_val, d_val, direction, prev_legs=prev_legs)
                        if len(d_list) > 1:
                            for idx_l, seg_d in enumerate(d_list):
                                if idx_l < len(rebuilt_legs) and seg_d:
                                    rebuilt_legs[idx_l]["date"] = seg_d
                        elif len(d_list) == 1 and d_val:
                            if len(rebuilt_legs) == 1:
                                rebuilt_legs[0]["date"] = d_val
                            elif cur_t is None or str(cur_t["trip_date"] or "").strip() != d_val:
                                for lg_it in rebuilt_legs:
                                    if lg_it.get("is_primary"):
                                        lg_it["date"] = d_val
                        legs_json = json.dumps(rebuilt_legs, ensure_ascii=False)
                    else:
                        legs_json = "[]"
                    prev_state = str(cur_t["review_state"] or "confirmed") if cur_t else "confirmed"
                    prev_t = str(cur_t["trip_time"] or "").strip() if cur_t else ""
                    prev_r = str(cur_t["route"] or "").strip() if cur_t else ""
                    time_edited = bool(t_val and t_val != prev_t)
                    route_edited = bool(r_val and r_val != prev_r)
                    if is_agent_origin:
                        eff_trip_state = prev_state if prev_state == "human_edited" else "confirmed"
                    else:
                        eff_trip_state = "human_edited" if (time_edited or route_edited or prev_state == "human_edited") else "confirmed"
                    conn.execute(
                        """
                        INSERT INTO trips(
                            trip_id, guest_id, direction, transport_no, terminal, eta,
                            trip_date, trip_time, route, remark, raw_text, parse_status,
                            raw_hash, legs_json, status, review_state, source_note, updated_at
                        ) VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, '', ?, 'ontime', ?, ?, ?)
                        ON CONFLICT(trip_id) DO UPDATE SET
                            transport_no=excluded.transport_no,
                            eta=excluded.eta,
                            trip_date=excluded.trip_date,
                            trip_time=excluded.trip_time,
                            route=excluded.route,
                            remark=excluded.remark,
                            raw_text=excluded.raw_text,
                            parse_status=excluded.parse_status,
                            legs_json=excluded.legs_json,
                            review_state=excluded.review_state,
                            source_note=excluded.source_note,
                            updated_at=excluded.updated_at
                        """,
                        (
                            eff_tid, gid, direction, f_val, eta,
                            d_val, t_val, r_val, rk_val,
                            f"{d_val} {f_val} {t_val}".strip(), p_status, legs_json, eff_trip_state, actor, now,
                        ),
                    )

            # Clear stale sync alerts for this guest since master was authoritatively edited
            sa_list = self._load_meta_json(conn, "master_sync_alerts", [])
            if isinstance(sa_list, list) and sa_list:
                changed_sa = False
                for a in sa_list:
                    if isinstance(a, dict) and str(a.get("guest_id") or "") == gid and not a.get("resolved"):
                        a["resolved"] = True
                        a["resolved_at"] = now
                        a["resolve_note"] = actor
                        changed_sa = True
                if changed_sa:
                    self._save_meta_json(conn, "master_sync_alerts", sa_list)

            if attendance_status == "cancelled":
                self._release_guest_unsealed_assignments_conn(conn, gid, now)

        return {"ok": True, "guest_id": gid, "created": is_new}

    def backfill_master_extra_fields(self, task_id: str, master_path: str | Path) -> dict[str, Any]:
        """Non-destructively backfill original Excel extra columns onto existing guests without overwriting core edits."""
        headers, rows = read_sheet_table(master_path)
        if not headers:
            return {"ok": False, "error": "未能读取主表表头"}
        name_col = _find_col(headers, ("姓名", "名字"))
        if not name_col:
            return {"ok": False, "error": "主表缺少姓名列"}
        dept_col = _find_col(headers, ("部门", "部局"))
        sex_col = _find_col(headers, ("性别",))
        inviter_phone_col = _find_col(headers, ("邀请人电话", "邀请人手机", "对接人电话", "联络人电话", "邀请人联系方式"))
        mob_candidates = [h for h in headers if h != inviter_phone_col and not any(k in h for k in ("邀请人", "对接人", "联络人"))]
        mob_col = _find_col(mob_candidates, ("手机", "电话", "联系方式")) or _find_col(headers, ("手机", "电话", "联系方式"))
        inviter_col = _find_col(
            [h for h in headers if h != inviter_phone_col and not any(k in h for k in ("电话", "手机"))],
            ("邀请人", "对接人", "联络人", "联系人", "接待人", "负责员工", "邀请方"),
        )
        id_col = _find_col(headers, ("身份证", "证件号"))
        _staff_exclude = ("身份证", "证件", "房型", "房间", "航班", "车次", "票", "餐")
        staff_candidates = [h for h in headers if h != id_col and not any(ex in h for ex in _staff_exclude)]
        staff_col = (
            _find_col(staff_candidates, ("工作人员", "是否工作", "人员类型", "人员类别", "人员属性", "参会身份"))
            or _find_col(staff_candidates, ("身份", "角色", "类别", "类型", "性质"))
        )
        diet_col = _find_col(headers, ("忌口", "饮食", "用餐备注"))
        core_mapped = {c for c in (name_col, dept_col, sex_col, mob_col, id_col, staff_col, diet_col, inviter_col, inviter_phone_col) if c}
        extra_pairs = self._extract_master_extra_headers(headers, core_mapped)
        extra_labels = [lbl for _, lbl in extra_pairs]
        updated = 0
        import_col_specs = self._build_master_import_columns(headers)
        with self._connect(task_id) as conn:
            if import_col_specs:
                self._save_meta_json(conn, "master_import_columns_v2", import_col_specs)
            if extra_labels:
                self._save_meta_json(conn, "master_extra_columns", extra_labels)
            all_g = [dict(r) for r in conn.execute("SELECT guest_id, name, dept, id_card, extra_fields_json FROM guests").fetchall()]
            by_idcard = {str(g["id_card"]).strip(): g for g in all_g if len(str(g.get("id_card") or "").strip()) >= 10}
            by_nd = {(str(g["name"]).strip(), str(g.get("dept") or "").strip()): g for g in all_g}
            by_name: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for g in all_g:
                by_name[str(g["name"]).strip()].append(g)
            for r in rows:
                nm = str(r.get(name_col, "")).strip()
                if not nm or self._is_summary_row_name(nm):
                    continue
                dp = str(r.get(dept_col, "")).strip() if dept_col else ""
                idv = str(r.get(id_col, "")).strip() if id_col else ""
                target_g = by_idcard.get(idv) if len(idv) >= 10 else None
                if target_g is None:
                    target_g = by_nd.get((nm, dp))
                if target_g is None and len(by_name.get(nm) or []) == 1:
                    target_g = by_name[nm][0]
                if target_g is None:
                    continue
                cur_ef = self._parse_extra_fields(target_g.get("extra_fields_json"))
                changed = False
                for raw_h, clean_lbl in extra_pairs:
                    val_x = str(r.get(raw_h, "")).strip()
                    if val_x and not cur_ef.get(clean_lbl):
                        cur_ef[clean_lbl] = val_x
                        changed = True
                if changed:
                    conn.execute(
                        "UPDATE guests SET extra_fields_json = ? WHERE guest_id = ?",
                        (json.dumps(cur_ef, ensure_ascii=False), target_g["guest_id"]),
                    )
                    target_g["extra_fields_json"] = json.dumps(cur_ef, ensure_ascii=False)
                    updated += 1
        return {"ok": True, "extra_columns": extra_labels, "updated_guests": updated}

    @staticmethod
    def _parse_uploaded_tabular(file_bytes: bytes, filename: str) -> tuple[list[str], list[tuple[int, dict[str, Any]]]]:
        """Parse .xlsx/.xlsm/.csv bytes into (headers, [(excel_row_num, row_dict), ...])."""
        from tabular_reader import read_tables
        headers, records = read_tables(file_bytes, filename, max_rows=2000, strict_formulas=True, all_sheets=False)
        return headers, [(int(r['__row__']), {k:v for k,v in r.items() if not k.startswith('__')}) for r in records]

    def preview_sheet_import(
        self,
        task_id: str,
        module: str,
        file_bytes: bytes,
        filename: str,
    ) -> dict[str, Any]:
        """Strictly validate an uploaded Excel/CSV against board schema and compute add/update diff preview."""
        mod = str(module or "master").strip().lower()
        headers, raw_rows = self._parse_uploaded_tabular(file_bytes, filename)
        if not headers:
            raise ValueError("未读取到有效表头")

        # Canonical field -> accepted column aliases
        alias_map: dict[str, tuple[str, ...]] = {
            "guest_id": ("guest_id", "人员ID", "ID"),
            "name": ("姓名", "名字", "嘉宾姓名", "人员姓名"),
            "dept": ("部门", "单位", "部门/单位", "所属部门", "机构"),
            "gender": ("性别",),
            "mobile": ("手机号", "手机", "联系电话", "电话"),
            "id_card": ("身份证号", "身份证", "证件号"),
            "is_staff": ("是否工作人员", "是否员工", "人员类型", "员工/嘉宾", "类型"),
            "vip_level": ("身份/职级", "VIP等级", "VIP", "身份", "职级", "职务"),
            "inviter": ("邀请人", "对接人"),
            "inviter_phone": ("邀请人电话", "对接人电话"),
            "diet_note": ("饮食禁忌/备注", "饮食禁忌", "忌口", "特殊忌口", "餐食备注"),
            "attendance_status": ("出席状态", "成行状态", "状态"),
            "arr_date": ("去程日期", "抵达日期", "到达日期"),
            "arr_flight": ("去程航班/车次", "去程航班", "抵达航班", "航班/车次", "去程车次"),
            "arr_time": ("去程时间", "去程时刻", "抵达时间", "抵达/出发时间"),
            "arr_route": ("去程航线", "去程路线"),
            "arr_remark": ("去程备注",),
            "dep_date": ("返程日期", "离程日期", "出发日期"),
            "dep_flight": ("返程航班/车次", "返程航班", "返程车次"),
            "dep_time": ("返程时间", "返程时刻", "离程时间"),
            "dep_route": ("返程航线", "返程路线"),
            "dep_remark": ("返程备注",),
            "source_note": ("备注", "说明"),
        }

        header_to_field: dict[str, str] = {}
        matched_fields: set[str] = set()
        for h in headers:
            h_clean = self._clean_extra_header(h)
            for fkey, aliases in alias_map.items():
                if h_clean in aliases and fkey not in matched_fields:
                    header_to_field[h_clean] = fkey
                    matched_fields.add(fkey)
                    break
        # Fallback substring match for headers like "志愿者 姓名" or "邀请人（部门）"
        if "name" not in matched_fields:
            for h in headers:
                hc = self._clean_extra_header(h)
                if "姓名" in hc and "邀请人" not in hc and hc not in header_to_field:
                    header_to_field[hc] = "name"
                    matched_fields.add("name")
                    break
        if "dept" not in matched_fields:
            for h in headers:
                hc = self._clean_extra_header(h)
                if "部门" in hc and hc not in header_to_field:
                    header_to_field[hc] = "dept"
                    matched_fields.add("dept")
                    break

        if "name" not in matched_fields:
            raise ValueError(f"表头缺少必填列「姓名」（当前表头：{', '.join(headers[:12])}）")

        extra_import_cols = [
            self._clean_extra_header(h)
            for h in headers
            if self._clean_extra_header(h)
            and self._clean_extra_header(h) not in header_to_field
            and self._clean_extra_header(h) not in {"序号", "编号", "No", "NO", "no", "#"}
        ]

        board = self.get_board(task_id)
        existing_guests = board.get("guests") or []
        by_gid = {str(g.get("guest_id") or ""): g for g in existing_guests if g.get("guest_id")}
        by_name_dept: dict[tuple[str, str], dict[str, Any]] = {}
        by_name_list: dict[str, list[dict[str, Any]]] = {}
        for g in existing_guests:
            nm_k = str(g.get("name") or "").strip()
            dp_k = str(g.get("dept") or "").strip()
            if nm_k:
                by_name_dept[(nm_k, dp_k)] = g
                by_name_list.setdefault(nm_k, []).append(g)

        arr_by_gid: dict[str, dict[str, Any]] = {}
        dep_by_gid: dict[str, dict[str, Any]] = {}
        for tr in board.get("trips") or []:
            gid_t = str(tr.get("guest_id") or "")
            if not gid_t:
                continue
            if tr.get("direction") == "departure":
                dep_by_gid[gid_t] = tr
            else:
                arr_by_gid[gid_t] = tr

        field_cn = {
            "name": "姓名", "dept": "部门", "gender": "性别", "mobile": "手机号",
            "id_card": "身份证号", "is_staff": "人员类型", "vip_level": "身份/职级",
            "inviter": "邀请人", "inviter_phone": "邀请人电话", "diet_note": "忌口",
            "attendance_status": "出席状态", "source_note": "备注",
            "arr_date": "去程日期", "arr_flight": "去程航班", "arr_time": "去程时间",
            "dep_date": "返程日期", "dep_flight": "返程航班", "dep_time": "返程时间",
        }

        errors: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        to_add: list[dict[str, Any]] = []
        to_update: list[dict[str, Any]] = []
        unchanged = 0
        normalized_rows: list[dict[str, Any]] = []

        for row_num, raw_d in raw_rows:
            mapped: dict[str, Any] = {}
            for h_key, fkey in header_to_field.items():
                mapped[fkey] = raw_d.get(h_key, "")

            name = str(mapped.get("name") or "").strip()
            if not name or self._is_summary_row_name(name):
                continue
            dept = str(mapped.get("dept") or "").strip()
            row_errs: list[str] = []

            clean: dict[str, Any] = {"name": name}
            if "dept" in matched_fields:
                clean["dept"] = dept
            if "gender" in matched_fields:
                gv, ge = self._norm_import_gender(mapped.get("gender"))
                if ge:
                    row_errs.append(ge)
                else:
                    clean["gender"] = gv
            if "mobile" in matched_fields:
                mv, me = self._norm_import_mobile(mapped.get("mobile"))
                if me:
                    row_errs.append(me)
                else:
                    clean["mobile"] = mv
            if "id_card" in matched_fields:
                clean["id_card"] = str(mapped.get("id_card") or "").strip()
            if "is_staff" in matched_fields:
                sv, se = self._norm_import_staff(mapped.get("is_staff"))
                if se:
                    row_errs.append(se)
                elif sv is not None:
                    clean["is_staff"] = sv
            if "vip_level" in matched_fields:
                clean["vip_level"] = str(mapped.get("vip_level") or "").strip()
            if "inviter" in matched_fields:
                clean["inviter"] = str(mapped.get("inviter") or "").strip()
            if "inviter_phone" in matched_fields:
                clean["inviter_phone"] = str(mapped.get("inviter_phone") or "").strip()
            if "diet_note" in matched_fields:
                clean["diet_note"] = str(mapped.get("diet_note") or "").strip()
            if "source_note" in matched_fields:
                clean["source_note"] = str(mapped.get("source_note") or "").strip()
            if "attendance_status" in matched_fields:
                av, ae = self._norm_import_attendance(mapped.get("attendance_status"))
                if ae:
                    row_errs.append(ae)
                elif av:
                    clean["attendance_status"] = av
            if "arr_date" in matched_fields:
                dv, de = self._norm_import_date(mapped.get("arr_date"), "去程日期")
                if de:
                    row_errs.append(de)
                else:
                    clean["arr_date"] = dv
            if "arr_flight" in matched_fields:
                clean["arr_flight"] = _normalize_transport_no(mapped.get("arr_flight"))
            if "arr_time" in matched_fields:
                clean["arr_time"] = str(mapped.get("arr_time") or "").strip()
            if "arr_route" in matched_fields:
                clean["arr_route"] = str(mapped.get("arr_route") or "").strip()
            if "arr_remark" in matched_fields:
                clean["arr_remark"] = str(mapped.get("arr_remark") or "").strip()
            if "dep_date" in matched_fields:
                dv, de = self._norm_import_date(mapped.get("dep_date"), "返程日期")
                if de:
                    row_errs.append(de)
                else:
                    clean["dep_date"] = dv
            if "dep_flight" in matched_fields:
                clean["dep_flight"] = _normalize_transport_no(mapped.get("dep_flight"))
            if "dep_time" in matched_fields:
                clean["dep_time"] = str(mapped.get("dep_time") or "").strip()
            if "dep_route" in matched_fields:
                clean["dep_route"] = str(mapped.get("dep_route") or "").strip()
            if "dep_remark" in matched_fields:
                clean["dep_remark"] = str(mapped.get("dep_remark") or "").strip()
            if extra_import_cols:
                row_extra = {
                    ec: str(raw_d.get(ec, "") or "").strip()
                    for ec in extra_import_cols
                }
                clean["extra_fields"] = row_extra

            # Match existing guest safely
            matched_g = None
            raw_gid = str(mapped.get("guest_id") or "").strip()
            if raw_gid and raw_gid in by_gid:
                matched_g = by_gid[raw_gid]
            elif (name, dept) in by_name_dept:
                matched_g = by_name_dept[(name, dept)]
            elif name in by_name_list:
                cands = by_name_list[name]
                if len(cands) == 1 and not dept:
                    matched_g = cands[0]
                elif len(cands) > 1 and not dept:
                    row_errs.append(f"系统内存在 {len(cands)} 位重名「{name}」，请填写「部门」列以精确匹配")

            if row_errs:
                errors.append({"row": row_num, "name": name, "dept": dept, "reasons": row_errs})
                continue

            if matched_g is None:
                if not dept and mod == "master":
                    warnings.append({"row": row_num, "name": name, "msg": "新增人员未填写部门"})
                to_add.append({"row": row_num, "name": name, "dept": dept})
                normalized_rows.append(clean)
            else:
                gid_m = str(matched_g["guest_id"])
                clean["guest_id"] = gid_m
                # Keep unmentioned existing fields intact so partial-column imports never wipe other columns
                merged_payload = {
                    "guest_id": gid_m,
                    "name": clean.get("name", matched_g.get("name", "")),
                    "dept": clean["dept"] if ("dept" in clean and clean["dept"]) else matched_g.get("dept", ""),
                    "gender": clean["gender"] if "gender" in clean else matched_g.get("gender", ""),
                    "mobile": clean["mobile"] if "mobile" in clean else matched_g.get("mobile", ""),
                    "id_card": clean["id_card"] if "id_card" in clean else matched_g.get("id_card", ""),
                    "is_staff": clean["is_staff"] if "is_staff" in clean else int(matched_g.get("is_staff") or 0),
                    "vip_level": clean["vip_level"] if "vip_level" in clean else matched_g.get("vip_level", ""),
                    "inviter": clean["inviter"] if "inviter" in clean else matched_g.get("inviter", ""),
                    "inviter_phone": clean["inviter_phone"] if "inviter_phone" in clean else matched_g.get("inviter_phone", ""),
                    "diet_note": clean["diet_note"] if "diet_note" in clean else matched_g.get("diet_note", ""),
                    "attendance_status": clean["attendance_status"] if "attendance_status" in clean else (matched_g.get("attendance_status") or "confirmed"),
                    "source_note": clean["source_note"] if "source_note" in clean else matched_g.get("source_note", ""),
                }
                cur_arr = arr_by_gid.get(gid_m) or {}
                cur_dep = dep_by_gid.get(gid_m) or {}
                if any(k in clean for k in ("arr_date", "arr_flight", "arr_time", "arr_route", "arr_remark")):
                    merged_payload["arr_date"] = clean.get("arr_date", cur_arr.get("trip_date", ""))
                    merged_payload["arr_flight"] = clean.get("arr_flight", cur_arr.get("transport_no", ""))
                    merged_payload["arr_time"] = clean.get("arr_time", cur_arr.get("trip_time", ""))
                    merged_payload["arr_route"] = clean.get("arr_route", cur_arr.get("route", ""))
                    merged_payload["arr_remark"] = clean.get("arr_remark", cur_arr.get("remark", ""))
                if any(k in clean for k in ("dep_date", "dep_flight", "dep_time", "dep_route", "dep_remark")):
                    merged_payload["dep_date"] = clean.get("dep_date", cur_dep.get("trip_date", ""))
                    merged_payload["dep_flight"] = clean.get("dep_flight", cur_dep.get("transport_no", ""))
                    merged_payload["dep_time"] = clean.get("dep_time", cur_dep.get("trip_time", ""))
                    merged_payload["dep_route"] = clean.get("dep_route", cur_dep.get("route", ""))
                    merged_payload["dep_remark"] = clean.get("dep_remark", cur_dep.get("remark", ""))
                cur_ef = matched_g.get("extra_fields") if isinstance(matched_g.get("extra_fields"), dict) else {}
                if isinstance(clean.get("extra_fields"), dict):
                    merged_ef = dict(cur_ef)
                    merged_ef.update(clean["extra_fields"])
                    merged_payload["extra_fields"] = merged_ef

                diffs: list[str] = []
                cur_flat = {
                    "dept": str(matched_g.get("dept") or ""),
                    "gender": str(matched_g.get("gender") or ""),
                    "mobile": str(matched_g.get("mobile") or ""),
                    "id_card": str(matched_g.get("id_card") or ""),
                    "is_staff": int(matched_g.get("is_staff") or 0),
                    "vip_level": str(matched_g.get("vip_level") or ""),
                    "inviter": str(matched_g.get("inviter") or ""),
                    "inviter_phone": str(matched_g.get("inviter_phone") or ""),
                    "diet_note": str(matched_g.get("diet_note") or ""),
                    "attendance_status": str(matched_g.get("attendance_status") or "confirmed"),
                    "arr_date": str(cur_arr.get("trip_date") or ""),
                    "arr_flight": str(cur_arr.get("transport_no") or "").upper(),
                    "arr_time": str(cur_arr.get("trip_time") or ""),
                    "dep_date": str(cur_dep.get("trip_date") or ""),
                    "dep_flight": str(cur_dep.get("transport_no") or "").upper(),
                    "dep_time": str(cur_dep.get("trip_time") or ""),
                }
                for fk in cur_flat:
                    if fk in clean and str(merged_payload.get(fk, "")) != str(cur_flat[fk]):
                        diffs.append(f"{field_cn.get(fk, fk)}: {cur_flat[fk] or '空'} → {merged_payload.get(fk) or '空'}")
                if isinstance(clean.get("extra_fields"), dict):
                    for ek, ev in clean["extra_fields"].items():
                        old_ev = str(cur_ef.get(ek) or "")
                        if str(ev or "") != old_ev:
                            diffs.append(f"{ek}: {old_ev or '空'} → {ev or '空'}")

                if diffs:
                    to_update.append({"row": row_num, "name": name, "dept": merged_payload["dept"], "changes": diffs})
                    normalized_rows.append(merged_payload)
                else:
                    unchanged += 1

        return {
            "ok": True,
            "module": mod,
            "filename": filename,
            "columns_detected": [field_cn.get(f, f) for f in matched_fields if f in field_cn] + extra_import_cols,
            "extra_columns_detected": extra_import_cols,
            "total_rows": len(raw_rows),
            "to_add_count": len(to_add),
            "to_update_count": len(to_update),
            "unchanged_count": unchanged,
            "error_count": len(errors),
            "warning_count": len(warnings),
            "to_add": to_add[:50],
            "to_update": to_update[:50],
            "errors": errors[:50],
            "warnings": warnings[:30],
            "can_commit": len(errors) == 0 and len(normalized_rows) > 0,
            "normalized_rows": normalized_rows,
        }

    def commit_sheet_import(
        self,
        task_id: str,
        module: str,
        rows: list[dict[str, Any]],
        *,
        actor: str = "标准表格导入",
    ) -> dict[str, Any]:
        """Atomically backup and commit strictly-validated import rows into SQLite logistics board."""
        if not isinstance(rows, list) or not rows:
            raise ValueError("没有可导入的有效数据行")
        self.backup_db(task_id, "before_sheet_import")
        added = 0
        updated = 0
        for r in rows:
            if not isinstance(r, dict):
                continue
            res = self.upsert_master_guest(task_id, r, actor=actor)
            if res.get("created"):
                added += 1
            else:
                updated += 1
        return {"ok": True, "module": module, "added": added, "updated": updated}
