"""Peer-level 5-module definitions: field schemas, module-scoped system prompts, and sheet extraction."""
from __future__ import annotations

from typing import Any

PEER_MODULES = ("master", "trips", "transfers", "rooms", "meals")

MODULE_SPECS: dict[str, dict[str, Any]] = {
    "master": {
        "key": "master",
        "label": "汇总表维护",
        "export_kind": "all",
        "required_columns": ["姓名", "部门"],
        "optional_columns": [
            "性别", "手机号", "身份证号", "人员类型", "身份/职级", "邀请人",
            "去程日期", "去程航班/车次", "去程时间", "返程日期", "返程航班/车次", "返程时间",
            "饮食禁忌/备注", "备注",
        ],
        "system_prompt": (
            "你当前处于【汇总表维护】最高权威视角。汇总表是全项目唯一真相源："
            "具备汇总表编辑权限的管理员/负责人下达新增、修改、删除人员指令时，先核对总表与参考表；"
            "确认无歧义后直接调用 upsert_master_guest_tool 或 remove_master_guest_tool 真实写入/移除汇总表，"
            "系统会自动向右侧「变更协同流」广播知会下游模块跟进；仅在查无此人、重名、信息缺失或遇已封账房态时才先请示确认。"
        ),
    },
    "trips": {
        "key": "trips",
        "label": "航班信息",
        "export_kind": "trips",
        "required_columns": ["姓名", "去程航班/车次", "去程时间"],
        "optional_columns": ["部门", "去程日期", "返程日期", "返程航班/车次", "返程时间", "出行方式"],
        "system_prompt": (
            "你当前处于【航班信息】模块视角。负责核对往返航班/高铁车次、起降时间与航段异常。"
            "当抵达或返程时间发生变动时，必须提示并联动接送机、住宿（晚到/延住）与餐食模块发起审批确认。"
        ),
    },
    "transfers": {
        "key": "transfers",
        "label": "接送机安排",
        "export_kind": "transfers",
        "required_columns": ["姓名", "方向", "航班/车次"],
        "optional_columns": ["部门", "日期", "抵达/出发时间", "派车方案", "车牌/司机"],
        "system_prompt": (
            "你当前处于【接送机安排】模块视角。负责根据航班/车次抵达与出发时间聚合拼车、分配车队与核对落单人员。"
            "若发现航班信息缺失或时间冲突，请发起审批流通知航班负责人核实。"
        ),
    },
    "rooms": {
        "key": "rooms",
        "label": "住宿安排",
        "export_kind": "rooms",
        "required_columns": ["姓名", "酒店名称", "房型"],
        "optional_columns": ["部门", "性别", "房号", "入住日期", "退房日期", "同住人"],
        "system_prompt": (
            "你当前处于【住宿安排】模块视角。负责酒店分房、房型配额、拼房规则与入住/退房日期核对。"
            "所有对外给酒店的名单以右侧标准住宿表单为准；涉及人员取消或日期变动时需通过审批流同步总表与接送机。"
        ),
    },
    "meals": {
        "key": "meals",
        "label": "餐食安排",
        "export_kind": "meals",
        "required_columns": ["姓名", "桌号"],
        "optional_columns": ["部门", "身份/职级", "饮食禁忌/备注", "出席状态"],
        "system_prompt": (
            "你当前处于【餐食安排】模块视角。负责宴会/工作餐排桌、席位均衡与饮食禁忌统计。"
            "当人员抵达时间变化影响当餐出席时，通过审批流确认增减人数并同步更新排桌表。"
        ),
    },
}


def get_module_spec(module: str) -> dict[str, Any]:
    key = str(module or "master").strip().lower()
    return MODULE_SPECS.get(key, MODULE_SPECS["master"])


def build_module_sheet_rows(
    board: dict[str, Any] | None,
    module: str,
    *,
    include_cancelled: bool = False,
    only_cancelled: bool = False,
) -> list[dict[str, str]]:
    """Extract clean, export-ready tabular rows for a specific module from the logistics board."""
    mod = str(module or "master").strip().lower()
    b = board if isinstance(board, dict) else {}
    guests = b.get("guests") or []

    # Build lookup maps from normalized SQLite board collections (fallback to legacy flat guest keys)
    guest_name_by_id: dict[str, str] = {}
    for g in guests:
        if isinstance(g, dict) and g.get("guest_id"):
            guest_name_by_id[str(g["guest_id"])] = str(g.get("name") or "").strip()

    hotel_id_to_name: dict[str, str] = {}
    for hc in (b.get("hotels_config") or []):
        if isinstance(hc, dict):
            hid = str(hc.get("id") or hc.get("hotel_id") or "").strip()
            hnm = str(hc.get("name") or hc.get("hotel_name") or "").strip()
            if hid and hnm:
                hotel_id_to_name[hid] = hnm

    arr_trip_by_gid: dict[str, dict[str, Any]] = {}
    dep_trip_by_gid: dict[str, dict[str, Any]] = {}
    for tr in (b.get("trips") or []):
        if not isinstance(tr, dict) or not tr.get("guest_id"):
            continue
        gid_t = str(tr["guest_id"])
        if str(tr.get("direction") or "arrival").lower() == "departure":
            dep_trip_by_gid[gid_t] = tr
        else:
            arr_trip_by_gid[gid_t] = tr

    room_info_by_id: dict[str, dict[str, Any]] = {}
    room_by_gid: dict[str, dict[str, Any]] = {}
    for rm in (b.get("rooms") or []):
        if not isinstance(rm, dict):
            continue
        rid = str(rm.get("room_id") or "").strip()
        hid = str(rm.get("hotel_id") or "").strip()
        h_nm = str(rm.get("hotel_name") or rm.get("hotel") or hotel_id_to_name.get(hid) or "").strip()
        r_type = str(rm.get("room_type") or "").strip()
        r_no = str(rm.get("room_no") or rid).strip()
        slots = [sl for sl in (rm.get("slots") or []) if isinstance(sl, dict) and sl.get("type") == "guest" and sl.get("guest_id")]
        slot_gids = [str(sl["guest_id"]) for sl in slots]
        info = {
            "hotel_name": h_nm,
            "room_type": r_type,
            "room_no": r_no,
            "check_in": str(rm.get("check_in") or "").strip(),
            "check_out": str(rm.get("check_out") or "").strip(),
            "gids": slot_gids,
        }
        if rid:
            room_info_by_id[rid] = info
        for gid_r in slot_gids:
            room_by_gid[gid_r] = dict(info)

    for st_rec in (b.get("room_stays") or []):
        if not isinstance(st_rec, dict) or str(st_rec.get("status") or "planned") == "cancelled":
            continue
        gid_s = str(st_rec.get("guest_id") or "").strip()
        rid_s = str(st_rec.get("room_id") or "").strip()
        if gid_s and rid_s and rid_s in room_info_by_id:
            base_info = dict(room_info_by_id[rid_s])
            if st_rec.get("check_in"):
                base_info["check_in"] = str(st_rec["check_in"])
            if st_rec.get("check_out"):
                base_info["check_out"] = str(st_rec["check_out"])
            room_by_gid[gid_s] = base_info

    fleet_map: dict[str, str] = {}
    for fl in (b.get("transfer_fleet") or []):
        if isinstance(fl, dict) and fl.get("id"):
            fleet_map[str(fl["id"])] = str(fl.get("name") or fl["id"]).strip()
    tf_plans = b.get("transfer_plans") if isinstance(b.get("transfer_plans"), dict) else {}
    tf_overrides = b.get("transfer_guest_overrides") if isinstance(b.get("transfer_guest_overrides"), dict) else {}
    plan_by_day_code: dict[tuple[str, str], dict[str, Any]] = {}
    for bid_key, pl_val in tf_plans.items():
        if not isinstance(pl_val, dict):
            continue
        parts = str(bid_key).split("|")
        if len(parts) >= 4 and parts[1] != "departure":
            plan_by_day_code[(parts[0], parts[3])] = {"bid": str(bid_key), "plan": pl_val}
    tf_by_gid: dict[str, str] = {}
    for tf in (b.get("transfers") or []):
        if not isinstance(tf, dict) or tf.get("direction") == "dropoff":
            continue
        v_lbl = str(tf.get("vehicle_label") or tf.get("label") or tf.get("bus_name") or tf.get("transfer_id") or "").strip()
        for sl in (tf.get("slots") or []):
            if isinstance(sl, dict) and sl.get("type") == "guest" and sl.get("guest_id"):
                tf_by_gid[str(sl["guest_id"])] = v_lbl
    mode_labels = {"car": "商务车/专车", "host": "主办方专接", "self": "自行前往"}

    meal_by_gid: dict[str, str] = {}
    for ml in (b.get("meals") or []):
        if not isinstance(ml, dict):
            continue
        t_no = str(ml.get("table_no") or ml.get("meal_id") or "").strip()
        for sl in (ml.get("slots") or []):
            if isinstance(sl, dict) and sl.get("type") == "guest" and sl.get("guest_id"):
                meal_by_gid[str(sl["guest_id"])] = t_no

    rows: list[dict[str, str]] = []
    for g in guests:
        if not isinstance(g, dict):
            continue
        name = str(g.get("name") or "").strip()
        if not name:
            continue
        is_cancelled = str(g.get("attendance_status") or "confirmed").strip().lower() == "cancelled"
        if only_cancelled:
            if not is_cancelled:
                continue
        elif not include_cancelled and is_cancelled:
            continue
        gid = str(g.get("guest_id") or "").strip()
        dept = str(g.get("dept") or g.get("department") or "").strip()
        if mod == "master":
            arr_tr = arr_trip_by_gid.get(gid) or {}
            dep_tr = dep_trip_by_gid.get(gid) or {}
            att = str(g.get("attendance_status") or "confirmed").strip().lower()
            row_m: dict[str, str] = {
                "姓名": name,
                "部门": dept,
                "性别": str(g.get("gender") or g.get("sex") or ""),
                "手机号": str(g.get("mobile") or g.get("phone") or ""),
                "身份证号": str(g.get("id_card") or ""),
                "人员类型": "员工" if int(g.get("is_staff") or 0) == 1 else "嘉宾",
                "身份/职级": str(g.get("vip_level") or g.get("role") or g.get("title") or ""),
                "邀请人": (
                    f"{str(g.get('inviter') or '').strip()} {str(g.get('inviter_phone') or '').strip()}".strip()
                    if (str(g.get("inviter_phone") or "").strip() and str(g.get("inviter_phone") or "").strip() not in str(g.get("inviter") or ""))
                    else str(g.get("inviter") or "").strip()
                ),
                "邀请人电话": str(g.get("inviter_phone") or ""),
                "去程日期": str(arr_tr.get("trip_date") or ""),
                "去程航班/车次": str(arr_tr.get("transport_no") or ""),
                "去程时间": str(arr_tr.get("trip_time") or arr_tr.get("eta") or ""),
                "返程日期": str(dep_tr.get("trip_date") or ""),
                "返程航班/车次": str(dep_tr.get("transport_no") or ""),
                "返程时间": str(dep_tr.get("trip_time") or dep_tr.get("eta") or ""),
                "饮食禁忌/备注": str(g.get("diet_note") or g.get("diet") or ""),
                "出席状态": "未成行" if att == "cancelled" else "正常出席",
                "备注": "",
            }
            ef = g.get("extra_fields") if isinstance(g.get("extra_fields"), dict) else {}
            user_remark = str(ef.get("备注") or g.get("note") or g.get("remarks") or "").strip()
            row_m["备注"] = user_remark
            for ec in (b.get("master_extra_columns") or []):
                ec_s = str(ec or "").strip()
                if ec_s and ec_s not in row_m:
                    row_m[ec_s] = str(ef.get(ec_s) or "")
            for ek, ev in ef.items():
                ek_s = str(ek or "").strip()
                if ek_s and ek_s not in row_m:
                    row_m[ek_s] = str(ev or "")
            rows.append(row_m)
        elif mod == "trips":
            arr_tr = arr_trip_by_gid.get(gid) or {}
            dep_tr = dep_trip_by_gid.get(gid) or {}
            arr = g.get("arrival") if isinstance(g.get("arrival"), dict) else {}
            dep = g.get("departure") if isinstance(g.get("departure"), dict) else {}
            arr_no = str(arr_tr.get("transport_no") or arr.get("flight") or arr.get("code") or g.get("arr_flight") or "")
            self_travel = bool(g.get("self_travel")) or arr_no in {"自驾", "自行前往", "自行安排", "当地", "无需接送"}
            rows.append({
                "姓名": name,
                "部门": dept,
                "去程日期": str(arr_tr.get("trip_date") or arr.get("date") or g.get("arr_date") or ""),
                "去程航班/车次": arr_no,
                "去程时间": str(arr_tr.get("trip_time") or arr_tr.get("eta") or arr.get("time") or g.get("arr_time") or ""),
                "返程日期": str(dep_tr.get("trip_date") or dep.get("date") or g.get("dep_date") or ""),
                "返程航班/车次": str(dep_tr.get("transport_no") or dep.get("flight") or dep.get("code") or g.get("dep_flight") or ""),
                "返程时间": str(dep_tr.get("trip_time") or dep_tr.get("eta") or dep.get("time") or g.get("dep_time") or ""),
                "出行方式": "自理" if self_travel else "统一保障",
            })
        elif mod == "transfers":
            arr_tr = arr_trip_by_gid.get(gid) or {}
            arr = g.get("arrival") if isinstance(g.get("arrival"), dict) else {}
            arr_date = str(arr_tr.get("trip_date") or arr.get("date") or g.get("arr_date") or "")
            arr_no = str(arr_tr.get("transport_no") or arr.get("flight") or arr.get("code") or g.get("arr_flight") or "")
            arr_time = str(arr_tr.get("trip_time") or arr_tr.get("eta") or arr.get("time") or g.get("arr_time") or "")
            tf_lbl = tf_by_gid.get(gid, "")
            if not tf_lbl and arr_date and arr_no:
                matched_pl = plan_by_day_code.get((arr_date, arr_no))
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
            self_travel = bool(g.get("self_travel")) or arr_no in {"自驾", "自行前往", "自行安排", "当地", "无需接送"}
            rows.append({
                "姓名": name,
                "部门": dept,
                "方向": "接机/接站",
                "日期": arr_date,
                "航班/车次": arr_no,
                "抵达/出发时间": arr_time,
                "派车方案": str(tf_lbl or g.get("transfer_bus") or g.get("arr_bus") or ("自理" if self_travel else "待排车")),
            })
        elif mod == "rooms":
            rm_info = room_by_gid.get(gid) or {}
            assigned_hid = str(g.get("assigned_hotel_id") or "").strip()
            rm_mates = [guest_name_by_id.get(other_gid, "") for other_gid in (rm_info.get("gids") or []) if other_gid != gid]
            rm_mate_str = "、".join(m for m in rm_mates if m)
            rows.append({
                "姓名": name,
                "部门": dept,
                "性别": str(g.get("gender") or g.get("sex") or ""),
                "酒店名称": str(rm_info.get("hotel_name") or g.get("hotel") or g.get("hotel_name") or hotel_id_to_name.get(assigned_hid) or "待分配"),
                "房型": str(rm_info.get("room_type") or g.get("room_type") or ""),
                "房号": str(rm_info.get("room_no") or g.get("room_no") or g.get("room_id") or ""),
                "入住日期": str(rm_info.get("check_in") or g.get("check_in") or ""),
                "退房日期": str(rm_info.get("check_out") or g.get("check_out") or ""),
                "同住人": str(rm_mate_str or g.get("roommate") or ""),
            })
        elif mod == "meals":
            att = str(g.get("attendance_status") or "confirmed").strip().lower()
            rows.append({
                "姓名": name,
                "部门": dept,
                "身份/职级": str(g.get("vip_level") or g.get("role") or g.get("title") or ""),
                "桌号": str(meal_by_gid.get(gid) or g.get("meal_table") or g.get("table_no") or "待排桌"),
                "饮食禁忌/备注": str(g.get("diet_note") or g.get("diet") or g.get("meal_note") or ""),
                "出席状态": str(g.get("meal_status") or ("已取消" if att == "cancelled" else "正常出席")),
            })
    return rows
