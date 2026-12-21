"""LAN/Web RBAC authorization, board scoping, session resolution & /api/auth/* routes."""
from __future__ import annotations

from http import HTTPStatus
from http.cookies import SimpleCookie
import json
from typing import Any

from starlette.requests import Request
from starlette.routing import Route

from business_policy import capabilities, require as require_business, room_action_permission
from web.helpers import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SEC,
    client_ip,
    cookie_flags,
    is_loopback_client,
    json_resp,
    read_json_body,
)


def _export_access_error(account: dict[str, Any], kind: str) -> str | None:
    required = {
        "rooms": ("rooms",),
        "transfers": ("transfers",),
        "trips": ("trips",),
        "meals": ("meals",),
        "all": ("trips", "rooms", "transfers", "meals"),
    }.get(kind)
    if required is None or any(_perm_level(account, sub) == "none" for sub in required):
        return "权限不足：无权导出该板块数据"
    if account.get("allowed_hotels") and kind != "rooms":
        return "权限不足：酒店受限账号仅可导出授权酒店住宿数据"
    return None



def _check_project_access(account: dict[str, Any], task_id: str) -> str | None:
    if task_id and account.get('role') == 'admin' and not account.get('system_only'):
        return None
    allowed = account.get("allowed_projects") or []
    if not task_id or task_id not in allowed:
        return "权限不足：当前账号无权访问此项目"
    return None


def _perm_level(account: dict[str, Any], subtab: str) -> str:
    perms = account.get("permissions") or {}
    if subtab in {'master','trips','rooms','transfers','meals'}:
        own = [action for action in capabilities(account,is_admin=account.get('role') == 'admin')['actions'] if action.startswith(subtab+'.')]
        if perms.get(subtab) == 'edit' and own:
            return 'edit'
        return 'edit' if any(not action.endswith('.read') for action in own) else ('read' if own else 'none')
    if account.get('role') == 'admin' and not account.get('system_only'):
        return 'edit'
    if perms.get('master') == 'edit' and subtab in {'master','trips','rooms','transfers','meals'}:
        return 'edit'
    return str(perms.get(subtab) or "none").lower()


def _business_admin_session(sess: dict[str, Any]) -> bool:
    account = sess.get('account') or {}
    return bool(sess.get('is_admin') and not account.get('system_only') and not account.get('allowed_hotels'))


def _parse_json_arg(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {}


def authorize_lan_tool_call(
    name: str,
    arguments: dict[str, Any],
    account: dict[str, Any],
    storage: Any = None,
) -> str | None:
    """Return error message if tool call is forbidden for this LAN account, else None."""
    if name == "app_get_state":
        return None

    task_id = str(arguments.get("task_id") or "").strip()

    business_actions = {
        'app_logistics_transfer_action': 'transfers.edit',
        'app_logistics_meal_action': 'meals.edit',
        'app_save_hotels_config': 'rooms.inventory',
        'app_sync_master_live': 'master.update', 'app_resolve_backfill': 'master.update',
        'app_resolve_sync_alert': 'master.update', 'app_human_update_logistics': 'master.update',
        'app_update_guest_attendance': 'master.update', 'app_sync_trips_from_master': 'master.update',
        'app_select_flight_segment': 'master.update', 'app_refresh_cached_flight': 'master.update',
        'app_apply_flight_templates': 'master.update', 'app_approve_logistics_blue': 'master.update',
        'app_export_logistics_excel': 'exports.download',
    }
    if name == 'app_archive_logistics_guests':
        business_actions[name] = 'master.remove'
    action = business_actions.get(name)
    if name == 'app_human_update_logistics':
        kind = str(arguments.get('kind') or '')
        if kind in {'guests', 'trips'}:
            action = 'master.update' if 'master.update' in capabilities(account, is_admin=account.get('role') == 'admin')['actions'] else 'changes.propose'
        else:
            action = {'rooms':'rooms.inventory','transfers':'transfers.edit','meals':'meals.edit'}.get(kind)
        if not action:
            return '不支持的业务数据类型'
    if name == 'app_logistics_room_action':
        action = room_action_permission(str(arguments.get('action') or ''), _parse_json_arg(arguments.get('payload_json') or arguments.get('payload')))
    if action:
        try:
            require_business(account, task_id, action, is_admin=account.get('role') == 'admin')
        except PermissionError as exc:
            return str(exc)
        if name == 'app_human_update_logistics':
            return None

    if name == "app_get_logistics_board":
        err = _check_project_access(account, task_id)
        if err:
            return err
        actions = capabilities(account, is_admin=account.get('role') == 'admin')['actions']
        if not any(k+'.read' in actions for k in ('master','trips','rooms','transfers','meals')):
            return "权限不足：当前账号未开放任何保障板块"
        return None

    if name == "app_export_logistics_excel":
        err = _check_project_access(account, task_id)
        if err:
            return err
        kind = str(arguments.get("kind") or "all").strip().lower()
        # The HTTP download route applies hotel row filtering. Do not expose
        # the unfiltered tool exporter to hotel-scoped accounts.
        if account.get("allowed_hotels"):
            return "权限不足：请通过下载入口导出授权酒店数据"
        return _export_access_error(account, kind)

    if name == "app_logistics_transfer_action":
        err = _check_project_access(account, task_id)
        if err:
            return err
        return None

    if name == "app_logistics_meal_action":
        err = _check_project_access(account, task_id)
        if err:
            return err
        act = str(arguments.get("action") or "").strip().lower()
        if act == "toggle_guest_vip":
            acts = capabilities(account, is_admin=account.get("role") == "admin")["actions"]
            if "master.update" not in acts:
                return "权限不足：修改总表 VIP 标识需要总表维护权限，请通过协同变更流提交申请"
            return None
        meal_edit_actions = {
            "save_calendar_day",
            "save_presets",
            "auto_assign",
            "add_table",
            "update_table",
            "delete_table",
            "clean_empty_tables",
            "swap_tables",
            "move_guest",
            "add_external_guests",
            "delete_external_guests",
        }
        if act not in meal_edit_actions:
            return f"不支持的餐食操作：{act}"
        return None

    if name == "app_logistics_report_action":
        err = _check_project_access(account, task_id)
        if err:
            return err
        act = str(arguments.get("action") or "").strip()
        if act != "submit":
            return "权限不足：仅管理员可处理或忽略现场异动"
        # Tag reporter identity cleanly
        pl = arguments.get("payload")
        if isinstance(pl, dict):
            pl["reporter"] = str(account.get("display_name") or account.get("username") or "协作者")
        return None

    if name == "app_logistics_room_action":
        try:
            require_business(account, task_id, room_action_permission(str(arguments.get('action') or ''), _parse_json_arg(arguments.get('payload_json') or arguments.get('payload'))), is_admin=account.get('role') == 'admin')
        except PermissionError as exc:
            return str(exc)
        err = _check_project_access(account, task_id)
        if err:
            return err
        allowed_hotels = [str(x).strip() for x in (account.get("allowed_hotels") or []) if str(x).strip()]
        if allowed_hotels:
            action = str(arguments.get("action") or "").strip().lower()
            payload = _parse_json_arg(arguments.get("payload_json") or arguments.get("payload"))
            if action in ("delete_hotel", "reorder_hotels", "undo", "remove_guest_from_all"):
                return "权限不足：单酒店账号不可执行全局酒店变更或整库撤回"
            if action in ("clear_unlocked", "clear_rooms") and str(payload.get("scope") or "") in ("day_all", "all_all"):
                return "权限不足：单酒店账号仅可清空本酒店未锁定房间"
            target_hid = str(payload.get("hotel_id") or "").strip()
            if action in ("save_hotel", "rough_assign", "lock_hotel_all", "clear_unlocked", "clear_rooms", "day_close", "close_day", "reopen_day", "update_hotel_fee", "transfer_guest_hotel", "add_one_room", "repack_room_type"):
                if target_hid and target_hid not in allowed_hotels:
                    return "权限不足：无权操作该酒店的房态数据"
                if action in ("save_hotel", "transfer_guest_hotel", "close_day", "reopen_day", "clear_unlocked", "rough_assign", "add_one_room", "repack_room_type") and not target_hid:
                    return "权限不足：必须指定已授权酒店"
            if action in ("assign_guests_hotel", "assign_hotel_batch"):
                if target_hid and target_hid not in allowed_hotels:
                    return "权限不足：仅可将人员划拨至已授权酒店或退回未分店"
            if storage is not None:
                try:
                    board = storage.get_logistics_board(task_id)
                    rooms_by_id = {r.get("room_id"): r for r in (board.get("rooms") or []) if isinstance(r, dict)}
                    stays_by_id = {s.get("stay_id"): s for s in (board.get("room_stays") or []) if isinstance(s, dict)}
                    hotels_by_id = {h.get("id"): h.get("name") for h in (board.get("hotels_config") or board.get("hotels") or []) if isinstance(h, dict)}
                    if action in ("transfer_guest_hotel", "place_guest_stay", "place_guest", "assign_guests_hotel", "assign_hotel_batch"):
                        target_gids: list[str] = []
                        gid_single = str(payload.get("guest_id") or "").strip()
                        if gid_single:
                            target_gids.append(gid_single)
                        if isinstance(payload.get("guest_ids"), list):
                            target_gids.extend(str(x).strip() for x in payload["guest_ids"] if str(x).strip())
                        target_gid_set = set(target_gids)
                        if target_gid_set:
                            for st in (board.get("room_stays") or []):
                                if not isinstance(st, dict) or st.get("guest_id") not in target_gid_set:
                                    continue
                                rm = rooms_by_id.get(st.get("room_id") or "")
                                if not rm:
                                    continue
                                rm_hid = str(rm.get("hotel_id") or "")
                                if rm_hid and rm_hid not in allowed_hotels and (st.get("locked") or rm.get("locked")):
                                    hname = hotels_by_id.get(rm_hid) or rm.get("hotel_name") or "其他酒店"
                                    return f"调配受阻：该人员在「{hname}」已被锁房，请联系该酒店负责人解锁后再调入"
                    check_rids: list[str] = []
                    for rkey in ("room_id", "target_room_id", "room_a", "room_b"):
                        rv = str(payload.get(rkey) or "").strip()
                        if rv:
                            check_rids.append(rv)
                    if isinstance(payload.get("room_ids"), list):
                        check_rids.extend(str(x).strip() for x in payload["room_ids"] if str(x).strip())
                    sid_val = str(payload.get("stay_id") or "").strip()
                    if sid_val and sid_val in stays_by_id:
                        check_rids.append(str(stays_by_id[sid_val].get("room_id") or ""))
                    for crid in check_rids:
                        rm = rooms_by_id.get(crid)
                        if rm and str(rm.get("hotel_id") or "") not in allowed_hotels:
                            return "权限不足：无权操作其他酒店的房间"
                except Exception:
                    return "权限校验失败，请稍后重试"
        return None

    if name == "app_sync_master_live":
        err = _check_project_access(account, task_id)
        if err:
            return err
        if arguments.get("allow_mass_change") and account.get("allowed_hotels"):
            return "权限不足：仅全局管理员可确认大批量同步变动"
        return None

    if name == "app_resolve_backfill":
        err = _check_project_access(account, task_id)
        if err:
            return err
        if account.get("allowed_hotels"):
            return "权限不足：仅总表/全局管理员可确认回写记录"
        return None

    if name == "app_resolve_sync_alert":
        err = _check_project_access(account, task_id)
        if err:
            return err
        if 'master.update' not in capabilities(account, is_admin=account.get('role') == 'admin')['actions']:
            return "权限不足：航班信息板块当前为只读状态"
        return None

    if name == "app_archive_logistics_guests":
        err = _check_project_access(account, task_id)
        if err:
            return err
        if account.get("allowed_hotels"):
            return "权限不足：仅全局管理员可归档清理总表外人员"
        return None

    if name == "app_save_hotels_config":
        err = _check_project_access(account, task_id)
        if err:
            return err
        # Hotel managers (rooms=edit) can edit their managed hotels (rooms/types/prices/dates),
        # while adding or deleting hotels is reserved for administrators.
        if storage is not None and hasattr(storage, "get_logistics_board"):
            try:
                board_hc = storage.get_logistics_board(task_id) or {}
                existing_hotels = [
                    h for h in (board_hc.get("hotels_config") or board_hc.get("hotels") or [])
                    if isinstance(h, dict) and str(h.get("id") or "").strip()
                ]
                existing_ids = {str(h["id"]).strip() for h in existing_hotels}
                allowed_set = {str(x).strip() for x in (account.get("allowed_hotels") or []) if str(x).strip()}
                scope_ids = (existing_ids & allowed_set) if allowed_set else existing_ids

                raw_cfg = arguments.get("hotels_config")
                if isinstance(raw_cfg, str):
                    raw_cfg = json.loads(raw_cfg)
                if not isinstance(raw_cfg, list):
                    return "参数无效：缺少有效的酒店配置列表"
                submitted_ids: set[str] = set()
                for item in raw_cfg:
                    if not isinstance(item, dict):
                        continue
                    hid = str(item.get("id") or "").strip()
                    if (not hid or hid not in existing_ids) and not ('master.update' in capabilities(account, is_admin=account.get('role') == 'admin')['actions']):
                        return "权限不足：添加新酒店仅限系统管理员操作"
                    if allowed_set and hid not in allowed_set:
                        return "权限不足：无权修改非管辖酒店的配置"
                    submitted_ids.add(hid)
                if not scope_ids.issubset(submitted_ids) and 'master.remove' not in capabilities(account, is_admin=account.get('role') == 'admin')['actions']:
                    return "权限不足：删除酒店仅限系统管理员操作"
            except Exception:
                return "校验酒店配置权限失败，请重试"
        return None

    if name in (
        "app_human_update_logistics",
        "app_update_guest_attendance",
        "app_sync_trips_from_master",
        "app_sync_logistics_guests",
        "app_select_flight_segment",
        "app_refresh_cached_flight",
        "app_apply_flight_templates",
        "app_approve_logistics_blue",
    ):
        err = _check_project_access(account, task_id)
        if err:
            return err
        return None

    # Everything else (ALL AI tools, settings, local path, file picker, quick tasks, todos, playbooks, etc.)
    return f"权限不足：该操作（{name}）仅限本机管理员使用"


def _filter_logistics_board_for_account(board: dict[str, Any], account: dict[str, Any]) -> dict[str, Any]:
    allowed_hotels = [str(x).strip() for x in (account.get("allowed_hotels") or []) if str(x).strip()]
    if not allowed_hotels or not isinstance(board, dict):
        return board

    out = dict(board)
    all_hotels = [h for h in (board.get("hotels_config") or board.get("hotels") or []) if isinstance(h, dict)]
    all_rooms = [r for r in (board.get("rooms") or []) if isinstance(r, dict)]
    all_stays = [s for s in (board.get("room_stays") or []) if isinstance(s, dict)]

    hotel_name_map = {str(h.get("id") or ""): str(h.get("name") or "") for h in all_hotels if h.get("id")}
    rooms_by_id = {str(r.get("room_id") or ""): r for r in all_rooms if r.get("room_id")}

    # Track which guests have locked stays in OTHER hotels so UI can show clear conflict status
    other_locked: dict[str, str] = {}
    for st in all_stays:
        gid = str(st.get("guest_id") or "")
        rm = rooms_by_id.get(str(st.get("room_id") or ""))
        if not gid or not rm:
            continue
        rm_hid = str(rm.get("hotel_id") or "")
        if rm_hid and rm_hid not in allowed_hotels and (st.get("locked") or rm.get("locked")):
            other_locked[gid] = hotel_name_map.get(rm_hid) or str(rm.get("hotel_name") or "其他酒店")

    visible_hotels = [h for h in all_hotels if str(h.get("id") or "") in allowed_hotels]
    visible_rooms = [r for r in all_rooms if str(r.get("hotel_id") or "") in allowed_hotels]
    visible_room_ids = {str(r.get("room_id") or "") for r in visible_rooms}
    visible_stays = [s for s in all_stays if str(s.get("room_id") or "") in visible_room_ids]

    if "hotels_config" in board:
        out["hotels_config"] = visible_hotels
    if "hotels" in board:
        out["hotels"] = visible_hotels
    out["rooms"] = visible_rooms
    out["room_stays"] = visible_stays
    out["all_hotel_names"] = hotel_name_map
    out["other_hotel_locked_guests"] = other_locked
    out["restricted_hotel_ids"] = allowed_hotels
    if isinstance(board.get("master_reconcile"), dict):
        out["master_reconcile"] = {**board["master_reconcile"], "orphan_guests": [], "has_mismatch": False}

    for cf_key in ("hotel_cap_conflicts", "hotel_capacity_conflicts"):
        if isinstance(board.get(cf_key), list):
            out[cf_key] = [
                c for c in board[cf_key]
                if isinstance(c, dict) and str(c.get("hotel_id") or "") in allowed_hotels
            ]
    if isinstance(board.get("stay_conflicts"), list):
        out["stay_conflicts"] = [
            c for c in board["stay_conflicts"]
            if isinstance(c, dict) and (
                str(c.get("hotel_id") or "") in allowed_hotels
                or str(c.get("room_id") or "") in visible_room_ids
            )
        ]
    if isinstance(board.get("cancelled_occupied"), list):
        vis_hnames = {str(h.get("name") or "").strip() for h in visible_hotels if h.get("name")}
        filtered_co = []
        for item in board["cancelled_occupied"]:
            if not isinstance(item, dict):
                continue
            r_list = [
                r for r in (item.get("rooms") or [])
                if any(hn and str(r).startswith(hn) for hn in vis_hnames)
            ]
            t_list = list(item.get("transfers") or [])
            if r_list or t_list:
                filtered_co.append({**item, "rooms": r_list, "transfers": t_list})
        out["cancelled_occupied"] = filtered_co
    return out


def filter_lan_tool_result(
    name: str,
    result: dict[str, Any],
    account: dict[str, Any],
) -> dict[str, Any]:
    """Strip unauthorized projects, admin configs, and unauthorized hotel details."""
    sc = result.get("structuredContent")
    if not isinstance(sc, dict):
        return result

    if name == "app_get_state":
        allowed_projects = set(account.get("allowed_projects") or [])
        tasks_out = []
        for t in (sc.get("tasks") or []):
            if not isinstance(t, dict):
                continue
            if t.get("task_mode") == "dedicated" and not t.get("archived") and t.get("id") in allowed_projects:
                san = dict(t)
                san.pop("doorbell_cmd", None)
                san.pop("workspace_dir", None)
                tasks_out.append(san)
        filtered_sc = {
            "tasks": tasks_out,
            "playbooks": [],
            "templates": [],
            "prompt_optimizer": {},
            "distill_instruction": "",
            "quick_runner_online": False,
            "quick_runner_batch": {"count": 0, "max": 0, "rotated_count": 0},
            "due_reminders": [],
            "engine_mode": "agy",
            "data_dir": "",
        }
        return {**result, "structuredContent": filtered_sc}

    if "logistics_board" in sc and isinstance(sc.get("logistics_board"), dict):
        new_sc = dict(sc)
        new_sc["logistics_board"] = _filter_logistics_board_for_account(sc["logistics_board"], account)
        return {**result, "structuredContent": new_sc}

    return result




def resolve_session(bridge: Any, request: Request) -> dict[str, Any]:
    is_local = is_loopback_client(request)
    raw_cookie = request.headers.get("cookie", "")
    if raw_cookie and bridge.storage is not None:
        c = SimpleCookie()
        try:
            c.load(raw_cookie)
        except Exception:
            pass
        morsel = c.get(SESSION_COOKIE_NAME)
        if morsel and morsel.value:
            aid = bridge._verify_session_token(morsel.value)
            if aid:
                acc = bridge.storage.get_lan_account_by_id(aid)
                if acc is not None:
                    is_prev = bool(bridge._is_preview_session(morsel.value)) if hasattr(bridge, "_is_preview_session") else False
                    return {
                        "authenticated": True,
                        "is_local": is_local and not bridge.server_mode,
                        "is_admin": str(acc.get("role") or "") == "admin",
                        "account": acc,
                        "is_preview": is_prev,
                    }
    if is_local and not bridge.server_mode:
        return {
            "authenticated": True,
            "is_local": True,
            "is_admin": True,
            "account": None,
            "is_preview": False,
        }
    return {
        "authenticated": False,
        "is_local": False,
        "is_admin": False,
        "account": None,
        "is_preview": False,
    }


def auth_routes(bridge: Any) -> list[Route]:
    async def auth_me(request: Request):
        sess = resolve_session(bridge, request)
        return json_resp(bridge, {
            "ok": True,
            "authenticated": sess["authenticated"],
            "is_local": sess["is_local"],
            "server_mode": bridge.server_mode,
            "is_admin": sess["is_admin"],
            "lan_enabled": bridge.is_lan_enabled(),
            "lan_urls": bridge.get_lan_urls() if sess["is_local"] else [],
            "port": bridge.port,
            "account": sess["account"],
            "preview_mode": bool(sess.get("is_preview") or (sess["is_local"] and sess.get("account"))),
            "capabilities": capabilities(sess.get("account") or {}, is_admin=sess["is_admin"]) if sess["authenticated"] else {},
        })

    async def auth_login(request: Request):
        ip = client_ip(bridge, request)
        if not bridge._allow_login(ip):
            return json_resp(
                bridge,
                {"error": "尝试过于频繁，请五分钟后重试"},
                status=HTTPStatus.TOO_MANY_REQUESTS,
                extra_headers={"Retry-After": "300"},
            )
        req = await read_json_body(request)
        if req is None or bridge.storage is None:
            return json_resp(bridge, {"ok": False, "error": "登录请求无效"}, status=HTTPStatus.BAD_REQUEST)
        if not bridge.server_mode and not is_loopback_client(request) and not bridge.is_lan_enabled():
            return json_resp(bridge, {"ok": False, "error": "局域网共享已关闭"}, status=HTTPStatus.FORBIDDEN)
        uname = str(req.get("username") or "").strip()
        pw = str(req.get("password") or "")
        acc = bridge.storage.verify_lan_account(uname, pw)
        if not acc:
            bridge._record_audit(action="auth.login", status="denied", actor_name=uname, ip=ip, detail={"username": uname})
            return json_resp(bridge, {"ok": False, "error": "账号或密码错误，或账号已停用"}, status=HTTPStatus.UNAUTHORIZED)
        tok = bridge._sign_session(acc["id"], is_preview=False)
        bridge._record_audit(
            action="auth.login",
            status="ok",
            actor_id=str(acc.get("id") or ""),
            actor_name=str(acc.get("username") or uname),
            role=str(acc.get("role") or ""),
            ip=ip,
        )
        cookie_hdr = f"{SESSION_COOKIE_NAME}={tok}; {cookie_flags(bridge, request)}; Max-Age={SESSION_TTL_SEC}"
        return json_resp(bridge, {"ok": True, "account": acc}, status=200, extra_headers={"Set-Cookie": cookie_hdr})

    async def auth_preview(request: Request):
        sess_prev = resolve_session(bridge, request)
        if (not sess_prev["is_admin"]) or bridge.storage is None:
            return json_resp(bridge, {"ok": False, "error": "仅管理员可预览协作者视图"}, status=HTTPStatus.FORBIDDEN)
        req = await read_json_body(request) or {}
        aid = str(req.get("account_id") or "").strip()
        acc = bridge.storage.get_lan_account_by_id(aid)
        if not acc:
            return json_resp(bridge, {"ok": False, "error": "账号不存在或已停用"}, status=HTTPStatus.NOT_FOUND)
        tok = bridge._sign_session(acc["id"], is_preview=True)
        cookie_hdr = f"{SESSION_COOKIE_NAME}={tok}; {cookie_flags(bridge, request)}; Max-Age={SESSION_TTL_SEC}"
        bridge._record_audit(
            action="auth.preview",
            status="ok",
            actor_name=str((sess_prev.get("account") or {}).get("username") or "admin"),
            role="admin",
            ip=client_ip(bridge, request),
            detail={"target_account_id": acc["id"], "target_username": acc.get("username")},
        )
        return json_resp(bridge, {"ok": True, "account": acc, "preview_mode": True}, status=200, extra_headers={"Set-Cookie": cookie_hdr})

    async def auth_logout(request: Request):
        sess_lo = resolve_session(bridge, request)
        c = SimpleCookie()
        try:
            c.load(request.headers.get("cookie", ""))
            if SESSION_COOKIE_NAME in c:
                bridge._revoke_session(c[SESSION_COOKIE_NAME].value)
        except Exception:
            pass
        bridge._record_audit(
            action="auth.logout",
            status="ok",
            actor_name=str((sess_lo.get("account") or {}).get("username") or ""),
            role="admin" if sess_lo.get("is_admin") else "collaborator",
            ip=client_ip(bridge, request),
        )
        cookie_hdr = f"{SESSION_COOKIE_NAME}=; {cookie_flags(bridge, request)}; Max-Age=0"
        return json_resp(bridge, {"ok": True}, status=200, extra_headers={"Set-Cookie": cookie_hdr})

    return [
        Route("/api/auth/me", auth_me, methods=["GET"]),
        Route("/api/auth/login", auth_login, methods=["POST"]),
        Route("/api/auth/preview", auth_preview, methods=["POST"]),
        Route("/api/auth/logout", auth_logout, methods=["POST"]),
    ]
