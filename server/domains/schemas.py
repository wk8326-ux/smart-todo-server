"""Single source of truth for core domain field contracts & canonical normalizers.

Eliminates recurring field-name drift across web_bridge, agent_runtime, agent_sandbox,
and excel exports (e.g. `trip_time` vs `eta_time`, `hotels_config` vs `hotels`,
`attendance_status != 'cancelled'` vs `status != 'cancelled'`).
"""
from __future__ import annotations

import re
from typing import Any, TypedDict


class HotelSummary(TypedDict, total=False):
    id: str
    name: str
    address: str


class TripLeg(TypedDict, total=False):
    direction: str
    date: str
    no: str
    time: str
    route: str


class GuestRecord(TypedDict, total=False):
    guest_id: str
    name: str
    dept: str
    gender: str
    is_staff: int
    role: str
    vip_level: str
    attendance_status: str
    assigned_hotel_id: str
    assigned_hotel_name: str
    room_pref_mode: str
    room_group_id: str
    room_type_pref: str
    diet_note: str
    source_note: str
    check_in: str
    check_out: str
    nights: int
    has_trip_dates: bool
    arr_date: str
    arr_flight: str
    arr_time: str
    arr_route: str
    dep_date: str
    dep_flight: str
    dep_time: str
    dep_route: str
    trips: list[TripLeg]
    extra_fields: dict[str, Any]


def is_active_guest(guest: dict[str, Any] | None, *, include_cancelled: bool = False) -> bool:
    """Canonical active-guest predicate shared across all modules."""
    if not isinstance(guest, dict):
        return False
    if str(guest.get("status") or "active").strip().lower() != "active":
        return False
    if not include_cancelled and str(guest.get("attendance_status") or "confirmed").strip().lower() == "cancelled":
        return False
    return True


def extract_hotel_list(board: dict[str, Any] | None) -> list[HotelSummary]:
    """Canonical hotel config extractor (`hotels_config` with legacy `hotels` fallback)."""
    if not isinstance(board, dict):
        return []
    raw = board.get("hotels_config") or board.get("hotels") or []
    out: list[HotelSummary] = []
    seen: set[str] = set()
    for h in raw:
        if not isinstance(h, dict):
            continue
        hid = str(h.get("id") or h.get("hotel_id") or "").strip()
        hname = str(h.get("name") or h.get("hotel_name") or "").strip()
        if not hid or hid in seen:
            continue
        seen.add(hid)
        out.append({"id": hid, "name": hname or hid, "address": str(h.get("address") or "")})
    return out


def extract_hotel_name_map(board: dict[str, Any] | None) -> dict[str, str]:
    """Build canonical `{hotel_id: hotel_name}` map from board config and rooms."""
    hmap: dict[str, str] = {}
    for h in extract_hotel_list(board):
        hid = h.get("id") or ""
        hname = h.get("name") or ""
        if hid and hname:
            hmap[hid] = hname
    if isinstance(board, dict):
        for r in (board.get("rooms") or []):
            if not isinstance(r, dict):
                continue
            hid = str(r.get("hotel_id") or "").strip()
            hname = str(r.get("hotel_name") or "").strip()
            if hid and hname and hid not in hmap:
                hmap[hid] = hname
    return hmap


def normalize_trip_leg(trip: dict[str, Any]) -> TripLeg:
    """Canonical single-leg trip field normalizer (`trip_time`/`eta` & `route`/`terminal`)."""
    direction = "departure" if str(trip.get("direction") or "").strip().lower() == "departure" else "arrival"
    return {
        "direction": direction,
        "date": str(trip.get("trip_date") or "").strip(),
        "no": str(trip.get("transport_no") or "").strip(),
        "time": str(trip.get("trip_time") or trip.get("eta") or "").strip(),
        "route": str(trip.get("route") or trip.get("terminal") or "").strip(),
    }


def summarize_guest_trips(raw_trips: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Build multi-leg arrival/departure summary fields + full `trips` list from raw trip rows."""
    active_legs = [
        normalize_trip_leg(t)
        for t in (raw_trips or [])
        if isinstance(t, dict) and str(t.get("status") or "active").strip().lower() != "cancelled"
    ]
    arr_legs = [x for x in active_legs if x["direction"] == "arrival"]
    dep_legs = [x for x in active_legs if x["direction"] == "departure"]

    def _join(legs: list[TripLeg]) -> tuple[str, str, str, str]:
        dates = [x["date"] for x in legs if x.get("date")]
        nos = [x["no"] for x in legs if x.get("no")]
        times = [x["time"] for x in legs if x.get("time")]
        routes = [x["route"] for x in legs if x.get("route")]
        return (dates[-1] if dates else ""), " / ".join(nos), " / ".join(times), " / ".join(routes)

    res: dict[str, Any] = {}
    if arr_legs:
        ad, af, at, ar = _join(arr_legs)
        res.update({"arr_date": ad, "arr_flight": af, "arr_time": at, "arr_route": ar})
    if dep_legs:
        dd, df, dt_s, dr = _join(dep_legs)
        res.update({"dep_date": dd, "dep_flight": df, "dep_time": dt_s, "dep_route": dr})
    if active_legs:
        res["trips"] = active_legs
    return res


def derive_gender_from_id_card(id_card: Any) -> str:
    """Derive '男'/'女' from 18-digit or 15-digit Chinese resident ID card, or '' if invalid."""
    clean_id = re.sub(r"\s+", "", str(id_card or ""))
    if len(clean_id) == 18 and clean_id[16].isdigit():
        return "男" if int(clean_id[16]) % 2 == 1 else "女"
    if len(clean_id) == 15 and clean_id[14].isdigit():
        return "男" if int(clean_id[14]) % 2 == 1 else "女"
    return ""
