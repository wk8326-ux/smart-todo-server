"""System, health, metrics, audit, ops, agent jobs & static web asset routes."""
from __future__ import annotations

from http import HTTPStatus
import hmac
import json
import mimetypes
import os
import re
from typing import Any

from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.routing import Route

from web.auth import resolve_session
from web.helpers import (
    APP_VERSION,
    bytes_resp,
    is_loopback_client,
    json_resp,
    read_json_body,
)


def system_routes(bridge: Any) -> list[Route]:
    async def api_health(request: Request):
        if bridge.server_mode and not is_loopback_client(request):
            sess_hl = resolve_session(bridge, request)
            if not (sess_hl.get("authenticated") and sess_hl.get("is_admin")):
                return json_resp(bridge, {"ok": True})
        return json_resp(bridge, {
            "ok": True,
            "mode": "standalone_web",
            "port": bridge.port,
            "bind_host": bridge.bind_host,
            "lan_enabled": True if bridge.server_mode else bridge.is_lan_enabled(),
            "server_mode": bridge.server_mode,
            "lan_urls": bridge.get_lan_urls(),
            "data_dir": str(bridge.data_dir or "") if is_loopback_client(request) and not bridge.server_mode else "",
            "tools": len(bridge.tool_registry),
        })

    async def healthz(request: Request):
        return json_resp(bridge, {"ok": True, "server_mode": bridge.server_mode, "version": APP_VERSION})

    async def api_metrics(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if not sess["is_admin"]:
            return json_resp(bridge, {"error": "仅管理员可查看运行指标"}, status=HTTPStatus.FORBIDDEN)
        return json_resp(bridge, bridge._collect_metrics(), status=200)

    async def ops_nodes(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if not sess["is_admin"]:
            return json_resp(bridge, {"error": "仅管理员可查看服务器节点状态"}, status=HTTPStatus.FORBIDDEN)
        mon = getattr(bridge, "_node_monitor", None)
        nodes = mon.snapshot() if mon is not None else []
        return json_resp(bridge, {"ok": True, "nodes": nodes}, status=200)

    async def ops_node_heartbeat(request: Request):
        expected_tok = os.environ.get("WORKDESK_PROBE_TOKEN", "").strip()
        got_tok = str(request.headers.get("x-workdesk-probe-token") or "").strip()
        if not expected_tok or not got_tok or not hmac.compare_digest(got_tok, expected_tok):
            return json_resp(bridge, {"error": "探针鉴权失败"}, status=HTTPStatus.FORBIDDEN)
        body = await read_json_body(request)
        if not isinstance(body, dict):
            return json_resp(bridge, {"error": "请求 JSON 格式无效"}, status=HTTPStatus.BAD_REQUEST)
        mon = getattr(bridge, "_node_monitor", None)
        if mon is None:
            return json_resp(bridge, {"error": "探针监控未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        try:
            rec = mon.record_heartbeat(
                node_id=str(body.get("node_id") or "").strip(),
                name=str(body.get("name") or "").strip(),
                role=str(body.get("role") or "frontend").strip(),
                region=str(body.get("region") or "").strip(),
                ip_masked=str(body.get("ip_masked") or "").strip(),
                cpu_pct=float(body.get("cpu_pct") or 0.0),
                mem_pct=float(body.get("mem_pct") or 0.0),
                mem_used_mb=float(body.get("mem_used_mb") or 0.0),
                mem_total_mb=float(body.get("mem_total_mb") or 0.0),
                load1=float(body.get("load1") or 0.0),
            )
            return json_resp(bridge, {"ok": True, "node": rec}, status=200)
        except (ValueError, TypeError) as exc:
            return json_resp(bridge, {"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    async def api_ai_usage(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if not sess["is_admin"]:
            return json_resp(bridge, {"error": "仅管理员可查看全站 AI 用量监控"}, status=HTTPStatus.FORBIDDEN)
        if bridge._chat_store is None:
            return json_resp(bridge, {"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        accs = []
        if bridge.storage is not None and hasattr(bridge.storage, "get_lan_access_config"):
            try:
                accs = bridge.storage.get_lan_access_config(include_hashes=False).get("accounts") or []
            except Exception:
                accs = []
        summary = bridge._chat_store.get_token_usage_summary(accounts=accs, recent_limit=30)
        return json_resp(bridge, {"ok": True, **summary}, status=200)

    async def api_audit(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if not sess["is_admin"]:
            return json_resp(bridge, {"error": "仅管理员可查看审计日志"}, status=HTTPStatus.FORBIDDEN)
        qs = request.query_params
        try:
            lim = int(str(qs.get("limit") or "100"))
        except ValueError:
            lim = 100
        events = bridge._audit_log.query(
            limit=lim,
            task_id=str(qs.get("task_id") or ""),
            action=str(qs.get("action") or ""),
            actor=str(qs.get("actor") or ""),
        ) if bridge._audit_log else []
        return json_resp(bridge, {"ok": True, "events": events, "total": bridge._audit_log.count() if bridge._audit_log else 0}, status=200)

    async def ops_agent_eval(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=401)
        if not sess["is_admin"]:
            return json_resp(bridge, {"error": "仅管理员可查看 Agent 体检评分卡"}, status=403)
        if bridge._chat_store is None or not hasattr(bridge._chat_store, "get_agent_observability_report"):
            return json_resp(bridge, {"error": "聊天日志存储未就绪"}, status=503)
        qs = request.query_params
        try:
            days_ev = int(qs.get("days") or 7)
        except ValueError:
            days_ev = 7
        try:
            limit_ev = int(qs.get("limit") or 200)
        except ValueError:
            limit_ev = 200
        from agent_eval import evaluate_agent_traces
        rep_ev = bridge._chat_store.get_agent_observability_report(days=days_ev, status="all", limit=limit_ev)
        scorecard = evaluate_agent_traces(rep_ev.get("turns") or [])
        return json_resp(bridge, {
            "ok": True,
            "days": days_ev,
            "scorecard": scorecard,
            "top_tools": rep_ev.get("top_tools") or [],
        }, status=200)

    async def ops_agent_traces(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=401)
        if not sess["is_admin"]:
            return json_resp(bridge, {"error": "仅管理员可导出 Agent 运行日志"}, status=403)
        if bridge._chat_store is None or not hasattr(bridge._chat_store, "get_agent_observability_report"):
            return json_resp(bridge, {"error": "聊天日志存储未就绪"}, status=503)
        qs = request.query_params
        try:
            days_tr = int(qs.get("days") or 7)
        except ValueError:
            days_tr = 7
        try:
            limit_tr = int(qs.get("limit") or 100)
        except ValueError:
            limit_tr = 100
        status_tr = str(qs.get("status") or "all").strip()
        fmt_tr = str(qs.get("format") or "json").strip().lower()
        tid_tr = str(qs.get("thread_id") or "").strip()
        mid_tr = str(qs.get("msg_id") or "").strip()
        report = bridge._chat_store.get_agent_observability_report(
            days=days_tr,
            status=status_tr,
            limit=limit_tr,
            thread_id=tid_tr,
            msg_id=mid_tr,
        )
        if fmt_tr == "jsonl":
            lines: list[str] = []
            if mid_tr:
                lines.append(json.dumps({
                    "record_type": "turn_context",
                    "thread_id": report.get("thread_id") or tid_tr,
                    "msg_id": mid_tr,
                    "thread": report.get("thread"),
                    "summary": report.get("summary"),
                    "user_message": report.get("user_message"),
                    "assistant_message": report.get("assistant_message"),
                }, ensure_ascii=False))
            elif tid_tr:
                lines.append(json.dumps({
                    "record_type": "thread_context",
                    "thread_id": tid_tr,
                    "thread": report.get("thread"),
                    "summary": report.get("summary"),
                    "messages": report.get("messages") or [],
                }, ensure_ascii=False))
            for t in (report.get("turns") or []):
                lines.append(json.dumps({"record_type": "turn", **t} if (tid_tr or mid_tr) else t, ensure_ascii=False))
            body_bytes = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
            if mid_tr:
                safe_mid = re.sub(r"[^a-zA-Z0-9_-]", "", mid_tr)[:40]
                fname = f"agent_turn_{safe_mid}.jsonl" if safe_mid else "agent_turn.jsonl"
            else:
                safe_tid = re.sub(r"[^a-zA-Z0-9_-]", "", tid_tr)[:40]
                fname = f"agent_trace_{safe_tid}.jsonl" if safe_tid else "agent_traces.jsonl"
            return bytes_resp(
                bridge,
                body_bytes,
                "application/x-ndjson; charset=utf-8",
                status=200,
                extra_headers={"Content-Disposition": f'attachment; filename="{fname}"'},
            )
        return json_resp(bridge, {"ok": True, **report}, status=200)

    async def admin_cleanup_uploads(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=401)
        if not sess["is_admin"]:
            return json_resp(bridge, {"error": "仅管理员可执行附件清理"}, status=403)
        body_cu = await read_json_body(request) or {}
        days_cu = body_cu.get("max_age_days")
        try:
            days_int = max(0, int(days_cu)) if days_cu is not None else None
        except (ValueError, TypeError):
            days_int = None
        res_cu = bridge._cleanup_expired_staged_uploads(max_age_days=days_int)
        bridge._record_audit(
            action="admin.cleanup_uploads",
            status="ok",
            actor_id=str((sess.get("account") or {}).get("id") or "local_admin"),
            detail=res_cu,
        )
        return json_resp(bridge, {"ok": True, **res_cu}, status=200)

    async def agent_jobs_get(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if not sess["is_admin"]:
            return json_resp(bridge, {"error": "仅管理员可查看 Agent 任务队列"}, status=HTTPStatus.FORBIDDEN)
        qs = request.query_params
        try:
            lim_j = int(str(qs.get("limit") or "50"))
        except ValueError:
            lim_j = 50
        jobs = bridge._agent_jobs.list_jobs(
            status=str(qs.get("status") or ""),
            task_id=str(qs.get("task_id") or ""),
            limit=lim_j,
        ) if bridge._agent_jobs else []
        return json_resp(bridge, {"ok": True, "jobs": jobs}, status=200)

    async def agent_jobs_post(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if not sess["is_admin"]:
            return json_resp(bridge, {"error": "仅管理员可派发 Agent 任务"}, status=HTTPStatus.FORBIDDEN)
        if bridge._agent_jobs is None:
            return json_resp(bridge, {"error": "Agent 任务队列未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        req_j = await read_json_body(request)
        if req_j is None:
            return json_resp(bridge, {"error": "请求 JSON 格式无效"}, status=HTTPStatus.BAD_REQUEST)
        acc_j = sess.get("account") or {}
        job = bridge._agent_jobs.enqueue(
            task_id=str(req_j.get("task_id") or ""),
            kind=str(req_j.get("kind") or "general"),
            prompt=str(req_j.get("prompt") or ""),
            payload=req_j.get("payload") if isinstance(req_j.get("payload"), dict) else {},
            created_by=str(acc_j.get("username") or "admin"),
        )
        bridge._record_audit(
            action="agent.enqueue",
            status="ok",
            actor_name=str(acc_j.get("username") or "admin"),
            role="admin",
            task_id=job["task_id"],
            detail={"job_id": job["job_id"], "kind": job["kind"]},
        )
        return json_resp(bridge, {"ok": True, "job": job}, status=HTTPStatus.CREATED)

    async def agent_claim_or_complete(request: Request):
        if not bridge._verify_agent_bearer(request.headers.get("authorization", "")):
            return json_resp(bridge, {"ok": False, "error": "Agent 鉴权失败"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge._agent_jobs is None:
            return json_resp(bridge, {"ok": False, "error": "Agent 任务队列未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        req_ag = await read_json_body(request) or {}
        if request.url.path == "/api/agent/claim":
            job = bridge._agent_jobs.claim_next(worker_id=str(req_ag.get("worker_id") or "agent"))
            return json_resp(bridge, {"ok": True, "job": job}, status=200)
        jid = str(req_ag.get("job_id") or "").strip()
        if not jid:
            return json_resp(bridge, {"ok": False, "error": "缺少 job_id"}, status=HTTPStatus.BAD_REQUEST)
        done_job = bridge._agent_jobs.complete(
            jid,
            status=str(req_ag.get("status") or "completed"),
            result=req_ag.get("result") if isinstance(req_ag.get("result"), dict) else {},
            error=str(req_ag.get("error") or ""),
        )
        if done_job is None:
            return json_resp(bridge, {"ok": False, "error": "任务不存在"}, status=HTTPStatus.NOT_FOUND)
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
        bridge._record_audit(
            action="agent.complete",
            status=done_job["status"],
            actor_name=done_job.get("worker_id", "agent"),
            task_id=done_job.get("task_id", ""),
            detail={"job_id": jid},
        )
        return json_resp(bridge, {"ok": True, "job": done_job}, status=200)

    async def serve_asset(request: Request):
        asset_name = str(request.path_params.get("asset_name") or "")
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", asset_name):
            return json_resp(bridge, {"error": "invalid_asset"}, status=HTTPStatus.BAD_REQUEST)
        target = None
        for assets_root in (
            (bridge.html_path.parent / "v2" / "assets").resolve(),
            (bridge.html_path.parent / "assets").resolve(),
        ):
            cand = (assets_root / asset_name).resolve()
            if cand.is_relative_to(assets_root) and cand.is_file():
                target = cand
                break
        if target is None:
            return json_resp(bridge, {"error": "not_found"}, status=HTTPStatus.NOT_FOUND)
        ctype = (
            "application/javascript; charset=utf-8" if asset_name.endswith(".js")
            else "text/css; charset=utf-8" if asset_name.endswith(".css")
            else (mimetypes.guess_type(str(target))[0] or "application/octet-stream")
        )
        return bytes_resp(
            bridge,
            target.read_bytes(),
            ctype,
            status=200,
            extra_headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    async def serve_v1_index(request: Request):
        web_html_path = bridge.html_path.parent / "web.html"
        use_split = (bridge.server_mode or request.url.path != "/app.html") and web_html_path.is_file()
        src_path = web_html_path if use_split else bridge.html_path
        if not src_path.exists():
            return bytes_resp(
                bridge,
                "工作台前端未构建，请先在 ui 目录执行 node build.mjs".encode("utf-8"),
                "text/plain; charset=utf-8",
                status=HTTPStatus.NOT_FOUND,
            )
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
        return bytes_resp(
            bridge,
            html.encode("utf-8"),
            "text/html; charset=utf-8",
            status=200,
            extra_headers={"Cache-Control": "no-cache"},
        )

    async def serve_v2_asset(request: Request):
        asset_name = str(request.path_params.get("asset_name") or "")
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", asset_name):
            return json_resp(bridge, {"error": "invalid_asset"}, status=HTTPStatus.BAD_REQUEST)
        assets_root = (bridge.html_path.parent / "v2" / "assets").resolve()
        target = (assets_root / asset_name).resolve()
        if not target.is_relative_to(assets_root) or not target.is_file():
            return json_resp(bridge, {"error": "not_found"}, status=HTTPStatus.NOT_FOUND)
        ctype = (
            "application/javascript; charset=utf-8" if asset_name.endswith(".js")
            else "text/css; charset=utf-8" if asset_name.endswith(".css")
            else (mimetypes.guess_type(str(target))[0] or "application/octet-stream")
        )
        return bytes_resp(
            bridge,
            target.read_bytes(),
            ctype,
            status=200,
            extra_headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    async def serve_v2_index(request: Request):
        v2_index = bridge.html_path.parent / "v2" / "index.html"
        if not v2_index.is_file():
            return await serve_v1_index(request)
        html = v2_index.read_text(encoding="utf-8")
        srv_flag = "1" if bridge.server_mode else "0"
        inject = f'  <meta name="zywoo-runtime" data-standalone="1" data-server-mode="{srv_flag}" />'
        if "</head>" in html:
            html = html.replace("</head>", f"{inject}\n</head>", 1)
        return bytes_resp(
            bridge,
            html.encode("utf-8"),
            "text/html; charset=utf-8",
            status=200,
            extra_headers={"Cache-Control": "no-cache"},
        )

    async def redirect_v2_to_root(request: Request):
        return RedirectResponse(url="/", status_code=308)

    return [
        Route("/api/health", api_health, methods=["GET"]),
        Route("/healthz", healthz, methods=["GET"]),
        Route("/api/metrics", api_metrics, methods=["GET"]),
        Route("/api/ops/nodes", ops_nodes, methods=["GET"]),
        Route("/api/ops/node-heartbeat", ops_node_heartbeat, methods=["POST"]),
        Route("/api/ai/usage", api_ai_usage, methods=["GET"]),
        Route("/api/audit", api_audit, methods=["GET"]),
        Route("/api/ops/agent-eval", ops_agent_eval, methods=["GET"]),
        Route("/api/ops/agent-traces", ops_agent_traces, methods=["GET"]),
        Route("/api/admin/cleanup_uploads", admin_cleanup_uploads, methods=["POST"]),
        Route("/api/agent/jobs", agent_jobs_get, methods=["GET"]),
        Route("/api/agent/jobs", agent_jobs_post, methods=["POST"]),
        Route("/api/agent/claim", agent_claim_or_complete, methods=["POST"]),
        Route("/api/agent/complete", agent_claim_or_complete, methods=["POST"]),
        Route("/assets/{asset_name:path}", serve_asset, methods=["GET"]),
        Route("/v2/assets/{asset_name:path}", serve_v2_asset, methods=["GET"]),
        Route("/v2", redirect_v2_to_root, methods=["GET"]),
        Route("/v2/", redirect_v2_to_root, methods=["GET"]),
        Route("/v2/{subpath:path}", redirect_v2_to_root, methods=["GET"]),
        Route("/v1", serve_v1_index, methods=["GET"]),
        Route("/v1/", serve_v1_index, methods=["GET"]),
        Route("/app.html", serve_v1_index, methods=["GET"]),
        Route("/", serve_v2_index, methods=["GET"]),
        Route("/index.html", serve_v2_index, methods=["GET"]),
    ]
