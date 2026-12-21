"""Dashboard, module sheets, exports, uploads & /api/tool gateway routes."""
from __future__ import annotations

import base64
import datetime
from http import HTTPStatus
import io
import json
import os
from pathlib import Path
import secrets
import tempfile
import time
from typing import Any
from urllib.parse import quote as _url_quote
import zipfile

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from business_policy import capabilities, dashboard_layout, dashboard_modules, require as require_business
from business_service import BusinessService
from cloud_files import MAX_FILE_BYTES, clean_name, project_archive_file, project_dir, resolve_download, save_table, validate_file
from domains.dashboard_details import filter_dashboard_payload, scope_dashboard_board
from domains.dashboard_stats import build_project_dashboard
from domains.module_specs import PEER_MODULES, build_module_sheet_rows, get_module_spec
from web.auth import (
    _business_admin_session,
    _check_project_access,
    _export_access_error,
    _filter_logistics_board_for_account,
    _perm_level,
    authorize_lan_tool_call,
    filter_lan_tool_result,
    resolve_session,
)
from web.helpers import (
    AUDIT_SKIP_READ_TOOLS,
    DEFAULT_MAX_UPLOADS_MB,
    SERVER_MODE_BLOCKED_TOOLS,
    _err_payload,
    bytes_resp,
    client_ip,
    file_download_resp,
    invoke_registered_tool,
    json_resp,
    read_json_body,
)

_BUSINESS_TOOLS = frozenset({
    "app_get_logistics_board",
    "app_export_logistics_excel",
    "app_logistics_transfer_action",
    "app_logistics_room_action",
    "app_logistics_meal_action",
    "app_save_hotels_config",
    "app_sync_master_live",
    "app_resolve_backfill",
    "app_resolve_sync_alert",
    "app_archive_logistics_guests",
    "app_human_update_logistics",
    "app_update_guest_attendance",
    "app_sync_trips_from_master",
    "app_select_flight_segment",
    "app_refresh_cached_flight",
    "app_apply_flight_templates",
    "app_approve_logistics_blue",
})


def _check_get_business_gate(bridge: Any, request: Request, sess: dict[str, Any]) -> Response | None:
    path = request.url.path
    export_route = path.startswith("/api/download/") or path == "/api/module/sheet/export"
    scoped_route = path in {"/api/module/sheet", "/api/module/sheet/export", "/api/download/master", "/api/project/dashboard"}
    if not (export_route or scoped_route):
        return None
    if not sess["authenticated"]:
        return json_resp(bridge, {"error": "请先登录"}, status=401)
    qs = request.query_params
    gate_pid = str(qs.get("project_id") or qs.get("task_id") or "")
    gate_mod = str(qs.get("module") or "master")
    try:
        if export_route:
            require_business(sess.get("account") or {}, gate_pid, "exports.download", is_admin=sess["is_admin"])
        if scoped_route and path != "/api/project/dashboard":
            require_business(sess.get("account") or {}, gate_pid, gate_mod + ".read", is_admin=sess["is_admin"])
    except PermissionError as exc:
        return json_resp(bridge, {"error": str(exc)}, status=403)
    return None


def data_routes(bridge: Any) -> list[Route]:
    async def project_dashboard(request: Request):
        sess = resolve_session(bridge, request)
        gate_err = _check_get_business_gate(bridge, request, sess)
        if gate_err is not None:
            return gate_err
        qs = request.query_params
        pid_d = str(qs.get("project_id") or "").strip()
        if not pid_d:
            return json_resp(bridge, {"error": "缺少 project_id"}, status=HTTPStatus.BAD_REQUEST)
        acc_d = sess.get("account") or {}
        modules_d = dashboard_modules(acc_d, is_admin=sess["is_admin"])
        if not _business_admin_session(sess):
            err_p = _check_project_access(acc_d, pid_d)
            if err_p:
                return json_resp(bridge, {"error": err_p}, status=HTTPStatus.FORBIDDEN)
            if not modules_d:
                return json_resp(bridge, {"error": "权限不足：当前账号未开放任何项目态势板块"}, status=HTTPStatus.FORBIDDEN)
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
            if hasattr(bridge.storage, "get_logistics_board"):
                try:
                    board_d = bridge.storage.get_logistics_board(pid_d)
                except Exception:
                    board_d = None
                    board_err = "业务数据暂时不可用，请稍后刷新"
        if not _business_admin_session(sess) and isinstance(board_d, dict):
            board_d = scope_dashboard_board(board_d, acc_d)
        day_d = str(qs.get("day") or "")
        if day_d:
            try:
                datetime.date.fromisoformat(day_d)
            except ValueError:
                return json_resp(bridge, {"error": "日期格式无效"}, status=400)
            board_d = {**(board_d or {}), "selected_day": day_d}
        pending_cr = 0
        if bridge.storage is not None:
            try:
                pending_cr = sum(
                    r.get("status") == "pending" and r.get("requires_review", False)
                    for r in BusinessService(bridge.storage).feed(pid_d, account=acc_d, is_admin=sess["is_admin"])
                )
            except Exception:
                pending_cr = 0
        payload_d = build_project_dashboard(board_d, project_id=pid_d, project_title=proj_title, pending_collab_count=pending_cr)
        filter_dashboard_payload(payload_d, modules_d)
        owner_d = str(acc_d.get("id") or "local_admin")
        pref_d = bridge.storage.get_dashboard_preferences(owner_d) if (bridge.storage and hasattr(bridge.storage, "get_dashboard_preferences")) else None
        saved_layout = pref_d.get("layout") if isinstance(pref_d, dict) else pref_d
        saved_prefs = pref_d.get("preferences") if isinstance(pref_d, dict) and isinstance(pref_d.get("preferences"), dict) else {}
        payload_d["layout"] = dashboard_layout(saved_layout, modules=modules_d)
        payload_d["preferences"] = saved_prefs
        payload_d["preferences_saved"] = pref_d is not None
        if board_err:
            payload_d["warning"] = board_err
        return json_resp(bridge, payload_d, status=200)

    async def dashboard_preferences(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=401)
        req_dp = await read_json_body(request)
        if not isinstance(req_dp, dict):
            return json_resp(bridge, {"error": "看板配置格式无效"}, status=400)
        has_layout = "layout" in req_dp
        has_prefs = "preferences" in req_dp
        if (not has_layout and not has_prefs) or (has_layout and not isinstance(req_dp.get("layout"), list)) or (has_prefs and not isinstance(req_dp.get("preferences"), dict)):
            return json_resp(bridge, {"error": "看板配置格式无效"}, status=400)
        acc_dp = sess.get("account") or {}
        owner_dp = str(acc_dp.get("id") or "local_admin")
        mods_dp = dashboard_modules(acc_dp, is_admin=sess["is_admin"])
        if bridge.storage is None or not hasattr(bridge.storage, "save_dashboard_preferences"):
            return json_resp(bridge, {"error": "偏好存储暂不可用"}, status=503)
        existing_dp = bridge.storage.get_dashboard_preferences(owner_dp) if hasattr(bridge.storage, "get_dashboard_preferences") else None
        prev_layout = existing_dp.get("layout") if isinstance(existing_dp, dict) else existing_dp
        prev_prefs = dict(existing_dp.get("preferences")) if isinstance(existing_dp, dict) and isinstance(existing_dp.get("preferences"), dict) else {}
        layout_dp = dashboard_layout(req_dp["layout"] if has_layout else prev_layout, modules=mods_dp)
        if has_prefs:
            for k_p, v_p in req_dp["preferences"].items():
                if k_p in {"palette_id", "custom_colors", "kpi_style", "widgets"}:
                    prev_prefs[k_p] = v_p
        if has_prefs or isinstance(existing_dp, dict):
            bridge.storage.save_dashboard_preferences(owner_dp, {"layout": layout_dp, "preferences": prev_prefs})
        else:
            bridge.storage.save_dashboard_preferences(owner_dp, layout_dp)
        return json_resp(bridge, {"ok": True, "layout": layout_dp, "preferences": prev_prefs}, status=200)

    async def module_sheet(request: Request):
        sess = resolve_session(bridge, request)
        gate_err = _check_get_business_gate(bridge, request, sess)
        if gate_err is not None:
            return gate_err
        qs = request.query_params
        pid_m = str(qs.get("project_id") or "").strip()
        mod_m = str(qs.get("module") or "master").strip().lower()
        if mod_m not in PEER_MODULES:
            mod_m = "master"
        if not pid_m:
            return json_resp(bridge, {"error": "缺少 project_id"}, status=HTTPStatus.BAD_REQUEST)
        acc_m = sess.get("account") or {}
        if not _business_admin_session(sess):
            err_p = _check_project_access(acc_m, pid_m)
            if err_p:
                return json_resp(bridge, {"error": err_p}, status=HTTPStatus.FORBIDDEN)
            if mod_m == "master":
                if acc_m.get("allowed_hotels") or (_perm_level(acc_m, "master") == "none" and _perm_level(acc_m, "overview") == "none"):
                    return json_resp(bridge, {"error": "权限不足：无权查看汇总表全员敏感信息"}, status=HTTPStatus.FORBIDDEN)
            elif _perm_level(acc_m, mod_m) == "none":
                return json_resp(bridge, {"error": f"权限不足：无权查看 {mod_m} 模块表单"}, status=HTTPStatus.FORBIDDEN)
        board_data = None
        if bridge.storage is not None and hasattr(bridge.storage, "get_logistics_board"):
            try:
                board_data = bridge.storage.get_logistics_board(pid_m)
            except Exception:
                board_data = None
        if not _business_admin_session(sess) and isinstance(board_data, dict):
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
        if not _business_admin_session(sess) and acc_m.get("allowed_hotels") and mod_m == "rooms" and isinstance(board_data, dict):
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
        can_edit = True if sess["is_admin"] else (False if mod_m == "master" else (_perm_level(acc_m, mod_m) == "edit"))
        return json_resp(bridge, {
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

    async def module_sheet_export(request: Request):
        sess = resolve_session(bridge, request)
        gate_err = _check_get_business_gate(bridge, request, sess)
        if gate_err is not None:
            return gate_err
        qs = request.query_params
        pid_e = str(qs.get("project_id") or "").strip()
        mod_e = str(qs.get("module") or "master").strip().lower()
        if mod_e not in PEER_MODULES:
            mod_e = "master"
        if not pid_e:
            return json_resp(bridge, {"error": "缺少 project_id"}, status=HTTPStatus.BAD_REQUEST)
        acc_e = sess.get("account") or {}
        if not _business_admin_session(sess):
            err_p = _check_project_access(acc_e, pid_e)
            if err_p:
                return json_resp(bridge, {"error": err_p}, status=HTTPStatus.FORBIDDEN)
            if mod_e != "master" and _perm_level(acc_e, mod_e) == "none":
                return json_resp(bridge, {"error": "权限不足"}, status=HTTPStatus.FORBIDDEN)
        board_e = bridge.storage.get_logistics_board(pid_e) if (bridge.storage and hasattr(bridge.storage, "get_logistics_board")) else {}
        if not _business_admin_session(sess) and isinstance(board_e, dict):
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
        preset_e = str(qs.get("preset") or "").strip().lower()
        cols_param_raw = str(qs.get("columns") or "").strip()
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
        fname_e = f"{spec_e['label']}_导出.xlsx" if (mod_e == "master" and custom_cols_used) else f"{spec_e['label']}_标准表.xlsx"
        return bytes_resp(
            bridge,
            xlsx_bytes,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            status=200,
            extra_headers={"Content-Disposition": f'attachment; filename="sheet.xlsx"; filename*=UTF-8\'\'{_url_quote(fname_e)}'},
        )

    async def module_sheet_import_preview(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge.storage is None or not hasattr(bridge.storage, "logistics"):
            return json_resp(bridge, {"error": "保障台账存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        req_ip = await read_json_body(request)
        if req_ip is None:
            return json_resp(bridge, {"error": "请求 JSON 格式无效"}, status=HTTPStatus.BAD_REQUEST)
        pid_ip = str(req_ip.get("project_id") or "").strip()
        mod_ip = str(req_ip.get("module") or "master").strip().lower()
        fname_ip = str(req_ip.get("filename") or "import.xlsx").strip()
        b64_ip = str(req_ip.get("data_b64") or "").strip()
        if not pid_ip or not b64_ip:
            return json_resp(bridge, {"error": "缺少项目 ID 或文件内容"}, status=HTTPStatus.BAD_REQUEST)
        if not _business_admin_session(sess):
            acc_ip = sess["account"] or {}
            err_p = _check_project_access(acc_ip, pid_ip)
            if err_p:
                return json_resp(bridge, {"error": err_p}, status=HTTPStatus.FORBIDDEN)
            if _perm_level(acc_ip, mod_ip) != "edit":
                return json_resp(bridge, {"error": "权限不足：当前账号无权导入该模块表格"}, status=HTTPStatus.FORBIDDEN)
        try:
            raw_bytes = base64.b64decode(b64_ip)
            if len(raw_bytes) > 15 * 1024 * 1024:
                raise ValueError("上传表格超过 15MB 限制")
            preview = bridge.storage.logistics.preview_sheet_import(pid_ip, mod_ip, raw_bytes, fname_ip)
        except ValueError as ve:
            return json_resp(bridge, {"error": str(ve)}, status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            return json_resp(bridge, {"error": f"解析表格失败：{exc}"}, status=HTTPStatus.BAD_REQUEST)
        return json_resp(bridge, preview, status=200)

    async def module_sheet_import_commit(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge.storage is None or not hasattr(bridge.storage, "logistics"):
            return json_resp(bridge, {"error": "保障台账存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        req_ic = await read_json_body(request)
        if req_ic is None:
            return json_resp(bridge, {"error": "请求 JSON 格式无效"}, status=HTTPStatus.BAD_REQUEST)
        pid_ic = str(req_ic.get("project_id") or "").strip()
        mod_ic = str(req_ic.get("module") or "master").strip().lower()
        rows_ic = req_ic.get("rows")
        if not pid_ic or not isinstance(rows_ic, list) or not rows_ic:
            return json_resp(bridge, {"error": "缺少待导入的有效行数据"}, status=HTTPStatus.BAD_REQUEST)
        if not _business_admin_session(sess):
            acc_ic = sess["account"] or {}
            err_p = _check_project_access(acc_ic, pid_ic)
            if err_p:
                return json_resp(bridge, {"error": err_p}, status=HTTPStatus.FORBIDDEN)
            if _perm_level(acc_ic, mod_ic) != "edit":
                return json_resp(bridge, {"error": "权限不足：当前账号无权导入该模块表格"}, status=HTTPStatus.FORBIDDEN)
        owner_id, owner_name = bridge._session_owner(sess)
        try:
            service_ic = BusinessService(bridge.storage)
            plan_ic = service_ic.prepare(
                pid_ic, "master_upsert", {"rows": rows_ic},
                account=sess.get("account") or {}, is_admin=sess["is_admin"],
                notification_mode=req_ic.get("notification_mode", "notify"),
            )
            if "master.update" in capabilities(sess.get("account") or {}, is_admin=sess["is_admin"])["actions"]:
                plan_ic = service_ic.execute(pid_ic, plan_ic["id"], account=sess.get("account") or {}, is_admin=sess["is_admin"])
            res_ic = {
                "ok": True,
                "plan": plan_ic,
                "needs_review": plan_ic["status"] == "pending",
                "added": sum(bool(x.get("created")) for x in plan_ic.get("results", [])),
                "updated": sum(not x.get("created", False) for x in plan_ic.get("results", [])),
            }
            board_ic = bridge.storage.get_logistics_board(pid_ic)
            if not _business_admin_session(sess):
                board_ic = _filter_logistics_board_for_account(board_ic, sess.get("account") or {})
        except (ValueError, PermissionError) as ve:
            return json_resp(bridge, {"error": str(ve)}, status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            return json_resp(bridge, {"error": f"导入失败：{exc}"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        bridge._record_audit(
            action="sheet.import.commit",
            status="ok",
            actor_id=owner_id,
            actor_name=owner_name,
            task_id=pid_ic,
            detail={"module": mod_ic, "added": res_ic.get("added"), "updated": res_ic.get("updated")},
        )
        return json_resp(bridge, {**res_ic, "logistics_board": board_ic}, status=200)

    async def download_file_or_project(request: Request):
        sess = resolve_session(bridge, request)
        gate_err = _check_get_business_gate(bridge, request, sess)
        if gate_err is not None:
            return gate_err
        if not _business_admin_session(sess) or bridge.storage is None:
            return json_resp(bridge, {"error": "权限不足，请使用授权板块的导出入口"}, status=403)
        qs = request.query_params
        try:
            if request.url.path.endswith("/project"):
                spool, _total_len = project_archive_file(bridge.storage, str(qs.get("task_id") or ""))
                try:
                    data = spool.read()
                finally:
                    spool.close()
                return bytes_resp(bridge, data, "application/zip", extra_headers={"Content-Disposition": "attachment; filename=project-files.zip"})
            path, name = resolve_download(bridge.storage, str(qs.get("path") or ""))
            return file_download_resp(bridge, path, name)
        except (ValueError, OSError) as exc:
            return json_resp(bridge, {"error": str(exc)}, status=400)

    async def download_master(request: Request):
        sess = resolve_session(bridge, request)
        gate_err = _check_get_business_gate(bridge, request, sess)
        if gate_err is not None:
            return gate_err
        qs = request.query_params
        task_id = str(qs.get("task_id") or "").strip()
        try:
            idx = int(qs.get("index") or "0")
        except Exception:
            idx = 0
        if not _business_admin_session(sess):
            err = _check_project_access(sess["account"], task_id)
            if err or sess["account"].get("allowed_hotels") or _perm_level(sess["account"], "master") == "none":
                return json_resp(bridge, {"error": err or "无权下载总表"}, status=HTTPStatus.FORBIDDEN)
        if bridge.storage is None:
            return json_resp(bridge, {"error": "存储服务未就绪"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        task = bridge.storage.get_task(task_id)
        if not task:
            return json_resp(bridge, {"error": "项目不存在"}, status=HTTPStatus.NOT_FOUND)
        masters = [t for t in (task.get("linked_tables") or []) if isinstance(t, dict) and t.get("role") == "master" and t.get("path")]
        if not masters and task.get("master_table_path"):
            masters = [{"path": task["master_table_path"]}]
        if not masters or idx < 0 or idx >= len(masters):
            return json_resp(bridge, {"error": "尚未绑定最新总表"}, status=HTTPStatus.NOT_FOUND)
        try:
            path = Path(str(masters[idx]["path"]))
            if bridge.server_mode:
                path, _ = resolve_download(bridge.storage, str(path))
            return file_download_resp(bridge, path, str(masters[idx].get("name") or path.name))
        except (ValueError, OSError) as exc:
            return json_resp(bridge, {"error": str(exc)}, status=400)

    async def download_export(request: Request):
        sess = resolve_session(bridge, request)
        gate_err = _check_get_business_gate(bridge, request, sess)
        if gate_err is not None:
            return gate_err
        qs = request.query_params
        task_id = str(qs.get("task_id") or "").strip()
        kind = str(qs.get("kind") or "all").strip().lower()
        if not _business_admin_session(sess):
            err = _check_project_access(sess["account"], task_id)
            if err or _export_access_error(sess["account"], kind):
                return json_resp(bridge, {"error": err or "无权导出该板块数据"}, status=HTTPStatus.FORBIDDEN)
        if bridge.storage is None:
            return json_resp(bridge, {"error": "存储服务未就绪"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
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
                    spool.seek(0)
                    zdata = spool.read()
                finally:
                    spool.close()
                return bytes_resp(bridge, zdata, "application/zip", extra_headers={"Content-Disposition": "attachment; filename=logistics-export.zip"})
            if not out_path:
                return json_resp(bridge, {"error": "导出文件路径为空"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return file_download_resp(bridge, Path(out_path))
        except Exception as exc:
            return json_resp(bridge, {"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    async def upload_file(request: Request):
        path = request.url.path
        sess_up = resolve_session(bridge, request)
        if not sess_up["authenticated"] or bridge.storage is None:
            return json_resp(bridge, {"error": "请先登录"}, status=401)
        qs = request.query_params
        tid = str(qs.get("task_id") or "").strip()
        name_up = clean_name(str(qs.get("filename") or "file.bin"))
        if not _business_admin_session(sess_up):
            acc = sess_up["account"] or {}
            if path == "/api/upload/stage":
                if bridge._session_ai_access(sess_up) == "none":
                    return json_resp(bridge, {"error": "当前账号未开通 AI 助手权限，无法上传对话附件"}, status=403)
                if tid and _check_project_access(acc, tid):
                    return json_resp(bridge, {"error": "权限不足，无法向该项目上传附件"}, status=403)
            else:
                allowed_actions = capabilities(acc, is_admin=sess_up["is_admin"])["actions"]
                if (
                    path not in {"/api/upload/master", "/api/upload/table"}
                    or _check_project_access(acc, tid)
                    or acc.get("allowed_hotels")
                    or "master.update" not in allowed_actions
                ):
                    return json_resp(bridge, {"error": "权限不足，当前账号不可上传此文件"}, status=403)
        if not bridge._upload_slots.acquire(blocking=False):
            return json_resp(bridge, {"error": "正在处理其他上传，请稍后重试"}, status=429)
        try:
            if tid:
                project_dir(bridge.storage, tid)
            elif path in {"/api/upload/master", "/api/upload/table"}:
                raise ValueError("缺少 task_id")
            try:
                length = int(request.headers.get("content-length", "0"))
            except ValueError:
                length = 0
            if length <= 0 or length > MAX_FILE_BYTES:
                return json_resp(bridge, {"error": "文件为空或超过 15MB 限制"}, status=413)
            try:
                quota_mb = max(1, int(os.environ.get("WORKDESK_MAX_UPLOADS_MB", str(DEFAULT_MAX_UPLOADS_MB))))
            except ValueError:
                quota_mb = DEFAULT_MAX_UPLOADS_MB
            if bridge._uploads_used_bytes() + length > quota_mb * 1024 * 1024:
                bridge._cleanup_expired_staged_uploads()
            if bridge._uploads_used_bytes() + length > quota_mb * 1024 * 1024:
                return json_resp(bridge, {"error": "服务器上传存储已达上限，请清理历史项目附件后重试"}, status=413)
            raw = await request.body()
            if len(raw) != length:
                raise ValueError("文件未上传完整，请重试")
            validate_file(raw, name_up)
            actor_name = str((sess_up.get("account") or {}).get("username") or "admin")
            actor_role = "admin" if sess_up["is_admin"] else "collaborator"
            ip_up = client_ip(bridge, request)
            if path in {"/api/upload/master", "/api/upload/table"}:
                role = "master" if path.endswith("/master") else str(qs.get("role") or "master")
                table = save_table(
                    bridge.storage, tid, name_up, raw, role,
                    replace_id=str(qs.get("replace_id") or ""),
                    primary=path.endswith("/master"),
                )
                bridge._record_audit(action=f"upload.{role}", status="ok", actor_name=actor_name, role=actor_role, ip=ip_up, task_id=tid, detail={"filename": name_up, "size": length})
                return json_resp(bridge, {"ok": True, "path": table["path"], "filename": name_up, "table": table})
            if path.endswith("/stage"):
                staged = bridge.storage._stage_raw_bytes(filename=name_up, raw_bytes=raw, task_id=tid)
                bridge._record_audit(action="upload.stage", status="ok", actor_name=actor_name, role=actor_role, ip=ip_up, task_id=tid, detail={"filename": name_up, "size": length})
                return json_resp(bridge, {"ok": True, "path": staged["stage_path"], "stage_id": staged["stage_id"], "staged_file": staged})
            directory = (bridge.storage.data_dir / "templates").resolve()
            directory.mkdir(parents=True, exist_ok=True)
            saved = directory / (secrets.token_hex(8) + "_" + name_up)
            saved.write_bytes(raw)
            bridge._record_audit(action="upload.template", status="ok", actor_name=actor_name, role=actor_role, ip=ip_up, task_id=tid, detail={"filename": name_up, "size": length})
            return json_resp(bridge, {"ok": True, "path": str(saved), "filename": name_up})
        except (ValueError, OSError, KeyError) as exc:
            return json_resp(bridge, {"error": str(exc)}, status=400)
        finally:
            bridge._upload_slots.release()

    async def api_tool(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, _err_payload("请先登录协作者账号"), status=HTTPStatus.UNAUTHORIZED)
        req = await read_json_body(request)
        if req is None:
            return json_resp(bridge, _err_payload("请求 JSON 格式无效"), status=HTTPStatus.BAD_REQUEST)
        name = str(req.get("name") or "").strip()
        arguments = req.get("arguments") if isinstance(req.get("arguments"), dict) else {}

        ip_req = client_ip(bridge, request)
        acc_info = sess.get("account") or {}
        actor_id = str(acc_info.get("id") or ("local_admin" if sess.get("is_local") else ""))
        actor_name = str(acc_info.get("username") or ("local_admin" if sess.get("is_local") else ""))
        actor_role = "admin" if sess.get("is_admin") else str(acc_info.get("role") or "member")
        tid_arg = str(arguments.get("task_id") or "").strip()

        if bridge.server_mode and name in SERVER_MODE_BLOCKED_TOOLS:
            bridge._record_audit(
                action=f"tool.{name}", status="blocked",
                actor_id=actor_id, actor_name=actor_name, role=actor_role, ip=ip_req, task_id=tid_arg, detail=arguments,
            )
            return json_resp(bridge, _err_payload(f"服务器模式已禁用本机桌面操作（{name}）"), status=HTTPStatus.FORBIDDEN)

        business_tool = name in _BUSINESS_TOOLS
        if not sess["is_admin"] or business_tool:
            deny_msg = authorize_lan_tool_call(name, arguments, acc_info or {"role": "admin"}, storage=bridge.storage)
            if deny_msg:
                bridge._record_audit(
                    action=f"tool.{name}", status="denied",
                    actor_id=actor_id, actor_name=actor_name, role=actor_role, ip=ip_req, task_id=tid_arg, detail=arguments,
                )
                return json_resp(bridge, _err_payload(deny_msg), status=200)
            if name == "app_save_hotels_config" and bridge.storage is not None and tid_arg:
                allowed_h_list = [str(x).strip() for x in ((sess.get("account") or {}).get("allowed_hotels") or []) if str(x).strip()]
                if allowed_h_list:
                    try:
                        full_board = bridge.storage.get_logistics_board(tid_arg) or {}
                        all_h = [dict(h) for h in (full_board.get("hotels_config") or full_board.get("hotels") or []) if isinstance(h, dict)]
                        sub_raw = arguments.get("hotels_config")
                        sub_list = json.loads(sub_raw) if isinstance(sub_raw, str) else sub_raw
                        if isinstance(sub_list, list):
                            sub_by_id = {
                                str(h.get("id") or "").strip(): h
                                for h in sub_list
                                if isinstance(h, dict) and str(h.get("id") or "").strip() in allowed_h_list
                            }
                            merged_h = [sub_by_id.get(str(h.get("id") or "").strip(), h) for h in all_h]
                            arguments = dict(arguments)
                            arguments["hotels_config"] = merged_h
                    except Exception:
                        pass

        if name == "app_human_update_logistics" and arguments.get("kind") == "trips":
            _raw_t_items = arguments.get("items") or []
            if (
                isinstance(_raw_t_items, list)
                and _raw_t_items
                and all(
                    isinstance(it, dict)
                    and "review_state" in it
                    and not any(k in it for k in ("trip_date", "transport_no", "trip_time", "route", "remark"))
                    for it in _raw_t_items
                )
            ):
                try:
                    _lock_results = [
                        bridge.storage.logistics.set_trip_review_state(
                            tid_arg,
                            str(it.get("guest_id") or ""),
                            str(it.get("direction") or "arrival"),
                            str(it.get("review_state") or "confirmed"),
                        )
                        for it in _raw_t_items
                    ]
                    _board_after = _filter_logistics_board_for_account(
                        bridge.storage.get_logistics_board(tid_arg),
                        sess.get("account") or {},
                    )
                    return json_resp(bridge, {
                        "isError": False,
                        "content": [{"type": "text", "text": "已更新锁定状态"}],
                        "structuredContent": {"results": _lock_results, "needs_review": False, "logistics_board": _board_after},
                    })
                except (ValueError, PermissionError, TypeError) as exc:
                    return json_resp(bridge, _err_payload(str(exc)))

        if name in {"app_update_guest_attendance", "app_archive_logistics_guests"} or (name == "app_human_update_logistics" and arguments.get("kind") in {"guests", "trips"}):
            try:
                svc_legacy = BusinessService(bridge.storage)
                if name == "app_archive_logistics_guests":
                    kind_legacy, input_legacy = "master_remove", {"guest_ids": arguments.get("guest_ids") or []}
                else:
                    kind_legacy = "master_upsert"
                    rows_legacy = []
                    with bridge.storage.logistics._connect(tid_arg) as conn_legacy:
                        raw_items = arguments.get("items") or [arguments]
                        for raw in raw_items:
                            g_legacy = conn_legacy.execute("SELECT * FROM guests WHERE guest_id=?", (str(raw.get("guest_id") or ""),)).fetchone()
                            if not g_legacy:
                                raise ValueError("人员不存在，请刷新名单")
                            patch_legacy = {"guest_id": g_legacy["guest_id"], "name": g_legacy["name"]}
                            if name == "app_update_guest_attendance":
                                patch_legacy["attendance_status"] = raw.get("attendance_status")
                            elif arguments.get("kind") == "trips":
                                prefix = "dep" if raw.get("direction") == "departure" else "arr"
                                for source, target_col in {"trip_date": "date", "transport_no": "flight", "trip_time": "time", "route": "route", "remark": "remark"}.items():
                                    if source in raw:
                                        patch_legacy[prefix + "_" + target_col] = raw[source]
                            else:
                                patch_legacy.update({k: v for k, v in raw.items() if k not in {"status", "review_state", "updated_at"}})
                            rows_legacy.append(patch_legacy)
                    input_legacy = {"rows": rows_legacy}
                actor_legacy = {"account": sess.get("account") or {}, "is_admin": sess["is_admin"]}
                p_legacy = svc_legacy.prepare(tid_arg, kind_legacy, input_legacy, **actor_legacy)
                p_legacy = svc_legacy.execute(tid_arg, p_legacy["id"], **actor_legacy)
                payload_legacy = {"plan": p_legacy, "needs_review": p_legacy["status"] == "pending"}
                payload_legacy["logistics_board"] = _filter_logistics_board_for_account(bridge.storage.get_logistics_board(tid_arg), sess.get("account") or {})
                return json_resp(bridge, {
                    "isError": False,
                    "content": [{"type": "text", "text": "待人工确认" if payload_legacy["needs_review"] else "已执行并同步"}],
                    "structuredContent": payload_legacy,
                })
            except (ValueError, PermissionError, TypeError) as exc:
                return json_resp(bridge, _err_payload(str(exc)))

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
                ip=ip_req,
                task_id=tid_arg,
                detail=arguments,
                duration_ms=dur_ms,
            )
        if not _business_admin_session(sess):
            result = filter_lan_tool_result(name, result, sess["account"])
        return json_resp(bridge, result, status=200)

    return [
        Route("/api/project/dashboard", project_dashboard, methods=["GET"]),
        Route("/api/dashboard/preferences", dashboard_preferences, methods=["POST"]),
        Route("/api/module/sheet", module_sheet, methods=["GET"]),
        Route("/api/module/sheet/export", module_sheet_export, methods=["GET"]),
        Route("/api/module/sheet/import_preview", module_sheet_import_preview, methods=["POST"]),
        Route("/api/module/sheet/import_commit", module_sheet_import_commit, methods=["POST"]),
        Route("/api/download/file", download_file_or_project, methods=["GET"]),
        Route("/api/download/project", download_file_or_project, methods=["GET"]),
        Route("/api/download/master", download_master, methods=["GET"]),
        Route("/api/download/export", download_export, methods=["GET"]),
        Route("/api/upload/master", upload_file, methods=["POST"]),
        Route("/api/upload/table", upload_file, methods=["POST"]),
        Route("/api/upload/stage", upload_file, methods=["POST"]),
        Route("/api/upload/template", upload_file, methods=["POST"]),
        Route("/api/tool", api_tool, methods=["POST"]),
    ]
