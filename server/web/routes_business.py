"""Business workflow plans, collaboration requests & master guest archive/upsert routes."""
from __future__ import annotations

from http import HTTPStatus
from typing import Any

from starlette.requests import Request
from starlette.routing import Route

from business_policy import capabilities
from business_service import BusinessService
from store.chat_store import VALID_MODULES as CHAT_VALID_MODULES
from web.auth import (
    _business_admin_session,
    _check_project_access,
    _filter_logistics_board_for_account,
    _perm_level,
    resolve_session,
)
from web.helpers import json_resp, read_json_body


def business_routes(bridge: Any) -> list[Route]:
    async def business_capabilities(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=401)
        return json_resp(bridge, {"ok": True, **capabilities(sess.get("account") or {}, is_admin=sess["is_admin"])}, status=200)

    async def business_plan_preview(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=401)
        qs = request.query_params
        pid_pp = str(qs.get("project_id") or "").strip()
        plan_pp = str(qs.get("plan_id") or "").strip()
        if not pid_pp or not plan_pp or bridge.storage is None or not hasattr(bridge.storage, "logistics"):
            return json_resp(bridge, {"error": "缺少 project_id 或 plan_id"}, status=400)
        try:
            prev_data = BusinessService(bridge.storage).preview(
                pid_pp, plan_pp, account=sess.get("account") or {}, is_admin=sess["is_admin"]
            )
            return json_resp(bridge, {"ok": True, "preview": prev_data}, status=200)
        except PermissionError as exc:
            return json_resp(bridge, {"error": str(exc)}, status=403)
        except (ValueError, KeyError) as exc:
            return json_resp(bridge, {"error": str(exc)}, status=400)

    async def master_archived_guests(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=401)
        pid_ag = str(request.query_params.get("project_id") or "").strip()
        if not pid_ag or bridge.storage is None or not hasattr(bridge.storage, "logistics"):
            return json_resp(bridge, {"error": "缺少 project_id"}, status=400)
        try:
            guests_ag = BusinessService(bridge.storage).list_archived_guests(
                pid_ag, account=sess.get("account") or {}, is_admin=sess["is_admin"]
            )
            return json_resp(bridge, {"ok": True, "guests": guests_ag}, status=200)
        except PermissionError as exc:
            return json_resp(bridge, {"error": str(exc)}, status=403)
        except (ValueError, TypeError) as exc:
            return json_resp(bridge, {"error": str(exc)}, status=400)

    async def master_guest_restore(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=401)
        body_rg = await read_json_body(request)
        if body_rg is None or bridge.storage is None or not hasattr(bridge.storage, "logistics"):
            return json_resp(bridge, {"error": "请求或业务存储无效"}, status=400)
        pid_rg = str(body_rg.get("project_id") or "").strip()
        gid_rg = str(body_rg.get("guest_id") or "").strip()
        actor_rg = {"account": sess.get("account") or {}, "is_admin": sess["is_admin"]}
        try:
            res_rg = BusinessService(bridge.storage).restore_guest(pid_rg, gid_rg, **actor_rg)
            bridge._record_audit(
                action="master.restore",
                status="ok",
                actor_id=str(actor_rg["account"].get("id") or "local_admin"),
                task_id=pid_rg,
                detail={"guest_id": gid_rg},
            )
            board_rg = (
                _filter_logistics_board_for_account(bridge.storage.get_logistics_board(pid_rg), actor_rg["account"])
                if not _business_admin_session(sess)
                else bridge.storage.get_logistics_board(pid_rg)
            )
            return json_resp(bridge, {"ok": True, "result": res_rg, "logistics_board": board_rg}, status=200)
        except PermissionError as exc:
            return json_resp(bridge, {"error": str(exc)}, status=403)
        except (ValueError, TypeError) as exc:
            return json_resp(bridge, {"error": str(exc)}, status=400)

    async def business_plan_action(request: Request):
        path = request.url.path
        sess_b = resolve_session(bridge, request)
        if not sess_b["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=401)
        body_b = await read_json_body(request)
        if body_b is None or bridge.storage is None or not hasattr(bridge.storage, "logistics"):
            return json_resp(bridge, {"error": "请求或业务存储无效"}, status=400)
        pid_b = str(body_b.get("project_id") or "").strip()
        thid_b = str(body_b.get("thread_id") or "").strip()
        actor_b = {"account": sess_b.get("account") or {}, "is_admin": sess_b["is_admin"]}
        service_b = BusinessService(bridge.storage)
        try:
            if path == "/api/business/followup":
                plan_b = service_b.followup(pid_b, str(body_b.get("plan_id") or ""), str(body_b.get("module") or ""), str(body_b.get("state") or ""), **actor_b)
            elif path == "/api/business/force_close":
                plan_b = service_b.force_close(pid_b, str(body_b.get("plan_id") or ""), **actor_b)
            elif path == "/api/business/rollback":
                plan_b = service_b.rollback(pid_b, str(body_b.get("plan_id") or ""), **actor_b)
            elif path in {"/api/business/execute", "/api/business/review"}:
                is_rej = str(body_b.get("decision") or "").lower() in {"reject", "rejected"}
                plan_b = service_b.execute(pid_b, str(body_b.get("plan_id") or ""), human_review=path.endswith("/review"), reject=is_rej, **actor_b)
            else:
                direct_b = path.startswith("/api/master/")
                kind_b = ("master_remove" if path.endswith("/remove") else "master_upsert") if direct_b else str(body_b.get("kind") or "")
                input_b = (
                    {"guest": body_b.get("guest") or {}}
                    if kind_b == "master_upsert"
                    else {"guest_ids": body_b.get("guest_ids") or [body_b.get("guest_id")]}
                ) if direct_b else (body_b.get("data") or {})
                plan_b = service_b.prepare(pid_b, kind_b, input_b, notification_mode=body_b.get("notification_mode", "notify"), **actor_b)
                if direct_b:
                    can_direct_approve = bool(body_b.get("confirmed")) and (
                        _business_admin_session(sess_b)
                        or "master.approve" in capabilities(actor_b["account"], is_admin=actor_b["is_admin"])["actions"]
                    )
                    plan_b = service_b.execute(pid_b, plan_b["id"], human_review=can_direct_approve, **actor_b)

            bridge._record_audit(
                action="business." + path.rsplit("/", 1)[-1],
                status=plan_b["status"],
                actor_id=str(actor_b["account"].get("id") or "local_admin"),
                task_id=pid_b,
                detail={"plan_id": plan_b["id"], "kind": plan_b["kind"]},
            )
            if thid_b and path in {"/api/business/review", "/api/business/rollback"} and getattr(bridge, "_chat_store", None) is not None:
                try:
                    acct_id_b = str(sess_b.get("account_id") or (actor_b["account"].get("id") or "__local_admin__"))
                    if path == "/api/business/rollback":
                        rs = plan_b.get("rollback_summary") or {}
                        skip_s = f"，跳过被他人修改 {rs.get('skipped_dirty_count', 0)} 人" if rs.get("skipped_dirty_count") else ""
                        rcpt = f"> **[系统回执]** 用户已撤销批量计划 `{plan_b['id']}`：恢复 {rs.get('restored_count', 0)} 人{skip_s}。"
                    elif plan_b["status"] == "rejected":
                        rcpt = f"> **[系统回执]** 用户已驳回批量变更计划 `{plan_b['id']}`（未落库）。"
                    else:
                        cnt_b = len(plan_b.get("results") or plan_b.get("diffs") or [])
                        rcpt = f"> **[系统回执]** 用户已确认并完成执行批量计划 `{plan_b['id']}`（落库 {cnt_b} 人）。"
                    bridge._chat_store.add_message(
                        thread_id=thid_b,
                        owner_account_id=acct_id_b,
                        role="assistant",
                        content=rcpt,
                    )
                except Exception:
                    pass

            response_b: dict[str, Any] = {
                "ok": True,
                "plan": plan_b,
                "needs_review": plan_b.get("requires_review", False) and plan_b["status"] == "pending",
            }
            if plan_b.get("rollback_summary"):
                response_b["rollback_summary"] = plan_b["rollback_summary"]
            if plan_b["status"] in {"applied", "rolled_back"}:
                response_b["logistics_board"] = (
                    _filter_logistics_board_for_account(bridge.storage.get_logistics_board(pid_b), actor_b["account"])
                    if not _business_admin_session(sess_b)
                    else bridge.storage.get_logistics_board(pid_b)
                )
                if plan_b.get("results") and plan_b["status"] == "applied":
                    response_b.update({k: v for k, v in plan_b["results"][0].items() if k in {"guest_id", "created", "archived"}})
            return json_resp(bridge, response_b, status=200)
        except PermissionError as exc:
            return json_resp(bridge, {"error": str(exc)}, status=403)
        except (ValueError, TypeError, KeyError) as exc:
            return json_resp(bridge, {"error": str(exc)}, status=400)

    async def collab_list(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge._chat_store is None:
            return json_resp(bridge, {"error": "协同存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        qs = request.query_params
        pid_c = str(qs.get("project_id") or "").strip()
        if pid_c and not _business_admin_session(sess):
            err_p = _check_project_access(sess["account"] or {}, pid_c)
            if err_p:
                return json_resp(bridge, {"error": err_p}, status=HTTPStatus.FORBIDDEN)
        reqs = bridge._chat_store.list_change_requests(project_id=pid_c, status=str(qs.get("status") or "").strip())
        if not _business_admin_session(sess) and not pid_c:
            allowed = set((sess["account"] or {}).get("allowed_projects") or [])
            reqs = [r for r in reqs if r.get("project_id") in allowed]
        if pid_c and bridge.storage is not None and hasattr(bridge.storage, "logistics"):
            try:
                plans = BusinessService(bridge.storage).feed(pid_c, account=sess.get("account") or {}, is_admin=sess["is_admin"])
                reqs = sorted(plans + reqs, key=lambda r: r.get("created_at", 0), reverse=True)
            except PermissionError:
                reqs = []
        if (sess.get("account") or {}).get("allowed_hotels"):
            reqs = [r for r in reqs if r.get("impact_level") == "PLAN"]
        return json_resp(bridge, {"ok": True, "requests": reqs}, status=200)

    async def collab_create(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge._chat_store is None:
            return json_resp(bridge, {"error": "协同存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        req_c = await read_json_body(request)
        if req_c is None:
            return json_resp(bridge, {"error": "请求 JSON 格式无效"}, status=HTTPStatus.BAD_REQUEST)
        pid_c = str(req_c.get("project_id") or "").strip()
        if not pid_c:
            return json_resp(bridge, {"error": "缺少 project_id"}, status=HTTPStatus.BAD_REQUEST)
        if not _business_admin_session(sess):
            err_p = _check_project_access(sess["account"] or {}, pid_c)
            if err_p:
                return json_resp(bridge, {"error": err_p}, status=HTTPStatus.FORBIDDEN)
        owner_id, owner_name = bridge._session_owner(sess)
        cr = bridge._chat_store.create_change_request(
            project_id=pid_c,
            proposer_id=owner_id,
            proposer_name=owner_name,
            target_entity=str(req_c.get("target_entity") or "未指定对象"),
            summary=str(req_c.get("summary") or ""),
            impact_level="L1",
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
        return json_resp(bridge, {"ok": True, "request": cr}, status=HTTPStatus.CREATED)

    async def collab_admin_approve_all(request: Request):
        sess_aa = resolve_session(bridge, request)
        if not sess_aa["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if not _business_admin_session(sess_aa):
            return json_resp(bridge, {"error": "仅系统管理员可执行一键审核"}, status=HTTPStatus.FORBIDDEN)
        req_aa = await read_json_body(request) or {}
        pid_aa = str(req_aa.get("project_id") or "").strip()
        if not pid_aa:
            return json_resp(bridge, {"error": "缺少 project_id"}, status=HTTPStatus.BAD_REQUEST)
        owner_id, owner_name = bridge._session_owner(sess_aa)
        actor_aa = {"account": sess_aa.get("account") or {}, "is_admin": True}
        res_plans: dict[str, Any] = {"approved_plans": 0, "closed_followups": 0, "skipped_plans": []}
        if bridge.storage is not None and hasattr(bridge.storage, "logistics"):
            try:
                res_plans = BusinessService(bridge.storage).approve_all_pending(pid_aa, **actor_aa)
            except PermissionError as exc:
                return json_resp(bridge, {"error": str(exc)}, status=HTTPStatus.FORBIDDEN)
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
        board_aa = (
            bridge.storage.get_logistics_board(pid_aa)
            if (bridge.storage is not None and hasattr(bridge.storage, "get_logistics_board"))
            else None
        )
        return json_resp(bridge, {
            "ok": True,
            "approved_plans": res_plans["approved_plans"],
            "closed_followups": res_plans["closed_followups"],
            "closed_requests": closed_reqs,
            "skipped_plans": res_plans["skipped_plans"],
            "logistics_board": board_aa,
        }, status=200)

    async def collab_decide(request: Request):
        sess_cd = resolve_session(bridge, request)
        if not sess_cd["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge._chat_store is None:
            return json_resp(bridge, {"error": "协同存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        req_dc = await read_json_body(request) or {}
        rid = str(req_dc.get("req_id") or "").strip()
        mod = str(req_dc.get("module") or "").strip()
        dec = str(req_dc.get("decision") or "approved").strip()
        if dec not in {"approved", "rejected", "acknowledged"}:
            return json_resp(bridge, {"error": "无效跟进状态"}, status=400)
        note = str(req_dc.get("note") or "").strip()
        existing_cr = bridge._chat_store.get_change_request(rid)
        if not existing_cr:
            return json_resp(bridge, {"error": "协同提案不存在"}, status=HTTPStatus.NOT_FOUND)
        pid_c = str(existing_cr.get("project_id") or "")
        if not _business_admin_session(sess_cd):
            acc_c = sess_cd["account"] or {}
            err_p = _check_project_access(acc_c, pid_c)
            if err_p:
                return json_resp(bridge, {"error": err_p}, status=HTTPStatus.FORBIDDEN)
            if mod not in CHAT_VALID_MODULES or _perm_level(acc_c, mod) != "edit":
                return json_resp(bridge, {"error": f"权限不足：仅 {mod} 模块编辑负责人可审批该节点"}, status=HTTPStatus.FORBIDDEN)
        owner_id, owner_name = bridge._session_owner(sess_cd)
        updated = bridge._chat_store.decide_change_request(rid, module=mod, decision=dec, approver_name=owner_name, note=note)
        if updated is None:
            return json_resp(bridge, {"error": "未找到对应的模块审批节点"}, status=HTTPStatus.NOT_FOUND)
        bridge._record_audit(
            action="collab.decide",
            status=dec,
            actor_id=owner_id,
            actor_name=owner_name,
            task_id=pid_c,
            detail={"req_id": rid, "module": mod, "overall": updated["status"]},
        )
        return json_resp(bridge, {"ok": True, "request": updated}, status=200)


    async def collab_unread_summary(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        acc = sess.get("account") or {}
        is_adm = _business_admin_session(sess)
        tasks = bridge.storage.list_tasks()
        allowed = set(acc.get("allowed_projects") or [])
        svc = BusinessService(bridge.storage)
        summary: dict[str, dict[str, int]] = {}
        for t in tasks:
            pid = str(t.get("id") or "")
            if not pid:
                continue
            if not is_adm and pid not in allowed:
                continue
            latest_ts = 0
            pending_cnt = 0
            try:
                plans = svc.feed(pid, account=acc, is_admin=is_adm)
                for p in plans:
                    ts = int(p.get("created_at") or 0)
                    if ts > latest_ts:
                        latest_ts = ts
                    st = str(p.get("status") or "")
                    fups = p.get("followups") or {}
                    has_pending_fu = st == "applied" and bool(fups) and any(
                        v not in {"completed", "acknowledged"} for v in fups.values()
                    )
                    if st == "pending" or has_pending_fu:
                        pending_cnt += 1
            except Exception:
                pass
            if bridge._chat_store is not None and not acc.get("allowed_hotels"):
                try:
                    for r in bridge._chat_store.list_change_requests(pid):
                        ts = int(r.get("created_at") or 0)
                        if ts > latest_ts:
                            latest_ts = ts
                        if str(r.get("status") or "") in {"pending", "needs_followup"}:
                            pending_cnt += 1
                except Exception:
                    pass
            summary[pid] = {"latest_ts": latest_ts, "pending_count": pending_cnt}
        return json_resp(bridge, {"ok": True, "projects": summary}, status=200)

    return [
        Route("/api/business/capabilities", business_capabilities, methods=["GET"]),
        Route("/api/business/plan/preview", business_plan_preview, methods=["GET"]),
        Route("/api/master/guests/archived", master_archived_guests, methods=["GET"]),
        Route("/api/master/guest/restore", master_guest_restore, methods=["POST"]),
        Route("/api/business/prepare", business_plan_action, methods=["POST"]),
        Route("/api/business/execute", business_plan_action, methods=["POST"]),
        Route("/api/business/review", business_plan_action, methods=["POST"]),
        Route("/api/business/rollback", business_plan_action, methods=["POST"]),
        Route("/api/business/followup", business_plan_action, methods=["POST"]),
        Route("/api/business/force_close", business_plan_action, methods=["POST"]),
        Route("/api/master/guest/remove", business_plan_action, methods=["POST"]),
        Route("/api/master/guest/upsert", business_plan_action, methods=["POST"]),
        Route("/api/collab/requests", collab_list, methods=["GET"]),
        Route("/api/collab/unread_summary", collab_unread_summary, methods=["GET"]),
        Route("/api/collab/requests", collab_create, methods=["POST"]),
        Route("/api/collab/admin_approve_all", collab_admin_approve_all, methods=["POST"]),
        Route("/api/collab/requests/decide", collab_decide, methods=["POST"]),
    ]
