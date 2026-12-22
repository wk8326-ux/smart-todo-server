"""Room roster query & real room-number sync planning / execution / rollback.

Handles:
1. Compact room roster query (`build_room_roster`) without reading full master table columns.
2. State-aware room-number sync (`plan_room_number_sync`):
   - Already in a room -> in-place rename (preserving stays, roommates, locked flag restore,
     multi-segment stay warning without evicting other stays) OR move to existing room.
   - Assigned to a hotel but no room -> assign to existing room or create room & assign.
   - Unassigned hotel & room -> infer if unique hotel matches, else `need_clarify`.
   - Hard guardrails: duplicate room_no across room types (`ambiguous`), target room collision,
     swap cycle two-phase rename, duplicate guest names (`need_clarify` with dept + current room),
     `solo` / `paired` / big-bed paired capacity checks, and atomic rollback.
"""
from __future__ import annotations

from datetime import date
import json
import re
from typing import Any
import uuid

from domains.logistics import (
    _add_days_iso,
    _effective_room_capacity,
    _iter_iso_dates,
    _normalize_slots,
    _now_iso,
)


def _norm_name(raw: str) -> str:
    return re.sub(r"\s+", "", str(raw or "")).strip().lower()


def _strip_note_parens(raw: str) -> str:
    cleaned = re.sub(r"[\(（\[【][^\)）\]】]*[\)）\]】]", "", str(raw or ""))
    return _norm_name(cleaned)


def _norm_room_no(raw: Any) -> str:
    s = str(raw or "").strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return s


def _build_paired_map(guests: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, str]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for g in guests.values():
        gid_grp = str(g.get("room_group_id") or "").strip()
        if gid_grp and str(g.get("room_pref_mode") or "").strip() == "paired":
            groups.setdefault(gid_grp, []).append(g)
    out: dict[str, list[dict[str, str]]] = {}
    for members in groups.values():
        for m in members:
            out[m["guest_id"]] = [
                {"guest_id": o["guest_id"], "name": str(o.get("name") or "")}
                for o in members
                if o["guest_id"] != m["guest_id"]
            ]
    return out


def _load_hotels_config(conn: Any, rooms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    row = conn.execute("SELECT value FROM meta WHERE key = 'hotels_config'").fetchone()
    hotels: list[dict[str, Any]] = []
    if row and row["value"]:
        try:
            raw = json.loads(row["value"])
            if isinstance(raw, list):
                hotels = [h for h in raw if isinstance(h, dict)]
        except Exception:
            hotels = []
    seen_ids = {str(h.get("id") or "").strip() for h in hotels if h.get("id")}
    for rm in rooms:
        hid = str(rm.get("hotel_id") or "").strip()
        hname = str(rm.get("hotel_name") or "").strip()
        if hid and hid not in seen_ids:
            seen_ids.add(hid)
            hotels.append({"id": hid, "name": hname or hid, "room_types": []})
    return hotels


def _find_duplicate_room_nos(
    rooms: list[dict[str, Any]],
    stays_by_room: dict[str, list[dict[str, Any]]],
    guests: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for rm in rooms:
        rno = _norm_room_no(rm.get("room_no"))
        if not rno:
            continue
        key = (str(rm.get("hotel_name") or rm.get("hotel_id") or ""), rno)
        by_key.setdefault(key, []).append(rm)
    dups: list[dict[str, Any]] = []
    for (hname, rno), rlist in sorted(by_key.items()):
        if len(rlist) > 1:
            dups.append({
                "hotel_name": hname,
                "room_no": rno,
                "rooms": [
                    {
                        "room_id": r["room_id"],
                        "room_type": str(r.get("room_type") or ""),
                        "capacity": int(r.get("capacity") or 2),
                        "extra_cap": int(r.get("extra_cap") or 0),
                        "occupants": sorted({
                            str((guests.get(st["guest_id"]) or {}).get("name") or st["guest_id"])
                            for st in (stays_by_room.get(r["room_id"]) or [])
                        }),
                    }
                    for r in rlist
                ],
            })
    return dups


def build_room_roster(
    store: Any,
    project_id: str,
    *,
    hotel_name: str = "",
    room_nos: list[str] | None = None,
    guest_names: list[str] | None = None,
    only_occupied: bool = False,
    allowed_hotels: set[str] | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Return compact room roster with occupant constraints & duplicate room_no warnings."""
    lim = max(1, min(int(limit or 100), 300))
    norm_rnos = {_norm_room_no(x) for x in (room_nos or []) if _norm_room_no(x)}
    norm_gnames = {_norm_name(x) for x in (guest_names or []) if _norm_name(x)}
    norm_gnames_stripped = {_strip_note_parens(x) for x in (guest_names or []) if _strip_note_parens(x)}
    h_filter = str(hotel_name or "").strip().lower()

    log_store = getattr(store, "logistics", store)
    with log_store.transaction(project_id) as conn:
        guest_rows = conn.execute(
            "SELECT guest_id, name, dept, gender, vip_level, room_pref_mode, room_group_id, "
            "room_type_pref, assigned_hotel_id, attendance_status "
            "FROM guests WHERE status = 'active' AND attendance_status != 'cancelled'"
        ).fetchall()
        guests = {str(r["guest_id"]): dict(r) for r in guest_rows}
        paired_map = _build_paired_map(guests)

        room_rows = conn.execute("SELECT * FROM rooms ORDER BY hotel_name, room_no, room_type").fetchall()
        all_rooms = [dict(r) for r in room_rows]
        if allowed_hotels:
            all_rooms = [r for r in all_rooms if str(r.get("hotel_id") or "") in allowed_hotels]

        stay_rows = conn.execute("SELECT * FROM room_stays WHERE status != 'cancelled' ORDER BY check_in, check_out").fetchall()
        stays_by_room: dict[str, list[dict[str, Any]]] = {}
        stays_by_guest: dict[str, list[dict[str, Any]]] = {}
        allowed_rids = {r["room_id"] for r in all_rooms}
        for sr in stay_rows:
            sd = dict(sr)
            if sd["room_id"] not in allowed_rids:
                continue
            stays_by_room.setdefault(sd["room_id"], []).append(sd)
            stays_by_guest.setdefault(sd["guest_id"], []).append(sd)

        hotels_cfg = _load_hotels_config(conn, all_rooms)
        if allowed_hotels:
            hotels_cfg = [h for h in hotels_cfg if str(h.get("id") or "") in allowed_hotels]
        hotel_name_by_id = {str(h.get("id") or ""): str(h.get("name") or h.get("id") or "") for h in hotels_cfg}
        duplicate_room_nos = _find_duplicate_room_nos(all_rooms, stays_by_room, guests)

        matched_rooms: list[dict[str, Any]] = []
        for rm in all_rooms:
            if h_filter and h_filter not in str(rm.get("hotel_name") or "").lower() and h_filter != str(rm.get("hotel_id") or "").lower():
                continue
            rno = _norm_room_no(rm.get("room_no"))
            rm_stays = stays_by_room.get(rm["room_id"]) or []
            if only_occupied and not rm_stays:
                continue
            if norm_rnos and rno not in norm_rnos:
                if not norm_gnames:
                    continue
            occ_list: list[dict[str, Any]] = []
            has_name_hit = False
            for st in rm_stays:
                g = guests.get(st["guest_id"]) or {}
                gname = str(g.get("name") or st["guest_id"])
                gn_norm = _norm_name(gname)
                if norm_gnames and (gn_norm in norm_gnames or _strip_note_parens(gname) in norm_gnames_stripped):
                    has_name_hit = True
                occ_list.append({
                    "guest_id": st["guest_id"],
                    "name": gname,
                    "dept": str(g.get("dept") or ""),
                    "gender": str(g.get("gender") or ""),
                    "vip_level": str(g.get("vip_level") or ""),
                    "check_in": str(st.get("check_in") or ""),
                    "check_out": str(st.get("check_out") or ""),
                    "room_pref_mode": str(g.get("room_pref_mode") or ""),
                    "room_group_id": str(g.get("room_group_id") or ""),
                    "paired_with": [x["name"] for x in paired_map.get(st["guest_id"], [])],
                    "room_type_pref": str(g.get("room_type_pref") or ""),
                })
            if norm_rnos and norm_gnames:
                if rno not in norm_rnos and not has_name_hit:
                    continue
            elif norm_gnames and not has_name_hit:
                continue
            matched_rooms.append({
                "room_id": rm["room_id"],
                "hotel_id": str(rm.get("hotel_id") or ""),
                "hotel_name": str(rm.get("hotel_name") or hotel_name_by_id.get(str(rm.get("hotel_id") or ""), "")),
                "room_no": rno,
                "room_type": str(rm.get("room_type") or ""),
                "capacity": int(rm.get("capacity") or 2),
                "extra_cap": int(rm.get("extra_cap") or 0),
                "locked": bool(int(rm.get("locked") or 0)),
                "occupants": occ_list,
            })

        unassigned_guests: list[dict[str, Any]] = []
        if norm_gnames:
            for g in guests.values():
                gn = str(g.get("name") or "")
                if _norm_name(gn) in norm_gnames or _strip_note_parens(gn) in norm_gnames_stripped:
                    if not stays_by_guest.get(g["guest_id"]):
                        ah = str(g.get("assigned_hotel_id") or "")
                        unassigned_guests.append({
                            "guest_id": g["guest_id"],
                            "name": gn,
                            "dept": str(g.get("dept") or ""),
                            "assigned_hotel_id": ah,
                            "assigned_hotel_name": hotel_name_by_id.get(ah, ah),
                            "room_pref_mode": str(g.get("room_pref_mode") or ""),
                            "room_group_id": str(g.get("room_group_id") or ""),
                            "paired_with": [x["name"] for x in paired_map.get(g["guest_id"], [])],
                            "room_type_pref": str(g.get("room_type_pref") or ""),
                        })

        hotels_summary = []
        for h in hotels_cfg:
            hid = str(h.get("id") or "")
            rts = []
            for rt in (h.get("room_types") or []):
                if isinstance(rt, dict):
                    rts.append({
                        "id": str(rt.get("id") or ""),
                        "name": str(rt.get("name") or ""),
                        "capacity": int(rt.get("capacity") or 2),
                    })
            hotels_summary.append({
                "hotel_id": hid,
                "hotel_name": str(h.get("name") or hid),
                "room_types": rts,
                "room_count": sum(1 for r in all_rooms if str(r.get("hotel_id") or "") == hid),
            })

        return {
            "total_rooms_matched": len(matched_rooms),
            "truncated": len(matched_rooms) > lim,
            "hotels": hotels_summary,
            "duplicate_room_nos": duplicate_room_nos,
            "rooms": matched_rooms[:lim],
            "unassigned_guests": unassigned_guests,
        }


def _match_hotel(
    hotels_cfg: list[dict[str, Any]],
    hotel_hint: str,
) -> dict[str, Any] | None:
    hint = str(hotel_hint or "").strip().lower()
    if not hint:
        return None
    for h in hotels_cfg:
        if hint in {str(h.get("id") or "").lower(), str(h.get("name") or "").lower()}:
            return h
    hits = [h for h in hotels_cfg if hint in str(h.get("name") or "").lower()]
    return hits[0] if len(hits) == 1 else None


def _pick_room_type_meta(
    hotel_cfg: dict[str, Any] | None,
    existing_rooms: list[dict[str, Any]],
    room_type_hint: str,
    guest_pref: str,
) -> dict[str, Any]:
    hint = str(room_type_hint or guest_pref or "").strip()
    rts = [rt for rt in ((hotel_cfg or {}).get("room_types") or []) if isinstance(rt, dict)]
    if hint and rts:
        for rt in rts:
            if hint == str(rt.get("name") or "") or hint == str(rt.get("id") or ""):
                return {
                    "room_type_id": str(rt.get("id") or "rt_default"),
                    "room_type": str(rt.get("name") or hint),
                    "capacity": max(1, int(rt.get("capacity") or (1 if "大床" in hint else 2))),
                    "unit_price": float(rt.get("unit_price") or 0),
                }
        for rt in rts:
            if hint in str(rt.get("name") or "") or str(rt.get("name") or "") in hint:
                return {
                    "room_type_id": str(rt.get("id") or "rt_default"),
                    "room_type": str(rt.get("name") or hint),
                    "capacity": max(1, int(rt.get("capacity") or (1 if "大床" in str(rt.get("name") or "") else 2))),
                    "unit_price": float(rt.get("unit_price") or 0),
                }
    if rts:
        rt0 = rts[0]
        return {
            "room_type_id": str(rt0.get("id") or "rt_default"),
            "room_type": str(rt0.get("name") or "标间"),
            "capacity": max(1, int(rt0.get("capacity") or 2)),
            "unit_price": float(rt0.get("unit_price") or 0),
        }
    if existing_rooms:
        for r in existing_rooms:
            if hint and hint in str(r.get("room_type") or ""):
                return {
                    "room_type_id": str(r.get("room_type_id") or "rt_default"),
                    "room_type": str(r.get("room_type") or hint),
                    "capacity": max(1, int(r.get("capacity") or (1 if "大床" in hint else 2))),
                    "unit_price": float(r.get("unit_price") or 0),
                }
        r0 = existing_rooms[0]
        return {
            "room_type_id": str(r0.get("room_type_id") or "rt_default"),
            "room_type": str(r0.get("room_type") or "标间"),
            "capacity": max(1, int(r0.get("capacity") or 2)),
            "unit_price": float(r0.get("unit_price") or 0),
        }
    eff_type = hint or "标间"
    return {
        "room_type_id": f"rt_{uuid.uuid4().hex[:6]}",
        "room_type": eff_type,
        "capacity": 1 if "大床" in eff_type else 2,
        "unit_price": 0.0,
    }


def plan_room_number_sync(
    store: Any,
    conn: Any,
    data: dict[str, Any],
    *,
    account: dict[str, Any],
    is_admin: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], list[dict[str, Any]], dict[str, Any]]:
    """Plan real room-number renames and guest room assignments with strict guardrails."""
    items = data.get("items") or []
    if not isinstance(items, list) or not items:
        raise ValueError("items 不能为空，请至少提供一条房号映射或落位指令")
    if len(items) > 200:
        raise ValueError("单次最多处理 200 条房号同步指令")

    allowed_hotels = set(account.get("allowed_hotels") or []) if not is_admin else set()
    guests_list = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM guests WHERE status = 'active' AND attendance_status != 'cancelled'"
        ).fetchall()
    ]
    guests = {g["guest_id"]: g for g in guests_list}
    paired_map = _build_paired_map(guests)

    all_rooms = [dict(r) for r in conn.execute("SELECT * FROM rooms ORDER BY hotel_id, room_no, room_type").fetchall()]
    rooms_by_id = {r["room_id"]: r for r in all_rooms}
    stays = [dict(r) for r in conn.execute("SELECT * FROM room_stays WHERE status != 'cancelled' ORDER BY check_in, check_out").fetchall()]
    trips = [dict(r) for r in conn.execute("SELECT * FROM trips").fetchall()]
    windows, _ = store._compute_guest_trip_windows(guests_list, trips, stays)
    hotels_cfg = _load_hotels_config(conn, all_rooms)
    hotel_by_id = {str(h.get("id") or ""): h for h in hotels_cfg}

    stays_by_room: dict[str, list[dict[str, Any]]] = {}
    stays_by_guest: dict[str, list[dict[str, Any]]] = {}
    for st in stays:
        stays_by_room.setdefault(st["room_id"], []).append(st)
        stays_by_guest.setdefault(st["guest_id"], []).append(st)

    by_name_exact: dict[str, list[dict[str, Any]]] = {}
    by_name_stripped: dict[str, list[dict[str, Any]]] = {}
    for g in guests_list:
        nk = _norm_name(g.get("name") or "")
        if nk:
            by_name_exact.setdefault(nk, []).append(g)
        sk = _strip_note_parens(g.get("name") or "")
        if sk:
            by_name_stripped.setdefault(sk, []).append(g)

    def _guest_brief(g: dict[str, Any]) -> dict[str, Any]:
        gs = stays_by_guest.get(g["guest_id"]) or []
        rm = rooms_by_id.get(gs[0]["room_id"]) if gs else None
        ah = str(g.get("assigned_hotel_id") or "")
        h_obj = hotel_by_id.get(ah) or {}
        return {
            "guest_id": g["guest_id"],
            "name": str(g.get("name") or ""),
            "dept": str(g.get("dept") or ""),
            "hotel_name": str(rm.get("hotel_name") or "") if rm else str(h_obj.get("name") or ah),
            "room_no": _norm_room_no(rm.get("room_no")) if rm else "",
            "room_type": str(rm.get("room_type") or "") if rm else "",
        }

    def _room_occ_summary(rid: str) -> list[str]:
        out = []
        seen = set()
        for st in (stays_by_room.get(rid) or []):
            gid = st["guest_id"]
            if gid in seen:
                continue
            seen.add(gid)
            gname = str((guests.get(gid) or {}).get("name") or gid)
            ci = str(st.get("check_in") or "")[5:]
            co = str(st.get("check_out") or "")[5:]
            out.append(f"{gname}({ci}~{co})" if ci and co else gname)
        return out

    # Pre-pass: identify rooms that are explicitly being renamed in this batch (for swap-cycle allowance)
    # We'll resolve each item in a clean pass.
    need_clarify: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    raw_ops: list[dict[str, Any]] = []

    # Track batch-level target_room assignments to support paired roommates moving together
    resolved_guest_targets: dict[str, str] = {}
    resolved_items: list[tuple[int, dict[str, Any], dict[str, Any] | None]] = []

    for idx, raw_it in enumerate(items):
        it = dict(raw_it) if isinstance(raw_it, dict) else {}
        target_no = _norm_room_no(it.get("target_room_no") or it.get("room_no"))
        if not target_no:
            unresolved.append({"index": idx, "item": it, "reason": "缺少目标房号 target_room_no"})
            continue
        gid = str(it.get("guest_id") or "").strip()
        gname = str(it.get("guest_name") or it.get("name") or "").strip()
        from_no = _norm_room_no(it.get("from_room_no"))
        from_rid = str(it.get("room_id") or "").strip()
        hotel_hint = str(it.get("hotel_name") or it.get("hotel_id") or "").strip()
        dept_hint = str(it.get("dept") or "").strip()

        if gid or gname:
            g_obj = guests.get(gid) if gid else None
            if not g_obj and gname:
                cands = by_name_exact.get(_norm_name(gname)) or by_name_stripped.get(_strip_note_parens(gname)) or []
                if len(cands) > 1 and dept_hint:
                    cands = [c for c in cands if dept_hint.lower() in str(c.get("dept") or "").lower()] or cands
                if len(cands) > 1 and hotel_hint:
                    hm = _match_hotel(hotels_cfg, hotel_hint)
                    if hm:
                        hid_m = str(hm.get("id") or "")
                        narrowed = [
                            c for c in cands
                            if str(c.get("assigned_hotel_id") or "") == hid_m
                            or any(str((rooms_by_id.get(s["room_id"]) or {}).get("hotel_id") or "") == hid_m for s in (stays_by_guest.get(c["guest_id"]) or []))
                        ]
                        if narrowed:
                            cands = narrowed
                if len(cands) == 1:
                    g_obj = cands[0]
                elif len(cands) > 1:
                    need_clarify.append({
                        "index": idx,
                        "kind": "duplicate_guest_name",
                        "guest_name": gname,
                        "target_room_no": target_no,
                        "message": f"存在 {len(cands)} 位同名人员「{gname}」，请按部门/现房号确认目标人员",
                        "candidates": [_guest_brief(c) for c in cands],
                    })
                    continue
                else:
                    unresolved.append({
                        "index": idx,
                        "guest_name": gname,
                        "target_room_no": target_no,
                        "reason": f"未在当前项目有效名单中找到「{gname}」",
                    })
                    continue
            if not g_obj:
                unresolved.append({"index": idx, "guest_id": gid, "target_room_no": target_no, "reason": f"未找到人员 {gid}"})
                continue
            resolved_guest_targets[g_obj["guest_id"]] = target_no
            resolved_items.append((idx, it, g_obj))
        elif from_rid or from_no:
            resolved_items.append((idx, it, None))
        else:
            unresolved.append({"index": idx, "item": it, "reason": "请提供 guest_name/guest_id 或 from_room_no/room_id"})

    # Collect which room_ids are candidate renames so swap-cycles (301->303, 303->301) are detected
    candidate_rename_from_rids: set[str] = set()
    for _idx, it, g_obj in resolved_items:
        from_rid = str(it.get("room_id") or "").strip()
        from_no = _norm_room_no(it.get("from_room_no"))
        hotel_hint = str(it.get("hotel_name") or it.get("hotel_id") or "").strip()
        rtype_hint = str(it.get("room_type") or "").strip()
        if g_obj is not None:
            gs = stays_by_guest.get(g_obj["guest_id"]) or []
            if gs:
                candidate_rename_from_rids.add(gs[0]["room_id"])
        elif from_rid and from_rid in rooms_by_id:
            candidate_rename_from_rids.add(from_rid)
        elif from_no:
            cands = [
                r for r in all_rooms
                if _norm_room_no(r.get("room_no")) == from_no
                and (not hotel_hint or hotel_hint.lower() in str(r.get("hotel_name") or "").lower() or hotel_hint.lower() == str(r.get("hotel_id") or "").lower())
                and (not rtype_hint or rtype_hint in str(r.get("room_type") or ""))
            ]
            if len(cands) == 1:
                candidate_rename_from_rids.add(cands[0]["room_id"])

    # Track planned renames by room_id to merge roommates mapping to same target_room_no
    planned_renames_by_rid: dict[str, dict[str, Any]] = {}
    planned_target_claim: dict[tuple[str, str], str] = {}  # (hotel_id, room_no) -> room_id
    virtual_stays_by_room: dict[str, list[dict[str, Any]]] = {
        rid: [dict(st) for st in slist] for rid, slist in stays_by_room.items()
    }
    virtual_created_rooms: dict[tuple[str, str], dict[str, Any]] = {}
    virtual_extra_bed: dict[str, int] = {}

    def _apply_virtual_move(
        moving_gid: str,
        replaced_stay_ids: list[str],
        target_rid: str,
        ci_v: str,
        co_v: str,
        extra_bed_v: bool,
    ) -> None:
        if replaced_stay_ids:
            rep_set = set(replaced_stay_ids)
            for _rid, _slist in virtual_stays_by_room.items():
                virtual_stays_by_room[_rid] = [x for x in _slist if x.get("stay_id") not in rep_set]
        virtual_stays_by_room.setdefault(target_rid, []).append(
            {"stay_id": f"__v_{moving_gid}_{target_rid}", "guest_id": moving_gid, "room_id": target_rid, "check_in": ci_v, "check_out": co_v}
        )
        if extra_bed_v:
            virtual_extra_bed[target_rid] = virtual_extra_bed.get(target_rid, 0) + 1

    for idx, it, g_obj in resolved_items:
        target_no = _norm_room_no(it.get("target_room_no") or it.get("room_no"))
        hotel_hint = str(it.get("hotel_name") or it.get("hotel_id") or "").strip()
        rtype_hint = str(it.get("room_type") or "").strip()
        extra_bed = bool(it.get("extra_bed"))
        allow_break_solo = bool(it.get("allow_break_solo"))
        allow_split_pair = bool(it.get("allow_split_pair"))

        # --- Branch 1: Room-based rename (no guest specified, only from_room_no / room_id) ---
        if g_obj is None:
            from_rid = str(it.get("room_id") or "").strip()
            from_no = _norm_room_no(it.get("from_room_no"))
            if from_rid:
                rm = rooms_by_id.get(from_rid)
                cands = [rm] if rm else []
            else:
                cands = [
                    r for r in all_rooms
                    if _norm_room_no(r.get("room_no")) == from_no
                    and (not hotel_hint or hotel_hint.lower() in str(r.get("hotel_name") or "").lower() or hotel_hint.lower() == str(r.get("hotel_id") or "").lower())
                    and (not rtype_hint or rtype_hint in str(r.get("room_type") or ""))
                ]
            if not cands:
                unresolved.append({"index": idx, "from_room_no": from_no, "target_room_no": target_no, "reason": f"未找到原房间「{hotel_hint} {from_no} {rtype_hint}」".strip()})
                continue
            if len(cands) > 1:
                ambiguous.append({
                    "index": idx,
                    "kind": "duplicate_room_no",
                    "from_room_no": from_no,
                    "target_room_no": target_no,
                    "message": f"存在多间房号为「{from_no}」的房间（房型或酒店不同），请明确房型后再改号",
                    "candidates": [
                        {
                            "room_id": r["room_id"],
                            "hotel_name": str(r.get("hotel_name") or ""),
                            "room_no": _norm_room_no(r.get("room_no")),
                            "room_type": str(r.get("room_type") or ""),
                            "occupants": _room_occ_summary(r["room_id"]),
                        }
                        for r in cands
                    ],
                })
                continue
            rm = cands[0]
            hid = str(rm.get("hotel_id") or "")
            if allowed_hotels and hid not in allowed_hotels:
                conflicts.append({"index": idx, "reason": f"无权操作酒店「{rm.get('hotel_name')}」的房间 {rm.get('room_no')}"})
                continue
            if _norm_room_no(rm.get("room_no")) == target_no and not extra_bed:
                continue
            # Collision check in same hotel
            clash = [
                r for r in all_rooms
                if str(r.get("hotel_id") or "") == hid
                and str(r.get("room_type") or "") == str(rm.get("room_type") or "")
                and _norm_room_no(r.get("room_no")) == target_no
                and r["room_id"] != rm["room_id"]
                and r["room_id"] not in candidate_rename_from_rids
            ]
            if clash:
                conflicts.append({
                    "index": idx,
                    "kind": "target_room_exists",
                    "from_room_no": _norm_room_no(rm.get("room_no")),
                    "target_room_no": target_no,
                    "reason": f"目标房号 {rm.get('hotel_name')} {target_no} 已存在（{clash[0].get('room_type')}，住客：{'、'.join(_room_occ_summary(clash[0]['room_id'])) or '空房'}），请核对避免撞号",
                })
                continue
            claim_key = (hid, target_no)
            if claim_key in planned_target_claim and planned_target_claim[claim_key] != rm["room_id"]:
                conflicts.append({
                    "index": idx,
                    "kind": "batch_target_collision",
                    "target_room_no": target_no,
                    "reason": f"同批多间房均映射到 {rm.get('hotel_name')} {target_no}，存在撞号冲突",
                })
                continue
            planned_target_claim[claim_key] = rm["room_id"]
            notes = []
            was_locked = bool(int(rm.get("locked") or 0))
            if was_locked:
                notes.append("原房已锁定，确认后将临时解锁改号并恢复锁定")
            if extra_bed:
                notes.append("加床 +1")
            op_data = {
                "op_type": "rename_room",
                "room_id": rm["room_id"],
                "hotel_id": hid,
                "hotel_name": str(rm.get("hotel_name") or ""),
                "room_type": str(rm.get("room_type") or ""),
                "from_room_no": _norm_room_no(rm.get("room_no")),
                "to_room_no": target_no,
                "occupants": _room_occ_summary(rm["room_id"]),
                "was_locked": was_locked,
                "extra_bed": extra_bed,
                "notes": notes,
            }
            planned_renames_by_rid[rm["room_id"]] = op_data
            continue

        # --- Branch 2: Guest-based sync (state machine: already in room / hotel-only / unassigned) ---
        gid = g_obj["guest_id"]
        gname = str(g_obj.get("name") or gid)
        g_stays = stays_by_guest.get(gid) or []

        def _validate_move_into_room(
            target_rm: dict[str, Any],
            moving_guest: dict[str, Any],
            move_ci: str,
            move_co: str,
            extra_bed_req: bool,
        ) -> list[str]:
            errs: list[str] = []
            trid = target_rm["room_id"]
            t_stays = [s for s in (virtual_stays_by_room.get(trid) or []) if s["guest_id"] != moving_guest["guest_id"]]
            in_mode = str(moving_guest.get("room_pref_mode") or "").strip()
            in_grp = str(moving_guest.get("room_group_id") or "").strip()
            # Check paired split
            if in_mode == "paired" and in_grp and not allow_split_pair:
                partners = paired_map.get(moving_guest["guest_id"]) or []
                for pt in partners:
                    pt_id = pt["guest_id"]
                    pt_target = resolved_guest_targets.get(pt_id)
                    pt_in_target = any(s["guest_id"] == pt_id for s in t_stays)
                    if not pt_in_target and pt_target != target_no:
                        errs.append(f"「{gname}」与「{pt['name']}」已绑定同住，单独迁入 {target_no} 会拆散同住组")
            # Check solo & capacity per day
            sim_rm = dict(target_rm)
            sim_rm["extra_cap"] = int(sim_rm.get("extra_cap") or 0) + virtual_extra_bed.get(trid, 0) + (1 if extra_bed_req else 0)
            ph_cnt = sum(1 for sl in _normalize_slots(sim_rm.get("slots_json") or "[]") if sl["type"] == "placeholder")
            for d in _iter_iso_dates(move_ci, move_co):
                day_occ = [s for s in t_stays if s["check_in"] <= d < s["check_out"]]
                if day_occ and in_mode == "solo" and not allow_break_solo:
                    errs.append(f"「{gname}」已标记必须单住，不能排入已有住客的房间 {target_no}")
                    break
                solo_hit = False
                for s_occ in day_occ:
                    og = guests.get(s_occ["guest_id"]) or {}
                    if str(og.get("room_pref_mode") or "").strip() == "solo" and not allow_break_solo:
                        errs.append(f"目标房间 {target_no} 在 {d} 已有单住人员「{og.get('name')}」，不可拼住")
                        solo_hit = True
                        break
                if solo_hit:
                    break
                day_rows = [moving_guest] + [guests.get(s_occ["guest_id"]) or {} for s_occ in day_occ]
                eff_cap = _effective_room_capacity(sim_rm, day_rows)
                if len(day_occ) + 1 + ph_cnt > eff_cap:
                    if int(sim_rm.get("capacity") or 2) == 1 and "大床" in str(sim_rm.get("room_type") or "") and len(day_rows) >= 2:
                        errs.append(f"目标房 {target_no} 为大床房，在 {d} 仅允许已绑定同住偏好的人员同住（有效上限 {eff_cap}）")
                    else:
                        errs.append(f"目标房 {target_no} 在 {d} 已达床位上限（{len(day_occ) + ph_cnt}/{eff_cap}）")
                    break
            return errs

        # Case A: Guest already has a room stay
        if g_stays:
            stay_id_hint = str(it.get("stay_id") or "").strip()
            from_no_hint = _norm_room_no(it.get("from_room_no"))
            from_hotel_hint = str(it.get("from_hotel_name") or "").strip().lower()
            ci_hint = str(it.get("check_in") or "").strip()
            co_hint = str(it.get("check_out") or "").strip()
            scope_hint = str(it.get("scope") or "").strip().lower()  # "all" | "segment" | ""
            create_if_missing = bool(it.get("create_if_missing"))

            matched_stays = list(g_stays)
            if len(g_stays) > 1:
                if stay_id_hint:
                    matched_stays = [s for s in g_stays if s["stay_id"] == stay_id_hint]
                else:
                    narrowed = list(g_stays)
                    if from_no_hint:
                        narrowed = [
                            s for s in narrowed
                            if _norm_room_no((rooms_by_id.get(s["room_id"]) or {}).get("room_no")) == from_no_hint
                        ]
                    if from_hotel_hint:
                        narrowed = [
                            s for s in narrowed
                            if from_hotel_hint in str((rooms_by_id.get(s["room_id"]) or {}).get("hotel_name") or "").lower()
                        ]
                    if ci_hint:
                        narrowed = [s for s in narrowed if s["check_in"] <= ci_hint < s["check_out"] or s["check_in"] == ci_hint]
                    elif co_hint:
                        narrowed = [s for s in narrowed if s["check_out"] == co_hint]
                    if narrowed and len(narrowed) < len(g_stays):
                        matched_stays = narrowed

                if len(matched_stays) != 1 and scope_hint != "all":
                    need_clarify.append({
                        "index": idx,
                        "kind": "multi_segment_stay",
                        "guest_id": gid,
                        "guest_name": gname,
                        "target_room_no": target_no,
                        "message": f"「{gname}」存在 {len(g_stays)} 段住宿记录，请明确是要调整哪一段（其余段保持不变），还是合并全期迁入「{target_no}」",
                        "segments": [
                            {
                                "stay_id": s["stay_id"],
                                "hotel_name": str((rooms_by_id.get(s["room_id"]) or {}).get("hotel_name") or ""),
                                "room_no": _norm_room_no((rooms_by_id.get(s["room_id"]) or {}).get("room_no")),
                                "room_type": str((rooms_by_id.get(s["room_id"]) or {}).get("room_type") or ""),
                                "check_in": s["check_in"],
                                "check_out": s["check_out"],
                            }
                            for s in g_stays
                        ],
                    })
                    continue

            if scope_hint == "all" and len(g_stays) > 1:
                cur_st = {
                    "stay_id": g_stays[0]["stay_id"],
                    "room_id": g_stays[0]["room_id"],
                    "check_in": min(s["check_in"] for s in g_stays),
                    "check_out": max(s["check_out"] for s in g_stays),
                }
                replace_stay_ids = [s["stay_id"] for s in g_stays]
            else:
                cur_st = matched_stays[0]
                replace_stay_ids = [cur_st["stay_id"]]

            cur_rm = rooms_by_id.get(cur_st["room_id"])
            if not cur_rm:
                unresolved.append({"index": idx, "guest_name": gname, "reason": "当前住宿关联房源缺失"})
                continue
            cur_hid = str(cur_rm.get("hotel_id") or "")
            if allowed_hotels and cur_hid not in allowed_hotels:
                conflicts.append({"index": idx, "guest_name": gname, "reason": f"无权操作酒店「{cur_rm.get('hotel_name')}」"})
                continue
            cur_rtype = str(cur_rm.get("room_type") or "")
            is_cross_type = bool(rtype_hint and (rtype_hint not in cur_rtype and cur_rtype not in rtype_hint))
            if _norm_room_no(cur_rm.get("room_no")) == target_no and not extra_bed and not is_cross_type and not hotel_hint:
                continue

            # Check if target_room_no already exists in target hotel
            tgt_hotel = _match_hotel(hotels_cfg, hotel_hint) if hotel_hint else hotel_by_id.get(cur_hid)
            if hotel_hint and not tgt_hotel:
                unresolved.append({"index": idx, "guest_name": gname, "reason": f"未找到酒店「{hotel_hint}」"})
                continue
            tgt_hid = str((tgt_hotel or {}).get("id") or cur_hid)
            tgt_hname = str((tgt_hotel or {}).get("name") or cur_rm.get("hotel_name") or tgt_hid)
            if allowed_hotels and tgt_hid not in allowed_hotels:
                conflicts.append({"index": idx, "guest_name": gname, "reason": f"无权操作酒店「{tgt_hname}」"})
                continue

            existing_targets = [
                r for r in all_rooms
                if str(r.get("hotel_id") or "") == tgt_hid
                and _norm_room_no(r.get("room_no")) == target_no
                and r["room_id"] != cur_rm["room_id"]
                and (not rtype_hint or rtype_hint in str(r.get("room_type") or ""))
            ]
            non_swap_targets = [r for r in existing_targets if r["room_id"] not in candidate_rename_from_rids]

            # Subcase A0: Cross-hotel or cross-room-type move where target_no does not exist yet
            if (tgt_hid != cur_hid or is_cross_type) and not non_swap_targets:
                hotel_rooms_tgt = [r for r in all_rooms if str(r.get("hotel_id") or "") == tgt_hid]
                if create_if_missing:
                    rt_meta = _pick_room_type_meta(tgt_hotel, hotel_rooms_tgt, rtype_hint, str(g_obj.get("room_type_pref") or ""))
                    vkey = (tgt_hid, target_no)
                    vrm = virtual_created_rooms.get(vkey)
                    if not vrm:
                        vrm = {
                            "room_id": f"__new__{tgt_hid}__{target_no}",
                            "hotel_id": tgt_hid,
                            "hotel_name": tgt_hname,
                            "room_no": target_no,
                            "room_type": rt_meta["room_type"],
                            "capacity": rt_meta["capacity"],
                            "extra_cap": 0,
                            "slots_json": "[]",
                        }
                        virtual_created_rooms[vkey] = vrm
                    errs = _validate_move_into_room(vrm, g_obj, cur_st["check_in"], cur_st["check_out"], extra_bed)
                    if errs:
                        conflicts.append({"index": idx, "guest_name": gname, "target_room_no": target_no, "reason": "；".join(errs)})
                        continue
                    notes = [f"将在「{tgt_hname}」新建 {rt_meta['room_type']} {target_no} 并从 {cur_rm.get('hotel_name')} {cur_rm.get('room_no')}({cur_rtype}) 迁入"]
                    if len(g_stays) > 1 and scope_hint != "all":
                        notes.append(f"仅迁移 {cur_st['check_in'][5:]}~{cur_st['check_out'][5:]} 这一段，其余 {len(g_stays) - 1} 段住宿保持不变")
                    raw_ops.append({
                        "op_type": "create_and_assign",
                        "guest_id": gid,
                        "guest_name": gname,
                        "from_room_no": f"{cur_rm.get('room_no')}({cur_rtype})",
                        "to_room_no": target_no,
                        "hotel_id": tgt_hid,
                        "hotel_name": tgt_hname,
                        "room_type_id": rt_meta["room_type_id"],
                        "room_type": rt_meta["room_type"],
                        "capacity": rt_meta["capacity"],
                        "unit_price": rt_meta["unit_price"],
                        "check_in": cur_st["check_in"],
                        "check_out": cur_st["check_out"],
                        "replace_stay_ids": replace_stay_ids,
                        "occupants": [f"{gname}({cur_st['check_in'][5:]}~{cur_st['check_out'][5:]})"],
                        "was_locked": False,
                        "extra_bed": extra_bed,
                        "notes": notes,
                    })
                    _apply_virtual_move(gid, replace_stay_ids, vrm["room_id"], cur_st["check_in"], cur_st["check_out"], extra_bed)
                    continue
                # Ask user: create new room OR rename an existing empty room of target type
                empty_same_type = [
                    {
                        "room_id": r["room_id"],
                        "room_no": _norm_room_no(r.get("room_no")),
                        "room_type": str(r.get("room_type") or ""),
                    }
                    for r in hotel_rooms_tgt
                    if (not rtype_hint or rtype_hint in str(r.get("room_type") or ""))
                    and not (virtual_stays_by_room.get(r["room_id"]) or [])
                ][:8]
                need_clarify.append({
                    "index": idx,
                    "kind": "cross_type_target_missing",
                    "guest_id": gid,
                    "guest_name": gname,
                    "current_room": {
                        "hotel_name": str(cur_rm.get("hotel_name") or ""),
                        "room_no": _norm_room_no(cur_rm.get("room_no")),
                        "room_type": cur_rtype,
                    },
                    "target_hotel_name": tgt_hname,
                    "target_room_no": target_no,
                    "target_room_type": rtype_hint or cur_rtype,
                    "empty_candidate_rooms": empty_same_type,
                    "message": f"「{gname}」当前住在 {cur_rm.get('hotel_name')} {cur_rm.get('room_no')}({cur_rtype})，而目标「{tgt_hname} {target_no}({rtype_hint or '跨店'})」尚不存在。请确认：① 新建 {target_no}({rtype_hint or cur_rtype}) 并迁入；或 ② 将现有空房改名为 {target_no} 再迁入（不会误改原 {cur_rtype} 门牌）",
                })
                continue

            # Subcase A1: target_room_no does NOT exist (or is being renamed away in same batch) & same hotel & same type -> in-place rename!
            if tgt_hid == cur_hid and not non_swap_targets:
                # Check if same room already planned to rename to a DIFFERENT number
                if cur_rm["room_id"] in planned_renames_by_rid:
                    prev_op = planned_renames_by_rid[cur_rm["room_id"]]
                    if prev_op["to_room_no"] == target_no:
                        if extra_bed:
                            prev_op["extra_bed"] = True
                        continue
                    # Roommates mapped to DIFFERENT numbers -> fall through to create/move or conflict
                    conflicts.append({
                        "index": idx,
                        "guest_name": gname,
                        "reason": f"同房住客分别映射到不同房号（{prev_op['to_room_no']} vs {target_no}），请确认是否拆分同住",
                    })
                    continue
                claim_key = (cur_hid, target_no)
                if claim_key in planned_target_claim and planned_target_claim[claim_key] != cur_rm["room_id"]:
                    conflicts.append({
                        "index": idx,
                        "guest_name": gname,
                        "reason": f"同批已有其他房间映射到 {cur_rm.get('hotel_name')} {target_no}",
                    })
                    continue
                planned_target_claim[claim_key] = cur_rm["room_id"]
                notes: list[str] = []
                was_locked = bool(int(cur_rm.get("locked") or 0))
                if was_locked:
                    notes.append("原房已锁定，确认后将临时解锁改号并恢复锁定")
                # Multi-segment check: notify about other guests in same room without evicting them
                other_stays = [s for s in (stays_by_room.get(cur_rm["room_id"]) or []) if s["guest_id"] != gid]
                other_non_overlap = []
                for os_row in other_stays:
                    if os_row["check_out"] <= cur_st["check_in"] or os_row["check_in"] >= cur_st["check_out"]:
                        oname = str((guests.get(os_row["guest_id"]) or {}).get("name") or os_row["guest_id"])
                        other_non_overlap.append(f"{oname}({os_row['check_in'][5:]}~{os_row['check_out'][5:]})")
                if other_non_overlap:
                    notes.append(f"该房还包含其他时段住客（{'、'.join(other_non_overlap)}），门牌号将同步变更且不迁出")
                if extra_bed:
                    notes.append("加床 +1")
                planned_renames_by_rid[cur_rm["room_id"]] = {
                    "op_type": "rename_room",
                    "room_id": cur_rm["room_id"],
                    "hotel_id": cur_hid,
                    "hotel_name": str(cur_rm.get("hotel_name") or ""),
                    "room_type": str(cur_rm.get("room_type") or ""),
                    "from_room_no": _norm_room_no(cur_rm.get("room_no")),
                    "to_room_no": target_no,
                    "occupants": _room_occ_summary(cur_rm["room_id"]),
                    "was_locked": was_locked,
                    "extra_bed": extra_bed,
                    "notes": notes,
                }
                continue

            # Subcase A2: target_room_no already exists -> disambiguate or move_to_room
            if len(non_swap_targets) > 1:
                ambiguous.append({
                    "index": idx,
                    "kind": "duplicate_room_no",
                    "guest_name": gname,
                    "target_room_no": target_no,
                    "message": f"酒店中存在多间房号为「{target_no}」的房间（房型不同），请明确要迁入哪一间",
                    "candidates": [
                        {
                            "room_id": r["room_id"],
                            "hotel_name": str(r.get("hotel_name") or ""),
                            "room_no": _norm_room_no(r.get("room_no")),
                            "room_type": str(r.get("room_type") or ""),
                            "occupants": _room_occ_summary(r["room_id"]),
                        }
                        for r in non_swap_targets
                    ],
                })
                continue
            if len(non_swap_targets) == 1:
                tgt_rm = non_swap_targets[0]
                errs = _validate_move_into_room(tgt_rm, g_obj, cur_st["check_in"], cur_st["check_out"], extra_bed)
                if errs:
                    conflicts.append({"index": idx, "guest_name": gname, "target_room_no": target_no, "reason": "；".join(errs)})
                    continue
                notes = []
                if bool(int(tgt_rm.get("locked") or 0)):
                    notes.append("目标房已锁定，确认后将临时解锁落位并恢复锁定")
                if extra_bed:
                    notes.append("目标房加床 +1")
                if len(g_stays) > 1 and scope_hint != "all":
                    notes.append(f"仅迁移 {cur_st['check_in'][5:]}~{cur_st['check_out'][5:]} 这一段，其余 {len(g_stays) - 1} 段住宿保持不变")
                raw_ops.append({
                    "op_type": "move_to_room",
                    "guest_id": gid,
                    "guest_name": gname,
                    "from_room_id": cur_rm["room_id"],
                    "from_room_no": _norm_room_no(cur_rm.get("room_no")),
                    "to_room_id": tgt_rm["room_id"],
                    "to_room_no": target_no,
                    "hotel_id": str(tgt_rm.get("hotel_id") or ""),
                    "hotel_name": str(tgt_rm.get("hotel_name") or ""),
                    "room_type": str(tgt_rm.get("room_type") or ""),
                    "check_in": cur_st["check_in"],
                    "check_out": cur_st["check_out"],
                    "replace_stay_ids": replace_stay_ids,
                    "occupants": [f"{gname}({cur_st['check_in'][5:]}~{cur_st['check_out'][5:]})"],
                    "was_locked": bool(int(tgt_rm.get("locked") or 0)),
                    "extra_bed": extra_bed,
                    "notes": notes,
                })
                _apply_virtual_move(gid, replace_stay_ids, tgt_rm["room_id"], cur_st["check_in"], cur_st["check_out"], extra_bed)
                continue

        # Case B & C: Guest has NO room stay yet
        gw = windows.get(gid) or {
            "check_in": date.today().isoformat(),
            "check_out": _add_days_iso(date.today().isoformat(), 1),
        }
        ci, co = str(it.get("check_in") or gw["check_in"]), str(it.get("check_out") or gw["check_out"])
        assigned_hid = str(g_obj.get("assigned_hotel_id") or "").strip()
        target_hotel: dict[str, Any] | None = None
        if hotel_hint:
            target_hotel = _match_hotel(hotels_cfg, hotel_hint)
            if not target_hotel:
                unresolved.append({"index": idx, "guest_name": gname, "reason": f"未找到酒店「{hotel_hint}」"})
                continue
        elif assigned_hid:
            target_hotel = hotel_by_id.get(assigned_hid) or {"id": assigned_hid, "name": assigned_hid, "room_types": []}
        else:
            # Unassigned hotel & unassigned room: check hotels
            visible_hotels = [h for h in hotels_cfg if not allowed_hotels or str(h.get("id") or "") in allowed_hotels]
            if len(visible_hotels) == 1:
                target_hotel = visible_hotels[0]
            else:
                matching_rooms = [
                    r for r in all_rooms
                    if _norm_room_no(r.get("room_no")) == target_no
                    and (not allowed_hotels or str(r.get("hotel_id") or "") in allowed_hotels)
                    and (not rtype_hint or rtype_hint in str(r.get("room_type") or ""))
                ]
                matching_hids = sorted({str(r.get("hotel_id") or "") for r in matching_rooms})
                if len(matching_hids) == 1:
                    target_hotel = hotel_by_id.get(matching_hids[0]) or {"id": matching_hids[0], "name": str(matching_rooms[0].get("hotel_name") or matching_hids[0]), "room_types": []}
                else:
                    need_clarify.append({
                        "index": idx,
                        "kind": "need_hotel",
                        "guest_id": gid,
                        "guest_name": gname,
                        "dept": str(g_obj.get("dept") or ""),
                        "target_room_no": target_no,
                        "message": f"「{gname}」尚未分配酒店，且无法唯一确定房号「{target_no}」所属酒店，请确认分到哪家酒店",
                        "hotel_options": [{"hotel_id": str(h.get("id") or ""), "hotel_name": str(h.get("name") or "")} for h in visible_hotels],
                    })
                    continue

        tgt_hid = str(target_hotel.get("id") or "")
        tgt_hname = str(target_hotel.get("name") or tgt_hid)
        if allowed_hotels and tgt_hid not in allowed_hotels:
            conflicts.append({"index": idx, "guest_name": gname, "reason": f"无权操作酒店「{tgt_hname}」"})
            continue

        hotel_rooms = [r for r in all_rooms if str(r.get("hotel_id") or "") == tgt_hid]
        hit_rooms = [
            r for r in hotel_rooms
            if _norm_room_no(r.get("room_no")) == target_no
            and (not rtype_hint or rtype_hint in str(r.get("room_type") or ""))
        ]
        if len(hit_rooms) > 1:
            ambiguous.append({
                "index": idx,
                "kind": "duplicate_room_no",
                "guest_name": gname,
                "target_room_no": target_no,
                "message": f"「{tgt_hname}」存在多间房号为「{target_no}」的房间，请明确房型",
                "candidates": [
                    {
                        "room_id": r["room_id"],
                        "hotel_name": tgt_hname,
                        "room_no": _norm_room_no(r.get("room_no")),
                        "room_type": str(r.get("room_type") or ""),
                        "occupants": _room_occ_summary(r["room_id"]),
                    }
                    for r in hit_rooms
                ],
            })
            continue
        if len(hit_rooms) == 1:
            tgt_rm = hit_rooms[0]
            errs = _validate_move_into_room(tgt_rm, g_obj, ci, co, extra_bed)
            if errs:
                conflicts.append({"index": idx, "guest_name": gname, "target_room_no": target_no, "reason": "；".join(errs)})
                continue
            notes = []
            if bool(int(tgt_rm.get("locked") or 0)):
                notes.append("目标房已锁定，确认后将临时解锁落位并恢复锁定")
            if extra_bed:
                notes.append("目标房加床 +1")
            raw_ops.append({
                "op_type": "assign_to_room",
                "guest_id": gid,
                "guest_name": gname,
                "from_room_no": "未分房",
                "to_room_id": tgt_rm["room_id"],
                "to_room_no": target_no,
                "hotel_id": tgt_hid,
                "hotel_name": tgt_hname,
                "room_type": str(tgt_rm.get("room_type") or ""),
                "check_in": ci,
                "check_out": co,
                "occupants": [f"{gname}({ci[5:]}~{co[5:]})"],
                "was_locked": bool(int(tgt_rm.get("locked") or 0)),
                "extra_bed": extra_bed,
                "notes": notes,
            })
            _apply_virtual_move(gid, [], tgt_rm["room_id"], ci, co, extra_bed)
        else:
            rt_meta = _pick_room_type_meta(target_hotel, hotel_rooms, rtype_hint, str(g_obj.get("room_type_pref") or ""))
            vkey = (tgt_hid, target_no)
            vrm = virtual_created_rooms.get(vkey)
            if not vrm:
                vrm = {
                    "room_id": f"__new__{tgt_hid}__{target_no}",
                    "hotel_id": tgt_hid,
                    "hotel_name": tgt_hname,
                    "room_no": target_no,
                    "room_type": rt_meta["room_type"],
                    "capacity": rt_meta["capacity"],
                    "extra_cap": 0,
                    "slots_json": "[]",
                }
                virtual_created_rooms[vkey] = vrm
            errs = _validate_move_into_room(vrm, g_obj, ci, co, extra_bed)
            if errs:
                conflicts.append({"index": idx, "guest_name": gname, "target_room_no": target_no, "reason": "；".join(errs)})
                continue
            raw_ops.append({
                "op_type": "create_and_assign",
                "guest_id": gid,
                "guest_name": gname,
                "from_room_no": "未分房（将新建房号）",
                "to_room_no": target_no,
                "hotel_id": tgt_hid,
                "hotel_name": tgt_hname,
                "room_type_id": rt_meta["room_type_id"],
                "room_type": rt_meta["room_type"],
                "capacity": rt_meta["capacity"],
                "unit_price": rt_meta["unit_price"],
                "check_in": ci,
                "check_out": co,
                "occupants": [f"{gname}({ci[5:]}~{co[5:]})"],
                "was_locked": False,
                "extra_bed": extra_bed,
                "notes": [f"将在「{tgt_hname}」新建 {rt_meta['room_type']} {target_no} 并落位"],
            })
            _apply_virtual_move(gid, [], vrm["room_id"], ci, co, extra_bed)

    operations: list[dict[str, Any]] = []
    for op_d in planned_renames_by_rid.values():
        operations.append({"kind": "room_number_sync", "data": op_d})
    for op_d in raw_ops:
        operations.append({"kind": "room_number_sync", "data": op_d})

    mapping_rows: list[dict[str, Any]] = []
    diffs: list[dict[str, Any]] = []
    action_labels = {
        "rename_room": "原地改房号",
        "move_to_room": "迁入已有房间",
        "assign_to_room": "落位已有房间",
        "create_and_assign": "新建房号并落位",
    }
    for op in operations:
        d = op["data"]
        act_lbl = action_labels.get(d["op_type"], d["op_type"])
        row = {
            "action": act_lbl,
            "hotel_name": d.get("hotel_name") or "",
            "room_type": d.get("room_type") or "",
            "from_room_no": d.get("from_room_no") or "",
            "to_room_no": d.get("to_room_no") or "",
            "occupants": d.get("occupants") or [],
            "was_locked": bool(d.get("was_locked")),
            "notes": d.get("notes") or [],
        }
        mapping_rows.append(row)
        occ_txt = "、".join(row["occupants"]) or "空房"
        note_txt = f"（{'；'.join(row['notes'])}）" if row["notes"] else ""
        diffs.append({
            "name": f"{row['hotel_name']} {row['room_type']}｜{occ_txt}".strip(),
            "changes": [
                {
                    "field": act_lbl,
                    "before": row["from_room_no"],
                    "after": f"{row['to_room_no']}{note_txt}",
                }
            ],
        })

    reasons = ["真实房号同步需管理员核对「原房号 → 现房号 / 在住人员」映射预览后确认执行"]
    issues: list[str] = []
    if not operations:
        for c in conflicts:
            issues.append(str(c.get("reason") or "存在房号冲突"))
        for a in ambiguous:
            issues.append(str(a.get("message") or "存在同号异型需确认"))
        for nc in need_clarify:
            issues.append(str(nc.get("message") or "存在待澄清项"))
        for u in unresolved:
            issues.append(str(u.get("reason") or "存在未识别项"))

    extra_preview = {
        "mapping_rows": mapping_rows,
        "need_clarify": need_clarify,
        "ambiguous": ambiguous,
        "unresolved": unresolved,
        "conflicts": conflicts,
    }
    return operations, diffs, reasons, issues, extra_preview


def execute_room_number_sync(
    store: Any,
    conn: Any,
    project_id: str,
    operations: list[dict[str, Any]],
    *,
    account: dict[str, Any],
    is_admin: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Execute planned room_number_sync operations atomically with rollback snapshot."""
    allowed_hotels = set(account.get("allowed_hotels") or []) if not is_admin else set()
    now = _now_iso()
    results: list[dict[str, Any]] = []
    undo_snapshot: list[dict[str, Any]] = []
    snapshotted_room_ids: set[str] = set()
    snapshotted_guest_ids: set[str] = set()

    rename_ops = [op["data"] for op in operations if op["data"].get("op_type") == "rename_room"]
    other_ops = [op["data"] for op in operations if op["data"].get("op_type") != "rename_room"]

    # Two-phase rename to guarantee swap cycles (e.g. 301 <-> 303) never collide
    if rename_ops:
        for i, d in enumerate(rename_ops):
            rid = d["room_id"]
            rm = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (rid,)).fetchone()
            if not rm:
                raise ValueError(f"房间 {rid} 不存在")
            if allowed_hotels and str(rm["hotel_id"] or "") not in allowed_hotels:
                raise PermissionError("酒店权限已变化")
            if rid not in snapshotted_room_ids:
                snapshotted_room_ids.add(rid)
                undo_snapshot.append({"kind": "room_update", "room_id": rid, "before_row": dict(rm)})
            tmp_no = f"__tmp_sync_{i}_{uuid.uuid4().hex[:6]}"
            conn.execute("UPDATE rooms SET room_no = ?, locked = 0, updated_at = ? WHERE room_id = ?", (tmp_no, now, rid))

        for d in rename_ops:
            rid = d["room_id"]
            rm = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (rid,)).fetchone()
            next_extra = int(rm["extra_cap"] or 0) + (1 if d.get("extra_bed") else 0)
            restore_lock = 1 if d.get("was_locked") else 0
            conn.execute(
                "UPDATE rooms SET room_no = ?, extra_cap = ?, locked = ?, updated_at = ? WHERE room_id = ?",
                (d["to_room_no"], next_extra, restore_lock, now, rid),
            )
            results.append({
                "op_type": "rename_room",
                "room_id": rid,
                "from_room_no": d["from_room_no"],
                "to_room_no": d["to_room_no"],
                "restored_locked": bool(restore_lock),
            })

    # Other ops: create_and_assign, assign_to_room, move_to_room
    created_by_hotel_no: dict[tuple[str, str], str] = {}
    for d in other_ops:
        op_type = d["op_type"]
        hid = str(d.get("hotel_id") or "")
        if allowed_hotels and hid not in allowed_hotels:
            raise PermissionError("酒店权限已变化")
        gid = d["guest_id"]
        g_row = conn.execute("SELECT * FROM guests WHERE guest_id = ?", (gid,)).fetchone()
        if not g_row:
            raise ValueError(f"人员 {gid} 不存在")
        before_stays = [dict(r) for r in conn.execute("SELECT * FROM room_stays WHERE guest_id = ?", (gid,)).fetchall()]
        if gid not in snapshotted_guest_ids:
            snapshotted_guest_ids.add(gid)
            undo_snapshot.append({
                "kind": "guest_stays_update",
                "guest_id": gid,
                "before_assigned_hotel_id": str(g_row["assigned_hotel_id"] or ""),
                "before_stays": before_stays,
            })

        if op_type == "create_and_assign":
            key = (hid, d["to_room_no"])
            if key in created_by_hotel_no:
                target_rid = created_by_hotel_no[key]
            else:
                target_rid = f"{d.get('room_type_id') or 'rt'}_r_{uuid.uuid4().hex[:6]}"
                conn.execute(
                    "INSERT INTO rooms(room_id, hotel_id, hotel_name, room_type_id, room_type, room_no, "
                    "capacity, extra_cap, unit_price, locked, checked_in, slots_json, review_state, source_note, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, '[]', 'confirmed', 'room_number_sync', ?)",
                    (
                        target_rid,
                        hid,
                        d.get("hotel_name") or "",
                        d.get("room_type_id") or "rt_default",
                        d.get("room_type") or "标间",
                        d["to_room_no"],
                        max(1, int(d.get("capacity") or 2)),
                        1 if d.get("extra_bed") else 0,
                        float(d.get("unit_price") or 0.0),
                        now,
                    ),
                )
                created_by_hotel_no[key] = target_rid
                undo_snapshot.append({"kind": "room_created", "room_id": target_rid})
            was_locked = False
        else:
            target_rid = d["to_room_id"]
            rm = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (target_rid,)).fetchone()
            if not rm:
                raise ValueError(f"目标房间 {target_rid} 不存在")
            was_locked = bool(int(rm["locked"] or 0))
            if (was_locked or d.get("extra_bed")) and target_rid not in snapshotted_room_ids:
                snapshotted_room_ids.add(target_rid)
                undo_snapshot.append({"kind": "room_update", "room_id": target_rid, "before_row": dict(rm)})
            if d.get("extra_bed"):
                conn.execute(
                    "UPDATE rooms SET extra_cap = COALESCE(extra_cap, 0) + 1, updated_at = ? WHERE room_id = ?",
                    (now, target_rid),
                )
            if was_locked:
                conn.execute("UPDATE rooms SET locked = 0, updated_at = ? WHERE room_id = ?", (now, target_rid))

        # Remove ONLY the replaced stay segment(s) so multi-segment guests keep untouched stays!
        touched_rids = {target_rid}
        rep_ids = d.get("replace_stay_ids")
        if isinstance(rep_ids, list) and rep_ids:
            rep_set = set(rep_ids)
            to_delete = [st_row for st_row in before_stays if st_row["stay_id"] in rep_set]
        else:
            to_delete = before_stays
        carried_ci: list[str] = []
        for st_row in to_delete:
            touched_rids.add(st_row["room_id"])
            try:
                old_ci = json.loads(st_row.get("checked_in_days_json") or "[]")
                if isinstance(old_ci, list):
                    carried_ci.extend(str(x) for x in old_ci)
            except Exception:
                pass
            conn.execute("DELETE FROM room_stays WHERE stay_id = ?", (st_row["stay_id"],))

        remaining_stays = conn.execute(
            "SELECT stay_id, room_id, check_in, check_out FROM room_stays WHERE guest_id = ? AND status != 'cancelled'",
            (gid,),
        ).fetchall()
        if remaining_stays:
            # Preserve untouched segments: validate capacity & solo on target_rid and insert exact replacement stay
            new_ci, new_co = d["check_in"], d["check_out"]
            rm_tgt = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (target_rid,)).fetchone()
            if not rm_tgt:
                raise ValueError(f"目标房间 {target_rid} 不存在")
            rm_tgt_dict = dict(rm_tgt)
            ph_cnt = sum(1 for sl in _normalize_slots(rm_tgt_dict.get("slots_json") or "[]") if sl["type"] == "placeholder")
            tgt_stays = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM room_stays WHERE room_id = ? AND guest_id != ? AND status != 'cancelled'",
                    (target_rid, gid),
                ).fetchall()
            ]
            in_g_dict = {
                "name": str(g_row["name"] or gid),
                "room_pref_mode": str(g_row["room_pref_mode"] or "").strip(),
                "room_group_id": str(g_row["room_group_id"] or "").strip(),
            }
            occ_gids = {st["guest_id"] for st in tgt_stays}
            occ_meta: dict[str, dict[str, str]] = {}
            if occ_gids:
                ph_q = ",".join("?" for _ in occ_gids)
                for gr in conn.execute(
                    f"SELECT guest_id, name, room_pref_mode, room_group_id FROM guests WHERE guest_id IN ({ph_q})",
                    tuple(occ_gids),
                ).fetchall():
                    occ_meta[gr["guest_id"]] = {
                        "name": str(gr["name"] or gr["guest_id"]),
                        "room_pref_mode": str(gr["room_pref_mode"] or "").strip(),
                        "room_group_id": str(gr["room_group_id"] or "").strip(),
                    }
            for day_s in _iter_iso_dates(new_ci, new_co):
                day_stays = [st for st in tgt_stays if st["check_in"] <= day_s < st["check_out"]]
                if in_g_dict["room_pref_mode"] == "solo" and (day_stays or ph_cnt > 0):
                    raise ValueError(f"「{in_g_dict['name']}」已设为必须单住，无法排入 {day_s} 已有占用的房间 {rm_tgt_dict.get('room_no') or target_rid}")
                for st_occ in day_stays:
                    om = occ_meta.get(st_occ["guest_id"]) or {}
                    if om.get("room_pref_mode") == "solo":
                        raise ValueError(f"房间 {rm_tgt_dict.get('room_no') or target_rid} 在 {day_s} 已被「{om.get('name') or st_occ['guest_id']}」设为单住独享")
                day_rows = [in_g_dict] + [occ_meta.get(st_occ["guest_id"], {}) for st_occ in day_stays]
                eff_cap = _effective_room_capacity(rm_tgt_dict, day_rows)
                if len(day_stays) + ph_cnt >= eff_cap:
                    raise ValueError(f"房间 {rm_tgt_dict.get('room_no') or target_rid} 在 {day_s} 晚已满（{len(day_stays) + ph_cnt}/{eff_cap}）")
            ci_sorted = sorted(set(x for x in carried_ci if new_ci <= x < new_co))
            new_sid = f"stay_{target_rid}_{gid}_{uuid.uuid4().hex[:6]}"
            conn.execute(
                "INSERT INTO room_stays(stay_id, guest_id, room_id, check_in, check_out, checked_in_days_json, status, switched_from, switched_to, note, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, '', '', '', ?)",
                (
                    new_sid,
                    gid,
                    target_rid,
                    new_ci,
                    new_co,
                    json.dumps(ci_sorted, ensure_ascii=False),
                    "checked_in" if ci_sorted else "assigned",
                    now,
                ),
            )
        else:
            store._move_guest_stay_from_day(
                conn,
                gid,
                target_rid,
                "",
                d["check_in"],
                d["check_out"],
                set(),
                now,
                check_cap=True,
                check_lock=False,
            )
            conn.execute("UPDATE guests SET assigned_hotel_id = ?, updated_at = ? WHERE guest_id = ?", (hid, now, gid))
        if was_locked:
            conn.execute("UPDATE rooms SET locked = 1, updated_at = ? WHERE room_id = ?", (now, target_rid))
        for trid in touched_rids:
            store._sync_room_slots_from_stays(conn, trid, now)

        results.append({
            "op_type": op_type,
            "guest_id": gid,
            "guest_name": d.get("guest_name") or gid,
            "room_id": target_rid,
            "to_room_no": d["to_room_no"],
            "restored_locked": was_locked,
        })

    return results, undo_snapshot


def rollback_room_number_sync(store: Any, conn: Any, snap: list[dict[str, Any]]) -> dict[str, Any]:
    """Restore rooms & room_stays modified by a room_number_sync plan."""
    now = _now_iso()
    restored = 0
    touched_rids: set[str] = set()
    # Two-phase restore for rooms in case of swap cycles
    room_updates: list[dict[str, Any]] = []
    seen_rb_rids: set[str] = set()
    for x in snap:
        if x.get("kind") == "room_update" and isinstance(x.get("before_row"), dict) and x["room_id"] not in seen_rb_rids:
            seen_rb_rids.add(x["room_id"])
            room_updates.append(x)
    for i, item in enumerate(room_updates):
        rid = item["room_id"]
        conn.execute("UPDATE rooms SET room_no = ?, locked = 0, updated_at = ? WHERE room_id = ?", (f"__tmp_rb_{i}_{uuid.uuid4().hex[:6]}", now, rid))
    for item in room_updates:
        rid = item["room_id"]
        br = item["before_row"]
        cols = [k for k in br.keys() if k != "room_id"]
        set_sql = ", ".join(f'"{c}"=?' for c in cols)
        conn.execute(f"UPDATE rooms SET {set_sql} WHERE room_id = ?", [br[c] for c in cols] + [rid])
        touched_rids.add(rid)
        restored += 1

    for item in snap:
        if item.get("kind") == "guest_stays_update":
            gid = item["guest_id"]
            for cur_s in conn.execute("SELECT room_id FROM room_stays WHERE guest_id = ?", (gid,)).fetchall():
                touched_rids.add(cur_s["room_id"])
            conn.execute("DELETE FROM room_stays WHERE guest_id = ?", (gid,))
            for bs in (item.get("before_stays") or []):
                cols = list(bs.keys())
                ph = ", ".join("?" for _ in cols)
                col_sql = ", ".join(f'"{c}"' for c in cols)
                conn.execute(f"INSERT INTO room_stays({col_sql}) VALUES ({ph})", [bs[c] for c in cols])
                touched_rids.add(bs["room_id"])
            conn.execute(
                "UPDATE guests SET assigned_hotel_id = ?, updated_at = ? WHERE guest_id = ?",
                (item.get("before_assigned_hotel_id") or "", now, gid),
            )
            restored += 1

    for item in snap:
        if item.get("kind") == "room_created":
            rid = item["room_id"]
            conn.execute("DELETE FROM room_stays WHERE room_id = ?", (rid,))
            conn.execute("DELETE FROM rooms WHERE room_id = ?", (rid,))
            touched_rids.discard(rid)
            restored += 1

    for trid in touched_rids:
        if conn.execute("SELECT 1 FROM rooms WHERE room_id = ?", (trid,)).fetchone():
            store._sync_room_slots_from_stays(conn, trid, now)

    return {"restored_count": restored, "skipped_dirty_count": 0, "skipped_dirty_names": []}
