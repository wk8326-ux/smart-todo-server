"""External table two-step reconciliation, ticket/trip diff auditing & batch master upsert."""
from __future__ import annotations

from datetime import datetime
import json
import logging
from pathlib import Path
import re
import secrets
import time
from typing import Any

from agent.attachments import (
    _REF_DEPT_RE,
    _REF_NAME_RE,
    _REF_PHONE_RE,
    _collect_thread_attachments,
    _list_project_reference_tables,
    _mask_ref_row,
    _read_tabular_rows,
    _search_reference_table_rows,
)
from agent.shared import (
    WorkdeskAgentDeps,
    _allowed_hotel_set,
    _cap_tool_payload,
    _ensure_active,
    _filter_board_for_deps,
    _now_as_of,
    _perm_level,
    _resolve_project_id,
    mask_phone,
)
from business_service import BusinessService
from domains.schemas import derive_gender_from_id_card

logger = logging.getLogger(__name__)


def _submit_agent_plan(deps, pid, kind, data, notification_mode='notify'):
    if deps.ai_access != 'propose':
        raise PermissionError('当前账号 AI 为只读模式')
    _ensure_active(deps)
    service = BusinessService(deps.storage)
    plan = service.prepare(pid, kind, data, account=deps.account, is_admin=deps.is_admin, notification_mode=notification_mode, origin='agent')
    if not plan['requires_review']:
        _ensure_active(deps)
        plan = service.execute(pid, plan['id'], account=deps.account, is_admin=deps.is_admin)
    row_cnt = len(data.get('rows') or []) if isinstance(data, dict) and isinstance(data.get('rows'), list) else (1 if isinstance(data, dict) and data.get('guest') else 0)
    deps.tool_events.append({
        'kind': 'business_plan',
        'plan_id': plan['id'],
        'project_id': pid,
        'plan_kind': kind,
        'status': plan['status'],
        'requires_review': bool(plan.get('requires_review')),
        'row_count': row_cnt,
        'summary': plan.get('review_reasons') or [],
    })
    res_out = {
        'plan': plan,
        'requires_review': bool(plan.get('requires_review')),
        'review_reasons': list(plan.get('review_reasons') or []),
        'as_of': _now_as_of(),
        'message': '已执行并同步' if plan['status'] == 'applied' else '已生成具体计划，请在协同流人工审核；尚未执行业务修改',
    }
    if plan['status'] == 'applied':
        res_out['tip'] = '以上变更已实时落库，直接向用户汇报即可，无需再调用 search_guests 复查。'
    if isinstance(plan.get('board_counts'), dict):
        res_out['board_counts'] = plan['board_counts']
    return res_out




def _parse_extra_fields(raw_val: Any) -> dict[str, str]:
    if isinstance(raw_val, dict):
        return {str(k).strip(): str(v or "").strip() for k, v in raw_val.items() if str(k).strip() and str(v or "").strip()}
    if isinstance(raw_val, str) and raw_val.strip():
        try:
            obj = json.loads(raw_val)
            if isinstance(obj, dict):
                return {str(k).strip(): str(v or "").strip() for k, v in obj.items() if str(k).strip() and str(v or "").strip()}
        except Exception:
            pass
    return {}


def _detect_name_value(rec: dict[str, str]) -> tuple[str, str, str]:
    """Extract (name, dept, phone_digits) from a tabular row (supports ticketing/OA headers)."""
    name = ""
    dept = ""
    phone = ""
    for k, v in rec.items():
        if str(k).startswith("__"):
            continue
        val = str(v or "").strip()
        if not val or val.startswith("[未计算公式"):
            continue
        kl = str(k or "").strip()
        if not name and (
            _REF_NAME_RE.match(kl)
            or any(tok in kl for tok in ("姓名", "乘客", "旅客", "乘机人", "乘车人", "持票人", "人员名称", "嘉宾"))
        ):
            name = re.sub(r"\s+", "", val)
        elif not dept and _REF_DEPT_RE.search(kl):
            dept = val
        elif not phone and _REF_PHONE_RE.search(kl):
            phone = re.sub(r"\D+", "", val)
    return name, dept, phone


def _compact_table_fields(fields: dict[str, Any], *, drop_name: str = "", drop_dept: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in (fields or {}).items():
        ks = str(k or "").strip()
        vs = str(v or "").strip()
        if not ks or not vs:
            continue
        if drop_name and re.sub(r"\s+", "", vs) == drop_name and _REF_NAME_RE.search(ks.lower()):
            continue
        if drop_dept and vs == drop_dept and _REF_DEPT_RE.search(ks.lower()):
            continue
        out[ks] = vs[:60] + ("…" if len(vs) > 60 else "")
    return out



_TICKET_CODE_COL_RE = re.compile(r"(航班号?|车次|班次|flight|train)", re.I)
_TICKET_DATE_COL_RE = re.compile(r"(出发日期|起飞日期|乘车日期|起飞时间|出发时间|乘车时间|日期|date)", re.I)
_TICKET_ROUTE_COL_RE = re.compile(r"(行程|航程|路线|区段|route)", re.I)
_TICKET_ORDER_TYPE_COL_RE = re.compile(r"(订单类型|票务状态|出票状态|状态|order_type)", re.I)
_TICKET_REFUND_FEE_COL_RE = re.compile(r"(退票费|退票金额|refund)", re.I)
_TRANSPORT_CODE_TOKEN_RE = re.compile(r"\b([A-Z0-9]{2}\d{2,4}|[GDCZTKYL]\d{1,4})\b", re.I)
_DATE_MMDD_RE = re.compile(r"(?:20\d{2}[-/.])?(\d{1,2})[-/.](\d{1,2})")


def _norm_mmdd(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    m = _DATE_MMDD_RE.search(s)
    if not m:
        return ""
    return f"{int(m.group(1)):02d}-{int(m.group(2)):02d}"


def _extract_transport_codes(raw: Any) -> list[str]:
    s = str(raw or "").upper().strip()
    if not s:
        return []
    out: list[str] = []
    for m in _TRANSPORT_CODE_TOKEN_RE.findall(s):
        tok = m.upper()
        if tok not in out:
            out.append(tok)
    return out


def _is_marked_ticketed(extra: dict[str, Any], direction: str) -> tuple[bool, str]:
    if not isinstance(extra, dict) or not extra:
        return False, ""
    dir_keys = ("去程出票", "来程出票", "到达出票") if direction == "arrival" else ("返程出票", "离开出票")
    for dk in dir_keys:
        v = str(extra.get(dk) or "").strip()
        if v:
            return ("已出票" in v or v in {"是", "已出", "Y", "y", "true", "1"}), f"{dk}={v}"
    # If the guest already uses ANY directional ticket column (arrival or departure),
    # never fall back to legacy directionless columns to avoid false positives on the other leg.
    all_dir_keys = ("去程出票", "来程出票", "到达出票", "返程出票", "离开出票")
    if any(str(extra.get(k) or "").strip() for k in all_dir_keys):
        return False, ""
    for gk in ("出票状态", "机票状态"):
        v = str(extra.get(gk) or "").strip()
        if v:
            if direction == "arrival" and ("去程" in v or ("返程" not in v and "已出票" in v)):
                return ("已出票" in v), f"{gk}={v}"
            if direction == "departure" and ("返程" in v or ("去程" not in v and "已出票" in v)):
                return ("已出票" in v), f"{gk}={v}"
    return False, ""


def _build_reconcile_ticket_and_trip_audit(
    *,
    headers: list[str],
    matched_row_records: dict[str, list[dict[str, Any]]],
    master_guests: list[dict[str, Any]],
    trips: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Deterministically compare table ticket/flight rows against Master Table trips & ticketed flags."""
    has_code_col = any(_TICKET_CODE_COL_RE.search(str(h or "")) for h in headers)
    has_route_col = any(_TICKET_ROUTE_COL_RE.search(str(h or "")) for h in headers)
    if not (has_code_col or has_route_col):
        return None

    trips_by_gid: dict[str, dict[str, dict[str, Any]]] = {}
    for tr in trips or []:
        if str(tr.get("status") or "active") == "cancelled":
            continue
        gid = str(tr.get("guest_id") or "").strip()
        if not gid:
            continue
        d = "departure" if str(tr.get("direction") or "arrival") == "departure" else "arrival"
        trips_by_gid.setdefault(gid, {})[d] = tr

    guest_by_gid = {str(g.get("guest_id") or ""): g for g in master_guests}

    in_table_not_marked: list[dict[str, Any]] = []
    marked_not_in_table: list[dict[str, Any]] = []
    trip_mismatches: list[dict[str, Any]] = []
    refund_rows: list[dict[str, Any]] = []

    active_table_legs: dict[tuple[str, str], list[dict[str, Any]]] = {}

    for gid, raw_rows in matched_row_records.items():
        g = guest_by_gid.get(gid) or {}
        g_name = str(g.get("name") or "")
        g_dept = str(g.get("dept") or "")
        g_trips = trips_by_gid.get(gid) or {}
        arr_tr = g_trips.get("arrival") or {}
        dep_tr = g_trips.get("departure") or {}
        arr_codes = set(_extract_transport_codes(arr_tr.get("transport_no")))
        dep_codes = set(_extract_transport_codes(dep_tr.get("transport_no")))
        arr_mmdd = _norm_mmdd(arr_tr.get("trip_date"))
        dep_mmdd = _norm_mmdd(dep_tr.get("trip_date"))

        for rec_info in raw_rows:
            fields = rec_info.get("fields") or {}
            row_no = rec_info.get("table_row") or ""
            codes: list[str] = []
            date_mmdd = ""
            date_raw = ""
            route_val = ""
            order_type = ""
            refund_fee = ""
            for k, v in fields.items():
                ks = str(k or "").strip()
                vs = str(v or "").strip()
                if not vs:
                    continue
                if _TICKET_CODE_COL_RE.search(ks):
                    for c in _extract_transport_codes(vs):
                        if c not in codes:
                            codes.append(c)
                if not date_mmdd and _TICKET_DATE_COL_RE.search(ks):
                    mm = _norm_mmdd(vs)
                    if mm:
                        date_mmdd = mm
                        date_raw = vs[:16]
                if not route_val and _TICKET_ROUTE_COL_RE.search(ks):
                    route_val = vs[:40]
                if not order_type and _TICKET_ORDER_TYPE_COL_RE.search(ks):
                    order_type = vs[:24]
                if not refund_fee and _TICKET_REFUND_FEE_COL_RE.search(ks):
                    refund_fee = vs[:20]

            is_refund = bool(
                re.search(r"退票|退订|作废|已取消|废票", order_type)
                or (refund_fee and re.search(r"[1-9]", refund_fee))
            )
            if is_refund:
                refund_rows.append({
                    "guest_id": gid,
                    "name": g_name,
                    "dept": g_dept,
                    "table_row": row_no,
                    "codes": codes,
                    "date": date_mmdd or date_raw,
                    "route": route_val,
                    "order_type": order_type,
                    "refund_fee": refund_fee,
                })
                continue

            leg = ""
            code_set = set(codes)
            if code_set and (code_set & arr_codes) and not (code_set & dep_codes):
                leg = "arrival"
            elif code_set and (code_set & dep_codes) and not (code_set & arr_codes):
                leg = "departure"
            elif date_mmdd and arr_mmdd and dep_mmdd and arr_mmdd != dep_mmdd:
                if date_mmdd == arr_mmdd:
                    leg = "arrival"
                elif date_mmdd == dep_mmdd:
                    leg = "departure"
                else:
                    leg = "arrival" if abs(int(date_mmdd.replace("-", "")) - int(arr_mmdd.replace("-", ""))) <= abs(int(date_mmdd.replace("-", "")) - int(dep_mmdd.replace("-", ""))) else "departure"
            elif date_mmdd and arr_mmdd and not dep_mmdd:
                leg = "arrival"
            elif date_mmdd and dep_mmdd and not arr_mmdd:
                leg = "departure"
            elif route_val:
                arr_r = str(arr_tr.get("route") or "")
                dep_r = str(dep_tr.get("route") or "")
                if arr_r and route_val in arr_r:
                    leg = "arrival"
                elif dep_r and route_val in dep_r:
                    leg = "departure"
            if not leg:
                leg = "unknown"

            active_table_legs.setdefault((gid, leg), []).append({
                "table_row": row_no,
                "codes": codes,
                "date": date_mmdd or date_raw,
                "route": route_val,
                "order_type": order_type,
            })

    for (gid, leg), leg_rows in active_table_legs.items():
        if leg not in {"arrival", "departure"}:
            continue
        g = guest_by_gid.get(gid) or {}
        g_name = str(g.get("name") or "")
        g_dept = str(g.get("dept") or "")
        ex_extra = _parse_extra_fields(g.get("extra_fields"))
        leg_cn = "去程" if leg == "arrival" else "返程"
        table_codes: list[str] = []
        table_dates: list[str] = []
        table_routes: list[str] = []
        for lr in leg_rows:
            for c in lr["codes"]:
                if c not in table_codes:
                    table_codes.append(c)
            if lr["date"] and lr["date"] not in table_dates:
                table_dates.append(lr["date"])
            if lr["route"] and lr["route"] not in table_routes:
                table_routes.append(lr["route"])

        marked, marked_val = _is_marked_ticketed(ex_extra, leg)
        if not marked:
            in_table_not_marked.append({
                "guest_id": gid,
                "name": g_name,
                "dept": g_dept,
                "leg": leg_cn,
                "table_codes": table_codes,
                "table_dates": table_dates,
                "master_ticket_status": marked_val or "未标记",
            })

        m_tr = (trips_by_gid.get(gid) or {}).get(leg) or {}
        m_codes = _extract_transport_codes(m_tr.get("transport_no"))
        m_mmdd = _norm_mmdd(m_tr.get("trip_date"))
        code_diff = bool(table_codes and m_codes and not set(table_codes).issubset(set(m_codes)))
        missing_master_trip = bool(table_codes and not m_codes)
        date_diff = bool(table_dates and m_mmdd and m_mmdd not in table_dates)
        if code_diff or missing_master_trip or date_diff:
            reasons: list[str] = []
            if missing_master_trip:
                reasons.append("总表无航班/车次")
            elif code_diff:
                reasons.append("航班/车次不一致")
            if date_diff:
                reasons.append("日期不一致")
            trip_mismatches.append({
                "guest_id": gid,
                "name": g_name,
                "dept": g_dept,
                "leg": leg_cn,
                "reasons": reasons,
                "master_flight": str(m_tr.get("transport_no") or ""),
                "master_date": str(m_tr.get("trip_date") or ""),
                "table_codes": table_codes,
                "table_dates": table_dates,
                "table_routes": table_routes,
            })

    for g in master_guests:
        gid = str(g.get("guest_id") or "")
        ex_extra = _parse_extra_fields(g.get("extra_fields"))
        for leg in ("arrival", "departure"):
            marked, marked_val = _is_marked_ticketed(ex_extra, leg)
            if not marked:
                continue
            if (gid, leg) not in active_table_legs and (gid, "unknown") not in active_table_legs:
                m_tr = (trips_by_gid.get(gid) or {}).get(leg) or {}
                marked_not_in_table.append({
                    "guest_id": gid,
                    "name": str(g.get("name") or ""),
                    "dept": str(g.get("dept") or ""),
                    "leg": "去程" if leg == "arrival" else "返程",
                    "master_flight": str(m_tr.get("transport_no") or ""),
                    "master_date": str(m_tr.get("trip_date") or ""),
                    "master_ticket_status": marked_val,
                })

    return {
        "audit_counts": {
            "in_table_not_marked_ticketed": len(in_table_not_marked),
            "marked_ticketed_not_in_table": len(marked_not_in_table),
            "trip_mismatches": len(trip_mismatches),
            "refund_or_abnormal_rows": len(refund_rows),
        },
        "in_table_not_marked_ticketed": in_table_not_marked,
        "marked_ticketed_not_in_table": marked_not_in_table,
        "trip_mismatches": trip_mismatches,
        "refund_or_abnormal_rows": refund_rows,
    }


def _reconcile_table_with_master_impl(
    deps: WorkdeskAgentDeps,
    *,
    source: str = "attachment",
    filename: str = "",
    sheet: str = "",
    offset: int = 0,
    limit: int = 80,
    include_table_fields: bool = True,
    project_id: str = "",
) -> dict[str, Any]:
    """Deterministically reconcile an uploaded chat attachment or project reference table against active master guests."""
    _ensure_active(deps)
    pid, err = _resolve_project_id(deps, project_id)
    if err:
        return {"error": err}
    if all(_perm_level(deps, m) == "none" for m in ("overview", "master", "trips", "rooms", "transfers", "meals")):
        return {"error": "权限不足：当前账号无权读取项目人员总表"}

    src_kind = str(source or "attachment").strip().lower()
    fname_q = str(filename or "").strip().lower()
    target_path: Path | None = None
    target_name = ""

    if src_kind == "reference":
        if not deps.is_admin and (
            _allowed_hotel_set(deps) or (_perm_level(deps, "master") == "none" and _perm_level(deps, "overview") == "none")
        ):
            return {"error": "权限不足：仅管理员或具备汇总表/总览权限的成员可比对项目参考表"}
        refs = _list_project_reference_tables(deps.storage, pid)
        chosen = next((t for t in refs if not fname_q or fname_q in str(t.get("name") or "").lower()), None)
        if not chosen or not chosen.get("path"):
            return {"error": "未找到匹配的可用项目参考表", "available_reference_tables": [t.get("name") for t in refs]}
        target_path = chosen["path"]
        target_name = str(chosen["name"])
    else:
        atts = _collect_thread_attachments(deps)
        if not atts:
            return {"error": "当前对话中尚未上传任何附件；如需比对项目参考表，请传 source='reference'。"}
        chosen = next((a for a in atts if not fname_q or fname_q in a["name"].lower()), None) or atts[0]
        if not chosen.get("path"):
            return {"error": f"附件「{chosen['name']}」暂存文件不可用，请重新上传。"}
        target_path = chosen["path"]
        target_name = str(chosen["name"])

    try:
        from tabular_reader import read_tables
        headers, records = read_tables(target_path, filename=target_name, max_rows=2000, strict_formulas=False, all_sheets=True)
    except Exception as exc:
        return {"error": f"表格解析失败：{exc}", "filename": target_name}

    sh_filter = str(sheet or "").strip().lower()
    if sh_filter:
        records = [r for r in records if sh_filter in str(r.get("__sheet__") or "").lower()]

    board = deps.storage.get_logistics_board(pid) or {}
    filtered_board = _filter_board_for_deps(board, deps)
    master_guests = [
        g for g in (filtered_board.get("guests") or [])
        if str(g.get("attendance_status") or "confirmed") != "cancelled"
    ]
    by_name: dict[str, list[dict[str, Any]]] = {}
    for g in master_guests:
        nm = re.sub(r"\s+", "", str(g.get("name") or ""))
        if nm:
            by_name.setdefault(nm, []).append(g)

    matched_gids: set[str] = set()
    matched_by_gid: dict[str, dict[str, Any]] = {}
    matched_row_records: dict[str, list[dict[str, Any]]] = {}
    matched_rows_count = 0
    ambiguous: list[dict[str, Any]] = []
    only_in_table: list[dict[str, Any]] = []
    skipped_blank_name = 0

    for rec in records:
        t_name, t_dept, t_phone = _detect_name_value(rec)
        clean_fields = {k: v for k, v in rec.items() if not str(k).startswith("__") and str(v or "").strip()}
        masked_fields, _, _ = _mask_ref_row(clean_fields)
        row_no = str(rec.get("__row__") or "")
        if not t_name:
            skipped_blank_name += 1
            continue
        cands = by_name.get(t_name) or []
        chosen_g: dict[str, Any] | None = None
        if len(cands) == 1:
            chosen_g = cands[0]
        elif len(cands) > 1:
            # Try disambiguating by phone last-4 or department
            if len(t_phone) >= 4:
                by_p = [g for g in cands if re.sub(r"\D+", "", str(g.get("mobile") or g.get("phone") or "")).endswith(t_phone[-4:])]
                if len(by_p) == 1:
                    chosen_g = by_p[0]
            if chosen_g is None and t_dept:
                by_d = [g for g in cands if t_dept in str(g.get("dept") or "") or str(g.get("dept") or "") in t_dept]
                if len(by_d) == 1:
                    chosen_g = by_d[0]
            if chosen_g is None:
                ambiguous.append({
                    "name": t_name,
                    "table_row": row_no,
                    "table_fields": masked_fields,
                    "candidates": [
                        {
                            "guest_id": str(g.get("guest_id") or ""),
                            "name": str(g.get("name") or ""),
                            "dept": str(g.get("dept") or ""),
                            "phone_masked": mask_phone(g.get("mobile") or g.get("phone") or ""),
                        }
                        for g in cands
                    ],
                })
                continue

        if chosen_g is not None:
            gid = str(chosen_g.get("guest_id") or "")
            matched_gids.add(gid)
            matched_rows_count += 1
            matched_row_records.setdefault(gid, []).append({"table_row": row_no, "fields": masked_fields})
            ex_extra = _parse_extra_fields(chosen_g.get("extra_fields"))
            compact_tf = _compact_table_fields(masked_fields, drop_name=t_name, drop_dept=str(chosen_g.get("dept") or "")) if include_table_fields else {}
            existing_entry = matched_by_gid.get(gid)
            if existing_entry is None:
                entry: dict[str, Any] = {
                    "guest_id": gid,
                    "name": str(chosen_g.get("name") or t_name),
                    "dept": str(chosen_g.get("dept") or ""),
                    "table_row": row_no,
                    "table_rows": [row_no] if row_no else [],
                    "row_count": 1,
                }
                if compact_tf:
                    entry["table_fields"] = dict(compact_tf)
                if ex_extra:
                    entry["existing_extra_fields"] = ex_extra
                matched_by_gid[gid] = entry
            else:
                existing_entry["row_count"] = int(existing_entry.get("row_count") or 1) + 1
                if row_no and row_no not in existing_entry["table_rows"]:
                    existing_entry["table_rows"].append(row_no)
                if compact_tf:
                    tf_acc = existing_entry.setdefault("table_fields", {})
                    for k, v in compact_tf.items():
                        prev = tf_acc.get(k, "")
                        if not prev:
                            tf_acc[k] = v
                        elif v and v not in prev.split(" / "):
                            merged = f"{prev} / {v}"
                            tf_acc[k] = merged[:120] + ("…" if len(merged) > 120 else "")
        else:
            compact_tf = _compact_table_fields(masked_fields, drop_name=t_name, drop_dept=t_dept) if include_table_fields else {}
            row_item: dict[str, Any] = {
                "name": t_name,
                "dept": t_dept,
                "table_row": row_no,
            }
            if compact_tf:
                row_item["table_fields"] = compact_tf
            only_in_table.append(row_item)

    only_in_master = [
        {
            "guest_id": str(g.get("guest_id") or ""),
            "name": str(g.get("name") or ""),
            "dept": str(g.get("dept") or ""),
            "is_staff": int(g.get("is_staff") or 0) == 1,
        }
        for g in master_guests
        if str(g.get("guest_id") or "") not in matched_gids
    ]

    matched = list(matched_by_gid.values())
    summary = {
        "table_total_rows": len(records),
        "skipped_blank_name_rows": skipped_blank_name,
        "master_active_guests": len(master_guests),
        "matched_rows_count": matched_rows_count,
        "matched_unique_guests": len(matched),
        "matched_count": len(matched),
        "ambiguous_count": len(ambiguous),
        "only_in_table_count": len(only_in_table),
        "only_in_master_count": len(only_in_master),
    }

    # Freeze immutable Staging snapshot in SQLite so apply_reconcile_job executes deterministically without TOCTOU drift
    reconcile_job_id = ""
    if deps.chat_store is not None and hasattr(deps.chat_store, "create_reconcile_job"):
        reconcile_job_id = deps.chat_store.create_reconcile_job(
            thread_id=deps.thread_id,
            account_id=deps.account_id,
            project_id=pid,
            source=src_kind,
            filename=target_name,
            payload={
                "source": src_kind,
                "filename": target_name,
                "headers": headers,
                "summary": summary,
                "matched": matched,
                "ambiguous": ambiguous,
                "only_in_table": only_in_table,
                "only_in_master": only_in_master,
            },
        )

    # Return compact, Context-Rot-proof summary (samples + conflicts + unmatched names) instead of dumping hundreds of rows
    if ambiguous:
        next_hint = (
            f"已冻结对账快照 {reconcile_job_id}。存在 {len(ambiguous)} 条同名冲突（见 ambiguous），"
            "请先向用户确认具体对应人员（或通过 disambiguation_map 指定 guest_id），再调用 apply_reconcile_job 一次性批量落库。"
        )
    else:
        next_hint = (
            f"已冻结对账快照 {reconcile_job_id}（精确匹配 {len(matched)} 人，无同名冲突）。"
            "如需批量更新这些匹配人员，直接调用 apply_reconcile_job(reconcile_job_id=...) 即可由后端一次性落库，无需逐人手抄 JSON。"
        )

    ticket_trip_audit = _build_reconcile_ticket_and_trip_audit(
        headers=headers,
        matched_row_records=matched_row_records,
        master_guests=master_guests,
        trips=filtered_board.get("trips") or [],
    )
    out_reconcile: dict[str, Any] = {
        "reconcile_job_id": reconcile_job_id,
        "status": "staged",
        "source": src_kind,
        "filename": target_name,
        "headers": headers,
        "summary": summary,
        "matched_sample": matched[:10],
        "ambiguous": ambiguous[:50],
        "only_in_table": [
            {"name": x.get("name", ""), "dept": x.get("dept", ""), "table_row": x.get("table_row", "")}
            for x in only_in_table[:200]
        ],
        "only_in_table_truncated": len(only_in_table) > 200,
        "only_in_master_sample": [x.get("name", "") for x in only_in_master[:200]],
        "next_step_hint": next_hint,
    }
    if ticket_trip_audit is not None:
        out_reconcile["ticket_and_trip_audit"] = ticket_trip_audit
    return _cap_tool_payload(out_reconcile, hint="如需进一步查看某人明细可用 search_guests 按姓名查询")


def _apply_reconcile_job_impl(
    deps: WorkdeskAgentDeps,
    *,
    reconcile_job_id: str,
    set_fields: dict[str, Any] | None = None,
    set_extra_fields: dict[str, Any] | None = None,
    copy_columns: dict[str, str] | None = None,
    exclude_names: list[str] | None = None,
    disambiguation_map: dict[str, str] | None = None,
    allow_skip_ambiguous: bool = False,
    create_missing: bool = False,
    notification_mode: str = "notify",
    project_id: str = "",
) -> dict[str, Any]:
    """Deterministically apply a staged reconcile_job snapshot to master guests with idempotency & ambiguity guardrails."""
    _ensure_active(deps)
    can_master = deps.is_admin or (
        not _allowed_hotel_set(deps) and _perm_level(deps, "master") == "edit"
    )
    if not can_master or deps.ai_access != "propose":
        return {"error": "权限不足：仅管理员或汇总表可编辑负责人可批量落库，请改用 propose_change_request 提交协同建议。"}

    jid = str(reconcile_job_id or "").strip()
    if not jid:
        return {"error": "缺少 reconcile_job_id，请先调用 reconcile_table_with_master 生成对账快照。"}
    if deps.chat_store is None or not hasattr(deps.chat_store, "get_reconcile_job"):
        return {"error": "对账快照存储不可用"}

    job = deps.chat_store.get_reconcile_job(jid, account_id="" if deps.is_admin else deps.account_id)
    if not job:
        return {"error": f"未找到对账快照 {jid}（或无权访问），请重新调用 reconcile_table_with_master。"}

    pid, err = _resolve_project_id(deps, project_id or job.get("project_id") or "")
    if err:
        return {"error": err}
    if job.get("project_id") and job["project_id"] != pid:
        return {"error": f"对账快照 {jid} 属于项目 {job['project_id']}，与当前项目 {pid} 不一致。"}

    # Natural state-machine idempotency (STAGED -> APPLIED)
    if job.get("status") == "applied":
        return {
            "status": "already_applied",
            "reconcile_job_id": jid,
            "applied_result": job.get("applied_result") or {},
            "note": "该对账批次已完成落库，已自动跳过重复执行。",
        }

    payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
    matched_rows = payload.get("matched") if isinstance(payload.get("matched"), list) else []
    ambiguous_rows = payload.get("ambiguous") if isinstance(payload.get("ambiguous"), list) else []
    only_in_table_rows = payload.get("only_in_table") if isinstance(payload.get("only_in_table"), list) else []

    excl = {re.sub(r"\s+", "", str(x or "")) for x in (exclude_names or []) if str(x or "").strip()}
    disamb = {str(k or "").strip(): str(v or "").strip() for k, v in (disambiguation_map or {}).items() if str(k or "").strip() and str(v or "").strip()}

    # Strict code-level ambiguity guardrail
    resolved_ambiguous: list[dict[str, Any]] = []
    unresolved_ambiguous: list[dict[str, Any]] = []
    for amb in ambiguous_rows:
        nm = re.sub(r"\s+", "", str(amb.get("name") or ""))
        rno = str(amb.get("table_row") or "")
        if nm in excl:
            continue
        chosen_gid = disamb.get(rno) or disamb.get(nm) or disamb.get(str(amb.get("name") or ""))
        if chosen_gid:
            cand_gids = {str(c.get("guest_id") or "") for c in (amb.get("candidates") or []) if isinstance(c, dict)}
            if cand_gids and chosen_gid not in cand_gids:
                return {
                    "error": f"disambiguation_map 中为「{amb.get('name')}」指定的 guest_id={chosen_gid} 不在候选名单内。",
                    "candidates": amb.get("candidates") or [],
                }
            resolved_ambiguous.append({
                "guest_id": chosen_gid,
                "name": str(amb.get("name") or ""),
                "table_row": rno,
                "table_fields": amb.get("table_fields") or {},
            })
        else:
            unresolved_ambiguous.append(amb)

    if unresolved_ambiguous and not allow_skip_ambiguous:
        return {
            "error": f"快照 {jid} 存在 {len(unresolved_ambiguous)} 条未消歧的同名冲突，代码层已拦截自动落库。请向用户确认后通过 disambiguation_map 指定 guest_id，或在用户明确同意跳过同名时传 allow_skip_ambiguous=True。",
            "unresolved_ambiguous": unresolved_ambiguous[:20],
        }

    std_fields_set = {
        "dept", "is_staff", "gender", "vip_level", "diet_note", "attendance_status", "source_note",
        "arr_date", "arr_flight", "arr_time", "arr_route", "arr_remark",
        "dep_date", "dep_flight", "dep_time", "dep_route", "dep_remark",
    }
    uniform_std = dict(set_fields or {})
    bad_std = sorted(k for k in uniform_std if k not in std_fields_set)
    if bad_std:
        return {
            "error": f"set_fields 包含不支持的标准字段: {', '.join(bad_std)}；自定义列请放进 set_extra_fields。",
            "supported_set_fields": sorted(std_fields_set),
        }
    uniform_extra = {str(k).strip(): str(v).strip() for k, v in (set_extra_fields or {}).items() if str(k).strip()}
    col_map = {str(k).strip(): str(v).strip() for k, v in (copy_columns or {}).items() if str(k).strip() and str(v).strip()}

    if not uniform_std and not uniform_extra and not col_map and not create_missing:
        return {
            "error": "未指定任何写入内容：请至少提供 set_fields、set_extra_fields、copy_columns 之一（或 create_missing=True）。",
            "available_table_headers": payload.get("headers") or [],
        }

    def _build_guest_payload(entry: dict[str, Any], *, is_new: bool = False) -> dict[str, Any]:
        g_item: dict[str, Any] = {}
        if not is_new and entry.get("guest_id"):
            g_item["guest_id"] = str(entry["guest_id"])
        if entry.get("name"):
            g_item["name"] = str(entry["name"])
        if is_new and entry.get("dept"):
            g_item["dept"] = str(entry["dept"])
        for k, v in uniform_std.items():
            g_item[k] = v
        extra_out = dict(uniform_extra)
        tf = entry.get("table_fields") if isinstance(entry.get("table_fields"), dict) else {}
        for src_col, dst_key in col_map.items():
            val = tf.get(src_col)
            if val is None or not str(val).strip():
                continue
            sval = str(val).strip()
            if dst_key in std_fields_set:
                g_item[dst_key] = sval
            else:
                extra_out[dst_key] = sval
        if extra_out:
            g_item["extra_fields"] = extra_out
        return g_item

    target_guests: list[dict[str, Any]] = []
    excluded_count = 0
    for m in matched_rows:
        nm = re.sub(r"\s+", "", str(m.get("name") or ""))
        if nm in excl:
            excluded_count += 1
            continue
        target_guests.append(_build_guest_payload(m, is_new=False))
    for ra in resolved_ambiguous:
        target_guests.append(_build_guest_payload(ra, is_new=False))
    if create_missing:
        for om in only_in_table_rows:
            nm = re.sub(r"\s+", "", str(om.get("name") or ""))
            if nm in excl:
                excluded_count += 1
                continue
            target_guests.append(_build_guest_payload(om, is_new=True))

    if not target_guests:
        return {"error": "过滤后没有需要写入的人员（全部被排除或匹配数为 0）。"}

    # Execute deterministically in chunks of 200 through the unified BusinessService pipeline
    plan_ids: list[str] = []
    total_applied = 0
    total_skipped = 0
    needs_review_plans: list[dict[str, Any]] = []
    last_board_counts: dict[str, Any] = {}
    chunk_size = 200
    for i in range(0, len(target_guests), chunk_size):
        chunk = target_guests[i : i + chunk_size]
        res = _batch_upsert_master_guests_impl(
            deps,
            guests=chunk,
            create_missing=create_missing,
            notification_mode=notification_mode,
            project_id=pid,
        )
        if res.get("error"):
            return {
                "error": f"第 {i // chunk_size + 1} 批落库失败：{res['error']}",
                "partial_applied_count": total_applied,
                "plan_ids": plan_ids,
            }
        pid_out = str(res.get("plan_id") or "")
        p_status = str(res.get("plan_status") or "")
        req_rev = bool(res.get("requires_review")) or p_status in {"pending", "needs_review"}
        if pid_out:
            plan_ids.append(pid_out)
        if req_rev:
            needs_review_plans.append({"plan_id": pid_out, "status": p_status or "pending", "count": len(chunk)})
        else:
            total_applied += int(res.get("updated_count") or len(chunk))
            if isinstance(res.get("board_counts"), dict):
                last_board_counts = res["board_counts"]
        total_skipped += int(res.get("skipped_count") or len(res.get("skipped") or []))

    if needs_review_plans:
        return {
            "status": "pending_review",
            "requires_review": True,
            "reconcile_job_id": jid,
            "filename": job.get("filename") or "",
            "pending_count": len(target_guests),
            "applied_count": total_applied,
            "excluded_count": excluded_count,
            "skipped_ambiguous_count": len(unresolved_ambiguous),
            "plan_ids": plan_ids,
            "sample_target_names": [g.get("name", "") for g in target_guests[:8]],
            "message": "该批次触发人工审核阈值，已生成待审预览计划（尚未落库）。请直接告知用户在下方卡片点击「确认执行」，严禁拆分成小批绕过审核。",
        }

    final_result = {
        "status": "applied",
        "requires_review": False,
        "reconcile_job_id": jid,
        "filename": job.get("filename") or "",
        "applied_count": total_applied,
        "excluded_count": excluded_count,
        "skipped_ambiguous_count": len(unresolved_ambiguous),
        "skipped_invalid_count": total_skipped,
        "plan_ids": plan_ids,
        "sample_updated_names": [g.get("name", "") for g in target_guests[:8]],
        "board_counts": last_board_counts,
    }
    deps.chat_store.mark_reconcile_job_applied(jid, result=final_result)
    return final_result


def _batch_upsert_master_guests_impl(
    deps: WorkdeskAgentDeps,
    *,
    guests: list[dict[str, Any]],
    create_missing: bool = False,
    notification_mode: str = "notify",
    project_id: str = "",
) -> dict[str, Any]:
    can_master = deps.is_admin or (
        not _allowed_hotel_set(deps) and _perm_level(deps, "master") == "edit"
    )
    if not can_master or deps.ai_access != "propose":
        return {"error": "权限不足：仅管理员或汇总表可编辑负责人可批量写入汇总表，请改用 propose_change_request 提交协同建议。"}
    pid, err = _resolve_project_id(deps, project_id)
    if err:
        return {"error": err}
    if not isinstance(guests, list) or not guests:
        return {"error": "guests 列表不能为空"}
    if len(guests) > 200:
        return {"error": f"单次批量上限为 200 人（当前传入 {len(guests)} 人），请分批调用"}
    if not hasattr(deps.storage, "logistics"):
        return {"error": "保障台账存储未就绪"}

    board = deps.storage.get_logistics_board(pid) or {}
    existing_guests = board.get("guests") or []
    by_gid = {str(g.get("guest_id") or ""): g for g in existing_guests if g.get("guest_id")}
    by_name: dict[str, list[dict[str, Any]]] = {}
    for g in existing_guests:
        nm = str(g.get("name") or "").strip()
        if nm:
            by_name.setdefault(nm, []).append(g)

    valid_rows: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    seen_gids: set[str] = set()
    trip_keys = ("arr_date", "arr_flight", "arr_time", "arr_route", "arr_remark", "dep_date", "dep_flight", "dep_time", "dep_route", "dep_remark")

    for idx, item in enumerate(guests):
        if not isinstance(item, dict):
            skipped.append({"index": idx, "reason": "条目格式无效"})
            continue
        req_gid = str(item.get("guest_id") or "").strip()
        clean_name = str(item.get("name") or "").strip()
        req_dept = str(item.get("dept") or "").strip()
        if not req_gid and not clean_name:
            skipped.append({"index": idx, "reason": "缺少 name 或 guest_id"})
            continue

        existing_row: dict[str, Any] | None = None
        if req_gid:
            existing_row = by_gid.get(req_gid)
            if existing_row is None:
                skipped.append({"name": clean_name or req_gid, "reason": "未找到对应 guest_id"})
                continue
        else:
            same_name = by_name.get(clean_name) or []
            if len(same_name) == 1:
                existing_row = same_name[0]
            elif len(same_name) > 1:
                if req_dept:
                    by_d = [g for g in same_name if str(g.get("dept") or "").strip() == req_dept]
                    if len(by_d) == 1:
                        existing_row = by_d[0]
                if existing_row is None:
                    skipped.append({
                        "name": clean_name,
                        "reason": f"汇总表存在 {len(same_name)} 位同名人员，需指定部门或 guest_id",
                        "candidates": [
                                {"guest_id": str(g.get("guest_id") or ""), "name": str(g.get("name") or ""), "dept": str(g.get("dept") or ""), "phone_masked": mask_phone(g.get("mobile") or g.get("phone") or "")}
                                for g in same_name[:6]
                            ],
                        })
                    continue
            elif not create_missing:
                skipped.append({"name": clean_name, "reason": "汇总表中未找到该人员（未开启新增）"})
                continue

        ex = existing_row or {}
        gid = str(ex.get("guest_id") or "")
        if gid and gid in seen_gids:
            skipped.append({"name": clean_name or str(ex.get("name") or ""), "reason": "本批次中重复出现，已忽略重复项"})
            continue
        if gid:
            seen_gids.add(gid)

        merged_extra: dict[str, str] = {}
        raw_old_extra = ex.get("extra_fields")
        if isinstance(raw_old_extra, str) and raw_old_extra.strip():
            try:
                parsed_old = json.loads(raw_old_extra)
                if isinstance(parsed_old, dict):
                    merged_extra.update({str(k): str(v or "") for k, v in parsed_old.items() if str(k).strip()})
            except Exception:
                pass
        elif isinstance(raw_old_extra, dict):
            merged_extra.update({str(k): str(v or "") for k, v in raw_old_extra.items() if str(k).strip()})
        inc_extra = item.get("extra_fields")
        extra_mobile_fb = ""
        extra_id_fb = ""
        if isinstance(inc_extra, dict):
            for k, v in inc_extra.items():
                ks = str(k or "").strip()
                vs = str(v or "").strip()
                if not ks:
                    continue
                if ks in ("手机号", "手机", "手机号码", "电话", "联系电话"):
                    if vs and "*" not in vs and not extra_mobile_fb:
                        extra_mobile_fb = vs
                    merged_extra[ks] = ""
                    continue
                if ks in ("身份证号", "身份证", "证件号", "证件号码"):
                    if vs and "*" not in vs and not extra_id_fb:
                        extra_id_fb = vs
                    merged_extra[ks] = ""
                    continue
                merged_extra[ks] = vs

        raw_mob = str(item.get("mobile") or "").strip()
        if "*" in raw_mob:
            raw_mob = ""
        raw_idc = str(item.get("id_card") or "").strip()
        if "*" in raw_idc:
            raw_idc = ""
        final_mob = raw_mob or extra_mobile_fb or str(ex.get("mobile") or ex.get("phone") or "").strip()
        final_idc = raw_idc or extra_id_fb or str(ex.get("id_card") or "").strip()
        final_gender = str(item.get("gender") or "").strip() or str(ex.get("gender") or "").strip()
        if not final_gender and final_idc:
            final_gender = derive_gender_from_id_card(final_idc)

        payload: dict[str, Any] = {
            "name": clean_name or str(ex.get("name") or "").strip(),
            "dept": req_dept or str(ex.get("dept") or "").strip(),
            "gender": final_gender,
            "mobile": final_mob,
            "id_card": final_idc,
            "is_staff": (1 if bool(item["is_staff"]) else 0) if item.get("is_staff") is not None else int(ex.get("is_staff") or 0),
            "vip_level": str(item.get("vip_level") or "").strip() or str(ex.get("vip_level") or "").strip(),
            "diet_note": str(item.get("diet_note") or "").strip() or str(ex.get("diet_note") or "").strip(),
            "inviter": str(item.get("inviter") or "").strip() or str(ex.get("inviter") or "").strip(),
            "inviter_phone": str(item.get("inviter_phone") or "").strip() or str(ex.get("inviter_phone") or "").strip(),
            "attendance_status": str(item.get("attendance_status") or "").strip() or str(ex.get("attendance_status") or "confirmed"),
            "source_note": str(item.get("source_note") or "").strip() or str(ex.get("source_note") or "").strip(),
        }
        if gid:
            payload["guest_id"] = gid
        for tk in trip_keys:
            val = str(item.get(tk) or "").strip()
            if val:
                payload[tk] = val
        if item.get("self_travel") is True:
            if not payload.get("arr_flight"):
                payload["arr_flight"] = "自理"
            if not payload.get("dep_flight"):
                payload["dep_flight"] = "自理"
        if merged_extra:
            payload["extra_fields"] = merged_extra
        valid_rows.append(payload)

    if not valid_rows:
        return {
            "ok": False,
            "updated_count": 0,
            "skipped_count": len(skipped),
            "skipped": skipped[:30],
            "error": "没有可执行的有效更新行，请核对姓名或开启 create_missing。",
        }

    try:
        plan_res = _submit_agent_plan(deps, pid, "master_upsert", {"rows": valid_rows}, notification_mode)
        plan = plan_res.get("plan") or {}
        req_rev = bool(plan.get("requires_review"))
        updated_summary = [
            {
                "name": str(r.get("name") or ""),
                "dept": str(r.get("dept") or ""),
                **({k: r[k] for k in ("arr_date", "arr_flight", "dep_date", "dep_flight", "attendance_status") if r.get(k)}),
            }
            for r in valid_rows[:10]
        ]
        recheck_tip = "" if req_rev else "（已实时落库，无需再调 search_guests 复查）"
        return {
            "ok": True,
            "updated_count": len(valid_rows),
            "with_mobile_count": sum(1 for r in valid_rows if r.get("mobile")),
            "with_id_card_count": sum(1 for r in valid_rows if r.get("id_card")),
            "skipped_count": len(skipped),
            "skipped": skipped[:30],
            "updated_summary": updated_summary,
            "plan_id": plan.get("id", ""),
            "plan_status": plan.get("status", ""),
            "requires_review": req_rev,
            "board_counts": plan.get("board_counts") or {},
            "message": f"本批共处理 {len(valid_rows)} 人（跳过 {len(skipped)} 人）：{plan_res.get('message', '')}{recheck_tip}",
        }
    except (ValueError, PermissionError) as exc:
        return {"error": str(exc), "skipped_count": len(skipped), "skipped": skipped[:30]}
