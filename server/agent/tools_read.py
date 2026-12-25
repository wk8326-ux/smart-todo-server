"""Read-only PydanticAI tool registrations for workdesk agent."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
from typing import Any

from agent.attachments import _search_reference_table_rows
from agent.reconcile import _parse_extra_fields
from agent.shared import (
    WorkdeskAgentDeps,
    _allowed_hotel_set,
    _cap_tool_payload,
    _check_read_dedup,
    _ensure_active,
    _filter_board_for_deps,
    _now_as_of,
    _perm_level,
    _raise_recoverable_retry,
    _resolve_project_id,
    mask_id_card,
    mask_phone,
)
from agent.summary import _get_module_summary_impl
from business_service import BusinessService
from domains.room_number_sync import build_room_roster
from domains.schemas import extract_hotel_name_map, normalize_trip_leg

try:
    from pydantic_ai import Agent, RunContext
except ImportError:  # pragma: no cover
    Agent = Any  # type: ignore[misc,assignment]
    RunContext = Any  # type: ignore[misc,assignment]


def _normalize_transport_date(raw: str) -> tuple[str, str]:
    """Normalize user/LLM date strings ('', '24', '24号', '12-24', '12月24日', '2026-12-24') -> ('YYYY-MM-DD', err)."""
    s = str(raw or "").strip()
    now_cst = datetime.now(timezone(timedelta(hours=8)))
    if not s:
        return now_cst.strftime("%Y-%m-%d"), ""
    m_full = re.match(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})[日号]?$", s)
    if m_full:
        y, mo, d = int(m_full.group(1)), int(m_full.group(2)), int(m_full.group(3))
    else:
        m_md = re.match(r"^(\d{1,2})[-/.月](\d{1,2})[日号]?$", s)
        if m_md:
            y, mo, d = now_cst.year, int(m_md.group(1)), int(m_md.group(2))
        else:
            m_day = re.match(r"^(\d{1,2})[日号]?$", s)
            if m_day:
                y, mo, d = now_cst.year, now_cst.month, int(m_day.group(1))
            else:
                return "", f"日期格式需为 YYYY-MM-DD（或 12-24 / 24号），收到：{s}"
    try:
        dt_obj = datetime(y, mo, d)
    except ValueError:
        return "", f"日期无效：{s}"
    return dt_obj.strftime("%Y-%m-%d"), ""


def _is_imminent_trip_date(dt_iso: str) -> bool:
    """Deterministic cache bypass rule: CST today (D+0) and tomorrow (D+1) always fetch live flight data."""
    try:
        target_d = datetime.strptime(dt_iso, "%Y-%m-%d").date()
        today_d = datetime.now(timezone(timedelta(hours=8))).date()
        diff = (target_d - today_d).days
        return diff in (0, 1)
    except Exception:
        return False


def _lookup_transport_schedule_impl(
    deps: WorkdeskAgentDeps,
    transport_no: str,
    trip_date: str = "",
    nocache: bool = False,
) -> dict[str, Any]:
    code = str(transport_no or "").strip().upper()
    if not code:
        return {"error": "请提供具体的航班号或车次号（例如 CZ6257、G123）"}
    dt, dt_err = _normalize_transport_date(trip_date)
    if dt_err:
        return {"error": dt_err}

    imminent = _is_imminent_trip_date(dt)
    eff_nocache = bool(nocache) or imminent

    dedup_hit = _check_read_dedup(deps, "lookup_transport_schedule", {
        "transport_no": code, "trip_date": dt, "nocache": eff_nocache,
    })
    if dedup_hit is not None:
        return dedup_hit

    try:
        from domains.logistics import (
            _call_flight_worker_batch,
            _call_train_worker_lookup,
            _lookup_train_12306,
            _split_transport_codes,
        )
    except Exception as exc:
        return {"error": f"行程查询模块暂不可用：{exc}", "as_of": _now_as_of()}

    lg_store = getattr(deps.storage, "logistics", None)
    if not eff_nocache and lg_store is not None and hasattr(lg_store, "_get_schedule_cache_map"):
        try:
            cmap = lg_store._get_schedule_cache_map({(dt, code)})
            cached = cmap.get((dt, code))
            if cached and (cached.get("dep_time") or cached.get("arr_time") or cached.get("route")):
                segs: list[Any] = []
                if cached.get("segments_json"):
                    try:
                        segs = json.loads(str(cached.get("segments_json")))
                    except Exception:
                        segs = []
                return {
                    "as_of": _now_as_of(),
                    "ok": True,
                    "from_cache": True,
                    "transport_no": code,
                    "trip_date": dt,
                    "transport_type": str(cached.get("transport_type") or ""),
                    "airline": str(cached.get("airline") or ""),
                    "dep_time": str(cached.get("dep_time") or ""),
                    "arr_time": str(cached.get("arr_time") or ""),
                    "dep_station": str(cached.get("dep_station") or ""),
                    "arr_station": str(cached.get("arr_station") or ""),
                    "route": str(cached.get("route") or ""),
                    "trip_time": str(cached.get("trip_time") or ""),
                    "segments": segs,
                    "source": str(cached.get("source") or "cache"),
                }
        except Exception:
            pass

    cfg = (
        lg_store.get_worker_config(include_secret=True)
        if (lg_store is not None and hasattr(lg_store, "get_worker_config"))
        else {}
    )
    legs_parsed = _split_transport_codes(code)
    kind = legs_parsed[0][0] if legs_parsed else ("train" if re.match(r"^[GDZTKCLYS]\d+", code) else "flight")

    try:
        if kind == "train":
            train_w_url = str(cfg.get("train_worker_url") or "").strip()
            train_w_tok = str(cfg.get("train_worker_token") or "").strip()
            r_t = None
            if train_w_url:
                r_t = _call_train_worker_lookup(
                    train_w_url,
                    train_w_tok,
                    code,
                    dt,
                    proxy_url=str(cfg.get("proxy_url") or ""),
                    insecure_ssl=bool(cfg.get("insecure_ssl", True)),
                )
            if not (r_t and r_t.get("ok")):
                r_t = _lookup_train_12306(code, dt)
            if not (r_t and (r_t.get("ok") or r_t.get("dep_time") or r_t.get("arr_time"))):
                return {
                    "as_of": _now_as_of(),
                    "ok": False,
                    "transport_no": code,
                    "trip_date": dt,
                    "transport_type": "train",
                    "error": f"12306 未查询到车次 {code}（{dt}）",
                }
            dep_st = str(r_t.get("dep_station") or "").strip()
            arr_st = str(r_t.get("arr_station") or "").strip()
            dep_tm = str(r_t.get("dep_time") or "").strip()
            arr_tm = str(r_t.get("arr_time") or "").strip()
            return {
                "as_of": _now_as_of(),
                "ok": True,
                "from_cache": False,
                "transport_no": code,
                "trip_date": dt,
                "transport_type": "train",
                "airline": "铁路12306",
                "dep_time": dep_tm,
                "arr_time": arr_tm,
                "dep_station": dep_st,
                "arr_station": arr_st,
                "route": f"{dep_st}-{arr_st}" if dep_st and arr_st else (dep_st or arr_st),
                "trip_time": f"{dep_tm}-{arr_tm}" if dep_tm and arr_tm else dep_tm,
                "source": "12306_worker" if train_w_url else "12306_direct",
            }
        else:
            worker_url = str(cfg.get("worker_url") or "").strip()
            if not worker_url:
                return {
                    "as_of": _now_as_of(),
                    "ok": False,
                    "transport_no": code,
                    "trip_date": dt,
                    "transport_type": "flight",
                    "error": "系统尚未配置航班查询 Worker 地址，请联系管理员在设置中配置。",
                }
            batch_res = _call_flight_worker_batch(
                worker_url,
                str(cfg.get("worker_token") or ""),
                [{"date": dt, "code": code}],
                proxy_url=str(cfg.get("proxy_url") or ""),
                nocache=eff_nocache,
                insecure_ssl=bool(cfg.get("insecure_ssl", True)),
            )
            r = next((x for x in (batch_res or []) if isinstance(x, dict) and x.get("ok")), None)
            if not r:
                err_msg = str(batch_res[0].get("error") if batch_res and isinstance(batch_res[0], dict) else "") or f"未查到航班 {code}（{dt}）"
                return {
                    "as_of": _now_as_of(),
                    "ok": False,
                    "transport_no": code,
                    "trip_date": dt,
                    "transport_type": "flight",
                    "error": err_msg,
                }
            dep_st = str(r.get("dep_station") or "").strip()
            arr_st = str(r.get("arr_station") or "").strip()
            dep_tm = str(r.get("dep_time") or "").strip()
            arr_tm = str(r.get("arr_time") or "").strip()
            return {
                "as_of": _now_as_of(),
                "ok": True,
                "from_cache": False,
                "transport_no": code,
                "trip_date": dt,
                "transport_type": "flight",
                "airline": str(r.get("airline") or ""),
                "dep_time": dep_tm,
                "arr_time": arr_tm,
                "dep_station": dep_st,
                "arr_station": arr_st,
                "route": f"{dep_st}-{arr_st}" if dep_st and arr_st else (dep_st or arr_st),
                "trip_time": f"{dep_tm}-{arr_tm}" if dep_tm and arr_tm else dep_tm,
                "segments": r.get("segments") if isinstance(r.get("segments"), list) else [],
                "is_estimated": bool(r.get("is_estimated")),
                "source": f"worker:{r.get('source') or 'flight'}",
            }
    except Exception as exc:
        return {
            "as_of": _now_as_of(),
            "ok": False,
            "transport_no": code,
            "trip_date": dt,
            "error": f"查询异常：{exc}",
        }


_SEAT_LABELS_CN = {
    "business": "商务座",
    "first_class": "一等座",
    "second_class": "二等座",
    "advanced_soft_sleeper": "高级软卧",
    "soft_sleeper": "软卧",
    "dongwo": "动卧",
    "hard_sleeper": "硬卧",
    "soft_seat": "软座",
    "hard_seat": "硬座",
    "no_seat": "无座",
}


def _compact_train_seats(raw_seats: Any) -> dict[str, str]:
    if not isinstance(raw_seats, dict):
        return {}
    out: dict[str, str] = {}
    for k, cn in _SEAT_LABELS_CN.items():
        v = str(raw_seats.get(k) or "").strip()
        if v and v != "--":
            out[cn] = v
    return out


def _search_transport_routes_impl(
    deps: WorkdeskAgentDeps,
    *,
    mode: str = "flight_route",
    origin: str = "",
    destination: str = "",
    trip_date: str = "",
    dep_after: str = "",
    dep_before: str = "",
    carrier: str = "",
    train_types: str = "",
    only_available: bool = False,
    board_type: str = "departures",
    include_codeshare: bool = False,
    limit: int = 80,
    nocache: bool = False,
) -> dict[str, Any]:
    m_key = str(mode or "flight_route").strip().lower()
    if m_key not in {"flight_route", "flight_airport", "train_tickets"}:
        return {"ok": False, "error": f"不支持的查询模式 '{m_key}'，可选 flight_route / flight_airport / train_tickets"}

    dt, dt_err = _normalize_transport_date(trip_date)
    if dt_err:
        return {"ok": False, "error": dt_err}

    orig = str(origin or "").strip()
    dest = str(destination or "").strip()
    cap = max(1, min(int(limit or 80), 120))
    imminent = _is_imminent_trip_date(dt)
    eff_nocache = bool(nocache) or imminent

    dedup_hit = _check_read_dedup(deps, "search_transport_routes", {
        "mode": m_key,
        "origin": orig,
        "destination": dest,
        "trip_date": dt,
        "dep_after": str(dep_after or "").strip(),
        "dep_before": str(dep_before or "").strip(),
        "carrier": str(carrier or "").strip().upper(),
        "train_types": str(train_types or "").strip().upper(),
        "only_available": bool(only_available),
        "board_type": str(board_type or "").strip().lower(),
        "include_codeshare": bool(include_codeshare),
        "nocache": eff_nocache,
    })
    if dedup_hit is not None:
        return dedup_hit

    try:
        from domains.logistics import (
            _call_flight_worker_airport,
            _call_flight_worker_route,
            _call_train_worker_tickets,
        )
    except Exception as exc:
        return {"ok": False, "error": f"行程查询模块暂不可用：{exc}", "as_of": _now_as_of()}

    lg_store = getattr(deps.storage, "logistics", None)
    cfg = (
        lg_store.get_worker_config(include_secret=True)
        if (lg_store is not None and hasattr(lg_store, "get_worker_config"))
        else {}
    )
    proxy_url = str(cfg.get("proxy_url") or "")
    insecure_ssl = bool(cfg.get("insecure_ssl", True))

    if m_key == "flight_route":
        if not orig or not dest:
            return {"ok": False, "error": "查询航线航班请同时提供出发地 origin 与目的地 destination（如 origin='北京', destination='上海'）"}
        worker_url = str(cfg.get("worker_url") or "").strip()
        if not worker_url:
            return {"ok": False, "error": "系统尚未配置航班查询 Worker 地址，请联系管理员在设置中配置。", "as_of": _now_as_of()}
        raw = _call_flight_worker_route(
            worker_url,
            str(cfg.get("worker_token") or ""),
            orig,
            dest,
            dt,
            dep_after=dep_after,
            dep_before=dep_before,
            carrier=carrier,
            include_codeshare=include_codeshare,
            nocache=eff_nocache,
            proxy_url=proxy_url,
            insecure_ssl=insecure_ssl,
        )
        if not raw.get("ok"):
            return {"ok": False, "as_of": _now_as_of(), "error": str(raw.get("error") or "航班航线查询失败")}
        all_flights = raw.get("flights") if isinstance(raw.get("flights"), list) else []
        shown = all_flights[:cap]
        return {
            "ok": True,
            "as_of": _now_as_of(),
            "mode": "flight_route",
            "cache_policy": "live_imminent" if imminent else "cached_schedule",
            "origin": orig,
            "destination": dest,
            "date": str(raw.get("date") or dt),
            "matched_date": str(raw.get("matched_date") or dt),
            "matched_weekday": str(raw.get("matched_weekday") or ""),
            "is_estimated": bool(raw.get("is_estimated")),
            "total_count": len(all_flights),
            "showing_count": len(shown),
            "truncated": len(all_flights) > len(shown),
            "flights": shown,
            "note": (
                f"目标日期 {dt} 超出实时 3 天窗口，已按同星期几（{raw.get('matched_date')}）航季班表返回参考时刻。"
                if raw.get("is_estimated")
                else ""
            ),
        }

    if m_key == "flight_airport":
        ap = orig or dest
        if not ap:
            return {"ok": False, "error": "查询机场进出港动态请提供机场或城市名称（origin，如 '黑河'、'PEK'）"}
        worker_url = str(cfg.get("worker_url") or "").strip()
        if not worker_url:
            return {"ok": False, "error": "系统尚未配置航班查询 Worker 地址，请联系管理员在设置中配置。", "as_of": _now_as_of()}
        raw = _call_flight_worker_airport(
            worker_url,
            str(cfg.get("worker_token") or ""),
            ap,
            board_type,
            dt,
            dep_after=dep_after,
            dep_before=dep_before,
            carrier=carrier,
            include_codeshare=include_codeshare,
            nocache=eff_nocache,
            proxy_url=proxy_url,
            insecure_ssl=insecure_ssl,
        )
        if not raw.get("ok"):
            return {"ok": False, "as_of": _now_as_of(), "error": str(raw.get("error") or "机场航班动态查询失败")}
        all_flights = raw.get("flights") if isinstance(raw.get("flights"), list) else []
        shown = all_flights[:cap]
        return {
            "ok": True,
            "as_of": _now_as_of(),
            "mode": "flight_airport",
            "cache_policy": "live_imminent" if imminent else "cached_schedule",
            "airport": ap,
            "board_type": str(raw.get("type") or board_type),
            "date": str(raw.get("date") or dt),
            "matched_date": str(raw.get("matched_date") or dt),
            "is_estimated": bool(raw.get("is_estimated")),
            "total_count": len(all_flights),
            "showing_count": len(shown),
            "truncated": len(all_flights) > len(shown),
            "flights": shown,
            "note": (
                f"目标日期 {dt} 超出实时 3 天窗口，已按同星期几（{raw.get('matched_date')}）航季班表返回参考。"
                if raw.get("is_estimated")
                else ""
            ),
        }

    # mode == "train_tickets"
    if not orig or not dest:
        return {"ok": False, "error": "查询 12306 车次与余票请同时提供出发地 origin 与目的地 destination（如 origin='北京', destination='上海'）"}
    train_w_url = str(cfg.get("train_worker_url") or "").strip()
    if not train_w_url:
        return {"ok": False, "error": "系统尚未配置 12306 Worker 地址，请联系管理员在设置中配置。", "as_of": _now_as_of()}
    raw = _call_train_worker_tickets(
        train_w_url,
        str(cfg.get("train_worker_token") or ""),
        orig,
        dest,
        dt,
        dep_after=dep_after,
        dep_before=dep_before,
        train_types=train_types,
        only_available=only_available,
        proxy_url=proxy_url,
        insecure_ssl=insecure_ssl,
    )
    if not (raw.get("ok") or raw.get("status")):
        return {"ok": False, "as_of": _now_as_of(), "error": str(raw.get("error") or "12306 余票查询失败")}
    raw_trains = raw.get("trains") if isinstance(raw.get("trains"), list) else []
    compact_trains = [
        {
            "code": str(t.get("code") or ""),
            "from": str(t.get("from_station_name") or t.get("from_station_code") or ""),
            "to": str(t.get("to_station_name") or t.get("to_station_code") or ""),
            "start_time": str(t.get("start_time") or ""),
            "arrive_time": str(t.get("arrive_time") or ""),
            "duration": str(t.get("duration") or ""),
            "can_buy": bool(t.get("can_buy")),
            "seats": _compact_train_seats(t.get("seats")),
        }
        for t in raw_trains[:cap]
    ]
    return {
        "ok": True,
        "as_of": _now_as_of(),
        "mode": "train_tickets",
        "origin": orig,
        "destination": dest,
        "date": str(raw.get("date") or dt),
        "total_count": len(raw_trains),
        "showing_count": len(compact_trains),
        "truncated": len(raw_trains) > len(compact_trains),
        "trains": compact_trains,
    }


def register_read_tools(agent: Agent[WorkdeskAgentDeps, str]) -> None:
    @agent.tool
    def search_guests(
        ctx: RunContext[WorkdeskAgentDeps],
        query: str = "",
        filter_issue: str = "all",
        names: list[str] | None = None,
        group_by: str = "",
        fields: str = "",
        status: str = "active",
        offset: int = 0,
        limit: int = 30,
    ) -> dict[str, Any]:
        """检索、单维度统计或定向列出汇总表人员名单（始终附带在册总人数/工作人员/客户计数；已脱敏手机号与证件号）。
        - 选型边界：定向查某几人、查单一异常名单或单维度 group_by 计数时用本工具；若需按部门/多维度交叉统计多项指标（如同时统计有效人数、缺航班、缺手机），请直接调 1 次 `run_data_script` 算全，禁止连调多次 `search_guests`。
        - 自动详略规则：传 `names` 精准查 ≤5 人且未传 `fields='trip'` 时自动返回完整行程对象、酒店与扩展列；大批量筛选自动返回紧凑摘要。
        - status 可选: 'active'（默认，仅查在册人员，绝不混入已移出人员）或 'archived'（只读查询系统自带的已移出归档表，保留原去程/返程出票标注、移出原因与历史行程，适合统计“已出票未成行”人员）。
        - filter_issue 可选: all, staff, client, missing_trip, missing_room, missing_phone, diet, vip, conflict。
        - group_by 可选: arr_flight, dep_flight, dept, hotel, is_staff, attendance_status, vip_level（按维度聚合计数，不拉明细行）。
        - fields 可选: ''（默认）或 'trip'（仅返回身份+行程+出票状态字段，改航班/核票首选，体积省 65%）。
        - 按 names 批量检索时，未精确命中的姓名会自动返回 fuzzy_suggestions 同姓/近似候选，一步定位错别字。"""
        deps = ctx.deps
        st_mode = str(status or "active").strip().lower()
        if st_mode not in {"active", "archived"}:
            st_mode = "active"
        clean_names_arg = sorted(str(n or "").strip() for n in (names or []) if str(n or "").strip())
        fields_norm = str(fields or "").strip().lower()
        # Deterministic detail routing: targeted lookup of <=5 people automatically returns detailed trips/hotel/extra_fields
        auto_rf = "detailed" if (1 <= len(clean_names_arg) <= 5 and fields_norm != "trip") else "concise"
        dedup_hit = _check_read_dedup(deps, "search_guests", {
            "query": str(query or "").strip().lower(),
            "filter_issue": str(filter_issue or "all").strip().lower(),
            "names": clean_names_arg,
            "group_by": str(group_by or "").strip().lower(),
            "response_format": auto_rf,
            "fields": fields_norm,
            "status": st_mode,
            "offset": int(offset or 0),
            "limit": int(limit or 30),
            "project_id": str(deps.project_id or "").strip(),
        })
        if dedup_hit is not None:
            return dedup_hit
        pid, err = _resolve_project_id(deps, "")
        if err:
            return {"error": err}

        def _mask_archived_for_llm(raw_r: dict[str, Any]) -> dict[str, Any]:
            item_a = dict(raw_r)
            mob_raw = str(item_a.pop("mobile", "") or "").strip()
            idc_raw = str(item_a.pop("id_card", "") or "").strip()
            item_a["has_mobile"] = bool(mob_raw)
            item_a["has_id_card"] = bool(idc_raw)
            if mob_raw:
                item_a["phone_masked"] = mask_phone(mob_raw)
            if idc_raw:
                item_a["id_card_masked"] = mask_id_card(idc_raw)
            return item_a

        if st_mode == "archived":
            try:
                svc = BusinessService(deps.storage)
                arch_rows = svc.list_archived_guests(pid, account=deps.account, is_admin=deps.is_admin)
            except Exception as exc:
                return {"error": f"无权或无法查询已移出归档表：{exc}", "as_of": _now_as_of()}
            q_low = str(query or "").strip().lower()
            name_set = {str(n or "").strip() for n in (names or []) if str(n or "").strip()}
            matched_arch: list[dict[str, Any]] = []
            for r in arch_rows:
                nm = str(r.get("name") or "")
                if name_set and nm not in name_set:
                    continue
                if q_low:
                    hay = " ".join([
                        nm,
                        str(r.get("dept") or ""),
                        str(r.get("removed_reason") or ""),
                        json.dumps(r.get("extra_fields") or {}, ensure_ascii=False),
                    ]).lower()
                    if q_low not in hay:
                        continue
                matched_arch.append(_mask_archived_for_llm(r))
            off = max(0, int(offset or 0))
            lim = max(1, min(int(limit or 30), 500))
            page = matched_arch[off : off + lim]
            return {
                "as_of": _now_as_of(),
                "scope": "archived_only",
                "note": "以下均为已从总表移出的归档人员（不计入在册总人数），保留其原有出票等自定义字段、历史行程与移出原因；手机号与身份证号已脱敏，如需明文请在前端「已移出名单」查看。",
                "archived_total": len(arch_rows),
                "matched": len(matched_arch),
                "offset": off,
                "showing": len(page),
                "guests": page,
            }
        if all(_perm_level(deps, m) == "none" for m in ("overview", "master", "trips", "rooms", "transfers", "meals")):
            return {"error": "权限不足：当前账号无权检索嘉宾名单"}
        try:
            board = deps.storage.get_logistics_board(pid)
        except KeyError:
            return {"error": f"未找到项目 ID：{pid}，请核对当前项目"}
        if not isinstance(board, dict):
            return {"error": "未找到项目业务数据"}
        filtered = _filter_board_for_deps(board, deps)
        guests = filtered.get("guests") or []
        trips = filtered.get("trips") or []
        rooms = filtered.get("rooms") or []
        conflicts = filtered.get("conflicts") or []

        total_active_guests = len(guests)
        staff_count = sum(1 for g in guests if int(g.get("is_staff") or 0) == 1)
        client_count = max(0, total_active_guests - staff_count)

        trip_by_gid: dict[str, list[dict[str, Any]]] = {}
        for tr in trips:
            gid = str(tr.get("guest_id") or "")
            if gid:
                trip_by_gid.setdefault(gid, []).append(tr)
        room_by_gid: dict[str, str] = {}
        hotel_by_gid: dict[str, str] = {}
        for rm in rooms:
            hname = str(rm.get("hotel_name") or "").strip()
            label = f"{hname} {rm.get('room_no') or rm.get('room_type') or ''}".strip()
            for sl in rm.get("slots") or []:
                if isinstance(sl, dict) and sl.get("guest_id"):
                    sl_gid = str(sl["guest_id"])
                    room_by_gid[sl_gid] = label
                    if hname:
                        hotel_by_gid[sl_gid] = hname
        conflict_gids = {str(c.get("guest_id") or "") for c in conflicts if isinstance(c, dict) and c.get("guest_id")}

        q = str(query or "").strip().lower()
        name_set = {re.sub(r"\s+", "", str(n or "")).lower() for n in (names or []) if str(n or "").strip()}
        fi = str(filter_issue or "all").strip().lower()
        gb = str(group_by or "").strip().lower()
        rf = auto_rf
        off = max(0, int(offset or 0))
        lim = max(1, min(int(limit or 30), 500))
        can_trips = _perm_level(deps, "trips") != "none" or _perm_level(deps, "overview") != "none"
        can_rooms = _perm_level(deps, "rooms") != "none" or _perm_level(deps, "overview") != "none"
        can_meals = _perm_level(deps, "meals") != "none" or _perm_level(deps, "overview") != "none"

        matched_raw: list[dict[str, Any]] = []
        for g in guests:
            gid = str(g.get("guest_id") or g.get("id") or "")
            name = str(g.get("name") or "")
            dept = str(g.get("dept") or "")
            diet = str(g.get("diet_note") or "").strip()
            vip_lvl = str(g.get("vip_level") or "").strip()
            phone_raw = str(g.get("mobile") or g.get("phone") or "").strip()
            is_staff_flag = int(g.get("is_staff") or 0) == 1
            has_trip = bool(trip_by_gid.get(gid))
            has_room = bool(room_by_gid.get(gid))
            has_conflict = gid in conflict_gids

            if fi == "staff" and not is_staff_flag:
                continue
            if fi == "client" and is_staff_flag:
                continue
            if fi == "missing_trip" and has_trip:
                continue
            if fi == "missing_room" and has_room:
                continue
            if fi == "missing_phone" and phone_raw:
                continue
            if fi == "diet" and (not diet or diet in {"无", "正常", "正常饮食", "-"}):
                continue
            if fi == "vip" and (not vip_lvl or vip_lvl.lower() in {"无", "否", "普通", "normal", "none", "-", "0", "false"}):
                continue
            if fi == "conflict" and not has_conflict:
                continue

            if name_set:
                if re.sub(r"\s+", "", name).lower() not in name_set:
                    continue
            elif q:
                role_kw = "工作人员 员工 staff" if is_staff_flag else "客户 嘉宾 client"
                ef_txt = json.dumps(_parse_extra_fields(g.get("extra_fields")), ensure_ascii=False)
                hay = f"{name} {dept} {diet} {vip_lvl} {role_kw} {room_by_gid.get(gid, '')} {g.get('source_note') or ''} {ef_txt}".lower()
                if q not in hay:
                    continue
            matched_raw.append(g)

        if gb:
            allowed_gb = {"arr_flight", "dep_flight", "dept", "hotel", "is_staff", "attendance_status", "vip_level"}
            if gb not in allowed_gb:
                return _raise_recoverable_retry(f"参数 group_by='{gb}' 无效；合法维度仅为: {', '.join(sorted(allowed_gb))}。请更换合法维度重试。")
            groups_map: dict[str, dict[str, Any]] = {}
            for g in matched_raw:
                gid = str(g.get("guest_id") or g.get("id") or "")
                gname = str(g.get("name") or "")
                key = "未填写"
                if gb == "dept":
                    key = str(g.get("dept") or "").strip() or "未填部门"
                elif gb == "hotel":
                    key = hotel_by_gid.get(gid) or str(g.get("assigned_hotel_id") or "").strip() or "待分房"
                elif gb == "is_staff":
                    key = "工作人员" if int(g.get("is_staff") or 0) == 1 else "客户/嘉宾"
                elif gb == "attendance_status":
                    key = str(g.get("attendance_status") or "confirmed").strip() or "confirmed"
                elif gb == "vip_level":
                    key = str(g.get("vip_level") or "").strip() or "普通"
                elif gb in {"arr_flight", "dep_flight"}:
                    want_dir = "departure" if gb == "dep_flight" else "arrival"
                    t_match = next(
                        (t for t in (trip_by_gid.get(gid) or []) if str(t.get("direction") or "arrival") == want_dir and str(t.get("status") or "active") != "cancelled"),
                        None,
                    )
                    if t_match:
                        d_s = str(t_match.get("trip_date") or "").strip()
                        no_s = str(t_match.get("transport_no") or "").strip()
                        tm_s = str(t_match.get("trip_time") or t_match.get("eta") or "").strip()
                        key = " ".join(p for p in (no_s or "待定", d_s, tm_s) if p).strip()
                    else:
                        key = "未填行程"
                bucket = groups_map.setdefault(key, {"key": key, "count": 0, "sample_names": []})
                bucket["count"] += 1
                if len(bucket["sample_names"]) < 5 and gname:
                    bucket["sample_names"].append(gname)
            groups_sorted = sorted(groups_map.values(), key=lambda x: (-x["count"], x["key"]))
            return {
                "group_by": gb,
                "total_matched": len(matched_raw),
                "total_active_guests": total_active_guests,
                "staff_count": staff_count,
                "client_count": client_count,
                "group_count": len(groups_sorted),
                "groups": groups_sorted[:50],
            }

        sliced_raw = matched_raw[off : off + lim]
        trip_only = str(fields or "").strip().lower() in {"trip", "trips"}
        compact_mode = (rf != "detailed") or (len(sliced_raw) > 30)
        out_guests: list[dict[str, Any]] = []
        for g in sliced_raw:
            gid = str(g.get("guest_id") or g.get("id") or "")
            phone_raw = str(g.get("mobile") or g.get("phone") or "").strip()
            extra = _parse_extra_fields(g.get("extra_fields"))
            snote = str(g.get("source_note") or "").strip()
            item: dict[str, Any] = {
                "guest_id": gid,
                "name": str(g.get("name") or ""),
                "dept": str(g.get("dept") or ""),
                "is_staff": int(g.get("is_staff") or 0) == 1,
            }
            if trip_only:
                if extra:
                    trip_extra = {k: v for k, v in extra.items() if str(v or "").strip() and any(w in str(k) for w in ("出票", "票号", "航班", "行程", "去程", "返程", "到达", "离开", "备注"))}
                    if trip_extra:
                        item["extra_fields"] = trip_extra
                if snote:
                    item["source_note"] = snote
                if can_trips:
                    tlist = trip_by_gid.get(gid) or []
                    t_out = []
                    for t in tlist:
                        td: dict[str, Any] = {
                            "dir": "去" if t.get("direction") != "departure" else "返",
                            "date": str(t.get("trip_date") or ""),
                            "no": str(t.get("transport_no") or ""),
                        }
                        if str(t.get("trip_time") or t.get("eta") or "").strip():
                            td["time"] = str(t.get("trip_time") or t.get("eta") or "").strip()
                        if str(t.get("route") or "").strip():
                            td["route"] = str(t.get("route") or "").strip()
                        t_out.append(td)
                    if t_out:
                        item["trips"] = t_out
                out_guests.append(item)
                continue
            if str(g.get("gender") or "").strip():
                item["gender"] = str(g.get("gender")).strip()
            if str(g.get("vip_level") or "").strip():
                item["vip_level"] = str(g.get("vip_level")).strip()
            if str(g.get("attendance_status") or "confirmed") != "confirmed":
                item["attendance_status"] = str(g.get("attendance_status"))
            if extra:
                item["extra_fields"] = extra
            if snote:
                item["source_note"] = snote
            if phone_raw and (rf == "detailed" or len(sliced_raw) <= 100):
                item["phone_masked"] = mask_phone(phone_raw)
            if rf == "detailed":
                item["has_conflict"] = gid in conflict_gids
                if g.get("id_card"):
                    item["id_card_masked"] = mask_id_card(g.get("id_card"))
            if can_trips:
                tlist = trip_by_gid.get(gid) or []
                if compact_mode:
                    t_sum = [f"{'来' if t.get('direction') != 'departure' else '去'}:{t.get('trip_date') or ''}/{t.get('transport_no') or ''}" for t in tlist]
                    if t_sum:
                        item["trips"] = t_sum
                else:
                    item["trips"] = [
                        {
                            **normalize_trip_leg(t),
                            "eta": t.get("eta"),
                            "terminal": t.get("terminal"),
                        }
                        for t in tlist
                    ]
            if can_rooms and (not compact_mode or room_by_gid.get(gid)):
                item["room"] = room_by_gid.get(gid) or "待分房"
                hid_cur = str(g.get("assigned_hotel_id") or "").strip()
                if hid_cur:
                    item["assigned_hotel_id"] = hid_cur
                    h_name = hotel_by_gid.get(gid) or extract_hotel_name_map(board).get(hid_cur, "")
                    if h_name:
                        item["assigned_hotel_name"] = h_name
            if can_rooms:
                rpm = str(g.get("room_pref_mode") or "").strip()
                rtp = str(g.get("room_type_pref") or "").strip()
                rgid = str(g.get("room_group_id") or "").strip()
                if rpm:
                    item["room_pref_mode"] = rpm
                if rtp:
                    item["room_type_pref"] = rtp
                if rgid:
                    mates = [str(og.get("name") or "") for og in guests if str(og.get("room_group_id") or "").strip() == rgid and str(og.get("guest_id") or og.get("id") or "") != gid]
                    if mates:
                        item["roommates"] = mates
            if can_meals and str(g.get("diet_note") or "").strip():
                item["diet_note"] = str(g.get("diet_note")).strip()
            out_guests.append(item)

        has_more = (off + len(out_guests)) < len(matched_raw)
        res_sg: dict[str, Any] = {
            "as_of": _now_as_of(),
            "total_matched": len(matched_raw),
            "total_active_guests": total_active_guests,
            "staff_count": staff_count,
            "client_count": client_count,
            "offset": off,
            "showing": len(out_guests),
            "has_more": has_more,
            "next_offset": (off + len(out_guests)) if has_more else None,
            "response_format": "trip" if trip_only else ("detailed" if rf == "detailed" else "concise"),
            "compact": compact_mode,
            "guests": out_guests,
        }
        if name_set:
            found_norm = {re.sub(r"\s+", "", str(g.get("name") or "")).lower() for g in matched_raw}
            missing_names = [str(n).strip() for n in (names or []) if str(n).strip() and re.sub(r"\s+", "", str(n)).lower() not in found_norm]
            if missing_names:
                res_sg["not_found"] = missing_names
                fuzzy: dict[str, list[dict[str, str]]] = {}
                for mn in missing_names[:10]:
                    mn_c = re.sub(r"\s+", "", mn)
                    cands: list[tuple[int, dict[str, str]]] = []
                    for g in guests:
                        gn = re.sub(r"\s+", "", str(g.get("name") or ""))
                        if not gn:
                            continue
                        score = 0
                        if mn_c and gn[0] == mn_c[0]:
                            score += 2
                        shared = len(set(mn_c) & set(gn))
                        if shared >= max(1, min(len(mn_c), len(gn)) - 1):
                            score += shared * 2
                        if score >= 3:
                            cands.append((score, {"guest_id": str(g.get("guest_id") or g.get("id") or ""), "name": str(g.get("name") or ""), "dept": str(g.get("dept") or "")}))
                    if cands:
                        cands.sort(key=lambda x: x[0], reverse=True)
                        fuzzy[mn] = [c[1] for c in cands[:4]]
                if fuzzy:
                    res_sg["fuzzy_suggestions"] = fuzzy
                # Also check archived guests for exact name hits so the model knows immediately without guessing
                try:
                    missing_norm = {re.sub(r"\s+", "", mn).lower() for mn in missing_names}
                    arch_all = BusinessService(deps.storage).list_archived_guests(
                        pid, account=deps.account, is_admin=deps.is_admin
                    )
                    arch_hits = [
                        _mask_archived_for_llm(ar)
                        for ar in arch_all
                        if re.sub(r"\s+", "", str(ar.get("name") or "")).lower() in missing_norm
                    ]
                    if arch_hits:
                        res_sg["archived_matches"] = arch_hits[:10]
                        res_sg["archived_note"] = "上述未在册姓名已在「已移出归档表」命中（不计入在册人数）；手机号与身份证号已脱敏，如需明文请在前端「已移出名单」查看。"
                except Exception:
                    pass
        return res_sg

    @agent.tool
    def search_reference_tables(
        ctx: RunContext[WorkdeskAgentDeps],
        query: str = "",
        table_name: str = "",
        names: list[str] | None = None,
        offset: int = 0,
        limit: int = 30,
    ) -> dict[str, Any]:
        """只读检索或分页读取本项目关联的参考表（单次最多 200 行，支持 offset 翻页与 names 批量查；自动脱敏手机号与身份证号）。"""
        deps = ctx.deps
        pid, err = _resolve_project_id(deps, "")
        if err:
            return {"error": err}
        if not deps.is_admin:
            if _allowed_hotel_set(deps) or (
                _perm_level(deps, "master") == "none" and _perm_level(deps, "overview") == "none"
            ):
                return {"error": "权限不足：仅管理员或具备汇总表/总览权限的成员可检索项目参考表"}
        return _cap_tool_payload(
            _search_reference_table_rows(
                deps.storage,
                pid,
                query=query,
                table_name=table_name,
                names=names,
                offset=offset,
                limit=limit,
                mask_pii=True,
                exact_name=False,
            ),
            hint="请传 names 精准查或缩小 limit/query",
        )

    @agent.tool
    def get_module_summary(
        ctx: RunContext[WorkdeskAgentDeps],
        module: str,
        date: str = "",
        category: str = "all",
        include_details: bool = False,
        limit: int = 15,
    ) -> dict[str, Any]:
        """统一只读态势与模块摘要入口。module 可选:
        - 'overview': 项目总览 KPI、酒店概况、饮食摘要与参考表清单
        - 'trips': 往返航班批次与人数分布（按人数降序，查大部队航班首选）
        - 'transfers': 接送机批次摘要（可按 date=YYYY-MM-DD 筛选）
        - 'rooms': 住宿分房概况（排房前传 include_details=True 获取完整房源与行程窗）
        - 'meals': 餐食排桌摘要（可按 date 筛选）
        - 'exceptions': 冲突、现场上报与待审批（category 可选 all/conflicts/field_reports/pending_approvals）"""
        dedup_hit = _check_read_dedup(ctx.deps, "get_module_summary", {
            "module": str(module or "").strip().lower(),
            "date": str(date or "").strip(),
            "category": str(category or "all").strip().lower(),
            "include_details": bool(include_details),
            "limit": int(limit or 15),
            "project_id": str(ctx.deps.project_id or "").strip(),
        })
        if dedup_hit is not None:
            return dedup_hit
        raw_mod = _get_module_summary_impl(
            ctx.deps,
            module=module,
            date=date,
            category=category,
            include_details=include_details,
            limit=limit,
            project_id="",
        )
        if isinstance(raw_mod, dict) and "as_of" not in raw_mod:
            raw_mod["as_of"] = _now_as_of()
        return _cap_tool_payload(
            raw_mod,
            hint="请传 date 筛选或保持 include_details=False",
        )

    @agent.tool
    def search_project_rules(
        ctx: RunContext[WorkdeskAgentDeps],
        query: str,
        limit: int = 5,
    ) -> dict[str, Any]:
        """按需检索管理员「技能库（Playbooks）」中的业务 SOP/示例规范与项目备注。若项目上下文已注明技能库为 0 条，请勿调用。"""
        deps = ctx.deps
        pid = str(deps.project_id or "").strip()
        if pid:
            _, err = _resolve_project_id(deps, pid)
            if err:
                return {"error": err}
        q = str(query or "").strip()
        if not q:
            return {"error": "检索关键词不能为空"}
        lim = max(1, min(int(limit or 5), 20))
        dedup_hit = _check_read_dedup(deps, "search_project_rules", {"query": q.lower(), "project_id": pid, "limit": lim})
        if dedup_hit is not None:
            return dedup_hit

        docs: list[tuple[str, str, str, str]] = []
        try:
            snap = deps.storage.get_snapshot()
            for pb in snap.get("playbooks") or []:
                if isinstance(pb, dict):
                    title = str(pb.get("name") or pb.get("title") or "经验规范")
                    steps_val = pb.get("steps")
                    steps_txt = "\n".join(f"{i+1}. {x}" for i, x in enumerate(steps_val)) if isinstance(steps_val, list) else str(steps_val or "")
                    kw_val = pb.get("keywords")
                    kw_txt = " ".join(str(x) for x in kw_val) if isinstance(kw_val, list) else str(kw_val or "")
                    sections = []
                    if pb.get("guardrail") or pb.get("redlines"):
                        sections.append(f"【红线保护】\n{pb.get('guardrail') or pb.get('redlines')}")
                    if pb.get("input_spec"):
                        sections.append(f"【输入与示例】\n{pb.get('input_spec')}")
                    if steps_txt:
                        sections.append(f"【标准步骤】\n{steps_txt}")
                    if pb.get("verify_spec") or pb.get("acceptance"):
                        sections.append(f"【核对验收】\n{pb.get('verify_spec') or pb.get('acceptance')}")
                    if pb.get("description"):
                        sections.append(str(pb.get("description")))
                    body = "\n".join(sections).strip()
                    if body:
                        docs.append(("playbook", title, kw_txt, body))
            if pid:
                for t in snap.get("tasks") or []:
                    if isinstance(t, dict) and str(t.get("id") or "") == pid:
                        for nd in (t.get("timeline") or [])[-30:]:
                            if isinstance(nd, dict) and nd.get("kind") == "note" and nd.get("text"):
                                docs.append(("project_note", f"项目备注 {nd.get('time_label') or ''}", "", str(nd.get("text"))))
                        if t.get("ai_summary"):
                            docs.append(("project_summary", "最新项目纪要", "", str(t.get("ai_summary"))))
        except Exception:
            pass

        if not docs:
            return {"matches": [], "note": "当前技能库与项目备注均为 0 条，请勿重复调用 search_project_rules，直接按系统提示词或总表已有记录执行。"}

        raw_tokens = [t.lower() for t in re.findall(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]{2,}", q) if t]
        if not raw_tokens:
            raw_tokens = [q.lower()]
        search_terms: list[str] = list(dict.fromkeys(raw_tokens))
        for tok in raw_tokens:
            if len(tok) >= 4 and all("\u4e00" <= ch <= "\u9fff" for ch in tok):
                for idx_c in range(len(tok) - 1):
                    bg = tok[idx_c:idx_c + 2]
                    if bg not in search_terms:
                        search_terms.append(bg)

        scored: list[tuple[int, str, str, str]] = []
        for kind, title, kw_txt, body in docs:
            tl, kl, bl = title.lower(), kw_txt.lower(), body.lower()
            score = 0
            if q.lower() in tl:
                score += 20
            for term in search_terms[:24]:
                if term in tl:
                    score += 6
                if term in kl:
                    score += 5
                if term in bl:
                    score += 2
            if score > 0:
                scored.append((score, kind, title, body))

        scored.sort(key=lambda x: x[0], reverse=True)
        matches: list[dict[str, str]] = []
        for _, kind, title, body in scored[:lim]:
            matches.append({
                "kind": kind,
                "title": title,
                "content": body[:8000] if kind == "playbook" else body[:2000],
            })
        if not matches:
            return {
                "query": q,
                "matches": [],
                "available_titles": [d[1] for d in docs[:10]],
                "note": "未命中关键词，可参考 available_titles 直接按标题查询一次，不要盲目重复搜索。",
            }
        return {"query": q, "matches": matches}

    @agent.tool
    def get_project_change_log(
        ctx: RunContext[WorkdeskAgentDeps],
        module: str = "",
        status: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        """只读查询本项目最近的业务变更审计日志（包含操作者、时间、模块、动作、对象与字段变更摘要；不含其他会话对话原文）。
        - module 可选: ''（全部）, master, rooms, trips, transfers, meals
        - status 可选: ''（全部）, applied, pending, rejected, rolled_back"""
        deps = ctx.deps
        pid, err = _resolve_project_id(deps, "")
        if err:
            return {"error": err}
        mod_f = str(module or "").strip().lower()
        st_f = str(status or "").strip().lower()
        lim = max(1, min(int(limit or 20), 100))
        dedup_hit = _check_read_dedup(deps, "get_project_change_log", {
            "project_id": pid, "module": mod_f, "status": st_f, "limit": lim,
        })
        if dedup_hit is not None:
            return dedup_hit

        entries: list[dict[str, Any]] = []
        try:
            svc = BusinessService(deps.storage)
            plans = svc.feed(pid, account=deps.account, is_admin=deps.is_admin)
            for p_item in plans or []:
                if not isinstance(p_item, dict):
                    continue
                pm = str(p_item.get("module") or "").lower()
                ps = str(p_item.get("status") or "").lower()
                if mod_f and pm != mod_f:
                    continue
                if st_f and ps != st_f:
                    continue
                raw_diffs = p_item.get("diffs") or []
                diff_briefs: list[str] = []
                for d in raw_diffs[:20]:
                    if not isinstance(d, dict):
                        continue
                    g_lbl = str(d.get("name") or d.get("guest_id") or d.get("target") or "").strip()
                    ch_list = d.get("changes") or d.get("fields") or []
                    if isinstance(ch_list, list) and ch_list:
                        def _fmt_val(v: Any) -> str:
                            if v is None or v == "":
                                return "空"
                            if isinstance(v, (dict, list)):
                                s_v = json.dumps(v, ensure_ascii=False)
                            else:
                                s_v = str(v)
                            return s_v[:120] + ("…" if len(s_v) > 120 else "")

                        f_parts: list[str] = []
                        for c in ch_list[:15]:
                            if isinstance(c, dict):
                                fn = str(c.get("label") or c.get("field") or "").strip()
                                if "before" in c or "after" in c:
                                    b_s = _fmt_val(c.get("before"))
                                    a_s = _fmt_val(c.get("after"))
                                    f_parts.append(f"{fn}:{b_s}→{a_s}" if fn else f"{b_s}→{a_s}")
                                elif fn:
                                    f_parts.append(fn)
                            else:
                                f_parts.append(str(c)[:40])
                        joined = "; ".join(f_parts)
                        diff_briefs.append(f"{g_lbl}[{joined}]" if g_lbl else joined)
                    elif g_lbl:
                        diff_briefs.append(g_lbl)
                ts_val = int(p_item.get("executed_at") or p_item.get("created_at") or 0)
                ts_str = datetime.fromtimestamp(ts_val, timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S") if ts_val else ""
                entries.append({
                    "_ts": ts_val,
                    "time": ts_str,
                    "source": "business_plan",
                    "plan_id": str(p_item.get("id") or ""),
                    "actor": str(p_item.get("owner_name") or p_item.get("owner") or ""),
                    "module": pm,
                    "action": str(p_item.get("kind") or p_item.get("action") or ""),
                    "status": ps,
                    "requires_review": bool(p_item.get("requires_review")),
                    "review_reasons": list(p_item.get("review_reasons") or []),
                    "affected_count": len(raw_diffs),
                    "summary": str(p_item.get("summary") or "")[:160],
                    "targets": diff_briefs,
                })
        except Exception:
            pass

        if deps.chat_store is not None and hasattr(deps.chat_store, "list_change_requests"):
            try:
                crs = deps.chat_store.list_change_requests(project_id=pid, limit=30)
                for cr in crs or []:
                    if not isinstance(cr, dict):
                        continue
                    crs_st = str(cr.get("status") or "").lower()
                    if st_f and crs_st != st_f:
                        continue
                    aff = [str(m).lower() for m in (cr.get("affected_modules") or [])]
                    if mod_f and mod_f not in aff:
                        continue
                    ts_val = int(cr.get("updated_at") or cr.get("created_at") or 0)
                    ts_str = datetime.fromtimestamp(ts_val, timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S") if ts_val else ""
                    entries.append({
                        "_ts": ts_val,
                        "time": ts_str,
                        "source": "change_request",
                        "req_id": str(cr.get("req_id") or ""),
                        "actor": str(cr.get("proposer_name") or ""),
                        "module": ",".join(aff) or "master",
                        "action": f"propose({cr.get('impact_level') or 'L1'})",
                        "status": crs_st,
                        "target": str(cr.get("target_entity") or ""),
                        "summary": str(cr.get("summary") or "")[:160],
                    })
            except Exception:
                pass

        entries.sort(key=lambda x: x.get("_ts", 0), reverse=True)
        cleaned = [{k: v for k, v in e.items() if k != "_ts"} for e in entries[:lim]]
        return _cap_tool_payload(
            {
                "as_of": _now_as_of(),
                "project_id": pid,
                "total": len(entries),
                "showing": len(cleaned),
                "changes": cleaned,
            },
            hint="请传 module/status 筛选或调小 limit",
        )

    @agent.tool
    def lookup_transport_schedule(
        ctx: RunContext[WorkdeskAgentDeps],
        transport_no: str = "",
        trip_date: str = "",
        mode: str = "",
        origin: str = "",
        destination: str = "",
        dep_after: str = "",
        dep_before: str = "",
        carrier: str = "",
        train_types: str = "",
        only_available: bool = False,
        board_type: str = "departures",
        limit: int = 80,
    ) -> dict[str, Any]:
        """一站式只读查询航班与 12306 高铁/火车时刻及实时余票（绝不修改任何业务表；今/明两天航班自动穿透缓存拿实时数据，后天及以后自动复用缓存，12306 余票始终实时；代码共享航班已自动过滤）。支持 4 种场景：
        1. 【已知具体航班号/车次号】传 `transport_no`（如 'CZ6257'、'G123'）+ `trip_date`（'YYYY-MM-DD'，也兼容 '12-24'/'24号' 自动按当月补全，留空默认今天），查精准起降/发到时刻、航站楼与经停站。
        2. 【按起终点城市查全天航班（含直飞与同航班号经停）】传 `mode='flight_route'` + `origin` + `destination` + `trip_date`（支持中文如 '北京'/'上海'/'黑河'，自动展开首都/大兴、虹桥/浦东多机场，中小机场自动包含同航班号经停航班；可选 `dep_after`/`dep_before` 如 '14:00'/'20:00'、`carrier` 如 'CA'）。若返回项 `is_stopover=True`，请明确标出 `stopover_stations`（经停地）与起终点全程时刻。
        3. 【按单机场查进/出港航班】传 `mode='flight_airport'` + `origin`（机场或城市名如 '黑河'/'PEK'）+ `board_type='arrivals'|'departures'` + `trip_date`。
        4. 【查 12306 站到站车次与实时余票】传 `mode='train_tickets'` + `origin` + `destination` + `trip_date`（支持中文城市或站名如 '北京'/'北京南'/'上海'；可选 `dep_after`/`dep_before`、`train_types='G,D'`、`only_available=True` 仅看有余票）。
        - 默认最多返回 80 班（京沪等大干线一次调用即可拿全，无需重复翻页或并发重复查同一路线）。
        - 若返回的航班结果带 `is_estimated=True`，请在回复中清晰说明“因超出 2 天实时窗口，已按同星期几航季班表参考”。"""
        if str(transport_no or "").strip() and not str(mode or "").strip():
            return _lookup_transport_schedule_impl(
                ctx.deps,
                transport_no=transport_no,
                trip_date=trip_date,
            )
        eff_mode = str(mode or "").strip().lower()
        if not eff_mode:
            if train_types or only_available:
                eff_mode = "train_tickets"
            else:
                eff_mode = "flight_route" if (origin and destination) else "flight_airport"
        if eff_mode in ("flight", "route", "flights"):
            eff_mode = "flight_route"
        elif eff_mode in ("airport", "arrivals", "departures"):
            if eff_mode in ("arrivals", "departures"):
                board_type = eff_mode
            eff_mode = "flight_airport"
        elif eff_mode in ("train", "trains", "12306", "ticket", "tickets"):
            eff_mode = "train_tickets"
        return _search_transport_routes_impl(
            ctx.deps,
            mode=eff_mode,
            origin=origin,
            destination=destination,
            trip_date=trip_date,
            dep_after=dep_after,
            dep_before=dep_before,
            carrier=carrier,
            train_types=train_types,
            only_available=only_available,
            board_type=board_type,
            include_codeshare=False,
            limit=limit,
        )

    @agent.tool
    def get_room_roster(
        ctx: RunContext[WorkdeskAgentDeps],
        hotel_name: str = "",
        room_nos: list[str] | None = None,
        guest_names: list[str] | None = None,
        only_occupied: bool = False,
        limit: int = 100,
    ) -> dict[str, Any]:
        """【查房态与住宿约束首选，勿查总表】直接查询当前已排房间、在住人员与入住时段、房间锁定状态、加床数，以及每位住客的必须单住(solo)/绑定同住(paired)/房型偏好，并自动列出同酒店同房号异房型预警(duplicate_room_nos)。
        - 当用户要求修改真实房号、核对某人/某房的当前安排、或发来「姓名->房号」映射表时，先调本工具定位现状，无需查询总表大字段。
        """
        deps = ctx.deps
        pid, err = _resolve_project_id(deps, "")
        if err:
            return {"error": err}
        allowed = _allowed_hotel_set(deps)
        return _cap_tool_payload(
            build_room_roster(
                deps.storage,
                pid,
                hotel_name=hotel_name,
                room_nos=room_nos,
                guest_names=guest_names,
                only_occupied=only_occupied,
                allowed_hotels=allowed if allowed else None,
                limit=limit,
            ),
            hint="请按 hotel_name / guest_names / room_nos 缩小查询范围",
        )

