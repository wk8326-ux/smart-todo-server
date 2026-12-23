"""Unified read-only project & module status summary builder."""
from __future__ import annotations

import json
from typing import Any

from agent.attachments import _get_project_task, _list_project_reference_tables
from agent.shared import (
    WorkdeskAgentDeps,
    _allowed_hotel_set,
    _ensure_active,
    _filter_board_for_deps,
    _perm_level,
    _raise_recoverable_retry,
    _resolve_project_id,
)
from business_policy import require as require_business
from domains.dashboard_stats import build_project_dashboard
from domains.schemas import extract_hotel_name_map


def _get_module_summary_impl(
    deps: WorkdeskAgentDeps,
    *,
    module: str,
    date: str = "",
    category: str = "all",
    include_details: bool = False,
    limit: int = 15,
    project_id: str = "",
) -> dict[str, Any]:
    """Unified, high-signal read-only summary across overview, trips, transfers, rooms, meals, and exceptions."""
    _ensure_active(deps)
    pid, err = _resolve_project_id(deps, project_id)
    if err:
        return {"error": err}
    mod = str(module or "").strip().lower()
    valid_mods = {"overview", "trips", "transfers", "rooms", "meals", "exceptions"}
    if mod not in valid_mods:
        return _raise_recoverable_retry(f"参数 module='{mod}' 无效；合法值仅为: {', '.join(sorted(valid_mods))}。请修正 module 参数后重试。")

    if mod == "overview":
        if _perm_level(deps, "overview") == "none" and _perm_level(deps, "trips") == "none" and _perm_level(deps, "rooms") == "none":
            return {"error": "权限不足：当前账号无权查看该项目总览"}
        board = deps.storage.get_logistics_board(pid)
        if not isinstance(board, dict):
            return {"error": "未找到项目业务数据"}
        filtered = _filter_board_for_deps(board, deps)
        pending_cr = 0
        if deps.chat_store is not None:
            try:
                pending_cr = len(deps.chat_store.list_change_requests(project_id=pid, status="pending", limit=200))
            except Exception:
                pending_cr = 0
        dash = build_project_dashboard(filtered, project_id=pid, pending_collab_count=pending_cr)
        task = _get_project_task(deps.storage, pid)
        ref_tables = [
            {"name": rt["name"], "usage": rt["usage"], "available": bool(rt.get("path"))}
            for rt in _list_project_reference_tables(deps.storage, pid)
        ] if not _allowed_hotel_set(deps) else []
        return {
            "module": "overview",
            "project_id": pid,
            "project_title": str((task or {}).get("title") or pid),
            "kpi": dash.get("kpi") or {},
            "hotels": (dash.get("hotels") or [])[:12],
            "diet_summary": (dash.get("diet_summary") or [])[:12],
            "reference_tables": ref_tables,
            "hotel_scoped": bool(_allowed_hotel_set(deps)),
        }

    if mod == "rooms":
        try:
            require_business(deps.account, pid, "rooms.read", is_admin=deps.is_admin)
        except (ValueError, PermissionError) as exc:
            return {"error": str(exc)}
        b = _filter_board_for_deps(deps.storage.get_logistics_board(pid) or {}, deps)
        guests = b.get("guests") or []
        rooms = b.get("rooms") or []
        stays = b.get("room_stays") or []
        # Build pre-bound room preferences summary (paired / solo / room_type_pref)
        paired_by_gid: dict[str, dict[str, Any]] = {}
        solo_list: list[dict[str, Any]] = []
        rt_only_list: list[dict[str, Any]] = []
        for g in guests:
            if str(g.get("attendance_status") or "") == "cancelled":
                continue
            rpm = str(g.get("room_pref_mode") or "").strip()
            rgid = str(g.get("room_group_id") or "").strip()
            rtp = str(g.get("room_type_pref") or "").strip()
            if rgid:
                grp = paired_by_gid.setdefault(rgid, {"group_id": rgid, "members": [], "room_type_pref": ""})
                grp["members"].append(str(g.get("name") or g.get("guest_id") or ""))
                if rtp and not grp["room_type_pref"]:
                    grp["room_type_pref"] = rtp
            elif rpm == "solo":
                solo_list.append({
                    "name": str(g.get("name") or ""),
                    "gender": str(g.get("gender") or ""),
                    "dept": str(g.get("dept") or ""),
                    "room_type_pref": rtp,
                })
            elif rtp:
                rt_only_list.append({
                    "name": str(g.get("name") or ""),
                    "gender": str(g.get("gender") or ""),
                    "dept": str(g.get("dept") or ""),
                    "room_type_pref": rtp,
                })
        paired_groups = [v for v in paired_by_gid.values() if len(v["members"]) >= 2]
        room_prefs_summary = {
            "counts": {
                "paired_groups": len(paired_groups),
                "paired_guests": sum(len(v["members"]) for v in paired_groups),
                "solo_guests": len(solo_list),
                "room_type_only_guests": len(rt_only_list),
            },
            "paired_groups": paired_groups,
            "solo_guests": solo_list,
            "room_type_only_guests": rt_only_list,
        }
        if include_details:
            lim_d = max(10, min(int(limit or 40), 120))
            windows, _ = deps.storage.logistics._compute_guest_trip_windows(guests, b.get("trips") or [], stays)
            h_map = extract_hotel_name_map(b)
            shown_guests = guests[:lim_d]
            return {
                "module": "rooms",
                "hotels": b.get("hotels_config") or [],
                "rooms_total": len(rooms),
                "rooms": [
                    {k: r.get(k) for k in ("room_id", "hotel_id", "hotel_name", "room_type", "room_type_id", "room_no", "capacity", "extra_cap", "locked")}
                    for r in rooms[:lim_d]
                ],
                "stays_total": len(stays),
                "stays": [
                    {k: s.get(k) for k in ("stay_id", "guest_id", "room_id", "check_in", "check_out", "status")}
                    for s in stays[:lim_d]
                ],
                "guests_total": len(guests),
                "guests_showing": len(shown_guests),
                "guests": [
                    {
                        **{k: g.get(k) for k in ("guest_id", "name", "dept", "gender", "is_staff", "attendance_status", "assigned_hotel_id", "room_pref_mode", "room_group_id", "room_type_pref")},
                        "assigned_hotel_name": h_map.get(str(g.get("assigned_hotel_id") or ""), ""),
                        "check_in": (windows.get(str(g.get("guest_id") or "")) or {}).get("check_in", ""),
                        "check_out": (windows.get(str(g.get("guest_id") or "")) or {}).get("check_out", ""),
                    }
                    for g in shown_guests
                ],
                "room_preferences": room_prefs_summary,
                "closed_days": b.get("closed_days") or [],
                "closed_days_by_hotel": b.get("closed_days_by_hotel") or {},
                "count": len(guests),
                "truncated_hint": (f"明细已按 limit={lim_d} 截断（总人数 {len(guests)}，总房间 {len(rooms)}）；如需全量计算请用 run_data_script。" if (len(guests) > lim_d or len(rooms) > lim_d or len(stays) > lim_d) else ""),
            }
        assigned_gids = {str(s.get("guest_id") or "") for s in stays if str(s.get("status") or "") != "cancelled" and s.get("guest_id")}
        by_hotel: dict[str, dict[str, Any]] = {}
        for rm in rooms:
            hname = str(rm.get("hotel_name") or rm.get("hotel_id") or "未命名酒店")
            entry = by_hotel.setdefault(hname, {"hotel": hname, "rooms": 0, "capacity": 0, "occupied": 0})
            entry["rooms"] += 1
            entry["capacity"] += int(rm.get("capacity") or 0) + int(rm.get("extra_cap") or 0)
            entry["occupied"] += len([sl for sl in (rm.get("slots") or []) if isinstance(sl, dict) and sl.get("guest_id")])
        return {
            "module": "rooms",
            "total_guests": len(guests),
            "assigned_guests": len(assigned_gids),
            "unassigned_guests": max(0, len(guests) - len(assigned_gids)),
            "hotels": list(by_hotel.values())[:20],
            "room_preferences": room_prefs_summary,
            "closed_days": b.get("closed_days") or [],
            "hint": "如需排房细节（完整房间列表、住宿段与行程窗），请传 include_details=True",
        }

    if mod == "exceptions":
        board = deps.storage.get_logistics_board(pid)
        if not isinstance(board, dict):
            return {"error": "未找到项目业务数据"}
        filtered = _filter_board_for_deps(board, deps)
        cat = str(category or "all").strip().lower()
        lim = max(1, min(int(limit or 15), 200))
        res: dict[str, Any] = {"module": "exceptions", "project_id": pid}
        if cat in {"all", "conflicts"}:
            cfs = filtered.get("conflicts") or []
            res["conflicts_total"] = len(cfs)
            res["conflicts"] = [
                {
                    "type": c.get("type") or c.get("kind"),
                    "severity": c.get("severity"),
                    "guest": c.get("guest_name") or c.get("name"),
                    "desc": c.get("desc") or c.get("message"),
                }
                for c in cfs[:lim]
                if isinstance(c, dict)
            ]
        if cat in {"all", "field_reports"}:
            reps = [r for r in (filtered.get("field_reports") or []) if isinstance(r, dict) and r.get("status") == "pending"]
            res["field_reports_pending"] = len(reps)
            res["field_reports"] = [
                {
                    "guest": r.get("guest_name"),
                    "category": r.get("category"),
                    "note": str(r.get("note") or "")[:160],
                }
                for r in reps[:lim]
            ]
        if cat in {"all", "pending_approvals"} and deps.chat_store is not None:
            reqs = deps.chat_store.list_change_requests(project_id=pid, status="pending", limit=lim)
            res["pending_approvals_total"] = len(reqs)
            res["pending_approvals"] = [
                {
                    "req_id": r.get("req_id"),
                    "target_entity": r.get("target_entity"),
                    "summary": r.get("summary"),
                    "impact_level": r.get("impact_level"),
                    "affected_modules": r.get("affected_modules"),
                }
                for r in reqs
            ]
        return res

    if _perm_level(deps, mod) == "none" and _perm_level(deps, "overview") == "none":
        return {"error": f"权限不足：当前账号无权查看 {mod} 模块"}

    board = _filter_board_for_deps(deps.storage.get_logistics_board(pid) or {}, deps)
    date_f = str(date or "").strip()

    if mod == "trips":
        trips = board.get("trips") or []
        guests = board.get("guests") or []
        arr_buckets: dict[tuple[str, str], dict[str, Any]] = {}
        dep_buckets: dict[tuple[str, str], dict[str, Any]] = {}
        has_arr: set[str] = set()
        has_dep: set[str] = set()
        for tr in trips:
            if str(tr.get("status") or "active") == "cancelled":
                continue
            d_str = str(tr.get("trip_date") or "").strip()
            if date_f and d_str != date_f:
                continue
            direction = str(tr.get("direction") or "arrival")
            code = str(tr.get("transport_no") or "待定").strip()
            gid = str(tr.get("guest_id") or "")
            t_time = str(tr.get("trip_time") or tr.get("eta") or "").strip()
            route = str(tr.get("route") or "").strip()
            target = dep_buckets if direction == "departure" else arr_buckets
            if gid:
                (has_dep if direction == "departure" else has_arr).add(gid)
            b = target.setdefault((d_str, code), {
                "date": d_str,
                "transport_no": code,
                "time": t_time,
                "route": route,
                "guest_count": 0,
            })
            b["guest_count"] += 1
        arr_sorted = sorted(arr_buckets.values(), key=lambda x: (-x["guest_count"], x["date"], x["transport_no"]))
        dep_sorted = sorted(dep_buckets.values(), key=lambda x: (-x["guest_count"], x["date"], x["transport_no"]))
        return {
            "module": "trips",
            "date_filter": date_f,
            "total_guests": len(guests),
            "arrival_ready": len(has_arr),
            "departure_ready": len(has_dep),
            "arrival_flights": arr_sorted[:150],
            "departure_flights": dep_sorted[:150],
        }

    if mod == "transfers":
        trips = board.get("trips") or []
        guests_by_id = {str(g.get("guest_id") or ""): g for g in (board.get("guests") or [])}
        plan_map = board.get("transfer_plans") or {}
        if isinstance(plan_map, list):
            plan_map = {str(p.get("block_key") or p.get("key") or ""): p for p in plan_map if isinstance(p, dict)}
        buckets: dict[tuple[str, str, str], dict[str, Any]] = {}
        for tr in trips:
            if str(tr.get("status") or "active") == "cancelled":
                continue
            d_str = str(tr.get("trip_date") or "").strip()
            if date_f and d_str != date_f:
                continue
            direction = str(tr.get("direction") or "arrival")
            code = str(tr.get("transport_no") or "待定").strip()
            key = (direction, d_str, code)
            b = buckets.setdefault(key, {
                "direction": direction,
                "date": d_str,
                "transport_no": code,
                "time": str(tr.get("trip_time") or tr.get("eta") or "").strip(),
                "terminal": str(tr.get("terminal") or "").strip(),
                "guest_count": 0,
                "guests": [],
            })
            gid = str(tr.get("guest_id") or "")
            g = guests_by_id.get(gid) or {}
            b["guest_count"] += 1
            if len(b["guests"]) < 15:
                b["guests"].append(str(g.get("name") or gid))
        batches = sorted(buckets.values(), key=lambda x: (x["date"], x["direction"], x["time"], x["transport_no"]))
        return {
            "module": "transfers",
            "date_filter": date_f,
            "total_batches": len(batches),
            "configured_plans_count": len(plan_map) if isinstance(plan_map, dict) else 0,
            "batches": batches[:150],
        }

    # meals
    raw_cal = board.get("meal_calendar")
    cal_list: list[dict[str, Any]] = []
    if isinstance(raw_cal, dict):
        for dt_key in sorted(raw_cal.keys()):
            dt_str = str(dt_key or "").strip()
            val = raw_cal.get(dt_key)
            if isinstance(val, dict):
                cal_list.append({"date": dt_str, "slots": val})
            else:
                cal_list.append({"date": dt_str, "value": val})
    elif isinstance(raw_cal, list):
        for item in raw_cal:
            if isinstance(item, dict):
                cal_list.append(item)

    meals = [m for m in (board.get("meals") or []) if isinstance(m, dict)]
    if date_f:
        cal_list = [
            c for c in cal_list
            if str(c.get("meal_date") or c.get("date") or "").strip() == date_f
        ]
        meals = [m for m in meals if str(m.get("meal_date") or "").strip() == date_f]

    guests_by_id = {
        str(g.get("guest_id") or ""): g
        for g in (board.get("guests") or [])
        if isinstance(g, dict) and g.get("guest_id")
    }
    tables_out = []
    total_seated = 0
    for m in meals:
        slots = m.get("slots") or []
        if isinstance(slots, str):
            try:
                slots = json.loads(slots)
            except Exception:
                slots = []
        if not isinstance(slots, list):
            slots = []
        guest_names: list[str] = []
        guest_details: list[dict[str, Any]] = []
        for idx_s, sl in enumerate(slots):
            gid = ""
            label = ""
            if isinstance(sl, dict):
                gid = str(sl.get("guest_id") or "").strip()
                label = str(sl.get("name") or sl.get("label") or "").strip()
            elif isinstance(sl, str):
                gid = sl.strip()
            g_obj = guests_by_id.get(gid) if gid else None
            nm = str((g_obj or {}).get("name") or label or (gid.split("::")[-1] if "::" in gid else gid)).strip()
            if not nm:
                continue
            guest_names.append(nm)
            if include_details:
                guest_details.append({
                    "seat_no": idx_s + 1,
                    "guest_id": gid,
                    "name": nm,
                    "dept": str((g_obj or {}).get("dept") or ""),
                    "vip_level": str((g_obj or {}).get("vip_level") or ""),
                    "is_staff": bool((g_obj or {}).get("is_staff")),
                    "diet_note": str((g_obj or {}).get("diet_note") or ""),
                })
        seated_cnt = len(guest_names)
        total_seated += seated_cnt
        entry: dict[str, Any] = {
            "meal_id": str(m.get("meal_id") or ""),
            "meal_date": str(m.get("meal_date") or ""),
            "meal_slot": str(m.get("meal_slot") or ""),
            "table_no": str(m.get("table_no") or ""),
            "venue": str(m.get("venue") or ""),
            "capacity": int(m.get("capacity") or 10),
            "seated": seated_cnt,
            "is_main": bool(m.get("is_main")),
            "locked": bool(m.get("locked")),
            "guest_names": guest_names,
        }
        if include_details:
            entry["guests"] = guest_details
        tables_out.append(entry)
    return {
        "module": "meals",
        "date_filter": date_f,
        "calendar_days": len(cal_list),
        "calendar": cal_list[:30],
        "table_count": len(tables_out),
        "total_seated": total_seated,
        "tables": tables_out[:150],
    }
