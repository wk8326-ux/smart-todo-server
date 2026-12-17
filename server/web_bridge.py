"""Local & optional LAN HTTP bridge serving dist/app.html with granular RBAC.

- Localhost (127.0.0.1) is local admin by default (no login needed).
- When LAN sharing is enabled in Settings, binds 0.0.0.0 and requires a signed
  collaborator session cookie for non-loopback clients.
- Enforces hard backend RBAC on /api/tool and /api/download/*: blocks all AI
  entry points, local OS/file tools, unauthorized projects, read-only subtabs,
  and unauthorized hotels while preserving unassigned-pool & cross-hotel
  conflict coordination.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import inspect
import io
import json
import logging
import os
import re
from collections import deque
import mimetypes
import secrets
import shutil
import socket
import tempfile
import threading
import time
import webbrowser
import zipfile
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, quote, urlencode, urlparse

from cloud_files import MAX_FILE_BYTES, clean_name, validate_file, save_table, project_dir, resolve_download, project_archive, project_archive_file
from store.agent_jobs import AgentJobStore
from store.audit_log import AuditLogStore
from store.chat_store import ChatStore, VALID_MODULES as CHAT_VALID_MODULES
from store.net_guard import NoRedirectHandler, read_bounded, validate_outbound_url
from domains.dashboard_stats import build_project_dashboard
from domains.module_specs import MODULE_SPECS, PEER_MODULES, build_module_sheet_rows, get_module_spec
from store.session_store import SessionRevocationStore
from agent_runtime import WorkdeskAgentDeps, build_chat_attachment_prompt_context, run_workdesk_agent_sync, stream_workdesk_agent, resolve_agent_llm_config
from business_service import BusinessService
from business_policy import capabilities, require as require_business, room_action_permission
from business_policy import dashboard_modules, dashboard_layout
from domains.dashboard_details import scope_dashboard_board, filter_dashboard_payload

APP_VERSION = "v2.0.0"
DEFAULT_MAX_UPLOADS_MB = 512
MAX_CONCURRENT_REQUESTS = 24
SERVER_MODE_BLOCKED_TOOLS = frozenset({
    "app_open_local_path",
    "app_test_reminder_toast",
    "app_open_external_url",
    "app_open_local_web",
    "app_pick_project_files",
    "app_open_gemini_terminal",
    "app_run_gemini_task",
    "app_spawn_ai_discussion",
    "app_ring_doorbell",
    "app_ring_quick_runner",
    "app_cancel_running",
    "app_scan_workspace_tables",
    "app_dispatch_logistics_note",
    "app_clean_dirty_trips_with_agy",
    "logistics_import_trips",
})
AUDIT_SKIP_READ_TOOLS = frozenset({
    "app_get_state",
    "app_get_logistics_board",
    "app_get_lan_access_config",
    "app_preview_rename_template",
})
DEFAULT_WEB_PORT = 28765
SESSION_COOKIE_NAME = "zywoo_lan_session"
SESSION_TTL_SEC = 7 * 24 * 3600
MAX_JSON_BYTES = 2 * 1024 * 1024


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


def get_lan_ipv4_addresses() -> list[str]:
    """Return non-loopback local IPv4 addresses for LAN sharing display."""
    ips: list[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                ips.append(ip)
        finally:
            s.close()
    except Exception:
        pass
    try:
        host = socket.gethostname()
        for info in socket.getaddrinfo(host, None, socket.AF_INET):
            ip = str(info[4][0])
            if ip and not ip.startswith("127.") and not ip.startswith("169.254.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips


def serialize_tool_result(res: Any) -> dict[str, Any]:
    """Convert an MCP CallToolResult (or plain dict) into JSON-serializable tool payload."""
    if isinstance(res, dict):
        return {
            "isError": bool(res.get("isError", False)),
            "content": res.get("content") or [],
            "structuredContent": res.get("structuredContent"),
        }
    is_err = bool(getattr(res, "isError", False))
    raw_content = getattr(res, "content", None) or []
    content_out: list[dict[str, Any]] = []
    for item in raw_content:
        if isinstance(item, dict):
            content_out.append(item)
        else:
            content_out.append({
                "type": str(getattr(item, "type", "text") or "text"),
                "text": str(getattr(item, "text", "") or ""),
            })
    structured = getattr(res, "structuredContent", None)
    return {
        "isError": is_err,
        "content": content_out,
        "structuredContent": structured,
    }


def invoke_registered_tool(
    tool_registry: dict[str, Callable[..., Any]],
    name: str,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Invoke a registered tool function safely by name and return serialized CallToolResult."""
    fn = tool_registry.get(name)
    if fn is None:
        return {
            "isError": True,
            "content": [{"type": "text", "text": f"未知工具：{name}"}],
            "structuredContent": None,
        }
    args = arguments if isinstance(arguments, dict) else {}
    try:
        sig = inspect.signature(fn)
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        call_kwargs = dict(args) if has_varkw else {k: v for k, v in args.items() if k in sig.parameters}
        res = fn(**call_kwargs)
        if inspect.isawaitable(res):
            res = asyncio.run(res)
        return serialize_tool_result(res)
    except (ValueError, KeyError, FileNotFoundError, PermissionError) as exc:
        return {
            "isError": True,
            "content": [{"type": "text", "text": str(exc)}],
            "structuredContent": None,
        }
    except Exception:
        logging.getLogger("workdesk.web_bridge").exception("Unhandled error in tool %s", name)
        return {
            "isError": True,
            "content": [{"type": "text", "text": "服务内部错误，请稍后重试或查看服务端日志"}],
            "structuredContent": None,
        }


def _err_payload(msg: str) -> dict[str, Any]:
    return {
        "isError": True,
        "content": [{"type": "text", "text": msg}],
        "structuredContent": None,
    }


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
                    if action == "transfer_guest_hotel":
                        gid = str(payload.get("guest_id") or "").strip()
                        if gid:
                            for st in (board.get("room_stays") or []):
                                if not isinstance(st, dict) or st.get("guest_id") != gid:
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


class _ExclusiveThreadingHTTPServer(ThreadingHTTPServer):
    """Prevent Windows SO_REUSEADDR silent port-collision with already-bound processes."""

    allow_reuse_address = os.name != "nt"
    daemon_threads = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._max_slots = MAX_CONCURRENT_REQUESTS
        self._slots = threading.BoundedSemaphore(self._max_slots)
        self._active_lock = threading.Lock()
        self.active_requests = 0
        super().__init__(*args, **kwargs)

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(30)
        return sock, address

    def process_request(self, request, client_address) -> None:
        if not self._slots.acquire(blocking=False):
            try:
                body = '{"error":"服务器当前繁忙，请稍后重试"}'.encode('utf-8')
                hdr = (
                    "HTTP/1.1 503 Service Unavailable\r\n"
                    "Content-Type: application/json; charset=utf-8\r\n"
                    "Retry-After: 2\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode('ascii')
                request.sendall(hdr + body)
            except Exception:
                pass
            self.shutdown_request(request)
            return
        with self._active_lock:
            self.active_requests += 1
        try:
            super().process_request(request, client_address)
        except Exception:
            with self._active_lock:
                self.active_requests = max(0, self.active_requests - 1)
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._active_lock:
                self.active_requests = max(0, self.active_requests - 1)
            self._slots.release()

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        super().server_bind()


class LocalWebBridge:
    """Thread-safe local & optional LAN HTTP server with RBAC enforcement."""

    def __init__(
        self,
        html_path: Path,
        tool_registry: dict[str, Callable[..., Any]],
        *,
        storage: Any = None,
        data_dir: Path | None = None,
        preferred_port: int = DEFAULT_WEB_PORT,
    ) -> None:
        self.html_path = Path(html_path)
        self.tool_registry = tool_registry
        self.storage = storage
        self.data_dir = Path(data_dir) if data_dir else None
        self.preferred_port = int(preferred_port)
        self.server_mode = os.environ.get("WORKDESK_SERVER_MODE", "").strip() == "1"
        self._lock = threading.Lock()
        self._upload_slots = threading.BoundedSemaphore(2)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._port: int = 0
        self._bind_host: str = "127.0.0.1"
        self._secret_key: bytes = self._load_or_create_secret()
        self._session_store: SessionRevocationStore | None = None
        if self.data_dir is not None:
            try:
                self._session_store = SessionRevocationStore(self.data_dir / "sessions.db")
            except Exception:
                logging.getLogger("workdesk.web_bridge").exception("Failed to initialize sessions.db; falling back to memory")
                self._session_store = None
        if self.server_mode and self._session_store is None:
            # Without durable revocation storage, rotate secret so logged-out tokens never revive.
            self._secret_key = hmac.new(self._secret_key, secrets.token_bytes(32), hashlib.sha256).digest()
        self._started_at = time.time()
        self._audit_log: AuditLogStore | None = None
        self._agent_jobs: AgentJobStore | None = None
        self._chat_store: ChatStore | None = None
        self._chat_slots = threading.BoundedSemaphore(4)
        self._agent_model_override: Any = None
        if self.data_dir is not None:
            try:
                self._audit_log = AuditLogStore(self.data_dir / "audit.db")
            except Exception:
                logging.getLogger("workdesk.web_bridge").exception("Failed to initialize audit.db")
                self._audit_log = None
            try:
                self._agent_jobs = AgentJobStore(self.data_dir / "agent_jobs.db")
            except Exception:
                logging.getLogger("workdesk.web_bridge").exception("Failed to initialize agent_jobs.db")
                self._agent_jobs = None
            try:
                self._chat_store = ChatStore(self.data_dir / "chat.db")
            except Exception:
                logging.getLogger("workdesk.web_bridge").exception("Failed to initialize chat.db")
                self._chat_store = None
        self._login_lock = threading.Lock()
        self._login_attempts: dict[str, deque] = {}
        self._global_login_attempts: deque = deque()
        self._revoked_sessions: dict[str, int] = {}

    def _record_audit(self, **kwargs: Any) -> None:
        if self._audit_log is None:
            return
        try:
            self._audit_log.record(**kwargs)
        except Exception:
            logging.getLogger("workdesk.web_bridge").exception("Failed to write audit log")

    def _collect_metrics(self) -> dict[str, Any]:
        disk_free_mb = 0.0
        disk_total_mb = 0.0
        uploads_mb = 0.0
        target_dir = self.data_dir if self.data_dir and self.data_dir.exists() else Path.cwd()
        try:
            du = shutil.disk_usage(target_dir)
            disk_free_mb = round(du.free / (1024 * 1024), 1)
            disk_total_mb = round(du.total / (1024 * 1024), 1)
        except OSError:
            pass
        if self.data_dir is not None:
            up_dir = self.data_dir / "uploads"
            if up_dir.exists():
                total_b = 0
                for p in up_dir.rglob("*"):
                    if p.is_file():
                        try:
                            total_b += p.stat().st_size
                        except OSError:
                            pass
                uploads_mb = round(total_b / (1024 * 1024), 2)
        ai_today_tokens = 0
        ai_today_calls = 0
        if self._chat_store is not None:
            try:
                us = self._chat_store.get_token_usage_summary(recent_limit=1)
                ai_today_tokens = int((us.get("totals") or {}).get("today_tokens") or 0)
                ai_today_calls = int((us.get("totals") or {}).get("today_calls") or 0)
            except Exception:
                pass
        return {
            "ok": True,
            "version": APP_VERSION,
            "server_mode": self.server_mode,
            "uptime_sec": int(max(0, time.time() - self._started_at)),
            "active_requests": int(getattr(self._httpd, "active_requests", 0) if self._httpd else 0),
            "max_requests": MAX_CONCURRENT_REQUESTS,
            "disk_free_mb": disk_free_mb,
            "disk_total_mb": disk_total_mb,
            "uploads_mb": uploads_mb,
            "audit_events": self._audit_log.count() if self._audit_log else 0,
            "agent_jobs_queued": self._agent_jobs.count_by_status("queued") if self._agent_jobs else 0,
            "ai_today_tokens": ai_today_tokens,
            "ai_today_calls": ai_today_calls,
        }

    @staticmethod
    def _session_ai_access(sess: dict[str, Any]) -> str:
        if sess.get("is_admin"):
            return "propose"
        acc = sess.get("account") or {}
        val = str(acc.get("ai_access") or "read").strip().lower()
        return val if val in {"none", "read", "propose"} else "read"

    def _build_agent_deps(
        self,
        sess: dict[str, Any],
        thr: dict[str, Any],
        *,
        current_attachments: list[dict[str, Any]] | None = None,
    ) -> WorkdeskAgentDeps:
        owner_id, owner_name = self._session_owner(sess)
        return WorkdeskAgentDeps(
            storage=self.storage,
            chat_store=self._chat_store,
            account_id=owner_id,
            username=owner_name,
            is_admin=bool(sess.get("is_admin")),
            account=dict(sess.get("account") or {}),
            project_id=str(thr.get("project_id") or "") if thr.get("scope") == "project" else "",
            thread_id=str(thr.get("thread_id") or ""),
            ai_access=self._session_ai_access(sess),
            thread_attachments=list(current_attachments or []),
        )

    @staticmethod
    def _session_owner(sess: dict[str, Any]) -> tuple[str, str]:
        acc = sess.get("account")
        if isinstance(acc, dict) and acc.get("id"):
            return str(acc["id"]), str(acc.get("display_name") or acc.get("username") or "user")
        return "__local_admin__", "管理员"

    def _get_chat_runtime_config(self) -> dict[str, Any]:
        from agent_runtime import resolve_agent_llm_candidates
        cfg = resolve_agent_llm_candidates(self.storage)
        primary = cfg.get("primary") or cfg
        fallback = cfg.get("fallback") or {}
        models: list[str] = []
        model_options: list[dict[str, str]] = []
        has_fb = bool(fallback.get("configured"))
        p_main = str(primary.get("main_model") or cfg.get("main_model") or "gpt-4o-mini").strip()
        p_fast = str(primary.get("fast_model") or "").strip()
        for m in list(dict.fromkeys([x for x in (p_main, p_fast) if x])):
            val = f"primary::{m}" if has_fb else m
            models.append(val)
            model_options.append({"value": val, "label": f"主 · {m}" if has_fb else m, "slot": "primary"})
        if has_fb:
            fb_main = str(fallback.get("main_model") or "").strip()
            fb_fast = str(fallback.get("fast_model") or "").strip()
            for m in list(dict.fromkeys([x for x in (fb_main, fb_fast) if x])):
                val = f"fallback::{m}"
                models.append(val)
                model_options.append({"value": val, "label": f"备 · {m}", "slot": "fallback"})
        default_val = models[0] if models else p_main
        return {
            "base_url": cfg['base_url'],
            "api_key": cfg['api_key'],
            "api_configured": cfg['configured'],
            "default_model": default_val,
            "models": models,
            "model_options": model_options,
        }

    def _build_project_context(self, project_id: str, sess: dict[str, Any]) -> str:
        if not project_id or self.storage is None:
            return ""
        try:
            state_obj = self.storage.get_full_state() if hasattr(self.storage, "get_full_state") else {}
        except Exception:
            state_obj = {}
        tasks = state_obj.get("tasks") or []
        proj = next((t for t in tasks if isinstance(t, dict) and t.get("id") == project_id), None)
        if not proj:
            return ""
        parts = [
            f"当前项目：{proj.get('title', project_id)}",
        ]
        if proj.get("start_at") or proj.get("due_at"):
            parts.append(f"周期：{proj.get('start_at', '')} ~ {proj.get('due_at', '')}")
        if proj.get("ai_summary"):
            parts.append(f"最新项目摘要：{str(proj.get('ai_summary'))[:500]}")
        pbs = [x for x in (state_obj.get("playbooks") or []) if isinstance(x, dict)]
        pb_id = proj.get("playbook_id")
        if pb_id:
            pb = next((x for x in pbs if x.get("id") == pb_id), None)
            if pb:
                parts.append(f"绑定技能/规范：{pb.get('name', '')}；护栏：{str(pb.get('guardrail', ''))[:300]}")
        if pbs:
            pb_titles = "；".join(f"{i + 1}.{x.get('name') or x.get('id')}" for i, x in enumerate(pbs[:12]))
            parts.append(f"可用技能库（共 {len(pbs)} 条，遇对应场景可用 search_project_rules 按标题一次读取完整 SOP 与示例）：{pb_titles}")
        else:
            parts.append("可用技能库：0 条（当前无自定义技能，禁止调用 search_project_rules 空搜）")
        linked = proj.get("linked_tables") or []
        if linked:
            master_names: list[str] = []
            ref_descs: list[str] = []
            for x in linked[:10]:
                if not isinstance(x, dict):
                    continue
                nm = str(x.get("name") or x.get("path") or "").strip()
                if not nm:
                    continue
                role_x = str(x.get("role") or "").strip().lower()
                usage_x = str(x.get("usage") or "").strip()[:80]
                if role_x == "master":
                    master_names.append(nm)
                else:
                    ref_descs.append(f"{nm}（用途：{usage_x}）" if usage_x else nm)
            if master_names:
                parts.append(f"关联汇总主表：{', '.join(master_names)}")
            if ref_descs:
                parts.append(
                    f"关联参考表（可用 search_reference_tables 脱敏检索）：{'；'.join(ref_descs)}"
                )
        if hasattr(self.storage, "get_logistics_board"):
            try:
                board = self.storage.get_logistics_board(project_id)
                counts = (board or {}).get("counts") or {}
                if counts:
                    parts.append(
                        "实时保障统计："
                        f"总人数 {counts.get('total', 0)}，"
                        f"缺航班 {counts.get('missing_trip', 0)}，"
                        f"待分房 {counts.get('unassigned_room', 0)}，"
                        f"冲突 {counts.get('conflicts', 0)}"
                    )
                trips_list = (board or {}).get("trips") or []
                if trips_list:
                    from collections import Counter as _TripCounter
                    arr_c: _TripCounter[tuple[str, str, str]] = _TripCounter()
                    dep_c: _TripCounter[tuple[str, str, str]] = _TripCounter()
                    for tr in trips_list:
                        if not isinstance(tr, dict):
                            continue
                        fno = str(tr.get("transport_no") or "").strip()
                        if not fno or fno in {"待定", "-", "无"}:
                            continue
                        key = (str(tr.get("trip_date") or "").strip(), fno, str(tr.get("eta") or "").strip())
                        if str(tr.get("direction") or "") == "departure":
                            dep_c[key] += 1
                        else:
                            arr_c[key] += 1
                    arr_top = "、".join(f"{d} {f}({t or '时间待定'},{n}人)" for (d, f, t), n in arr_c.most_common(3) if n >= 2)
                    dep_top = "、".join(f"{d} {f}({t or '时间待定'},{n}人)" for (d, f, t), n in dep_c.most_common(3) if n >= 2)
                    if arr_top or dep_top:
                        parts.append(
                            f"高频/大部队航班速查（随大部队改签可直接引用，无需另调 get_module_summary）："
                            f"{'去程 ' + arr_top if arr_top else ''}{'；' if arr_top and dep_top else ''}{'返程 ' + dep_top if dep_top else ''}"
                        )
            except Exception:
                pass
        if _business_admin_session(sess):
            parts.append(
                "当前用户权限：管理员（汇总表为最高权威源，5 模块全权可读写；"
                "核实人员信息无歧义后可调用 upsert_master_guest_tool 直写汇总表并自动广播变更知会；"
                "若汇总表与参考表均查不到或有歧义，必须先请示确认再写入）"
            )
            parts.append("模块提示词规范：" + get_module_spec("master")["system_prompt"])
        else:
            acc = sess.get("account") or {}
            edit_mods = [m for m in PEER_MODULES if _perm_level(acc, m) == "edit"]
            read_mods = [m for m in PEER_MODULES if _perm_level(acc, m) == "read"]
            parts.append(
                f"当前用户权限：可编辑模块={', '.join(edit_mods) or '无'}；只读模块={', '.join(read_mods) or '无'}。"
                "涉及汇总表或跨模块调整时请提交协同建议，不得越权改写。"
            )
            primary_mod = edit_mods[0] if edit_mods else (read_mods[0] if read_mods else "master")
            parts.append("主责模块系统提示词：" + get_module_spec(primary_mod)["system_prompt"])
        return "\n".join(parts)

    def _call_chat_llm(
        self,
        *,
        messages: list[dict[str, str]],
        model: str,
        effort: str,
    ) -> tuple[str | None, str]:
        rt = self._get_chat_runtime_config()
        if not rt["api_configured"]:
            return None, "not_configured"
        if not self._chat_slots.acquire(blocking=False):
            return None, "busy"
        try:
            import ssl
            import urllib.request
            import urllib.error
            try:
                import certifi
                ssl_ctx = ssl.create_default_context(cafile=certifi.where())
            except Exception:
                ssl_ctx = ssl.create_default_context()
            raw_url = rt["base_url"].rstrip("/")
            if raw_url.endswith("/chat/completions"):
                endpoint = raw_url
            elif raw_url.endswith("/v1"):
                endpoint = f"{raw_url}/chat/completions"
            else:
                endpoint = f"{raw_url}/v1/chat/completions"
            validate_outbound_url(endpoint, allow_http=not self.server_mode, label="对话模型接口")
            temp = 0.2 if effort == "fast" else (0.7 if effort == "deep" else 0.4)
            body = json.dumps(
                {
                    "model": model or rt["default_model"],
                    "messages": messages,
                    "temperature": temp,
                },
                ensure_ascii=False,
            ).encode("utf-8")
            req = urllib.request.Request(
                endpoint,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {rt['api_key']}",
                },
                method="POST",
            )
            opener = urllib.request.build_opener(NoRedirectHandler(), urllib.request.HTTPSHandler(context=ssl_ctx))
            with opener.open(req, timeout=45) as resp:
                data = json.loads(read_bounded(resp, max_bytes=2 * 1024 * 1024).decode("utf-8", errors="replace"))
            choices = data.get("choices") or []
            if choices and isinstance(choices[0], dict):
                msg = choices[0].get("message") or {}
                txt = str(msg.get("content") or "").strip()
                if txt:
                    return txt, "ok"
            return None, "empty_response"
        except Exception as exc:
            logging.getLogger("workdesk.web_bridge").warning("Chat LLM call failed: %s", exc)
            return None, "upstream_error"
        finally:
            self._chat_slots.release()

    def _get_agent_token(self) -> str:
        env_tok = os.environ.get("WORKDESK_AGENT_TOKEN", "").strip()
        if env_tok:
            return env_tok
        if self.data_dir is not None:
            tok_path = self.data_dir / ".agent_token"
            try:
                if tok_path.exists():
                    raw = tok_path.read_text(encoding="utf-8").strip()
                    if len(raw) >= 16:
                        return raw
                self.data_dir.mkdir(parents=True, exist_ok=True)
                new_tok = secrets.token_hex(24)
                tok_path.write_text(new_tok, encoding="utf-8")
                try:
                    os.chmod(tok_path, 0o600)
                except OSError:
                    pass
                return new_tok
            except Exception:
                pass
        return ""

    def _verify_agent_bearer(self, auth_header: str) -> bool:
        hdr = str(auth_header or "").strip()
        if not hdr.lower().startswith("bearer "):
            return False
        presented = hdr[7:].strip()
        expected = self._get_agent_token()
        return bool(presented and expected and hmac.compare_digest(presented, expected))

    def _uploads_used_bytes(self) -> int:
        if self.data_dir is None:
            return 0
        total = 0
        for sub in ("uploads", "projects", "inbox", "templates"):
            d = self.data_dir / sub
            if not d.exists():
                continue
            for p in d.rglob("*"):
                if p.is_file():
                    try:
                        total += p.stat().st_size
                    except OSError:
                        pass
        return total

    def _cleanup_expired_staged_uploads(self, max_age_days: int | None = None) -> dict[str, int]:
        if max_age_days is None:
            try:
                max_age_days = max(1, int(os.environ.get("WORKDESK_STAGE_TTL_DAYS", "14")))
            except ValueError:
                max_age_days = 14
        cutoff = time.time() - max_age_days * 86400
        dirs: list[Path] = []
        if self.storage is not None and getattr(self.storage, "staging_dir", None):
            dirs.append(Path(self.storage.staging_dir))
        if self.data_dir is not None:
            dirs.append(self.data_dir / "uploads" / "staged")
        seen: set[Path] = set()
        removed_files = 0
        freed_bytes = 0
        for d in dirs:
            try:
                rd = d.resolve()
            except OSError:
                continue
            if rd in seen or not rd.exists() or not rd.is_dir():
                continue
            seen.add(rd)
            for f in rd.rglob("*"):
                if not f.is_file():
                    continue
                try:
                    st = f.stat()
                    if st.st_mtime < cutoff:
                        sz = st.st_size
                        f.unlink()
                        removed_files += 1
                        freed_bytes += sz
                except OSError:
                    pass
        return {"removed_files": removed_files, "freed_bytes": freed_bytes, "max_age_days": max_age_days}

    def _allow_chat(self, owner_id: str, *, window_sec: int = 60, max_per_user: int = 30) -> bool:
        now = time.monotonic()
        with self._login_lock:
            buckets = getattr(self, "_chat_rate_buckets", None)
            if buckets is None:
                buckets = {}
                self._chat_rate_buckets = buckets
            q = buckets.setdefault(owner_id or "anon", deque())
            while q and now - q[0] >= window_sec:
                q.popleft()
            if len(q) >= max_per_user:
                return False
            q.append(now)
            return True

    def _allow_login(self, ip: str) -> bool:
        if self._session_store is not None:
            return self._session_store.record_and_allow_login(ip, window_sec=300, max_per_ip=10, max_global=100)
        now = time.monotonic()
        with self._login_lock:
            self._login_attempts = {k: v for k, v in self._login_attempts.items() if v and now - v[-1] < 300}
            q = self._login_attempts.setdefault(ip, deque())
            for bucket in (q, self._global_login_attempts):
                while bucket and now - bucket[0] >= 300:
                    bucket.popleft()
            if len(q) >= 10 or len(self._global_login_attempts) >= 100:
                return False
            q.append(now)
            self._global_login_attempts.append(now)
            return True

    def _session_key(self, account_id: str) -> bytes:
        if self.storage is None:
            return self._secret_key
        cfg = self.storage.get_lan_access_config(include_hashes=True)
        credential = next((a.get("password_hash", "") for a in cfg.get("accounts", []) if a.get("id") == account_id), "")
        return hmac.new(self._secret_key, str(credential).encode(), hashlib.sha256).digest()

    def _revoke_session(self, token: str) -> None:
        if self._verify_session_token(token):
            token_hash = hashlib.sha256(token.encode()).hexdigest()
            exp = int(token.split(".")[1])
            if self._session_store is not None:
                self._session_store.revoke(token_hash, exp)
                return
            with self._login_lock:
                now = int(time.time())
                self._revoked_sessions = {k: e for k, e in self._revoked_sessions.items() if e >= now}
                # Rotate the shared secret on overflow instead of forgetting live revocations.
                if len(self._revoked_sessions) >= 4096:
                    self._secret_key = secrets.token_bytes(32)
                    self._revoked_sessions.clear()
                self._revoked_sessions[token_hash] = exp

    def _load_or_create_secret(self) -> bytes:
        if self.data_dir is not None:
            secret_path = self.data_dir / ".lan_secret"
            try:
                if secret_path.exists():
                    raw = secret_path.read_text(encoding="utf-8").strip()
                    if len(raw) >= 32:
                        return raw.encode("utf-8")
                self.data_dir.mkdir(parents=True, exist_ok=True)
                new_sec = secrets.token_hex(32)
                secret_path.write_text(new_sec, encoding="utf-8")
                try:
                    os.chmod(secret_path, 0o600)
                except OSError:
                    pass
                return new_sec.encode("utf-8")
            except Exception:
                pass
        return secrets.token_hex(32).encode("utf-8")

    def _sign_session(self, account_id: str) -> str:
        exp = int(time.time()) + SESSION_TTL_SEC
        payload = f"{account_id}.{exp}.{secrets.token_hex(16)}"
        sig = hmac.new(self._session_key(account_id), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{payload}.{sig}"

    def _verify_session_token(self, token: str) -> str | None:
        try:
            parts = str(token or "").split(".")
            if len(parts) != 4:
                return None
            account_id, exp_s, nonce, sig = parts
            token_hash = hashlib.sha256(token.encode()).hexdigest()
            if self._session_store is not None:
                if self._session_store.is_revoked(token_hash):
                    return None
            elif token_hash in self._revoked_sessions:
                return None
            if int(exp_s) < int(time.time()):
                return None
            payload = f"{account_id}.{exp_s}.{nonce}"
            expected = hmac.new(self._session_key(account_id), payload.encode("utf-8"), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, expected):
                return None
            return account_id
        except Exception:
            return None

    def is_lan_enabled(self) -> bool:
        if self.storage is not None and hasattr(self.storage, "get_lan_access_config"):
            try:
                return bool(self.storage.get_lan_access_config().get("enabled", False))
            except Exception:
                pass
        return False

    @property
    def port(self) -> int:
        return self._port

    @property
    def bind_host(self) -> str:
        return self._bind_host

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._port}" if self._port else ""

    def get_lan_urls(self) -> list[str]:
        if not self._port:
            return []
        return [f"http://{ip}:{self._port}/" for ip in get_lan_ipv4_addresses()]

    def build_url(self, *, project_id: str = "", subtab: str = "") -> str:
        if not self._port:
            self.start()
        params: dict[str, str] = {}
        if project_id:
            params["project"] = project_id
        if subtab:
            params["tab"] = subtab
        qs = f"?{urlencode(params)}" if params else ""
        return f"http://127.0.0.1:{self._port}/{qs}"

    def reconfigure_bind(self, lan_enabled: bool) -> str:
        desired_host = "0.0.0.0" if lan_enabled and not self.server_mode else "127.0.0.1"
        if self._httpd is not None and self._bind_host == desired_host and self._port > 0:
            return self.base_url
        self.stop()
        return self.start(bind_host=desired_host)

    def start(self, *, bind_host: str | None = None) -> str:
        with self._lock:
            if self._httpd is not None and self._port > 0:
                return self.base_url

            target_host = bind_host or ("0.0.0.0" if self.is_lan_enabled() and not self.server_mode else "127.0.0.1")
            bridge = self

            class _Handler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                    return

                def _is_loopback_client(self) -> bool:
                    ip = str(self.client_address[0] if self.client_address else "")
                    return ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

                def _client_ip(self) -> str:
                    ip = str(self.client_address[0] if self.client_address else "")
                    if self._is_loopback_client() and bridge.server_mode:
                        real_ip = str(self.headers.get("X-Real-IP") or "").strip()
                        if real_ip:
                            return real_ip
                        xff = str(self.headers.get("X-Forwarded-For") or "").strip()
                        if xff:
                            return xff.split(",")[-1].strip() or ip
                    return ip

                def _is_https_req(self) -> bool:
                    return str(self.headers.get("X-Forwarded-Proto") or "").strip().lower() == "https"

                def _cookie_flags(self) -> str:
                    sec = "; Secure" if bridge.server_mode or self._is_https_req() else ""
                    return f"Path=/; HttpOnly; SameSite=Lax{sec}"

                def _resolve_session(self) -> dict[str, Any]:
                    is_local = self._is_loopback_client()
                    raw_cookie = self.headers.get("Cookie", "")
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
                                    return {
                                        "authenticated": True,
                                        "is_local": is_local and not bridge.server_mode,
                                        "is_admin": str(acc.get("role") or "") == "admin",
                                        "account": acc,
                                    }
                    if is_local and not bridge.server_mode:
                        return {
                            "authenticated": True,
                            "is_local": True,
                            "is_admin": True,
                            "account": None,
                        }
                    return {
                        "authenticated": False,
                        "is_local": False,
                        "is_admin": False,
                        "account": None,
                    }

                def _send_bytes(
                    self,
                    body: bytes,
                    content_type: str,
                    status: int = 200,
                    extra_headers: dict[str, str] | None = None,
                ) -> None:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    if bridge.server_mode:
                        self.send_header("X-Frame-Options", "DENY")
                        self.send_header("Referrer-Policy", "same-origin")
                    if extra_headers:
                        for k, v in extra_headers.items():
                            self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(body)

                def _send_json(
                    self,
                    payload: dict[str, Any],
                    status: int = 200,
                    extra_headers: dict[str, str] | None = None,
                ) -> None:
                    raw = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
                    self._send_bytes(raw, "application/json; charset=utf-8", status=status, extra_headers=extra_headers)

                def _read_json_body(self) -> dict[str, Any] | None:
                    try:
                        length = int(self.headers.get("Content-Length", "0") or "0")
                    except Exception:
                        return None
                    if length < 0 or length > MAX_JSON_BYTES:
                        self.close_connection = True
                        return None
                    raw = self.rfile.read(max(0, length)) if length > 0 else b"{}"
                    try:
                        obj = json.loads(raw.decode("utf-8"))
                        return obj if isinstance(obj, dict) else None
                    except Exception:
                        return None

                def _send_stream(
                    self,
                    stream: Any,
                    length: int,
                    content_type: str,
                    status: int = 200,
                    extra_headers: dict[str, str] | None = None,
                ) -> None:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(length))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    if bridge.server_mode:
                        self.send_header("X-Frame-Options", "DENY")
                        self.send_header("Referrer-Policy", "same-origin")
                    if extra_headers:
                        for k, v in extra_headers.items():
                            self.send_header(k, v)
                    self.end_headers()
                    shutil.copyfileobj(stream, self.wfile, length=65536)

                def _send_file_download(self, file_path: Path, filename: str = "") -> None:
                    if not file_path.exists() or not file_path.is_file():
                        self._send_json({"error": "文件不存在"}, status=HTTPStatus.NOT_FOUND)
                        return
                    size = file_path.stat().st_size
                    ctype = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
                    encoded_name = quote(filename or file_path.name)
                    with file_path.open("rb") as fp:
                        self._send_stream(
                            fp,
                            size,
                            ctype,
                            status=200,
                            extra_headers={
                                "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}",
                            },
                        )

                def do_GET(self) -> None:
                    parsed = urlparse(self.path)
                    qs = parse_qs(parsed.query)

                    export_route = parsed.path.startswith('/api/download/') or parsed.path == '/api/module/sheet/export'
                    scoped_route = parsed.path in {'/api/module/sheet', '/api/module/sheet/export', '/api/download/master', '/api/project/dashboard'}
                    if export_route or scoped_route:
                        gate = self._resolve_session()
                        if not gate['authenticated']:
                            self._send_json({'error':'请先登录'}, status=401)
                            return
                        gate_pid = str((qs.get('project_id') or qs.get('task_id') or [''])[0])
                        gate_mod = str((qs.get('module') or ['master'])[0])
                        try:
                            if export_route:
                                require_business(gate.get('account') or {},gate_pid,'exports.download',is_admin=gate['is_admin'])
                            if scoped_route and parsed.path != '/api/project/dashboard':
                                require_business(gate.get('account') or {},gate_pid,gate_mod+'.read',is_admin=gate['is_admin'])
                        except PermissionError as exc:
                            self._send_json({'error':str(exc)},status=403)
                            return

                    if parsed.path == "/api/health":
                        if bridge.server_mode and not self._is_loopback_client():
                            sess_hl = self._resolve_session()
                            if not (sess_hl.get("authenticated") and sess_hl.get("is_admin")):
                                self._send_json({"ok": True})
                                return
                        self._send_json({
                            "ok": True,
                            "mode": "standalone_web",
                            "port": bridge.port,
                            "bind_host": bridge.bind_host,
                            "lan_enabled": True if bridge.server_mode else bridge.is_lan_enabled(),
                            "server_mode": bridge.server_mode,
                            "lan_urls": bridge.get_lan_urls(),
                            "data_dir": str(bridge.data_dir or "") if self._is_loopback_client() and not bridge.server_mode else "",
                            "tools": len(bridge.tool_registry),
                        })
                        return

                    if parsed.path == "/healthz":
                        self._send_json({"ok": True, "server_mode": bridge.server_mode, "version": APP_VERSION})
                        return

                    if parsed.path == "/api/metrics":
                        sess_m = self._resolve_session()
                        if not sess_m["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if not sess_m["is_admin"]:
                            self._send_json({"error": "仅管理员可查看运行指标"}, status=HTTPStatus.FORBIDDEN)
                            return
                        self._send_json(bridge._collect_metrics(), status=200)
                        return

                    if parsed.path == "/api/ai/usage":
                        sess_u = self._resolve_session()
                        if not sess_u["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if not sess_u["is_admin"]:
                            self._send_json({"error": "仅管理员可查看全站 AI 用量监控"}, status=HTTPStatus.FORBIDDEN)
                            return
                        if bridge._chat_store is None:
                            self._send_json({"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        accs = []
                        if bridge.storage is not None and hasattr(bridge.storage, "get_lan_access_config"):
                            try:
                                accs = bridge.storage.get_lan_access_config(include_hashes=False).get("accounts") or []
                            except Exception:
                                accs = []
                        summary = bridge._chat_store.get_token_usage_summary(accounts=accs, recent_limit=30)
                        self._send_json({"ok": True, **summary}, status=200)
                        return

                    if parsed.path == "/api/audit":
                        sess_a = self._resolve_session()
                        if not sess_a["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if not sess_a["is_admin"]:
                            self._send_json({"error": "仅管理员可查看审计日志"}, status=HTTPStatus.FORBIDDEN)
                            return
                        lim_raw = str((qs.get("limit") or ["100"])[0])
                        try:
                            lim = int(lim_raw)
                        except ValueError:
                            lim = 100
                        events = bridge._audit_log.query(
                            limit=lim,
                            task_id=str((qs.get("task_id") or [""])[0]),
                            action=str((qs.get("action") or [""])[0]),
                            actor=str((qs.get("actor") or [""])[0]),
                        ) if bridge._audit_log else []
                        self._send_json({"ok": True, "events": events, "total": bridge._audit_log.count() if bridge._audit_log else 0}, status=200)
                        return

                    if parsed.path == "/api/agent/jobs":
                        sess_aj = self._resolve_session()
                        if not sess_aj["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if not sess_aj["is_admin"]:
                            self._send_json({"error": "仅管理员可查看 Agent 任务队列"}, status=HTTPStatus.FORBIDDEN)
                            return
                        try:
                            lim_j = int(str((qs.get("limit") or ["50"])[0]))
                        except ValueError:
                            lim_j = 50
                        jobs = bridge._agent_jobs.list_jobs(
                            status=str((qs.get("status") or [""])[0]),
                            task_id=str((qs.get("task_id") or [""])[0]),
                            limit=lim_j,
                        ) if bridge._agent_jobs else []
                        self._send_json({"ok": True, "jobs": jobs}, status=200)
                        return

                    if parsed.path == "/api/chat/threads":
                        sess_ct = self._resolve_session()
                        if not sess_ct["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if bridge._chat_store is None:
                            self._send_json({"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        owner_id, _ = bridge._session_owner(sess_ct)
                        sc_q = str((qs.get("scope") or [""])[0]).strip()
                        pid_q = str((qs.get("project_id") or [""])[0]).strip()
                        if pid_q and not _business_admin_session(sess_ct):
                            err_p = _check_project_access(sess_ct["account"] or {}, pid_q)
                            if err_p:
                                self._send_json({"error": err_p}, status=HTTPStatus.FORBIDDEN)
                                return
                        inc_arch = str((qs.get("include_archived") or [""])[0]).strip().lower() in {"1", "true", "yes"}
                        threads = bridge._chat_store.list_threads(
                            owner_account_id=owner_id,
                            scope=sc_q,
                            project_id=pid_q,
                            include_archived=inc_arch,
                        )
                        rt_cfg = bridge._get_chat_runtime_config()
                        self._send_json({
                            "ok": True,
                            "threads": threads,
                            "models": rt_cfg["models"], "model_options": rt_cfg.get("model_options", []),
                            "default_model": rt_cfg["default_model"],
                            "api_configured": rt_cfg["api_configured"],
                        }, status=200)
                        return

                    if parsed.path == "/api/chat/messages":
                        sess_cm = self._resolve_session()
                        if not sess_cm["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if bridge._chat_store is None:
                            self._send_json({"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        owner_id, _ = bridge._session_owner(sess_cm)
                        thr_id = str((qs.get("thread_id") or [""])[0]).strip()
                        thr = bridge._chat_store.get_thread(thr_id, owner_account_id=owner_id)
                        if thr is None:
                            self._send_json({"error": "会话不存在或无权访问"}, status=HTTPStatus.NOT_FOUND)
                            return
                        if thr.get("scope") == "project" and thr.get("project_id") and not _business_admin_session(sess_cm):
                            err_p = _check_project_access(sess_cm["account"] or {}, str(thr["project_id"]))
                            if err_p:
                                self._send_json({"error": err_p}, status=HTTPStatus.FORBIDDEN)
                                return
                        msgs = bridge._chat_store.list_messages(thr_id, owner_account_id=owner_id) or []
                        self._send_json({"ok": True, "thread": thr, "messages": msgs}, status=200)
                        return

                    if parsed.path == "/api/collab/requests":
                        sess_cr = self._resolve_session()
                        if not sess_cr["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if bridge._chat_store is None:
                            self._send_json({"error": "协同存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        pid_c = str((qs.get("project_id") or [""])[0]).strip()
                        if pid_c and not _business_admin_session(sess_cr):
                            err_p = _check_project_access(sess_cr["account"] or {}, pid_c)
                            if err_p:
                                self._send_json({"error": err_p}, status=HTTPStatus.FORBIDDEN)
                                return
                        reqs = bridge._chat_store.list_change_requests(
                            project_id=pid_c,
                            status=str((qs.get("status") or [""])[0]).strip(),
                        )
                        if not _business_admin_session(sess_cr) and not pid_c:
                            allowed = set((sess_cr["account"] or {}).get("allowed_projects") or [])
                            reqs = [r for r in reqs if r.get("project_id") in allowed]
                        if pid_c and bridge.storage is not None and hasattr(bridge.storage, 'logistics'):
                            try:
                                plans = BusinessService(bridge.storage).feed(pid_c, account=sess_cr.get('account') or {}, is_admin=sess_cr['is_admin'])
                                reqs = sorted(plans + reqs, key=lambda r: r.get('created_at', 0), reverse=True)
                            except PermissionError:
                                reqs = []
                        if (sess_cr.get('account') or {}).get('allowed_hotels'):
                            reqs = [r for r in reqs if r.get('impact_level') == 'PLAN']
                        self._send_json({"ok": True, "requests": reqs}, status=200)
                        return

                    if parsed.path == '/api/master/guests/archived':
                        sess_ag = self._resolve_session()
                        if not sess_ag['authenticated']:
                            self._send_json({'error': '请先登录'}, status=401)
                            return
                        qs_ag = parse_qs(parsed.query)
                        pid_ag = str((qs_ag.get('project_id') or [''])[0] or '').strip()
                        if not pid_ag or bridge.storage is None or not hasattr(bridge.storage, 'logistics'):
                            self._send_json({'error': '缺少 project_id'}, status=400)
                            return
                        try:
                            guests_ag = BusinessService(bridge.storage).list_archived_guests(
                                pid_ag, account=sess_ag.get('account') or {}, is_admin=sess_ag['is_admin']
                            )
                            self._send_json({'ok': True, 'guests': guests_ag}, status=200)
                        except PermissionError as exc:
                            self._send_json({'error': str(exc)}, status=403)
                        except (ValueError, TypeError) as exc:
                            self._send_json({'error': str(exc)}, status=400)
                        return

                    if parsed.path == '/api/business/plan/preview':
                        sess_pp = self._resolve_session()
                        if not sess_pp['authenticated']:
                            self._send_json({'error': '请先登录'}, status=401)
                            return
                        qs_pp = parse_qs(parsed.query)
                        pid_pp = str((qs_pp.get('project_id') or [''])[0] or '').strip()
                        plan_pp = str((qs_pp.get('plan_id') or [''])[0] or '').strip()
                        if not pid_pp or not plan_pp or bridge.storage is None or not hasattr(bridge.storage, 'logistics'):
                            self._send_json({'error': '缺少 project_id 或 plan_id'}, status=400)
                            return
                        try:
                            prev_data = BusinessService(bridge.storage).preview(
                                pid_pp, plan_pp, account=sess_pp.get('account') or {}, is_admin=sess_pp['is_admin']
                            )
                            self._send_json({'ok': True, 'preview': prev_data}, status=200)
                        except PermissionError as exc:
                            self._send_json({'error': str(exc)}, status=403)
                        except (ValueError, KeyError) as exc:
                            self._send_json({'error': str(exc)}, status=400)
                        return

                    if parsed.path == '/api/ops/agent-eval':
                        sess_ev = self._resolve_session()
                        if not sess_ev['authenticated']:
                            self._send_json({'error': '请先登录'}, status=401)
                            return
                        if not sess_ev['is_admin']:
                            self._send_json({'error': '仅管理员可查看 Agent 体检评分卡'}, status=403)
                            return
                        if bridge._chat_store is None or not hasattr(bridge._chat_store, 'get_agent_observability_report'):
                            self._send_json({'error': '聊天日志存储未就绪'}, status=503)
                            return
                        qs_ev = parse_qs(parsed.query)
                        try:
                            days_ev = int((qs_ev.get('days') or ['7'])[0] or 7)
                        except ValueError:
                            days_ev = 7
                        try:
                            limit_ev = int((qs_ev.get('limit') or ['200'])[0] or 200)
                        except ValueError:
                            limit_ev = 200
                        from agent_eval import evaluate_agent_traces
                        rep_ev = bridge._chat_store.get_agent_observability_report(
                            days=days_ev, status='all', limit=limit_ev
                        )
                        scorecard = evaluate_agent_traces(rep_ev.get('turns') or [])
                        self._send_json({
                            'ok': True,
                            'days': days_ev,
                            'scorecard': scorecard,
                            'top_tools': rep_ev.get('top_tools') or [],
                        }, status=200)
                        return

                    if parsed.path == '/api/ops/agent-traces':
                        sess_tr = self._resolve_session()
                        if not sess_tr['authenticated']:
                            self._send_json({'error': '请先登录'}, status=401)
                            return
                        if not sess_tr['is_admin']:
                            self._send_json({'error': '仅管理员可导出 Agent 运行日志'}, status=403)
                            return
                        if bridge._chat_store is None or not hasattr(bridge._chat_store, 'get_agent_observability_report'):
                            self._send_json({'error': '聊天日志存储未就绪'}, status=503)
                            return
                        qs_tr = parse_qs(parsed.query)
                        try:
                            days_tr = int((qs_tr.get('days') or ['7'])[0] or 7)
                        except ValueError:
                            days_tr = 7
                        try:
                            limit_tr = int((qs_tr.get('limit') or ['100'])[0] or 100)
                        except ValueError:
                            limit_tr = 100
                        status_tr = str((qs_tr.get('status') or ['all'])[0] or 'all').strip()
                        fmt_tr = str((qs_tr.get('format') or ['json'])[0] or 'json').strip().lower()
                        report = bridge._chat_store.get_agent_observability_report(
                            days=days_tr, status=status_tr, limit=limit_tr
                        )
                        if fmt_tr == 'jsonl':
                            lines = [json.dumps(t, ensure_ascii=False) for t in (report.get('turns') or [])]
                            body_bytes = ('\n'.join(lines) + ('\n' if lines else '')).encode('utf-8')
                            self.send_response(200)
                            self.send_header('Content-Type', 'application/x-ndjson; charset=utf-8')
                            self.send_header('Content-Disposition', 'attachment; filename="agent_traces.jsonl"')
                            self.send_header('Content-Length', str(len(body_bytes)))
                            self.end_headers()
                            self.wfile.write(body_bytes)
                            return
                        self._send_json({'ok': True, **report}, status=200)
                        return

                    if parsed.path == '/api/business/capabilities':
                        sess_b = self._resolve_session()
                        if not sess_b['authenticated']:
                            self._send_json({'error':'请先登录'}, status=401)
                            return
                        self._send_json({'ok':True, **capabilities(sess_b.get('account') or {}, is_admin=sess_b['is_admin'])}, status=200)
                        return

                    if parsed.path == "/api/project/dashboard":
                        sess_db = self._resolve_session()
                        if not sess_db["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        pid_d = str((qs.get("project_id") or [""])[0]).strip()
                        if not pid_d:
                            self._send_json({"error": "缺少 project_id"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        acc_d = sess_db.get("account") or {}
                        modules_d = dashboard_modules(acc_d, is_admin=sess_db['is_admin'])
                        if not _business_admin_session(sess_db):
                            err_p = _check_project_access(acc_d, pid_d)
                            if err_p:
                                self._send_json({"error": err_p}, status=HTTPStatus.FORBIDDEN)
                                return
                            if not modules_d:
                                self._send_json({"error": "权限不足：当前账号未开放任何项目态势板块"}, status=HTTPStatus.FORBIDDEN)
                                return
                        board_d = None
                        proj_title = ""
                        board_err = ""
                        if bridge.storage is not None:
                            if hasattr(bridge.storage, "get_task"):
                                try:
                                    pr = bridge.storage.get_task(pid_d)
                                    if isinstance(pr, dict):
                                        proj_title = str(pr.get("title") or "")
                                except Exception:
                                    pass
                            if not proj_title and hasattr(bridge.storage, "get_full_state"):
                                try:
                                    st_all = bridge.storage.get_full_state() or {}
                                    pr = next((t for t in (st_all.get("tasks") or []) if isinstance(t, dict) and t.get("id") == pid_d), None)
                                    if pr:
                                        proj_title = str(pr.get("title") or "")
                                except Exception:
                                    pass
                            if hasattr(bridge.storage, "get_logistics_board"):
                                try:
                                    board_d = bridge.storage.get_logistics_board(pid_d)
                                except Exception as exc_b:
                                    board_d = None
                                    board_err = '业务数据暂时不可用，请稍后刷新'
                        if not _business_admin_session(sess_db) and isinstance(board_d, dict):
                            board_d = scope_dashboard_board(board_d, acc_d)
                        day_d = str((qs.get('day') or [''])[0])
                        if day_d:
                            try:
                                __import__('datetime').date.fromisoformat(day_d)
                            except ValueError:
                                self._send_json({'error': '日期格式无效'}, status=400)
                                return
                            board_d = {**(board_d or {}), 'selected_day': day_d}
                        pending_cr = 0
                        if bridge.storage is not None:
                            try:
                                pending_cr = sum(r.get('status') == 'pending' and r.get('requires_review', False) for r in BusinessService(bridge.storage).feed(pid_d, account=acc_d, is_admin=sess_db['is_admin']))
                            except Exception:
                                pending_cr = 0
                        payload_d = build_project_dashboard(
                            board_d,
                            project_id=pid_d,
                            project_title=proj_title,
                            pending_collab_count=pending_cr,
                        )
                        filter_dashboard_payload(payload_d, modules_d)
                        owner_d = str(acc_d.get('id') or 'local_admin')
                        pref_d = bridge.storage.get_dashboard_preferences(owner_d) if hasattr(bridge.storage, 'get_dashboard_preferences') else None
                        payload_d['layout'] = dashboard_layout(pref_d, modules=modules_d)
                        payload_d['preferences_saved'] = pref_d is not None
                        if board_err:
                            payload_d["warning"] = board_err
                        self._send_json(payload_d, status=200)
                        return

                    if parsed.path == "/api/module/sheet":
                        sess_ms = self._resolve_session()
                        if not sess_ms["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        pid_m = str((qs.get("project_id") or [""])[0]).strip()
                        mod_m = str((qs.get("module") or "master")[0]).strip().lower()
                        if mod_m not in PEER_MODULES:
                            mod_m = "master"
                        if not pid_m:
                            self._send_json({"error": "缺少 project_id"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        acc_m = sess_ms.get("account") or {}
                        if not _business_admin_session(sess_ms):
                            err_p = _check_project_access(acc_m, pid_m)
                            if err_p:
                                self._send_json({"error": err_p}, status=HTTPStatus.FORBIDDEN)
                                return
                            if mod_m == "master":
                                if acc_m.get("allowed_hotels") or (
                                    _perm_level(acc_m, "master") == "none" and _perm_level(acc_m, "overview") == "none"
                                ):
                                    self._send_json({"error": "权限不足：无权查看汇总表全员敏感信息"}, status=HTTPStatus.FORBIDDEN)
                                    return
                            elif _perm_level(acc_m, mod_m) == "none":
                                self._send_json({"error": f"权限不足：无权查看 {mod_m} 模块表单"}, status=HTTPStatus.FORBIDDEN)
                                return
                        board_data = None
                        if bridge.storage is not None and hasattr(bridge.storage, "get_logistics_board"):
                            try:
                                board_data = bridge.storage.get_logistics_board(pid_m)
                            except Exception:
                                board_data = None
                        if not _business_admin_session(sess_ms) and isinstance(board_data, dict):
                            board_data = _filter_logistics_board_for_account(board_data, acc_m)
                        spec = get_module_spec(mod_m)
                        extra_cols_m = [
                            str(c).strip()
                            for c in ((board_data or {}).get("master_extra_columns") or [])
                            if str(c).strip()
                        ] if mod_m == "master" else []
                        base_req = list(spec["required_columns"])
                        base_opt = list(spec["optional_columns"])
                        seen_c = set(base_req) | set(base_opt)
                        merged_opt = base_opt + [c for c in extra_cols_m if c not in seen_c]
                        rows = build_module_sheet_rows(board_data, mod_m)
                        if not _business_admin_session(sess_ms) and acc_m.get("allowed_hotels") and mod_m == "rooms" and isinstance(board_data, dict):
                            allowed_hnames = {
                                str(h.get("name") or "").strip()
                                for h in (board_data.get("hotels_config") or board_data.get("hotels") or [])
                                if isinstance(h, dict) and str(h.get("name") or "").strip()
                            }
                            rows = [
                                r for r in rows
                                if str(r.get("酒店名称") or "").strip() in allowed_hnames
                                or str(r.get("酒店名称") or "").strip() in ("", "待分配")
                            ]
                        can_edit = True if sess_ms["is_admin"] else (
                            False if mod_m == "master" else (_perm_level(acc_m, mod_m) == "edit")
                        )
                        self._send_json({
                            "ok": True,
                            "project_id": pid_m,
                            "module": spec["key"],
                            "label": spec["label"],
                            "export_kind": spec["export_kind"],
                            "required_columns": base_req,
                            "optional_columns": merged_opt,
                            "columns": base_req + merged_opt,
                            "system_prompt": spec["system_prompt"],
                            "can_edit": can_edit,
                            "total": len(rows),
                            "rows": rows[:300],
                        }, status=200)
                        return

                    if parsed.path == "/api/module/sheet/export":
                        sess_ex = self._resolve_session()
                        if not sess_ex["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        pid_e = str((qs.get("project_id") or [""])[0]).strip()
                        mod_e = str((qs.get("module") or "master")[0]).strip().lower()
                        if mod_e not in PEER_MODULES:
                            mod_e = "master"
                        if not pid_e:
                            self._send_json({"error": "缺少 project_id"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        acc_e = sess_ex.get("account") or {}
                        if not _business_admin_session(sess_ex):
                            err_p = _check_project_access(acc_e, pid_e)
                            if err_p:
                                self._send_json({"error": err_p}, status=HTTPStatus.FORBIDDEN)
                                return
                            if mod_e != "master" and _perm_level(acc_e, mod_e) == "none":
                                self._send_json({"error": "权限不足"}, status=HTTPStatus.FORBIDDEN)
                                return
                        board_e = bridge.storage.get_logistics_board(pid_e) if (bridge.storage and hasattr(bridge.storage, "get_logistics_board")) else {}
                        if not _business_admin_session(sess_ex) and isinstance(board_e, dict):
                            board_e = _filter_logistics_board_for_account(board_e, acc_e)
                        spec_e = get_module_spec(mod_e)
                        default_cols = list(spec_e["required_columns"]) + list(spec_e["optional_columns"])
                        if mod_e == "master" and isinstance(board_e, dict):
                            seen_ce = set(default_cols)
                            for ec in (board_e.get("master_extra_columns") or []):
                                ec_s = str(ec or "").strip()
                                if ec_s and ec_s not in seen_ce:
                                    seen_ce.add(ec_s)
                                    default_cols.append(ec_s)
                        preset_e = str((qs.get("preset") or [""])[0]).strip().lower()
                        cols_param_raw = str((qs.get("columns") or [""])[0]).strip()
                        col_specs: list[tuple[str, str]] = []
                        custom_cols_used = False
                        if cols_param_raw:
                            try:
                                parsed_cols = json.loads(cols_param_raw)
                                if isinstance(parsed_cols, list):
                                    for item in parsed_cols:
                                        if isinstance(item, dict):
                                            ck = str(item.get("key") or "").strip()
                                            cl = str(item.get("label") or ck).strip()
                                            if ck:
                                                col_specs.append((ck, cl or ck))
                                        elif isinstance(item, str) and item.strip():
                                            cs = item.strip()
                                            col_specs.append((cs, cs))
                                    if col_specs:
                                        custom_cols_used = True
                            except Exception:
                                col_specs = []
                        if not col_specs:
                            imp_cols = (board_e.get("master_import_columns") or []) if (mod_e == "master" and isinstance(board_e, dict)) else []
                            if mod_e == "master" and preset_e != "standard" and isinstance(imp_cols, list) and imp_cols:
                                for item in imp_cols:
                                    if isinstance(item, dict) and str(item.get("key") or "").strip():
                                        ck = str(item.get("key") or "").strip()
                                        cl = str(item.get("label") or ck).strip()
                                        col_specs.append((ck, cl or ck))
                                if col_specs:
                                    custom_cols_used = True
                        if not col_specs:
                            col_specs = [(c, c) for c in default_cols]
                        col_headers = [lbl for _, lbl in col_specs]
                        rows_e = build_module_sheet_rows(board_e, mod_e)
                        import openpyxl
                        from openpyxl.styles import Font, PatternFill
                        from openpyxl.utils import get_column_letter
                        wb_e = openpyxl.Workbook()
                        ws_e = wb_e.active
                        ws_e.title = spec_e["label"][:31]
                        ws_e.append(col_headers)
                        hdr_font = Font(bold=True)
                        hdr_fill = PatternFill(start_color="EFEFEA", end_color="EFEFEA", fill_type="solid")
                        for ci in range(1, len(col_headers) + 1):
                            cell = ws_e.cell(row=1, column=ci)
                            cell.font = hdr_font
                            cell.fill = hdr_fill
                        for r_idx, rr in enumerate(rows_e, start=1):
                            ws_e.append([r_idx if ck == "__seq__" else rr.get(ck, "") for ck, _ in col_specs])
                        ws_e.freeze_panes = "A2"
                        for ci, col_name in enumerate(col_headers, start=1):
                            col_letter = get_column_letter(ci)
                            ws_e.column_dimensions[col_letter].width = max(10 if col_specs[ci - 1][0] == "__seq__" else 12, min(26, len(col_name) * 2 + 4))
                        # For master export, place any cancelled/removed guests in a separate sheet so main sheet stays 100% clean
                        if mod_e == "master":
                            cancelled_rows_e = build_module_sheet_rows(board_e, "master", only_cancelled=True)
                            if cancelled_rows_e:
                                ws_c = wb_e.create_sheet(title="已退出_未成行")
                                ws_c.append(col_headers)
                                for ci in range(1, len(col_headers) + 1):
                                    cell_c = ws_c.cell(row=1, column=ci)
                                    cell_c.font = hdr_font
                                    cell_c.fill = hdr_fill
                                for r_idx, rr in enumerate(cancelled_rows_e, start=1):
                                    ws_c.append([r_idx if ck == "__seq__" else rr.get(ck, "") for ck, _ in col_specs])
                                ws_c.freeze_panes = "A2"
                                for ci, col_name in enumerate(col_headers, start=1):
                                    col_letter = get_column_letter(ci)
                                    ws_c.column_dimensions[col_letter].width = max(10 if col_specs[ci - 1][0] == "__seq__" else 12, min(26, len(col_name) * 2 + 4))
                        buf_e = io.BytesIO()
                        wb_e.save(buf_e)
                        xlsx_bytes = buf_e.getvalue()
                        from urllib.parse import quote as _url_quote
                        fname_e = f"{spec_e['label']}_导出.xlsx" if (mod_e == "master" and custom_cols_used) else f"{spec_e['label']}_标准表.xlsx"
                        self._send_bytes(
                            xlsx_bytes,
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            status=200,
                            extra_headers={
                                "Content-Disposition": f'attachment; filename="sheet.xlsx"; filename*=UTF-8\'\'{_url_quote(fname_e)}',
                            },
                        )
                        return

                    if parsed.path == "/api/auth/me":
                        sess = self._resolve_session()
                        self._send_json({
                            "ok": True,
                            "authenticated": sess["authenticated"],
                            "is_local": sess["is_local"],
                            "server_mode": bridge.server_mode,
                            "is_admin": sess["is_admin"],
                            "lan_enabled": bridge.is_lan_enabled(),
                            "lan_urls": bridge.get_lan_urls() if sess["is_local"] else [],
                            "port": bridge.port,
                            "account": sess["account"],
                            "capabilities": capabilities(sess.get('account') or {}, is_admin=sess['is_admin']) if sess['authenticated'] else {},
                        })
                        return

                    if parsed.path.startswith("/api/chat/download/"):
                        sess_cdl = self._resolve_session()
                        if not sess_cdl["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if bridge.storage is None:
                            self._send_json({"error": "存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        fid = parsed.path[len("/api/chat/download/"):].strip()
                        if not re.match(r"^[a-f0-9]{16,32}$", fid):
                            self._send_json({"error": "无效的文件标识"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        exp_dir = Path(getattr(bridge.storage, "data_dir", Path.cwd() / "data")) / "chat_exports"
                        meta_p = exp_dir / f"{fid}.meta.json"
                        if not meta_p.is_file():
                            self._send_json({"error": "文件不存在或已过期"}, status=HTTPStatus.NOT_FOUND)
                            return
                        try:
                            meta_d = json.loads(meta_p.read_text(encoding="utf-8"))
                        except Exception:
                            self._send_json({"error": "文件元数据损坏"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                            return
                        owner_id_dl, is_admin_dl = bridge._session_owner(sess_cdl)
                        if not is_admin_dl and meta_d.get("owner_account_id") and str(meta_d.get("owner_account_id")) != str(owner_id_dl):
                            self._send_json({"error": "无权下载此文件"}, status=HTTPStatus.FORBIDDEN)
                            return
                        ext_dl = str(meta_d.get("ext") or "").strip().lower()
                        file_p = exp_dir / f"{fid}.{ext_dl}"
                        if not file_p.is_file():
                            self._send_json({"error": "文件实体不存在"}, status=HTTPStatus.NOT_FOUND)
                            return
                        self._send_file_download(file_p, str(meta_d.get("filename") or file_p.name))
                        return

                    if parsed.path in {"/api/download/file", "/api/download/project"}:
                        sess_file = self._resolve_session()
                        if not sess_file["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=401)
                            return
                        if not _business_admin_session(sess_file) or bridge.storage is None:
                            self._send_json({"error": "权限不足，请使用授权板块的导出入口"}, status=403)
                            return
                        try:
                            if parsed.path.endswith("/project"):
                                spool, total_len = project_archive_file(bridge.storage, str((qs.get("task_id") or [""])[0]))
                                try:
                                    self._send_stream(spool, total_len, "application/zip", extra_headers={"Content-Disposition": "attachment; filename=project-files.zip"})
                                finally:
                                    spool.close()
                                return
                            path, name = resolve_download(bridge.storage, str((qs.get("path") or [""])[0]))
                            self._send_file_download(path, name)
                        except (ValueError, OSError) as exc:
                            self._send_json({"error": str(exc)}, status=400)
                        return

                    if parsed.path == "/api/download/master":
                        sess = self._resolve_session()
                        if not sess["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        task_id = str((qs.get("task_id") or [""])[0]).strip()
                        idx = 0
                        try:
                            idx = int((qs.get("index") or ["0"])[0])
                        except Exception:
                            idx = 0
                        if not _business_admin_session(sess):
                            err = _check_project_access(sess["account"], task_id)
                            if err or sess["account"].get("allowed_hotels") or _perm_level(sess["account"], 'master') == 'none':
                                self._send_json({"error": err or "无权下载总表"}, status=HTTPStatus.FORBIDDEN)
                                return
                        if bridge.storage is None:
                            self._send_json({"error": "存储服务未就绪"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                            return
                        task = bridge.storage.get_task(task_id)
                        if not task:
                            self._send_json({"error": "项目不存在"}, status=HTTPStatus.NOT_FOUND)
                            return
                        masters = [
                            t for t in (task.get("linked_tables") or [])
                            if isinstance(t, dict) and t.get("role") == "master" and t.get("path")
                        ]
                        if not masters and task.get("master_table_path"):
                            masters = [{"path": task["master_table_path"]}]
                        if not masters or idx < 0 or idx >= len(masters):
                            self._send_json({"error": "尚未绑定最新总表"}, status=HTTPStatus.NOT_FOUND)
                            return
                        try:
                            path = Path(str(masters[idx]["path"]))
                            if bridge.server_mode:
                                path, _ = resolve_download(bridge.storage, str(path))
                            self._send_file_download(path, str(masters[idx].get("name") or path.name))
                        except (ValueError, OSError) as exc:
                            self._send_json({"error": str(exc)}, status=400)
                        return

                    if parsed.path == "/api/download/export":
                        sess = self._resolve_session()
                        if not sess["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        task_id = str((qs.get("task_id") or [""])[0]).strip()
                        kind = str((qs.get("kind") or "all")[0]).strip().lower()
                        if not _business_admin_session(sess):
                            err = _check_project_access(sess["account"], task_id)
                            if err or _export_access_error(sess["account"], kind):
                                self._send_json({"error": err or "无权导出该板块数据"}, status=HTTPStatus.FORBIDDEN)
                                return
                        if bridge.storage is None:
                            self._send_json({"error": "存储服务未就绪"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                            return
                        try:
                            exp_allowed = None
                            if not _business_admin_session(sess) and kind == "rooms":
                                ah = [str(x).strip() for x in ((sess["account"] or {}).get("allowed_hotels") or []) if str(x).strip()]
                                if ah:
                                    exp_allowed = ah
                            exp_res = bridge.storage.export_logistics_excel(task_id, kind=kind, allowed_hotel_ids=exp_allowed)
                            out_path = str(exp_res.get("path") or (exp_res.get("exported_paths") or [""])[0] or "")
                            if len(exp_res.get("exported_paths") or []) > 1:
                                spool = tempfile.SpooledTemporaryFile(max_size=4 * 1024 * 1024, mode="w+b")
                                try:
                                    with zipfile.ZipFile(spool, "w", zipfile.ZIP_DEFLATED) as archive:
                                        for item in exp_res["exported_paths"]:
                                            archive.write(item, Path(item).name)
                                    spool.flush()
                                    total_len = spool.tell()
                                    spool.seek(0)
                                    self._send_stream(spool, total_len, "application/zip", extra_headers={"Content-Disposition": "attachment; filename=logistics-export.zip"})
                                finally:
                                    spool.close()
                                return
                            if not out_path:
                                self._send_json({"error": "导出文件路径为空"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                                return
                            self._send_file_download(Path(out_path))
                        except Exception as exc:
                            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                        return

                    if parsed.path.startswith("/assets/"):
                        asset_name = parsed.path[len("/assets/"):]
                        if not re.fullmatch(r"[a-zA-Z0-9._-]+", asset_name):
                            self._send_json({"error": "invalid_asset"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        assets_root = (bridge.html_path.parent / "assets").resolve()
                        target = (assets_root / asset_name).resolve()
                        if not target.is_relative_to(assets_root) or not target.is_file():
                            self._send_json({"error": "not_found"}, status=HTTPStatus.NOT_FOUND)
                            return
                        ctype = (
                            "application/javascript; charset=utf-8" if asset_name.endswith(".js")
                            else "text/css; charset=utf-8" if asset_name.endswith(".css")
                            else (mimetypes.guess_type(str(target))[0] or "application/octet-stream")
                        )
                        self._send_bytes(
                            target.read_bytes(),
                            ctype,
                            status=200,
                            extra_headers={"Cache-Control": "public, max-age=31536000, immutable"},
                        )
                        return

                    if parsed.path in ("/", "/index.html", "/app.html"):
                        web_html_path = bridge.html_path.parent / "web.html"
                        use_split = (bridge.server_mode or parsed.path != "/app.html") and web_html_path.is_file()
                        src_path = web_html_path if use_split else bridge.html_path
                        if not src_path.exists():
                            self._send_bytes(
                                "工作台前端未构建，请先在 ui 目录执行 node build.mjs".encode("utf-8"),
                                "text/plain; charset=utf-8",
                                status=HTTPStatus.NOT_FOUND,
                            )
                            return
                        html = src_path.read_text(encoding="utf-8")
                        if use_split:
                            srv_flag = "1" if bridge.server_mode else "0"
                            inject = f'  <meta name="zywoo-runtime" data-standalone="1" data-server-mode="{srv_flag}" />'
                        else:
                            inject = "<script>window.__ZYWOO_STANDALONE_WEB__=true;window.__ZYWOO_SERVER_MODE__=" + ("true" if bridge.server_mode else "false") + ";</script>"
                        if "</head>" in html:
                            html = html.replace("</head>", f"{inject}\n</head>", 1)
                        else:
                            html = inject + html
                        self._send_bytes(
                            html.encode("utf-8"),
                            "text/html; charset=utf-8",
                            status=200,
                            extra_headers={"Cache-Control": "no-cache"},
                        )
                        return

                    self._send_json({"error": "not_found"}, status=HTTPStatus.NOT_FOUND)

                def do_POST(self) -> None:
                    self.close_connection = True
                    parsed = urlparse(self.path)
                    # Reject browser cross-site requests, including login CSRF.
                    origin = self.headers.get("Origin")
                    host = self.headers.get("Host", "")
                    allowed_origin = os.environ.get("WORKDESK_PUBLIC_ORIGIN", "").rstrip("/")
                    expected_origin = allowed_origin or f"{'https' if self._is_https_req() else 'http'}://{host}"
                    if self.headers.get("Sec-Fetch-Site") == "cross-site" or (origin and origin != expected_origin):
                        self.close_connection = True
                        self._send_json({"error": "跨站请求已拒绝"}, status=HTTPStatus.FORBIDDEN)
                        return
                    if self.headers.get("Transfer-Encoding"):
                        self.close_connection = True
                        self._send_json({"error": "不支持的请求编码"}, status=HTTPStatus.BAD_REQUEST)
                        return

                    if parsed.path == '/api/dashboard/preferences':
                        sess_dp = self._resolve_session()
                        if not sess_dp['authenticated']:
                            self._send_json({'error': '请先登录'}, status=401)
                            return
                        req_dp = self._read_json_body()
                        if not isinstance(req_dp, dict) or not isinstance(req_dp.get('layout'), list):
                            self._send_json({'error': '看板配置格式无效'}, status=400)
                            return
                        acc_dp = sess_dp.get('account') or {}
                        layout_dp = dashboard_layout(req_dp['layout'], modules=dashboard_modules(acc_dp, is_admin=sess_dp['is_admin']))
                        if not hasattr(bridge.storage, 'save_dashboard_preferences'):
                            self._send_json({'error': '偏好存储暂不可用'}, status=503)
                            return
                        bridge.storage.save_dashboard_preferences(str(acc_dp.get('id') or 'local_admin'), layout_dp)
                        self._send_json({'ok': True, 'layout': layout_dp}, status=200)
                        return

                    if parsed.path in {"/api/agent/claim", "/api/agent/complete"}:
                        if not bridge._verify_agent_bearer(self.headers.get("Authorization", "")):
                            self._send_json({"ok": False, "error": "Agent 鉴权失败"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if bridge._agent_jobs is None:
                            self._send_json({"ok": False, "error": "Agent 任务队列未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        req_ag = self._read_json_body() or {}
                        if parsed.path == "/api/agent/claim":
                            job = bridge._agent_jobs.claim_next(worker_id=str(req_ag.get("worker_id") or "agent"))
                            self._send_json({"ok": True, "job": job}, status=200)
                            return
                        jid = str(req_ag.get("job_id") or "").strip()
                        if not jid:
                            self._send_json({"ok": False, "error": "缺少 job_id"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        done_job = bridge._agent_jobs.complete(
                            jid,
                            status=str(req_ag.get("status") or "completed"),
                            result=req_ag.get("result") if isinstance(req_ag.get("result"), dict) else {},
                            error=str(req_ag.get("error") or ""),
                        )
                        if done_job is None:
                            self._send_json({"ok": False, "error": "任务不存在"}, status=HTTPStatus.NOT_FOUND)
                            return
                        if done_job.get("kind") == "chat_reply" and bridge._chat_store is not None:
                            pl = done_job.get("payload") if isinstance(done_job.get("payload"), dict) else {}
                            amid = str(pl.get("assistant_msg_id") or "").strip()
                            if amid:
                                res_obj = done_job.get("result") if isinstance(done_job.get("result"), dict) else {}
                                reply_txt = str(res_obj.get("reply") or res_obj.get("content") or res_obj.get("text") or "").strip()
                                if done_job["status"] == "failed":
                                    err_txt = str(done_job.get("error") or "Agent 处理失败").strip()
                                    bridge._chat_store.update_message(amid, content=f"处理失败：{err_txt}", status="error")
                                elif reply_txt:
                                    bridge._chat_store.update_message(amid, content=reply_txt, status="done")
                                else:
                                    bridge._chat_store.update_message(amid, status="done")
                        bridge._record_audit(action="agent.complete", status=done_job["status"], actor_name=done_job.get("worker_id", "agent"), task_id=done_job.get("task_id", ""), detail={"job_id": jid})
                        self._send_json({"ok": True, "job": done_job}, status=200)
                        return

                    if parsed.path == "/api/agent/jobs":
                        sess_aj = self._resolve_session()
                        if not sess_aj["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if not sess_aj["is_admin"]:
                            self._send_json({"error": "仅管理员可派发 Agent 任务"}, status=HTTPStatus.FORBIDDEN)
                            return
                        if bridge._agent_jobs is None:
                            self._send_json({"error": "Agent 任务队列未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        req_j = self._read_json_body()
                        if req_j is None:
                            self._send_json({"error": "请求 JSON 格式无效"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        acc_j = sess_aj.get("account") or {}
                        job = bridge._agent_jobs.enqueue(
                            task_id=str(req_j.get("task_id") or ""),
                            kind=str(req_j.get("kind") or "general"),
                            prompt=str(req_j.get("prompt") or ""),
                            payload=req_j.get("payload") if isinstance(req_j.get("payload"), dict) else {},
                            created_by=str(acc_j.get("username") or "admin"),
                        )
                        bridge._record_audit(action="agent.enqueue", status="ok", actor_name=str(acc_j.get("username") or "admin"), role="admin", task_id=job["task_id"], detail={"job_id": job["job_id"], "kind": job["kind"]})
                        self._send_json({"ok": True, "job": job}, status=HTTPStatus.CREATED)
                        return

                    if parsed.path == "/api/chat/threads":
                        sess_ct = self._resolve_session()
                        if not sess_ct["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if bridge._chat_store is None:
                            self._send_json({"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        req_t = self._read_json_body()
                        if req_t is None:
                            self._send_json({"error": "请求 JSON 格式无效"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        scope_v = str(req_t.get("scope") or "ephemeral").strip()
                        pid_v = str(req_t.get("project_id") or "").strip()
                        if scope_v == "project" and pid_v and not _business_admin_session(sess_ct):
                            err_p = _check_project_access(sess_ct["account"] or {}, pid_v)
                            if err_p:
                                self._send_json({"error": err_p}, status=HTTPStatus.FORBIDDEN)
                                return
                        owner_id, owner_name = bridge._session_owner(sess_ct)
                        rt_cfg = bridge._get_chat_runtime_config()
                        thr = bridge._chat_store.create_thread(
                            owner_account_id=owner_id,
                            owner_username=owner_name,
                            scope=scope_v,
                            project_id=pid_v,
                            title=str(req_t.get("title") or ""),
                            model=str(req_t.get("model") or rt_cfg["default_model"]),
                            effort=str(req_t.get("effort") or "balanced"),
                        )
                        self._send_json({"ok": True, "thread": thr}, status=HTTPStatus.CREATED)
                        return

                    if parsed.path == "/api/chat/thread/update":
                        sess_cu = self._resolve_session()
                        if not sess_cu["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if bridge._chat_store is None:
                            self._send_json({"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        req_u = self._read_json_body() or {}
                        owner_id, _ = bridge._session_owner(sess_cu)
                        thr = bridge._chat_store.update_thread(
                            str(req_u.get("thread_id") or ""),
                            owner_account_id=owner_id,
                            title=req_u.get("title"),
                            model=req_u.get("model"),
                            effort=req_u.get("effort"),
                            archived=req_u.get("archived") if "archived" in req_u else None,
                        )
                        if thr is None:
                            self._send_json({"error": "会话不存在或无权修改"}, status=HTTPStatus.NOT_FOUND)
                            return
                        self._send_json({"ok": True, "thread": thr}, status=200)
                        return

                    if parsed.path == "/api/chat/thread/delete":
                        sess_cd = self._resolve_session()
                        if not sess_cd["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if bridge._chat_store is None:
                            self._send_json({"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        req_d = self._read_json_body() or {}
                        owner_id, _ = bridge._session_owner(sess_cd)
                        ok_del = bridge._chat_store.delete_thread(
                            str(req_d.get("thread_id") or ""),
                            owner_account_id=owner_id,
                        )
                        if not ok_del:
                            self._send_json({"error": "会话不存在或无权删除"}, status=HTTPStatus.NOT_FOUND)
                            return
                        self._send_json({"ok": True}, status=200)
                        return

                    if parsed.path == "/api/chat/optimize_prompt":
                        sess_op = self._resolve_session()
                        if not sess_op["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if bridge.storage is None:
                            self._send_json({"error": "存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        req_op = self._read_json_body() or {}
                        raw_txt = str(req_op.get("text") or "").strip()
                        ctx_hint = str(req_op.get("context_hint") or "").strip()
                        if not raw_txt:
                            self._send_json({"error": "请先输入需要润色的内容"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        try:
                            op_res = bridge.storage.optimize_prompt(text=raw_txt, context_hint=ctx_hint)
                            self._send_json({"ok": True, **op_res}, status=200)
                        except RuntimeError as exc:
                            msg = "尚未配置模型 API，请在管理员设置中配置后再使用润色功能" if "UNCONFIGURED" in str(exc) else str(exc)
                            self._send_json({"error": msg}, status=HTTPStatus.BAD_REQUEST)
                        except Exception as exc:
                            self._send_json({"error": f"润色失败：{exc}"}, status=HTTPStatus.BAD_GATEWAY)
                        return

                    if parsed.path == "/api/chat/messages/retry_rewind":
                        sess_rw = self._resolve_session()
                        if not sess_rw["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if bridge._chat_store is None:
                            self._send_json({"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        req_rw = self._read_json_body() or {}
                        owner_id, _ = bridge._session_owner(sess_rw)
                        rw_res = bridge._chat_store.rewind_for_retry(
                            str(req_rw.get("thread_id") or ""),
                            str(req_rw.get("message_id") or ""),
                            owner_account_id=owner_id,
                        )
                        if not rw_res:
                            self._send_json({"error": "消息不存在或无权操作"}, status=HTTPStatus.NOT_FOUND)
                            return
                        if rw_res.get("error"):
                            self._send_json({"error": rw_res["error"]}, status=HTTPStatus.BAD_REQUEST)
                            return
                        um = rw_res.get("user_message") or {}
                        self._send_json({
                            "ok": True,
                            "deleted_count": rw_res.get("deleted_count", 0),
                            "content": str(um.get("content") or ""),
                            "attachments": um.get("attachments") or [],
                        }, status=200)
                        return

                    if parsed.path in {"/api/chat/send", "/api/chat/send_stream"}:
                        is_stream = parsed.path == "/api/chat/send_stream"
                        sess_cs = self._resolve_session()
                        if not sess_cs["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if bridge._session_ai_access(sess_cs) == "none":
                            self._send_json({"error": "当前账号未开通 AI 助手权限，请联系管理员在账号设置中开启"}, status=HTTPStatus.FORBIDDEN)
                            return
                        if bridge._chat_store is None:
                            self._send_json({"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        req_s = self._read_json_body()
                        if req_s is None:
                            self._send_json({"error": "请求 JSON 格式无效"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        content_txt = str(req_s.get("content") or "").strip()
                        attachments = req_s.get("attachments") if isinstance(req_s.get("attachments"), list) else []
                        if not content_txt and not attachments:
                            self._send_json({"error": "请输入消息内容或添加附件"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        if len(content_txt) > 16000:
                            self._send_json({"error": "单条消息内容不能超过 16000 字符"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        owner_id, owner_name = bridge._session_owner(sess_cs)
                        if not bridge._allow_chat(owner_id):
                            self._send_json({"error": "发送过于频繁，请稍后再试"}, status=HTTPStatus.TOO_MANY_REQUESTS)
                            return
                        thr_id = str(req_s.get("thread_id") or "").strip()
                        model_v = str(req_s.get("model") or "").strip()
                        effort_v = str(req_s.get("effort") or "balanced").strip()
                        thr = bridge._chat_store.get_thread(thr_id, owner_account_id=owner_id) if thr_id else None
                        if thr is None:
                            sc_v = str(req_s.get("scope") or "ephemeral").strip()
                            pid_v = str(req_s.get("project_id") or "").strip()
                            if sc_v == "project" and pid_v and not _business_admin_session(sess_cs):
                                err_p = _check_project_access(sess_cs["account"] or {}, pid_v)
                                if err_p:
                                    self._send_json({"error": err_p}, status=HTTPStatus.FORBIDDEN)
                                    return
                            thr = bridge._chat_store.create_thread(
                                owner_account_id=owner_id,
                                owner_username=owner_name,
                                scope=sc_v,
                                project_id=pid_v,
                                model=model_v,
                                effort=effort_v,
                            )
                            thr_id = thr["thread_id"]
                        else:
                            if thr.get("scope") == "project" and thr.get("project_id") and not _business_admin_session(sess_cs):
                                err_p = _check_project_access(sess_cs["account"] or {}, str(thr["project_id"]))
                                if err_p:
                                    self._send_json({"error": err_p}, status=HTTPStatus.FORBIDDEN)
                                    return
                            if model_v or effort_v:
                                thr = bridge._chat_store.update_thread(
                                    thr_id,
                                    owner_account_id=owner_id,
                                    model=model_v or None,
                                    effort=effort_v or None,
                                ) or thr
                        prior_history = bridge._chat_store.list_messages(thr_id, owner_account_id=owner_id, limit=60) or []
                        user_msg = bridge._chat_store.add_message(
                            thr_id,
                            owner_account_id=owner_id,
                            role="user",
                            content=content_txt,
                            attachments=attachments,
                            model=thr.get("model") or model_v,
                            effort=thr.get("effort") or effort_v,
                            status="done",
                        )
                        prompt_with_att = content_txt
                        if attachments:
                            att_ctx = build_chat_attachment_prompt_context(bridge.storage, attachments)
                            if att_ctx:
                                prompt_with_att = f"{content_txt}\n\n{att_ctx}".strip()
                            else:
                                anames = [str(a.get("name") or "") for a in attachments if isinstance(a, dict) and a.get("name")]
                                if anames:
                                    prompt_with_att = f"{content_txt}\n[附件: {', '.join(anames)}]".strip()
                        proj_ctx = ""
                        if thr.get("scope") == "project" and thr.get("project_id"):
                            proj_ctx = bridge._build_project_context(thr["project_id"], sess_cs)
                        deps = bridge._build_agent_deps(sess_cs, thr, current_attachments=attachments)
                        req_model = str(thr.get("model") or model_v or "").strip()

                        def _enqueue_fallback(mode_status: str, err_detail: str = "") -> dict[str, Any]:
                            assistant_status = "queued" if mode_status in {"busy", "not_configured"} else "error"
                            amsg = bridge._chat_store.add_message(
                                thr_id,
                                owner_account_id=owner_id,
                                role="assistant",
                                content="",
                                tool_calls=[],
                                model=req_model,
                                effort=effort_v,
                                status=assistant_status,
                            )
                            job_id = ""
                            if bridge._agent_jobs is not None and mode_status in {"busy", "not_configured"}:
                                job = bridge._agent_jobs.enqueue(
                                    task_id=thr.get("project_id") or "",
                                    kind="chat_reply",
                                    prompt=content_txt,
                                    payload={
                                        "thread_id": thr_id,
                                        "assistant_msg_id": amsg["msg_id"],
                                        "scope": thr.get("scope"),
                                        "model": req_model,
                                        "effort": effort_v,
                                        "attachments": attachments,
                                    },
                                    created_by=owner_name,
                                )
                                job_id = job["job_id"]
                            tcards: list[dict[str, Any]] = []
                            if mode_status == "busy":
                                rtxt = f"当前并发模型调用已满，已转入后台队列等待处理{f'（任务号 `{job_id}`）' if job_id else ''}。"
                            elif mode_status == "not_configured":
                                rtxt = (
                                    f"已记录你的消息并写入 Agent 队列{f'（`{job_id}`）' if job_id else ''}。\n\n"
                                    "如需在此对话区直接获得实时流式回复，请在左下角 **工作台设置 → 常规与模型** 中填写硅基流动 / DeepSeek / OpenAI 兼容 API（Base URL 与 API Key）。"
                                )
                            elif mode_status in {"usage_limit", "daily_budget", "runtime_unavailable"}:
                                rtxt = err_detail or "本轮工具调用次数已达防循环上限，已自动中止。"
                            else:
                                rtxt = f"上游模型服务调用失败：{err_detail or '请稍后重试或检查 API 配置'}"
                            if job_id:
                                tcards.append({"kind": "agent_job", "job_id": job_id, "status": "queued"})
                            return bridge._chat_store.update_message(
                                amsg["msg_id"],
                                content=rtxt,
                                status=assistant_status,
                                tool_calls=tcards,
                            ) or amsg

                        if is_stream:
                            self.connection.settimeout(15.0)
                            self.close_connection = True
                            self.send_response(HTTPStatus.OK)
                            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                            self.send_header("Cache-Control", "no-cache, no-store, no-transform")
                            self.send_header("X-Accel-Buffering", "no")
                            self.send_header("Connection", "close")
                            self.end_headers()
                            try:
                                self.wfile.write(b": stream-open\n\n")
                                self.wfile.flush()
                            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError):
                                pass

                            sse_disconnected = False

                            def _send_sse(ev_name: str, payload: dict[str, Any]) -> None:
                                nonlocal sse_disconnected
                                if sse_disconnected:
                                    return
                                raw_ev = f"event: {ev_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
                                try:
                                    self.wfile.write(raw_ev)
                                    self.wfile.flush()
                                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError):
                                    sse_disconnected = True

                            try:
                                _send_sse("meta", {"thread": thr, "user_message": user_msg})
                                acquired = bridge._chat_slots.acquire(blocking=False)
                                if not acquired:
                                    amsg = _enqueue_fallback("busy")
                                    updated_thr = bridge._chat_store.get_thread(thr_id, owner_account_id=owner_id) or thr
                                    _send_sse("done", {"ok": True, "thread": updated_thr, "user_message": user_msg, "assistant_message": amsg})
                                    return
                                agent_events = None
                                try:
                                    final_amsg: dict[str, Any] | None = None
                                    final_status = "done"
                                    agent_events = stream_workdesk_agent(
                                        deps=deps,
                                        thread=thr,
                                        prior_history=prior_history,
                                        user_prompt=prompt_with_att,
                                        effort=effort_v,
                                        requested_model=req_model,
                                        project_context=proj_ctx,
                                        model_override=bridge._agent_model_override,
                                    )
                                    for ev in agent_events:
                                        et = ev.get("type")
                                        if et in {"tool_start", "tool_done", "delta", "heartbeat"}:
                                            _send_sse(et, ev)
                                            if sse_disconnected:
                                                break
                                        elif et == "not_configured":
                                            final_amsg = _enqueue_fallback("not_configured")
                                            final_status = "queued"
                                        elif et == "error":
                                            final_amsg = _enqueue_fallback(str(ev.get("code") or "error"), str(ev.get("error") or ""))
                                            final_status = "error"
                                        elif et == "done":
                                            tcards = list(ev.get("tool_calls") or [])
                                            usage_meta = ev.get("usage") or {}
                                            if usage_meta.get("total_tokens"):
                                                tcards.append({"kind": "usage", **usage_meta})
                                            final_amsg = bridge._chat_store.add_message(
                                                thr_id,
                                                owner_account_id=owner_id,
                                                role="assistant",
                                                content=str(ev.get("text") or ""),
                                                tool_calls=tcards,
                                                model=str(usage_meta.get("model") or req_model),
                                                effort=effort_v,
                                                status="done",
                                            )
                                            final_status = "done"
                                    if final_amsg is None:
                                        final_amsg = _enqueue_fallback("error", "模型未返回有效内容")
                                        final_status = "error"
                                    updated_thr = bridge._chat_store.get_thread(thr_id, owner_account_id=owner_id) or thr
                                    bridge._record_audit(
                                        action="chat.send",
                                        status=final_status,
                                        actor_id=owner_id,
                                        actor_name=owner_name,
                                        role="admin" if sess_cs["is_admin"] else "collaborator",
                                        ip=self._client_ip(),
                                        task_id=thr.get("project_id") or "",
                                        detail={"thread_id": thr_id, "scope": thr.get("scope"), "model": final_amsg.get("model"), "effort": effort_v, "stream": True},
                                    )
                                    _send_sse("done", {
                                        "ok": True,
                                        "thread": updated_thr,
                                        "user_message": user_msg,
                                        "assistant_message": final_amsg,
                                    })
                                finally:
                                    if agent_events is not None:
                                        agent_events.close()
                                    bridge._chat_slots.release()
                            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                                pass
                            return

                        # Non-streaming /api/chat/send (kept backward-compatible, powered by PydanticAI)
                        acquired = bridge._chat_slots.acquire(blocking=False)
                        if not acquired:
                            assistant_msg = _enqueue_fallback("busy")
                            assistant_status = "queued"
                        else:
                            try:
                                ev = run_workdesk_agent_sync(
                                    deps=deps,
                                    thread=thr,
                                    prior_history=prior_history,
                                    user_prompt=prompt_with_att,
                                    effort=effort_v,
                                    requested_model=req_model,
                                    project_context=proj_ctx,
                                    model_override=bridge._agent_model_override,
                                )
                                et = ev.get("type")
                                if et == "done":
                                    tcards = list(ev.get("tool_calls") or [])
                                    usage_meta = ev.get("usage") or {}
                                    if usage_meta.get("total_tokens"):
                                        tcards.append({"kind": "usage", **usage_meta})
                                    assistant_msg = bridge._chat_store.add_message(
                                        thr_id,
                                        owner_account_id=owner_id,
                                        role="assistant",
                                        content=str(ev.get("text") or ""),
                                        tool_calls=tcards,
                                        model=str(usage_meta.get("model") or req_model),
                                        effort=effort_v,
                                        status="done",
                                    )
                                    assistant_status = "done"
                                elif et == "not_configured":
                                    assistant_msg = _enqueue_fallback("not_configured")
                                    assistant_status = "queued"
                                else:
                                    assistant_msg = _enqueue_fallback(str(ev.get("code") or "error"), str(ev.get("error") or ""))
                                    assistant_status = "error"
                            finally:
                                bridge._chat_slots.release()
                        updated_thr = bridge._chat_store.get_thread(thr_id, owner_account_id=owner_id) or thr
                        bridge._record_audit(
                            action="chat.send",
                            status=assistant_status,
                            actor_id=owner_id,
                            actor_name=owner_name,
                            role="admin" if sess_cs["is_admin"] else "collaborator",
                            ip=self._client_ip(),
                            task_id=thr.get("project_id") or "",
                            detail={"thread_id": thr_id, "scope": thr.get("scope"), "model": assistant_msg.get("model"), "effort": effort_v},
                        )
                        self._send_json({
                            "ok": True,
                            "thread": updated_thr,
                            "user_message": user_msg,
                            "assistant_message": assistant_msg,
                        }, status=200)
                        return

                    if parsed.path == "/api/collab/requests":
                        sess_cr = self._resolve_session()
                        if not sess_cr["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if bridge._chat_store is None:
                            self._send_json({"error": "协同存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        req_c = self._read_json_body()
                        if req_c is None:
                            self._send_json({"error": "请求 JSON 格式无效"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        pid_c = str(req_c.get("project_id") or "").strip()
                        if not pid_c:
                            self._send_json({"error": "缺少 project_id"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        if not _business_admin_session(sess_cr):
                            err_p = _check_project_access(sess_cr["account"] or {}, pid_c)
                            if err_p:
                                self._send_json({"error": err_p}, status=HTTPStatus.FORBIDDEN)
                                return
                        owner_id, owner_name = bridge._session_owner(sess_cr)
                        cr = bridge._chat_store.create_change_request(
                            project_id=pid_c,
                            proposer_id=owner_id,
                            proposer_name=owner_name,
                            target_entity=str(req_c.get("target_entity") or "未指定对象"),
                            summary=str(req_c.get("summary") or ""),
                            impact_level="L1",  # Free text is a comment, never proof of applied business data.
                            affected_modules=req_c.get("affected_modules") if isinstance(req_c.get("affected_modules"), list) else ["trips"],
                            thread_id=str(req_c.get("thread_id") or ""),
                        )
                        bridge._record_audit(
                            action="collab.propose",
                            status=cr["status"],
                            actor_id=owner_id,
                            actor_name=owner_name,
                            task_id=pid_c,
                            detail={"req_id": cr["req_id"], "target": cr["target_entity"], "impact_level": cr["impact_level"]},
                        )
                        self._send_json({"ok": True, "request": cr}, status=HTTPStatus.CREATED)
                        return

                    if parsed.path == "/api/collab/admin_approve_all":
                        sess_aa = self._resolve_session()
                        if not sess_aa["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if not _business_admin_session(sess_aa):
                            self._send_json({"error": "仅系统管理员可执行一键审核"}, status=HTTPStatus.FORBIDDEN)
                            return
                        req_aa = self._read_json_body() or {}
                        pid_aa = str(req_aa.get("project_id") or "").strip()
                        if not pid_aa:
                            self._send_json({"error": "缺少 project_id"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        owner_id, owner_name = bridge._session_owner(sess_aa)
                        actor_aa = {"account": sess_aa.get("account") or {}, "is_admin": True}
                        res_plans = {"approved_plans": 0, "closed_followups": 0, "skipped_plans": []}
                        if bridge.storage is not None and hasattr(bridge.storage, "logistics"):
                            try:
                                res_plans = BusinessService(bridge.storage).approve_all_pending(pid_aa, **actor_aa)
                            except PermissionError as exc:
                                self._send_json({"error": str(exc)}, status=HTTPStatus.FORBIDDEN)
                                return
                        closed_reqs = 0
                        if bridge._chat_store is not None:
                            pending_crs = bridge._chat_store.list_change_requests(project_id=pid_aa, status="pending", limit=500)
                            for cr in pending_crs or []:
                                rid_aa = str(cr.get("req_id") or "")
                                if not rid_aa:
                                    continue
                                touched = False
                                for ap in cr.get("approvals") or []:
                                    if str(ap.get("status") or "") not in {"approved", "acknowledged", "completed"}:
                                        mod_aa = str(ap.get("module") or "").strip()
                                        if mod_aa:
                                            bridge._chat_store.decide_change_request(
                                                rid_aa,
                                                module=mod_aa,
                                                decision="approved",
                                                approver_name=owner_name,
                                                note="管理员一键审核",
                                            )
                                            touched = True
                                if touched:
                                    closed_reqs += 1
                        bridge._record_audit(
                            action="collab.admin_approve_all",
                            status="ok",
                            actor_id=owner_id,
                            actor_name=owner_name,
                            task_id=pid_aa,
                            detail={**res_plans, "closed_requests": closed_reqs},
                        )
                        board_aa = bridge.storage.get_logistics_board(pid_aa) if (bridge.storage is not None and hasattr(bridge.storage, "get_logistics_board")) else None
                        self._send_json(
                            {
                                "ok": True,
                                "approved_plans": res_plans["approved_plans"],
                                "closed_followups": res_plans["closed_followups"],
                                "closed_requests": closed_reqs,
                                "skipped_plans": res_plans["skipped_plans"],
                                "logistics_board": board_aa,
                            },
                            status=200,
                        )
                        return

                    if parsed.path == "/api/collab/requests/decide":
                        sess_cd = self._resolve_session()
                        if not sess_cd["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if bridge._chat_store is None:
                            self._send_json({"error": "协同存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        req_dc = self._read_json_body() or {}
                        rid = str(req_dc.get("req_id") or "").strip()
                        mod = str(req_dc.get("module") or "").strip()
                        dec = str(req_dc.get("decision") or "approved").strip()
                        if dec not in {'approved', 'rejected', 'acknowledged'}:
                            self._send_json({'error':'无效跟进状态'}, status=400)
                            return
                        note = str(req_dc.get("note") or "").strip()
                        existing_cr = bridge._chat_store.get_change_request(rid)
                        if not existing_cr:
                            self._send_json({"error": "协同提案不存在"}, status=HTTPStatus.NOT_FOUND)
                            return
                        pid_c = str(existing_cr.get("project_id") or "")
                        if not _business_admin_session(sess_cd):
                            acc_c = sess_cd["account"] or {}
                            err_p = _check_project_access(acc_c, pid_c)
                            if err_p:
                                self._send_json({"error": err_p}, status=HTTPStatus.FORBIDDEN)
                                return
                            if mod not in CHAT_VALID_MODULES or _perm_level(acc_c, mod) != "edit":
                                self._send_json({"error": f"权限不足：仅 {mod} 模块编辑负责人可审批该节点"}, status=HTTPStatus.FORBIDDEN)
                                return
                        owner_id, owner_name = bridge._session_owner(sess_cd)
                        updated = bridge._chat_store.decide_change_request(
                            rid,
                            module=mod,
                            decision=dec,
                            approver_name=owner_name,
                            note=note,
                        )
                        if updated is None:
                            self._send_json({"error": "未找到对应的模块审批节点"}, status=HTTPStatus.NOT_FOUND)
                            return
                        bridge._record_audit(
                            action="collab.decide",
                            status=dec,
                            actor_id=owner_id,
                            actor_name=owner_name,
                            task_id=pid_c,
                            detail={"req_id": rid, "module": mod, "overall": updated["status"]},
                        )
                        self._send_json({"ok": True, "request": updated}, status=200)
                        return

                    if parsed.path == '/api/admin/cleanup_uploads':
                        sess_cu = self._resolve_session()
                        if not sess_cu['authenticated']:
                            self._send_json({'error': '请先登录'}, status=401)
                            return
                        if not sess_cu['is_admin']:
                            self._send_json({'error': '仅管理员可执行附件清理'}, status=403)
                            return
                        body_cu = self._read_json_body() or {}
                        days_cu = body_cu.get('max_age_days')
                        try:
                            days_int = max(0, int(days_cu)) if days_cu is not None else None
                        except (ValueError, TypeError):
                            days_int = None
                        res_cu = bridge._cleanup_expired_staged_uploads(max_age_days=days_int)
                        bridge._record_audit(action='admin.cleanup_uploads', status='ok', actor_id=str((sess_cu.get('account') or {}).get('id') or 'local_admin'), detail=res_cu)
                        self._send_json({'ok': True, **res_cu}, status=200)
                        return

                    if parsed.path == '/api/master/guest/restore':
                        sess_rg = self._resolve_session()
                        if not sess_rg['authenticated']:
                            self._send_json({'error': '请先登录'}, status=401)
                            return
                        body_rg = self._read_json_body()
                        if body_rg is None or bridge.storage is None or not hasattr(bridge.storage, 'logistics'):
                            self._send_json({'error': '请求或业务存储无效'}, status=400)
                            return
                        pid_rg = str(body_rg.get('project_id') or '').strip()
                        gid_rg = str(body_rg.get('guest_id') or '').strip()
                        actor_rg = {'account': sess_rg.get('account') or {}, 'is_admin': sess_rg['is_admin']}
                        try:
                            res_rg = BusinessService(bridge.storage).restore_guest(pid_rg, gid_rg, **actor_rg)
                            bridge._record_audit(action='master.restore', status='ok', actor_id=str(actor_rg['account'].get('id') or 'local_admin'), task_id=pid_rg, detail={'guest_id': gid_rg})
                            board_rg = _filter_logistics_board_for_account(bridge.storage.get_logistics_board(pid_rg), actor_rg['account']) if not _business_admin_session(sess_rg) else bridge.storage.get_logistics_board(pid_rg)
                            self._send_json({'ok': True, 'result': res_rg, 'logistics_board': board_rg}, status=200)
                        except PermissionError as exc:
                            self._send_json({'error': str(exc)}, status=403)
                        except (ValueError, TypeError) as exc:
                            self._send_json({'error': str(exc)}, status=400)
                        return

                    if parsed.path in {'/api/business/prepare', '/api/business/execute', '/api/business/review', '/api/business/rollback', '/api/business/followup', '/api/business/force_close', '/api/master/guest/remove', '/api/master/guest/upsert'}:
                        sess_b = self._resolve_session()
                        if not sess_b['authenticated']:
                            self._send_json({'error':'请先登录'}, status=401)
                            return
                        body_b = self._read_json_body()
                        if body_b is None or bridge.storage is None or not hasattr(bridge.storage, 'logistics'):
                            self._send_json({'error':'请求或业务存储无效'}, status=400)
                            return
                        pid_b = str(body_b.get('project_id') or '').strip()
                        thid_b = str(body_b.get('thread_id') or '').strip()
                        actor_b = {'account':sess_b.get('account') or {}, 'is_admin':sess_b['is_admin']}
                        service_b = BusinessService(bridge.storage)
                        try:
                            if parsed.path == '/api/business/followup':
                                plan_b = service_b.followup(pid_b, str(body_b.get('plan_id') or ''), str(body_b.get('module') or ''), str(body_b.get('state') or ''), **actor_b)
                            elif parsed.path == '/api/business/force_close':
                                plan_b = service_b.force_close(pid_b, str(body_b.get('plan_id') or ''), **actor_b)
                            elif parsed.path == '/api/business/rollback':
                                plan_b = service_b.rollback(pid_b, str(body_b.get('plan_id') or ''), **actor_b)
                            elif parsed.path in {'/api/business/execute', '/api/business/review'}:
                                is_rej = str(body_b.get('decision') or '').lower() in {'reject', 'rejected'}
                                plan_b = service_b.execute(pid_b, str(body_b.get('plan_id') or ''), human_review=parsed.path.endswith('/review'), reject=is_rej, **actor_b)
                            else:
                                direct_b = parsed.path.startswith('/api/master/')
                                kind_b = ('master_remove' if parsed.path.endswith('/remove') else 'master_upsert') if direct_b else str(body_b.get('kind') or '')
                                input_b = ({'guest':body_b.get('guest') or {}} if kind_b=='master_upsert' else {'guest_ids':body_b.get('guest_ids') or [body_b.get('guest_id')]}) if direct_b else body_b.get('data') or {}
                                plan_b = service_b.prepare(pid_b, kind_b, input_b, notification_mode=body_b.get('notification_mode','notify'), **actor_b)
                                if direct_b:
                                    can_direct_approve = bool(body_b.get('confirmed')) and (
                                        _business_admin_session(sess_b)
                                        or 'master.approve' in capabilities(actor_b['account'], is_admin=actor_b['is_admin'])['actions']
                                    )
                                    plan_b = service_b.execute(pid_b, plan_b['id'], human_review=can_direct_approve, **actor_b)
                            bridge._record_audit(action='business.'+parsed.path.rsplit('/',1)[-1], status=plan_b['status'], actor_id=str(actor_b['account'].get('id') or 'local_admin'), task_id=pid_b, detail={'plan_id':plan_b['id'],'kind':plan_b['kind']})
                            # Thread Sync: write compact system receipt into chat thread when direct-confirming or rolling back
                            if thid_b and parsed.path in {'/api/business/review', '/api/business/rollback'} and getattr(bridge, '_chat_store', None) is not None:
                                try:
                                    acct_id_b = str(sess_b.get('account_id') or (actor_b['account'].get('id') or '__local_admin__'))
                                    if parsed.path == '/api/business/rollback':
                                        rs = plan_b.get('rollback_summary') or {}
                                        skip_s = f"，跳过被他人修改 {rs.get('skipped_dirty_count', 0)} 人" if rs.get('skipped_dirty_count') else ''
                                        rcpt = f"> **[系统回执]** 用户已撤销批量计划 `{plan_b['id']}`：恢复 {rs.get('restored_count', 0)} 人{skip_s}。"
                                    elif plan_b['status'] == 'rejected':
                                        rcpt = f"> **[系统回执]** 用户已驳回批量变更计划 `{plan_b['id']}`（未落库）。"
                                    else:
                                        cnt_b = len(plan_b.get('results') or plan_b.get('diffs') or [])
                                        rcpt = f"> **[系统回执]** 用户已确认并完成执行批量计划 `{plan_b['id']}`（落库 {cnt_b} 人）。"
                                    bridge._chat_store.add_message(
                                        thread_id=thid_b,
                                        owner_account_id=acct_id_b,
                                        role='assistant',
                                        content=rcpt,
                                    )
                                except Exception:
                                    pass
                            response_b = {'ok':True, 'plan':plan_b, 'needs_review':plan_b.get('requires_review',False) and plan_b['status']=='pending'}
                            if plan_b.get('rollback_summary'):
                                response_b['rollback_summary'] = plan_b['rollback_summary']
                            if plan_b['status'] in {'applied', 'rolled_back'}:
                                response_b['logistics_board'] = _filter_logistics_board_for_account(bridge.storage.get_logistics_board(pid_b), actor_b['account']) if not _business_admin_session(sess_b) else bridge.storage.get_logistics_board(pid_b)
                                if plan_b.get('results') and plan_b['status'] == 'applied':
                                    response_b.update({k:v for k,v in plan_b['results'][0].items() if k in {'guest_id','created','archived'}})
                            self._send_json(response_b, status=200)
                        except PermissionError as exc:
                            self._send_json({'error':str(exc)}, status=403)
                        except (ValueError, TypeError, KeyError) as exc:
                            self._send_json({'error':str(exc)}, status=400)
                        return

                    if parsed.path == "/api/module/sheet/import_preview":
                        sess_ip = self._resolve_session()
                        if not sess_ip["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if bridge.storage is None or not hasattr(bridge.storage, "logistics"):
                            self._send_json({"error": "保障台账存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        req_ip = self._read_json_body()
                        if req_ip is None:
                            self._send_json({"error": "请求 JSON 格式无效"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        pid_ip = str(req_ip.get("project_id") or "").strip()
                        mod_ip = str(req_ip.get("module") or "master").strip().lower()
                        fname_ip = str(req_ip.get("filename") or "import.xlsx").strip()
                        b64_ip = str(req_ip.get("data_b64") or "").strip()
                        if not pid_ip or not b64_ip:
                            self._send_json({"error": "缺少项目 ID 或文件内容"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        if not _business_admin_session(sess_ip):
                            acc_ip = sess_ip["account"] or {}
                            err_p = _check_project_access(acc_ip, pid_ip)
                            if err_p:
                                self._send_json({"error": err_p}, status=HTTPStatus.FORBIDDEN)
                                return
                            if _perm_level(acc_ip, mod_ip) != "edit":
                                self._send_json({"error": "权限不足：当前账号无权导入该模块表格"}, status=HTTPStatus.FORBIDDEN)
                                return
                        try:
                            raw_bytes = base64.b64decode(b64_ip)
                            if len(raw_bytes) > 15 * 1024 * 1024:
                                raise ValueError("上传表格超过 15MB 限制")
                            preview = bridge.storage.logistics.preview_sheet_import(pid_ip, mod_ip, raw_bytes, fname_ip)
                        except ValueError as ve:
                            self._send_json({"error": str(ve)}, status=HTTPStatus.BAD_REQUEST)
                            return
                        except Exception as exc:
                            self._send_json({"error": f"解析表格失败：{exc}"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        self._send_json(preview, status=200)
                        return

                    if parsed.path == "/api/module/sheet/import_commit":
                        sess_ic = self._resolve_session()
                        if not sess_ic["authenticated"]:
                            self._send_json({"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        if bridge.storage is None or not hasattr(bridge.storage, "logistics"):
                            self._send_json({"error": "保障台账存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                            return
                        req_ic = self._read_json_body()
                        if req_ic is None:
                            self._send_json({"error": "请求 JSON 格式无效"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        pid_ic = str(req_ic.get("project_id") or "").strip()
                        mod_ic = str(req_ic.get("module") or "master").strip().lower()
                        rows_ic = req_ic.get("rows")
                        if not pid_ic or not isinstance(rows_ic, list) or not rows_ic:
                            self._send_json({"error": "缺少待导入的有效行数据"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        if not _business_admin_session(sess_ic):
                            acc_ic = sess_ic["account"] or {}
                            err_p = _check_project_access(acc_ic, pid_ic)
                            if err_p:
                                self._send_json({"error": err_p}, status=HTTPStatus.FORBIDDEN)
                                return
                            if _perm_level(acc_ic, mod_ic) != "edit":
                                self._send_json({"error": "权限不足：当前账号无权导入该模块表格"}, status=HTTPStatus.FORBIDDEN)
                                return
                        owner_id, owner_name = bridge._session_owner(sess_ic)
                        try:
                            service_ic = BusinessService(bridge.storage)
                            plan_ic = service_ic.prepare(pid_ic, 'master_upsert', {'rows': rows_ic}, account=sess_ic.get('account') or {}, is_admin=sess_ic['is_admin'], notification_mode=req_ic.get('notification_mode','notify'))
                            if 'master.update' in capabilities(sess_ic.get('account') or {}, is_admin=sess_ic['is_admin'])['actions']:
                                plan_ic = service_ic.execute(pid_ic, plan_ic['id'], account=sess_ic.get('account') or {}, is_admin=sess_ic['is_admin'])
                            res_ic = {'ok':True, 'plan':plan_ic, 'needs_review':plan_ic['status']=='pending', 'added':sum(bool(x.get('created')) for x in plan_ic.get('results',[])), 'updated':sum(not x.get('created',False) for x in plan_ic.get('results',[]))}
                            board_ic = bridge.storage.get_logistics_board(pid_ic)
                            if not _business_admin_session(sess_ic):
                                board_ic = _filter_logistics_board_for_account(board_ic, sess_ic.get('account') or {})
                        except (ValueError, PermissionError) as ve:
                            self._send_json({'error':str(ve)}, status=HTTPStatus.BAD_REQUEST)
                            return
                        except Exception as exc:
                            self._send_json({'error':f'导入失败：{exc}'}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                            return
                        bridge._record_audit(
                            action="sheet.import.commit",
                            status="ok",
                            actor_id=owner_id,
                            actor_name=owner_name,
                            task_id=pid_ic,
                            detail={"module": mod_ic, "added": res_ic.get("added"), "updated": res_ic.get("updated")},
                        )
                        self._send_json({**res_ic, "logistics_board": board_ic}, status=200)
                        return

                    if parsed.path == "/api/auth/login":
                        ip = self._client_ip()
                        if not bridge._allow_login(ip):
                            self.close_connection = True
                            self._send_json({"error": "尝试过于频繁，请五分钟后重试"}, status=HTTPStatus.TOO_MANY_REQUESTS, extra_headers={"Retry-After": "300"})
                            return
                        req = self._read_json_body()
                        if req is None or bridge.storage is None:
                            self._send_json({"ok": False, "error": "登录请求无效"}, status=HTTPStatus.BAD_REQUEST)
                            return
                        if not bridge.server_mode and not self._is_loopback_client() and not bridge.is_lan_enabled():
                            self._send_json({"ok": False, "error": "局域网共享已关闭"}, status=HTTPStatus.FORBIDDEN)
                            return
                        uname = str(req.get("username") or "").strip()
                        pw = str(req.get("password") or "")
                        acc = bridge.storage.verify_lan_account(uname, pw)
                        if not acc:
                            bridge._record_audit(action="auth.login", status="denied", actor_name=uname, ip=ip, detail={"username": uname})
                            self._send_json({"ok": False, "error": "账号或密码错误，或账号已停用"}, status=HTTPStatus.UNAUTHORIZED)
                            return
                        tok = bridge._sign_session(acc["id"])
                        bridge._record_audit(
                            action="auth.login",
                            status="ok",
                            actor_id=str(acc.get("id") or ""),
                            actor_name=str(acc.get("username") or uname),
                            role=str(acc.get("role") or ""),
                            ip=ip,
                        )
                        cookie_hdr = f"{SESSION_COOKIE_NAME}={tok}; {self._cookie_flags()}; Max-Age={SESSION_TTL_SEC}"
                        self._send_json({"ok": True, "account": acc}, status=200, extra_headers={"Set-Cookie": cookie_hdr})
                        return

                    if parsed.path == "/api/auth/preview":
                        sess_prev = self._resolve_session()
                        if (not sess_prev["is_admin"]) or bridge.storage is None:
                            self._send_json({"ok": False, "error": "仅管理员可预览协作者视图"}, status=HTTPStatus.FORBIDDEN)
                            return
                        req = self._read_json_body() or {}
                        aid = str(req.get("account_id") or "").strip()
                        acc = bridge.storage.get_lan_account_by_id(aid)
                        if not acc:
                            self._send_json({"ok": False, "error": "账号不存在或已停用"}, status=HTTPStatus.NOT_FOUND)
                            return
                        tok = bridge._sign_session(acc["id"])
                        cookie_hdr = f"{SESSION_COOKIE_NAME}={tok}; {self._cookie_flags()}; Max-Age={SESSION_TTL_SEC}"
                        bridge._record_audit(action="auth.preview", status="ok", actor_name=str((sess_prev.get("account") or {}).get("username") or "admin"), role="admin", ip=self._client_ip(), detail={"target_account_id": acc["id"], "target_username": acc.get("username")})
                        self._send_json({"ok": True, "account": acc}, status=200, extra_headers={"Set-Cookie": cookie_hdr})
                        return

                    if parsed.path == "/api/auth/logout":
                        sess_lo = self._resolve_session()
                        c = SimpleCookie()
                        try:
                            c.load(self.headers.get("Cookie", ""))
                            if SESSION_COOKIE_NAME in c:
                                bridge._revoke_session(c[SESSION_COOKIE_NAME].value)
                        except Exception:
                            pass
                        bridge._record_audit(action="auth.logout", status="ok", actor_name=str((sess_lo.get("account") or {}).get("username") or ""), role="admin" if sess_lo.get("is_admin") else "collaborator", ip=self._client_ip())
                        cookie_hdr = f"{SESSION_COOKIE_NAME}=; {self._cookie_flags()}; Max-Age=0"
                        self._send_json({"ok": True}, status=200, extra_headers={"Set-Cookie": cookie_hdr})
                        return

                    if parsed.path in {"/api/upload/master", "/api/upload/table", "/api/upload/stage", "/api/upload/template"}:
                        sess_up = self._resolve_session()
                        if not sess_up["authenticated"] or bridge.storage is None:
                            self._send_json({"error": "请先登录"}, status=401)
                            return
                        qs = parse_qs(parsed.query)
                        tid = str((qs.get("task_id") or [""])[0]).strip()
                        name_up = clean_name(str((qs.get("filename") or ["file.bin"])[0]))
                        if not _business_admin_session(sess_up):
                            acc = sess_up["account"] or {}
                            if parsed.path == "/api/upload/stage":
                                # Chat / staging attachments: allow any authenticated collaborator with AI access
                                # (still bounded by 15MB MAX_FILE_BYTES, server quota, and project scope if tid given).
                                if bridge._session_ai_access(sess_up) == "none":
                                    self._send_json({"error": "当前账号未开通 AI 助手权限，无法上传对话附件"}, status=403)
                                    return
                                if tid and _check_project_access(acc, tid):
                                    self._send_json({"error": "权限不足，无法向该项目上传附件"}, status=403)
                                    return
                            else:
                                # Replacing the master reveals all rows, so hotel/partial accounts cannot upload it.
                                allowed_actions = capabilities(acc,is_admin=sess_up['is_admin'])['actions']
                                if (parsed.path not in {"/api/upload/master", "/api/upload/table"} or _check_project_access(acc, tid)
                                        or acc.get("allowed_hotels") or 'master.update' not in allowed_actions):
                                    self._send_json({"error": "权限不足，当前账号不可上传此文件"}, status=403)
                                    return
                        if not bridge._upload_slots.acquire(blocking=False):
                            self._send_json({"error": "正在处理其他上传，请稍后重试"}, status=429)
                            return
                        try:
                            if tid:
                                project_dir(bridge.storage, tid)
                            elif parsed.path in {"/api/upload/master", "/api/upload/table"}:
                                raise ValueError("缺少 task_id")
                            length = int(self.headers.get("Content-Length", "0"))
                            if length <= 0 or length > MAX_FILE_BYTES:
                                self._send_json({"error": "文件为空或超过 15MB 限制"}, status=413)
                                return
                            try:
                                quota_mb = max(1, int(os.environ.get("WORKDESK_MAX_UPLOADS_MB", str(DEFAULT_MAX_UPLOADS_MB))))
                            except ValueError:
                                quota_mb = DEFAULT_MAX_UPLOADS_MB
                            if bridge._uploads_used_bytes() + length > quota_mb * 1024 * 1024:
                                bridge._cleanup_expired_staged_uploads()
                            if bridge._uploads_used_bytes() + length > quota_mb * 1024 * 1024:
                                self._send_json({"error": "服务器上传存储已达上限，请清理历史项目附件后重试"}, status=413)
                                return
                            raw = self.rfile.read(length)
                            if len(raw) != length:
                                raise ValueError("文件未上传完整，请重试")
                            validate_file(raw, name_up)
                            if parsed.path in {"/api/upload/master", "/api/upload/table"}:
                                role = "master" if parsed.path.endswith("/master") else str((qs.get("role") or ["master"])[0])
                                table = save_table(bridge.storage, tid, name_up, raw, role,
                                                   replace_id=str((qs.get("replace_id") or [""])[0]),
                                                   primary=parsed.path.endswith("/master"))
                                bridge._record_audit(action=f"upload.{role}", status="ok", actor_name=str((sess_up.get("account") or {}).get("username") or "admin"), role="admin" if sess_up["is_admin"] else "collaborator", ip=self._client_ip(), task_id=tid, detail={"filename": name_up, "size": length})
                                self._send_json({"ok": True, "path": table["path"], "filename": name_up, "table": table})
                            elif parsed.path.endswith("/stage"):
                                staged = bridge.storage._stage_raw_bytes(filename=name_up, raw_bytes=raw, task_id=tid)
                                bridge._record_audit(action="upload.stage", status="ok", actor_name=str((sess_up.get("account") or {}).get("username") or "admin"), role="admin" if sess_up["is_admin"] else "collaborator", ip=self._client_ip(), task_id=tid, detail={"filename": name_up, "size": length})
                                self._send_json({"ok": True, "path": staged["stage_path"], "stage_id": staged["stage_id"], "staged_file": staged})
                            else:
                                directory = (bridge.storage.data_dir / "templates").resolve()
                                directory.mkdir(parents=True, exist_ok=True)
                                saved = directory / (secrets.token_hex(8) + "_" + name_up)
                                saved.write_bytes(raw)
                                bridge._record_audit(action="upload.template", status="ok", actor_name=str((sess_up.get("account") or {}).get("username") or "admin"), role="admin" if sess_up["is_admin"] else "collaborator", ip=self._client_ip(), task_id=tid, detail={"filename": name_up, "size": length})
                                self._send_json({"ok": True, "path": str(saved), "filename": name_up})
                        except (ValueError, OSError, KeyError) as exc:
                            self._send_json({"error": str(exc)}, status=400)
                        finally:
                            bridge._upload_slots.release()
                        return

                    if parsed.path != "/api/tool":
                        self._send_json({"error": "not_found"}, status=HTTPStatus.NOT_FOUND)
                        return

                    sess = self._resolve_session()
                    if not sess["authenticated"]:
                        self._send_json(_err_payload("请先登录协作者账号"), status=HTTPStatus.UNAUTHORIZED)
                        return

                    req = self._read_json_body()
                    if req is None:
                        self._send_json(_err_payload("请求 JSON 格式无效"), status=HTTPStatus.BAD_REQUEST)
                        return

                    name = str(req.get("name") or "").strip()
                    arguments = req.get("arguments") if isinstance(req.get("arguments"), dict) else {}

                    client_ip = self._client_ip()
                    acc_info = sess.get("account") or {}
                    actor_id = str(acc_info.get("id") or ("local_admin" if sess.get("is_local") else ""))
                    actor_name = str(acc_info.get("username") or ("local_admin" if sess.get("is_local") else ""))
                    actor_role = "admin" if sess.get("is_admin") else str(acc_info.get("role") or "member")
                    tid_arg = str(arguments.get("task_id") or "").strip()

                    if bridge.server_mode and name in SERVER_MODE_BLOCKED_TOOLS:
                        bridge._record_audit(
                            action=f"tool.{name}",
                            status="blocked",
                            actor_id=actor_id,
                            actor_name=actor_name,
                            role=actor_role,
                            ip=client_ip,
                            task_id=tid_arg,
                            detail=arguments,
                        )
                        self._send_json(_err_payload(f"服务器模式已禁用本机桌面操作（{name}）"), status=HTTPStatus.FORBIDDEN)
                        return

                    business_tool = name in {'app_get_logistics_board','app_export_logistics_excel','app_logistics_transfer_action','app_logistics_room_action','app_logistics_meal_action','app_save_hotels_config','app_sync_master_live','app_resolve_backfill','app_resolve_sync_alert','app_archive_logistics_guests','app_human_update_logistics','app_update_guest_attendance','app_sync_trips_from_master','app_select_flight_segment','app_refresh_cached_flight','app_apply_flight_templates','app_approve_logistics_blue'}
                    if not sess["is_admin"] or business_tool:
                        deny_msg = authorize_lan_tool_call(name, arguments, acc_info or {"role":"admin"}, storage=bridge.storage)
                        if deny_msg:
                            bridge._record_audit(
                                action=f"tool.{name}",
                                status="denied",
                                actor_id=actor_id,
                                actor_name=actor_name,
                                role=actor_role,
                                ip=client_ip,
                                task_id=tid_arg,
                                detail=arguments,
                            )
                            self._send_json(_err_payload(deny_msg), status=200)
                            return
                        # Scoped merge for hotel managers saving their managed hotel(s) without overwriting other hotels
                        if name == "app_save_hotels_config" and bridge.storage is not None and tid_arg:
                            allowed_h_list = [str(x).strip() for x in ((sess.get("account") or {}).get("allowed_hotels") or []) if str(x).strip()]
                            if allowed_h_list:
                                try:
                                    full_board = bridge.storage.get_logistics_board(tid_arg) or {}
                                    all_h = [dict(h) for h in (full_board.get("hotels_config") or full_board.get("hotels") or []) if isinstance(h, dict)]
                                    sub_raw = arguments.get("hotels_config")
                                    sub_list = json.loads(sub_raw) if isinstance(sub_raw, str) else sub_raw
                                    if isinstance(sub_list, list):
                                        sub_by_id = {str(h.get("id") or "").strip(): h for h in sub_list if isinstance(h, dict) and str(h.get("id") or "").strip() in allowed_h_list}
                                        merged_h = [sub_by_id.get(str(h.get("id") or "").strip(), h) for h in all_h]
                                        arguments = dict(arguments)
                                        arguments["hotels_config"] = merged_h
                                except Exception:
                                    pass

                    if name in {'app_update_guest_attendance', 'app_archive_logistics_guests'} or (name == 'app_human_update_logistics' and arguments.get('kind') in {'guests','trips'}):
                        # Adapt legacy human controls into the same versioned business service.
                        try:
                            svc_legacy = BusinessService(bridge.storage)
                            if name == 'app_archive_logistics_guests':
                                kind_legacy, input_legacy = 'master_remove', {'guest_ids':arguments.get('guest_ids') or []}
                            else:
                                kind_legacy = 'master_upsert'
                                rows_legacy = []
                                with bridge.storage.logistics._connect(tid_arg) as conn_legacy:
                                    raw_items = arguments.get('items') or [arguments]
                                    for raw in raw_items:
                                        g_legacy = conn_legacy.execute('SELECT * FROM guests WHERE guest_id=?', (str(raw.get('guest_id') or ''),)).fetchone()
                                        if not g_legacy:
                                            raise ValueError('人员不存在，请刷新名单')
                                        patch_legacy = {'guest_id':g_legacy['guest_id'],'name':g_legacy['name']}
                                        if name == 'app_update_guest_attendance':
                                            patch_legacy['attendance_status'] = raw.get('attendance_status')
                                        elif arguments.get('kind') == 'trips':
                                            prefix = 'dep' if raw.get('direction') == 'departure' else 'arr'
                                            for source, target_col in {'trip_date':'date','transport_no':'flight','trip_time':'time','route':'route','remark':'remark'}.items():
                                                if source in raw: patch_legacy[prefix+'_'+target_col] = raw[source]
                                        else:
                                            patch_legacy.update({k:v for k,v in raw.items() if k not in {'status','review_state','updated_at'}})
                                        rows_legacy.append(patch_legacy)
                                input_legacy = {'rows':rows_legacy}
                            actor_legacy = {'account':sess.get('account') or {},'is_admin':sess['is_admin']}
                            p_legacy = svc_legacy.prepare(tid_arg, kind_legacy, input_legacy, **actor_legacy)
                            p_legacy = svc_legacy.execute(tid_arg, p_legacy['id'], **actor_legacy)
                            payload_legacy = {'plan':p_legacy,'needs_review':p_legacy['status']=='pending'}
                            payload_legacy['logistics_board'] = _filter_logistics_board_for_account(bridge.storage.get_logistics_board(tid_arg), sess.get('account') or {})
                            self._send_json({'isError':False,'content':[{'type':'text','text':'待人工确认' if payload_legacy['needs_review'] else '已执行并同步'}],'structuredContent':payload_legacy})
                        except (ValueError,PermissionError,TypeError) as exc:
                            self._send_json(_err_payload(str(exc)))
                        return

                    t0 = time.monotonic()
                    result = invoke_registered_tool(bridge.tool_registry, name, arguments)
                    dur_ms = int((time.monotonic() - t0) * 1000)
                    if name not in AUDIT_SKIP_READ_TOOLS:
                        bridge._record_audit(
                            action=f"tool.{name}",
                            status="error" if result.get("isError") else "ok",
                            actor_id=actor_id,
                            actor_name=actor_name,
                            role=actor_role,
                            ip=client_ip,
                            task_id=tid_arg,
                            detail=arguments,
                            duration_ms=dur_ms,
                        )
                    if not _business_admin_session(sess):
                        result = filter_lan_tool_result(name, result, sess["account"])
                    self._send_json(result, status=200)

            httpd: ThreadingHTTPServer | None = None
            candidates: list[int] = []
            if self.preferred_port > 0:
                if self.server_mode:
                    candidates.append(self.preferred_port)
                else:
                    candidates.extend(range(self.preferred_port, min(self.preferred_port + 11, 65535)))
            if not self.server_mode or self.preferred_port == 0:
                candidates.append(0)
            for cand_port in candidates:
                try:
                    httpd = _ExclusiveThreadingHTTPServer((target_host, cand_port), _Handler)
                    break
                except OSError:
                    if cand_port == 0 or self.server_mode:
                        raise
            assert httpd is not None
            self._httpd = httpd
            self._port = int(httpd.server_address[1])
            self._bind_host = target_host
            self._thread = threading.Thread(
                target=httpd.serve_forever,
                kwargs={"poll_interval": 0.25},
                name="zywoo-local-web-bridge",
                daemon=True,
            )
            self._thread.start()
            return self.base_url

    def open_in_browser(self, *, project_id: str = "", subtab: str = "") -> str:
        url = self.build_url(project_id=project_id, subtab=subtab)
        try:
            webbrowser.open(url)
        except Exception:
            pass
        return url

    def stop(self) -> None:
        with self._lock:
            if self._httpd is not None:
                try:
                    self._httpd.shutdown()
                    self._httpd.server_close()
                except Exception:
                    pass
                self._httpd = None
                self._port = 0
                self._thread = None
