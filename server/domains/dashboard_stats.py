"""Fast in-memory aggregator for the Tremor-style Project Situation Dashboard."""
from __future__ import annotations

from collections import Counter, defaultdict
import re
import time
from typing import Any
from .dashboard_details import enrich_dashboard


_VIP_RE = re.compile(r"(vip|领导|总裁|董事|副总|总经理|主席|首席|嘉宾|部长|局长|主任|院长|重要)", re.IGNORECASE)
_EMPTY_VIP = {"", "无", "否", "普通", "normal", "none", "-", "0", "false"}


def _is_vip(g: dict[str, Any]) -> bool:
    if NumberBool(g.get("is_vip")) or NumberBool(g.get("vip")):
        return True
    vl = str(g.get("vip_level") or "").strip()
    if vl and vl.lower() not in _EMPTY_VIP:
        return True
    role = f"{g.get('role') or ''} {g.get('title') or ''} {g.get('level') or ''}"
    return bool(_VIP_RE.search(role))


def _is_staff(g: dict[str, Any]) -> bool:
    if g.get('is_staff') is not None:
        return NumberBool(g['is_staff'])
    role = f"{g.get('role') or ''} {g.get('title') or ''}"
    return "员工" in role or "工作人员" in role or "会务" in role


def NumberBool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    return str(val or "").strip().lower() in {"1", "true", "yes", "是"}


def _extract_hour(time_str: str) -> str:
    matches = re.findall(r"(\d{1,2})[:：]\d{2}", str(time_str or ""))
    if not matches:
        return ""
    h = int(matches[-1])
    if 0 <= h <= 23:
        return f"{h:02d}:00"
    return ""


def _resolve_station(tr: dict[str, Any]) -> str:
    term = str(tr.get("terminal") or "").strip()
    if term:
        return term
    rt = str(tr.get("route") or "").strip()
    if rt:
        parts = re.split(r"[-—→至到]+", rt)
        if parts:
            return parts[-1].strip()
    return ""


def build_project_dashboard(
    board: dict[str, Any] | None,
    *,
    project_id: str,
    project_title: str = "",
    pending_collab_count: int = 0,
) -> dict[str, Any]:
    """Compute a lightweight Tremor-ready analytics payload from the logistics board."""
    b = board if isinstance(board, dict) else {}
    raw_guests = [g for g in (b.get("guests") or []) if isinstance(g, dict) and g.get("status", "active") == "active" and str(g.get("name") or "").strip()]
    guests = [g for g in raw_guests if str(g.get("attendance_status") or "confirmed") != "cancelled"]
    counts = b.get("counts") or {}
    total = len(guests)

    # Hotel ID -> Name lookup from hotels_config
    hotel_id_to_name: dict[str, str] = {}
    for hc in (b.get("hotels_config") or []):
        if isinstance(hc, dict):
            hid = str(hc.get("id") or hc.get("hotel_id") or "").strip()
            hnm = str(hc.get("name") or hc.get("hotel_name") or "").strip()
            if hid and hnm:
                hotel_id_to_name[hid] = hnm

    # Trips lookup (arrival)
    arr_trip_by_gid: dict[str, dict[str, Any]] = {}
    for tr in (b.get("trips") or []):
        if isinstance(tr, dict) and tr.get("direction") != "departure" and tr.get("guest_id"):
            arr_trip_by_gid[str(tr["guest_id"])] = tr

    # Rooms & room_stays lookup
    room_meta_by_id: dict[str, tuple[str, str]] = {}
    room_by_gid: dict[str, tuple[str, str]] = {}
    for rm in (b.get("rooms") or []):
        if not isinstance(rm, dict):
            continue
        rid = str(rm.get("room_id") or "").strip()
        hid = str(rm.get("hotel_id") or "").strip()
        h_nm = str(rm.get("hotel_name") or rm.get("hotel") or hotel_id_to_name.get(hid) or "").strip()
        r_no = str(rm.get("room_no") or '').strip()
        if rid:
            room_meta_by_id[rid] = (h_nm, r_no)
        for sl in (rm.get("slots") or []):
            if isinstance(sl, dict) and sl.get("type") == "guest" and sl.get("guest_id"):
                room_by_gid[str(sl["guest_id"])] = (h_nm, r_no)

    for st_rec in (b.get("room_stays") or []):
        if not isinstance(st_rec, dict):
            continue
        if str(st_rec.get("status") or "planned") == "cancelled":
            continue
        gid_s = str(st_rec.get("guest_id") or "").strip()
        rid_s = str(st_rec.get("room_id") or "").strip()
        if gid_s and rid_s and gid_s not in room_by_gid and rid_s in room_meta_by_id:
            room_by_gid[gid_s] = room_meta_by_id[rid_s]

    # Fleet & modern transfer_plans lookup
    fleet_map: dict[str, str] = {}
    for fl in (b.get("transfer_fleet") or []):
        if isinstance(fl, dict) and fl.get("id"):
            fleet_map[str(fl["id"])] = str(fl.get("name") or fl["id"]).strip()

    tf_plans = b.get("transfer_plans") if isinstance(b.get("transfer_plans"), dict) else {}
    tf_overrides = b.get("transfer_guest_overrides") if isinstance(b.get("transfer_guest_overrides"), dict) else {}

    # Legacy transfers table lookup
    tf_by_gid: dict[str, tuple[str, str]] = {}
    for tf in (b.get("transfers") or []):
        if not isinstance(tf, dict) or tf.get("direction") == "dropoff":
            continue
        v_lbl = str(tf.get("vehicle_label") or tf.get("label") or tf.get("bus_name") or tf.get("transfer_id") or "").strip()
        d_tm = str(tf.get("depart_time") or tf.get("time") or "").strip()
        for sl in (tf.get("slots") or []):
            if isinstance(sl, dict) and sl.get("type") == "guest" and sl.get("guest_id"):
                tf_by_gid[str(sl["guest_id"])] = (v_lbl, d_tm)

    # Meals lookup
    meal_by_gid: dict[str, str] = {}
    for ml in (b.get("meals") or []):
        if not isinstance(ml, dict):
            continue
        t_no = str(ml.get("table_no") or ml.get("meal_id") or "").strip()
        for sl in (ml.get("slots") or []):
            if isinstance(sl, dict) and sl.get("type") == "guest" and sl.get("guest_id"):
                meal_by_gid[str(sl["guest_id"])] = t_no

    # Index transfer_plans by (day, code) for fast matching against arrival trips
    plan_by_day_code: dict[tuple[str, str], dict[str, Any]] = {}
    for bid_key, pl_val in tf_plans.items():
        if not isinstance(pl_val, dict):
            continue
        parts = str(bid_key).split("|")
        if len(parts) >= 4 and parts[1] != "departure":
            plan_by_day_code[(parts[0], parts[3])] = {"bid": str(bid_key), "plan": pl_val}

    staff_cnt = 0
    client_cnt = 0
    vip_total = 0
    vip_list: list[dict[str, Any]] = []
    gender_counter: Counter[str] = Counter()
    dept_counter: Counter[str] = Counter()
    dept_staff: Counter[str] = Counter()
    hour_buckets: dict[str, list[str]] = defaultdict(list)
    flight_clusters: dict[str, dict[str, Any]] = {}
    bus_clusters: dict[str, dict[str, Any]] = {}
    hotel_guests: dict[str, list[dict[str, Any]]] = defaultdict(list)
    diet_map: dict[str, list[str]] = defaultdict(list)

    trip_ready = 0
    room_assigned = 0
    transfer_assigned = 0
    meal_assigned = 0

    mode_labels = {"car": "商务车/专车", "host": "主办方专接", "self": "自行前往"}

    for g in guests:
        gid = str(g.get("guest_id") or "")
        name = str(g.get("name") or "").strip()
        dept = str(g.get("dept") or g.get("department") or "未分组").strip() or "未分组"
        role = str(g.get("vip_level") or g.get("role") or g.get("title") or "").strip()
        sex_raw = str(g.get("sex") or g.get("gender") or "").strip()
        sex = "男" if "男" in sex_raw or sex_raw.upper() == "M" else ("女" if "女" in sex_raw or sex_raw.upper() == "F" else "未知")
        vip = _is_vip(g)
        staff = _is_staff(g)

        if staff:
            staff_cnt += 1
        else:
            client_cnt += 1
        gender_counter[sex] += 1
        dept_counter[dept] += 1
        dept_staff[dept] += int(staff)

        tr_rec = arr_trip_by_gid.get(gid) or {}
        arr = g.get("arrival") if isinstance(g.get("arrival"), dict) else {}
        arr_flight = str(tr_rec.get("transport_no") or arr.get("flight") or arr.get("code") or g.get("arr_flight") or "").strip()
        arr_date = str(tr_rec.get("trip_date") or arr.get("date") or g.get("arr_date") or "").strip()
        arr_time = str(tr_rec.get("trip_time") or tr_rec.get("eta") or arr.get("time") or g.get("arr_time") or "").strip()
        self_travel = bool(g.get("self_travel")) or arr_flight in {"自驾", "自行前往", "自行安排", "当地", "无需接送"}

        if arr_flight or self_travel:
            trip_ready += 1

        if arr_time:
            hr = _extract_hour(arr_time)
            if hr:
                hour_buckets[hr].append(name)

        if arr_flight:
            fkey = f"{arr_date}|{arr_flight}"
            fc = flight_clusters.setdefault(
                fkey,
                {"code": arr_flight, "date": arr_date, "time": arr_time, "guests": []},
            )
            if not fc["time"] and arr_time:
                fc["time"] = arr_time
            fc["guests"].append({"name": name, "dept": dept, "is_vip": vip})

        # Resolve transfer assignment: legacy transfers -> modern transfer_plans -> guest field
        tf_lbl, tf_tm = tf_by_gid.get(gid, ("", ""))
        if not tf_lbl and arr_date and arr_flight:
            matched_pl = plan_by_day_code.get((arr_date, arr_flight))
            if matched_pl:
                bid_k = matched_pl["bid"]
                ov = tf_overrides.get(f"{bid_k}::{gid}")
                pl = matched_pl["plan"]
                if isinstance(ov, dict) and ov.get("mode"):
                    m_ov = str(ov.get("mode") or "")
                    tf_lbl = str(ov.get("vehicle") or mode_labels.get(m_ov) or m_ov).strip()
                else:
                    m_pl = str(pl.get("mode") or "")
                    if m_pl == "bus":
                        b_ids = pl.get("bus_ids") if isinstance(pl.get("bus_ids"), list) else []
                        parts_v = [fleet_map.get(str(x), str(x)) for x in b_ids if str(x).strip()]
                        cv = str(pl.get("custom_vehicle") or "").strip()
                        if cv:
                            parts_v.append(cv)
                        tf_lbl = " + ".join(parts_v)
                    elif m_pl in mode_labels:
                        tf_lbl = mode_labels[m_pl]
                    tf_tm = str(pl.get("depart_time") or "").strip()

        bus_name = str(tf_lbl or g.get("transfer_bus") or g.get("arr_bus") or "").strip()
        if bus_name:
            transfer_assigned += 1
            bkey = f"{arr_date}|{bus_name}"
            bc = bus_clusters.setdefault(
                bkey,
                {"bus": bus_name, "date": arr_date, "time": tf_tm or arr_time or "待定", "guests": []},
            )
            bc["guests"].append({"name": name, "dept": dept, "flight": arr_flight, "is_vip": vip})

        rm_hotel, rm_no = room_by_gid.get(gid, ("", ""))
        assigned_hid = str(g.get("assigned_hotel_id") or "").strip()
        hotel = str(rm_hotel or g.get("hotel") or g.get("hotel_name") or hotel_id_to_name.get(assigned_hid) or "").strip()
        room_no = str(rm_no or g.get("room_no") or "").strip()
        if room_no:
            room_assigned += 1
        if hotel:
            hotel_guests[hotel].append({"name": name, "room_no": room_no})

        meal_tbl = str(meal_by_gid.get(gid) or g.get("meal_table") or g.get("table_no") or "").strip()
        if meal_tbl:
            meal_assigned += 1

        diet = str(g.get("diet_note") or g.get("diet") or g.get("meal_note") or "").strip()
        if diet and diet not in {"无", "正常", "正常饮食", "-"}:
            diet_map[diet].append(name)

        if vip:
            vip_total += 1
            if len(vip_list) < 24:
                vip_list.append({
                    "name": name,
                    "dept": dept,
                    "role": role or "VIP",
                    "flight": arr_flight or ("自理" if self_travel else "待补"),
                    "hotel": hotel or "待分房",
                    "bus": bus_name or ("自理" if self_travel else "待排车"),
                })

    def pct(n: int, d: int) -> int:
        return round((n / d) * 100) if d > 0 else 0

    top_depts = [
        {"name": d_name, "count": cnt, "staff":dept_staff[d_name], "clients":cnt-dept_staff[d_name], "pct": pct(cnt, total)}
        for d_name, cnt in dept_counter.most_common(8)
    ]

    arrival_peaks = [
        {"hour": hr, "count": len(names), "guests": names[:12]}
        for hr, names in sorted(hour_buckets.items())
    ]

    flight_groups = sorted(
        [
            {
                "code": fc["code"],
                "date": fc["date"],
                "time": fc["time"],
                "count": len(fc["guests"]),
                "guests": fc["guests"][:16],
            }
            for fc in flight_clusters.values()
        ],
        key=lambda x: (-x["count"], x["date"], x["time"]),
    )[:16]

    transfer_schedule = sorted(
        [
            {
                "bus": bc["bus"],
                "date": bc["date"],
                "time": bc["time"],
                "count": len(bc["guests"]),
                "guests": bc["guests"][:45],
            }
            for bc in bus_clusters.values()
        ],
        key=lambda x: (x["date"], x["time"], x["bus"]),
    )[:24]

    # Inventory and nightly occupancy are distinct from hotel allocation.
    # Pick an explicitly labelled activity night; never divide people by rooms.
    stay_days = sorted({s.get('check_in') for s in b.get('room_stays') or [] if s.get('check_in') and s.get('status') != 'cancelled'})
    occupancy_day = str(b.get('selected_day') or (stay_days[0] if stay_days else ''))
    hotels = []
    for h_name in sorted(set(hotel_guests) | set(hotel_id_to_name.values())):
        h_list = hotel_guests.get(h_name, [])
        stock = [r for r in b.get('rooms') or [] if (r.get('hotel_name') or hotel_id_to_name.get(r.get('hotel_id'))) == h_name and r.get('room_no')]
        stock_ids = {r['room_id'] for r in stock}
        active_stays = [s for s in b.get('room_stays') or [] if s.get('room_id') in stock_ids and s.get('status') != 'cancelled' and s.get('check_in','') <= occupancy_day < s.get('check_out','')]
        occupied_rooms = len({s['room_id'] for s in active_stays})
        beds = sum(int(r.get('capacity') or 0) + int(r.get('extra_cap') or 0) for r in stock)
        uniq_rooms = len({x["room_no"] for x in h_list if x["room_no"]})
        hotels.append({
            "name": h_name,
            "guests": len(h_list),
            "rooms": uniq_rooms,
            "assigned_people": sum(bool(x['room_no']) for x in h_list),
            "pending_people": sum(not x['room_no'] for x in h_list),
            "inventory_rooms":len(stock), "inventory_beds":beds,
            "occupied_rooms":occupied_rooms, "occupied_beds":len(active_stays),
            "available_beds":max(0,beds-len(active_stays)),
            "occupancy_day":occupancy_day,
            "pct": pct(occupied_rooms, len(stock)) if occupancy_day else None,
        })

    diet_summary = [
        {"note": d_note, "count": len(d_names), "guests": d_names[:10]}
        for d_note, d_names in sorted(diet_map.items(), key=lambda kv: -len(kv[1]))
    ][:12]

    return enrich_dashboard({
        "ok": True,
        "project_id": project_id,
        "project_title": project_title,
        "generated_at": int(time.time()),
        "kpi": {
            "total_guests": total,
            "staff_count": staff_cnt,
            "client_count": client_cnt,
            "vip_count": vip_total,
            "trip_ready_count": trip_ready,
            "trip_ready_pct": pct(trip_ready, total),
            "missing_trip_count": max(0, total - trip_ready),
            "room_assigned_count": room_assigned,
            "hotel_assigned_count": sum(len(v) for v in hotel_guests.values()),
            "room_assigned_pct": pct(room_assigned, total),
            "unassigned_room_count": max(0, total - room_assigned),
            "transfer_assigned_count": transfer_assigned,
            "meal_assigned_count": meal_assigned,
            "diet_special_count": sum(len(v) for v in diet_map.values()),
            "pending_collab_count": int(pending_collab_count or 0),
            "conflicts_count": int(counts.get("red_conflicts") or counts.get("conflicts") or len(b.get("conflicts") or [])),
        },
        "demographics": {
            "role_split": [
                {"label": "客户/嘉宾", "count": client_cnt, "pct": pct(client_cnt, total)},
                {"label": "工作人员", "count": staff_cnt, "pct": pct(staff_cnt, total)},
            ],
            "gender_split": [
                {"label": "男", "count": gender_counter["男"], "pct": pct(gender_counter["男"], total)},
                {"label": "女", "count": gender_counter["女"], "pct": pct(gender_counter["女"], total)},
                {"label": "未知", "count": gender_counter["未知"], "pct": pct(gender_counter["未知"], total)},
            ],
            "top_depts": top_depts,
            "vip_list": vip_list,
        },
        "arrival_peaks": arrival_peaks,
        "flight_groups": flight_groups,
        "transfer_schedule": transfer_schedule,
        "hotels": hotels,
        "diet_summary": diet_summary,
    }, b, _is_vip, _is_staff)
