"""AI Chat workspace routes (threads, messages, prompt optimizer, downloads & async SSE)."""
from __future__ import annotations

import asyncio
from http import HTTPStatus
import json
from pathlib import Path
import re
import threading
from typing import Any

from starlette.requests import Request
from starlette.responses import StreamingResponse
from starlette.routing import Route

from agent_runtime import (
    build_chat_attachment_prompt_context,
    run_workdesk_agent_sync,
    stream_workdesk_agent,
)
from web.auth import _business_admin_session, _check_project_access, resolve_session
from web.helpers import (
    apply_security_headers,
    client_ip,
    file_download_resp,
    json_resp,
    read_json_body,
)


def _format_sse(ev_name: str, payload: dict[str, Any]) -> bytes:
    return f"event: {ev_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


def _compose_chat_prompt(
    content_txt: str,
    *,
    ui_context: str = "",
    att_ctx: str = "",
    attachment_names: list[str] | None = None,
) -> str:
    """Compose final user prompt preserving both ui_context and attachment context."""
    prompt = str(content_txt or "")
    raw_ui_ctx = str(ui_context or "").strip()
    if raw_ui_ctx:
        safe_ui_ctx = raw_ui_ctx[:1200]
        prompt = f"[用户当前同屏画面上下文]\n{safe_ui_ctx}\n\n[用户指令]\n{prompt}".strip()
    if att_ctx:
        prompt = f"{prompt}\n\n{att_ctx}".strip()
    elif attachment_names:
        prompt = f"{prompt}\n[附件: {', '.join(attachment_names)}]".strip()
    return prompt


def chat_routes(bridge: Any) -> list[Route]:
    async def list_threads(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge._chat_store is None:
            return json_resp(bridge, {"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        owner_id, _ = bridge._session_owner(sess)
        qs = request.query_params
        sc_q = str(qs.get("scope") or "").strip()
        pid_q = str(qs.get("project_id") or "").strip()
        if pid_q and not _business_admin_session(sess):
            err_p = _check_project_access(sess["account"] or {}, pid_q)
            if err_p:
                return json_resp(bridge, {"error": err_p}, status=HTTPStatus.FORBIDDEN)
        inc_arch = str(qs.get("include_archived") or "").strip().lower() in {"1", "true", "yes"}
        threads = bridge._chat_store.list_threads(
            owner_account_id=owner_id,
            scope=sc_q,
            project_id=pid_q,
            include_archived=inc_arch,
        )
        rt_cfg = bridge._get_chat_runtime_config()
        return json_resp(bridge, {
            "ok": True,
            "threads": threads,
            "models": rt_cfg["models"],
            "model_options": rt_cfg.get("model_options", []),
            "default_model": rt_cfg["default_model"],
            "api_configured": rt_cfg["api_configured"],
        }, status=200)

    async def create_thread(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge._chat_store is None:
            return json_resp(bridge, {"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        req_t = await read_json_body(request)
        if req_t is None:
            return json_resp(bridge, {"error": "请求 JSON 格式无效"}, status=HTTPStatus.BAD_REQUEST)
        scope_v = str(req_t.get("scope") or "ephemeral").strip()
        pid_v = str(req_t.get("project_id") or "").strip()
        if scope_v == "project" and pid_v and not _business_admin_session(sess):
            err_p = _check_project_access(sess["account"] or {}, pid_v)
            if err_p:
                return json_resp(bridge, {"error": err_p}, status=HTTPStatus.FORBIDDEN)
        owner_id, owner_name = bridge._session_owner(sess)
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
        return json_resp(bridge, {"ok": True, "thread": thr}, status=HTTPStatus.CREATED)

    async def list_messages(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge._chat_store is None:
            return json_resp(bridge, {"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        owner_id, _ = bridge._session_owner(sess)
        thr_id = str(request.query_params.get("thread_id") or "").strip()
        thr = bridge._chat_store.get_thread(thr_id, owner_account_id=owner_id)
        if thr is None:
            return json_resp(bridge, {"error": "会话不存在或无权访问"}, status=HTTPStatus.NOT_FOUND)
        if thr.get("scope") == "project" and thr.get("project_id") and not _business_admin_session(sess):
            err_p = _check_project_access(sess["account"] or {}, str(thr["project_id"]))
            if err_p:
                return json_resp(bridge, {"error": err_p}, status=HTTPStatus.FORBIDDEN)
        msgs = bridge._chat_store.list_messages(thr_id, owner_account_id=owner_id) or []
        active_run_payload = None
        runs_lock = getattr(bridge, "_active_chat_runs_lock", None)
        runs_map = getattr(bridge, "_active_chat_runs", None)
        if runs_lock is not None and isinstance(runs_map, dict):
            with runs_lock:
                rec = runs_map.get(thr_id)
                if rec and rec.get("running") and str(rec.get("owner_account_id") or "") == str(owner_id):
                    active_run_payload = {
                        "running": True,
                        "partial_text": str(rec.get("partial_text") or ""),
                        "live_tools": list(rec.get("live_tools") or []),
                    }
        return json_resp(bridge, {"ok": True, "thread": thr, "messages": msgs, "active_run": active_run_payload}, status=200)

    async def update_thread(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge._chat_store is None:
            return json_resp(bridge, {"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        req_u = await read_json_body(request) or {}
        owner_id, _ = bridge._session_owner(sess)
        thr = bridge._chat_store.update_thread(
            str(req_u.get("thread_id") or ""),
            owner_account_id=owner_id,
            title=req_u.get("title"),
            model=req_u.get("model"),
            effort=req_u.get("effort"),
            archived=req_u.get("archived") if "archived" in req_u else None,
        )
        if thr is None:
            return json_resp(bridge, {"error": "会话不存在或无权修改"}, status=HTTPStatus.NOT_FOUND)
        return json_resp(bridge, {"ok": True, "thread": thr}, status=200)

    async def delete_thread(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge._chat_store is None:
            return json_resp(bridge, {"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        req_d = await read_json_body(request) or {}
        owner_id, _ = bridge._session_owner(sess)
        ok_del = bridge._chat_store.delete_thread(
            str(req_d.get("thread_id") or ""),
            owner_account_id=owner_id,
        )
        if not ok_del:
            return json_resp(bridge, {"error": "会话不存在或无权删除"}, status=HTTPStatus.NOT_FOUND)
        return json_resp(bridge, {"ok": True}, status=200)

    async def optimize_prompt(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge.storage is None:
            return json_resp(bridge, {"error": "存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        req_op = await read_json_body(request) or {}
        raw_txt = str(req_op.get("text") or "").strip()
        ctx_hint = str(req_op.get("context_hint") or "").strip()
        if not raw_txt:
            return json_resp(bridge, {"error": "请先输入需要润色的内容"}, status=HTTPStatus.BAD_REQUEST)
        try:
            op_res = await asyncio.to_thread(bridge.storage.optimize_prompt, text=raw_txt, context_hint=ctx_hint)
            return json_resp(bridge, {"ok": True, **op_res}, status=200)
        except RuntimeError as exc:
            msg = "尚未配置模型 API，请在管理员设置中配置后再使用润色功能" if "UNCONFIGURED" in str(exc) else str(exc)
            return json_resp(bridge, {"error": msg}, status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            return json_resp(bridge, {"error": f"润色失败：{exc}"}, status=HTTPStatus.BAD_GATEWAY)

    async def retry_rewind(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge._chat_store is None:
            return json_resp(bridge, {"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        req_rw = await read_json_body(request) or {}
        owner_id, _ = bridge._session_owner(sess)
        rw_res = bridge._chat_store.rewind_for_retry(
            str(req_rw.get("thread_id") or ""),
            str(req_rw.get("message_id") or ""),
            owner_account_id=owner_id,
        )
        if not rw_res:
            return json_resp(bridge, {"error": "消息不存在或无权操作"}, status=HTTPStatus.NOT_FOUND)
        if rw_res.get("error"):
            return json_resp(bridge, {"error": rw_res["error"]}, status=HTTPStatus.BAD_REQUEST)
        um = rw_res.get("user_message") or {}
        return json_resp(bridge, {
            "ok": True,
            "deleted_count": rw_res.get("deleted_count", 0),
            "content": str(um.get("content") or ""),
            "attachments": um.get("attachments") or [],
        }, status=200)

    async def chat_download(request: Request):
        sess = resolve_session(bridge, request)
        if not sess["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge.storage is None:
            return json_resp(bridge, {"error": "存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        fid = str(request.path_params.get("fid") or "").strip()
        if not re.match(r"^[a-f0-9]{16,32}$", fid):
            return json_resp(bridge, {"error": "无效的文件标识"}, status=HTTPStatus.BAD_REQUEST)
        exp_dir = Path(getattr(bridge.storage, "data_dir", Path.cwd() / "data")) / "chat_exports"
        meta_p = exp_dir / f"{fid}.meta.json"
        if not meta_p.is_file():
            return json_resp(bridge, {"error": "文件不存在或已过期"}, status=HTTPStatus.NOT_FOUND)
        try:
            meta_d = json.loads(meta_p.read_text(encoding="utf-8"))
        except Exception:
            return json_resp(bridge, {"error": "文件元数据损坏"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        owner_id_dl, is_admin_dl = bridge._session_owner(sess)
        if not is_admin_dl and meta_d.get("owner_account_id") and str(meta_d.get("owner_account_id")) != str(owner_id_dl):
            return json_resp(bridge, {"error": "无权下载此文件"}, status=HTTPStatus.FORBIDDEN)
        ext_dl = str(meta_d.get("ext") or "").strip().lower()
        file_p = exp_dir / f"{fid}.{ext_dl}"
        if not file_p.is_file():
            return json_resp(bridge, {"error": "文件实体不存在"}, status=HTTPStatus.NOT_FOUND)
        return file_download_resp(bridge, file_p, str(meta_d.get("filename") or file_p.name))

    async def chat_send(request: Request):
        is_stream = request.url.path == "/api/chat/send_stream"
        sess_cs = resolve_session(bridge, request)
        if not sess_cs["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge._session_ai_access(sess_cs) == "none":
            return json_resp(bridge, {"error": "当前账号未开通 AI 助手权限，请联系管理员在账号设置中开启"}, status=HTTPStatus.FORBIDDEN)
        if bridge._chat_store is None:
            return json_resp(bridge, {"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        req_s = await read_json_body(request)
        if req_s is None:
            return json_resp(bridge, {"error": "请求 JSON 格式无效"}, status=HTTPStatus.BAD_REQUEST)
        content_txt = str(req_s.get("content") or "").strip()
        attachments = req_s.get("attachments") if isinstance(req_s.get("attachments"), list) else []
        if not content_txt and not attachments:
            return json_resp(bridge, {"error": "请输入消息内容或添加附件"}, status=HTTPStatus.BAD_REQUEST)
        if len(content_txt) > 16000:
            return json_resp(bridge, {"error": "单条消息内容不能超过 16000 字符"}, status=HTTPStatus.BAD_REQUEST)
        owner_id, owner_name = bridge._session_owner(sess_cs)
        if not bridge._allow_chat(owner_id):
            return json_resp(bridge, {"error": "发送过于频繁，请稍后再试"}, status=HTTPStatus.TOO_MANY_REQUESTS)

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
                    return json_resp(bridge, {"error": err_p}, status=HTTPStatus.FORBIDDEN)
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
                    return json_resp(bridge, {"error": err_p}, status=HTTPStatus.FORBIDDEN)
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
        att_ctx = ""
        anames: list[str] = []
        if attachments:
            att_ctx = build_chat_attachment_prompt_context(bridge.storage, attachments)
            if not att_ctx:
                anames = [str(a.get("name") or "") for a in attachments if isinstance(a, dict) and a.get("name")]
        prompt_with_att = _compose_chat_prompt(
            content_txt,
            ui_context=str(req_s.get("ui_context") or ""),
            att_ctx=att_ctx,
            attachment_names=anames,
        )
        proj_ctx = ""
        if thr.get("scope") == "project" and thr.get("project_id"):
            proj_ctx = bridge._build_project_context(thr["project_id"], sess_cs)
        deps = bridge._build_agent_deps(sess_cs, thr, current_attachments=attachments)
        req_model = str(thr.get("model") or model_v or "").strip()
        req_ip = client_ip(bridge, request)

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
            async def sse_gen():
                yield b": stream-open\n\n"
                yield _format_sse("meta", {"thread": thr, "user_message": user_msg})
                acquired = bridge._chat_slots.acquire(blocking=False)
                if not acquired:
                    amsg = _enqueue_fallback("busy")
                    updated_thr = bridge._chat_store.get_thread(thr_id, owner_account_id=owner_id) or thr
                    yield _format_sse("done", {"ok": True, "thread": updated_thr, "user_message": user_msg, "assistant_message": amsg})
                    return

                loop = asyncio.get_running_loop()
                ev_q: asyncio.Queue[bytes | None] = asyncio.Queue()
                sse_detached = threading.Event()
                runs_lock = getattr(bridge, "_active_chat_runs_lock", None)
                runs_map = getattr(bridge, "_active_chat_runs", None)
                run_rec: dict[str, Any] = {
                    "running": True,
                    "partial_text": "",
                    "live_tools": [],
                    "cancel_event": deps.cancel_event,
                    "owner_account_id": owner_id,
                }
                if runs_lock is not None and isinstance(runs_map, dict):
                    with runs_lock:
                        runs_map[thr_id] = run_rec

                def _push(chunk: bytes | None) -> None:
                    if sse_detached.is_set() and chunk is not None:
                        return
                    try:
                        loop.call_soon_threadsafe(ev_q.put_nowait, chunk)
                    except RuntimeError:
                        pass

                def _producer() -> None:
                    agent_events = None
                    try:
                        final_amsg: dict[str, Any] | None = None
                        final_status = "done"
                        stopped_by_user = False
                        agent_events = stream_workdesk_agent(
                            deps=deps,
                            thread=thr,
                            prior_history=prior_history,
                            user_prompt=prompt_with_att,
                            effort=effort_v,
                            requested_model=req_model,
                            project_context=proj_ctx,
                            model_override=bridge._agent_model_override,
                            cancel_event=deps.cancel_event,
                        )
                        for ev in agent_events:
                            et = ev.get("type")
                            if deps.cancel_event.is_set():
                                stopped_by_user = True
                                break
                            if et == "delta":
                                d_txt = str(ev.get("delta") or ev.get("text") or "")
                                if runs_lock is not None:
                                    with runs_lock:
                                        run_rec["partial_text"] = str(run_rec.get("partial_text") or "") + d_txt
                                _push(_format_sse(et, ev))
                            elif et == "tool_start":
                                t_name = str(ev.get("tool") or "")
                                if runs_lock is not None:
                                    with runs_lock:
                                        lt = list(run_rec.get("live_tools") or [])
                                        lt.append({"tool": t_name, "status": "running"})
                                        run_rec["live_tools"] = lt
                                _push(_format_sse(et, ev))
                            elif et == "tool_done":
                                t_name = str(ev.get("tool") or "")
                                if runs_lock is not None:
                                    with runs_lock:
                                        lt = list(run_rec.get("live_tools") or [])
                                        for item_t in reversed(lt):
                                            if item_t.get("tool") == t_name and item_t.get("status") == "running":
                                                item_t["status"] = "done"
                                                break
                                        run_rec["live_tools"] = lt
                                _push(_format_sse(et, ev))
                            elif et == "heartbeat":
                                _push(_format_sse(et, ev))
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
                        if (stopped_by_user or deps.cancel_event.is_set()) and final_amsg is None:
                            partial = str((run_rec.get("partial_text") if runs_lock else "") or "").strip()
                            stop_txt = f"{partial}\n\n[已手动停止生成]" if partial else "[已手动停止生成]"
                            final_amsg = bridge._chat_store.add_message(
                                thr_id,
                                owner_account_id=owner_id,
                                role="assistant",
                                content=stop_txt,
                                tool_calls=list(run_rec.get("live_tools") or []),
                                model=req_model,
                                effort=effort_v,
                                status="stopped",
                            )
                            final_status = "stopped"
                        elif final_amsg is None:
                            final_amsg = _enqueue_fallback("error", "模型未返回有效内容")
                            final_status = "error"
                        updated_thr = bridge._chat_store.get_thread(thr_id, owner_account_id=owner_id) or thr
                        bridge._record_audit(
                            action="chat.send",
                            status=final_status,
                            actor_id=owner_id,
                            actor_name=owner_name,
                            role="admin" if sess_cs["is_admin"] else "collaborator",
                            ip=req_ip,
                            task_id=thr.get("project_id") or "",
                            detail={"thread_id": thr_id, "scope": thr.get("scope"), "model": final_amsg.get("model"), "effort": effort_v, "stream": True},
                        )
                        _push(_format_sse("done", {
                            "ok": True,
                            "thread": updated_thr,
                            "user_message": user_msg,
                            "assistant_message": final_amsg,
                        }))
                    except Exception as exc:
                        import logging
                        logging.getLogger("workdesk.web_bridge").exception("SSE agent stream failed")
                        try:
                            err_msg = _enqueue_fallback("error", str(exc))
                            updated_thr = bridge._chat_store.get_thread(thr_id, owner_account_id=owner_id) or thr
                            _push(_format_sse("done", {
                                "ok": True,
                                "thread": updated_thr,
                                "user_message": user_msg,
                                "assistant_message": err_msg,
                            }))
                        except Exception:
                            pass
                    finally:
                        if runs_lock is not None and isinstance(runs_map, dict):
                            with runs_lock:
                                run_rec["running"] = False
                                if runs_map.get(thr_id) is run_rec:
                                    runs_map.pop(thr_id, None)
                        if agent_events is not None:
                            try:
                                agent_events.close()
                            except Exception:
                                pass
                        bridge._chat_slots.release()
                        _push(None)

                worker = threading.Thread(target=_producer, name="zywoo-sse-agent", daemon=True)
                worker.start()
                try:
                    while True:
                        chunk = await ev_q.get()
                        if chunk is None:
                            break
                        yield chunk
                except asyncio.CancelledError:
                    sse_detached.set()
                    raise

            resp = StreamingResponse(
                sse_gen(),
                media_type="text/event-stream; charset=utf-8",
                headers={
                    "Cache-Control": "no-cache, no-store, no-transform",
                    "X-Accel-Buffering": "no",
                },
            )
            return apply_security_headers(bridge, resp)

        # Non-streaming /api/chat/send
        def _run_sync() -> tuple[dict[str, Any], str]:
            acquired = bridge._chat_slots.acquire(blocking=False)
            if not acquired:
                return _enqueue_fallback("busy"), "queued"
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
                    amsg = bridge._chat_store.add_message(
                        thr_id,
                        owner_account_id=owner_id,
                        role="assistant",
                        content=str(ev.get("text") or ""),
                        tool_calls=tcards,
                        model=str(usage_meta.get("model") or req_model),
                        effort=effort_v,
                        status="done",
                    )
                    return amsg, "done"
                if et == "not_configured":
                    return _enqueue_fallback("not_configured"), "queued"
                return _enqueue_fallback(str(ev.get("code") or "error"), str(ev.get("error") or "")), "error"
            finally:
                bridge._chat_slots.release()

        assistant_msg, assistant_status = await asyncio.to_thread(_run_sync)
        updated_thr = bridge._chat_store.get_thread(thr_id, owner_account_id=owner_id) or thr
        bridge._record_audit(
            action="chat.send",
            status=assistant_status,
            actor_id=owner_id,
            actor_name=owner_name,
            role="admin" if sess_cs["is_admin"] else "collaborator",
            ip=req_ip,
            task_id=thr.get("project_id") or "",
            detail={"thread_id": thr_id, "scope": thr.get("scope"), "model": assistant_msg.get("model"), "effort": effort_v},
        )
        return json_resp(bridge, {
            "ok": True,
            "thread": updated_thr,
            "user_message": user_msg,
            "assistant_message": assistant_msg,
        }, status=200)

    async def chat_stop(request: Request):
        sess_st = resolve_session(bridge, request)
        if not sess_st["authenticated"]:
            return json_resp(bridge, {"error": "请先登录"}, status=HTTPStatus.UNAUTHORIZED)
        if bridge._chat_store is None:
            return json_resp(bridge, {"error": "会话存储未就绪"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
        req_st = await read_json_body(request) or {}
        thr_id_st = str(req_st.get("thread_id") or "").strip()
        if not thr_id_st:
            return json_resp(bridge, {"error": "缺少 thread_id"}, status=HTTPStatus.BAD_REQUEST)
        owner_id_st, _ = bridge._session_owner(sess_st)
        thr_st = bridge._chat_store.get_thread(thr_id_st, owner_account_id=owner_id_st)
        if thr_st is None:
            return json_resp(bridge, {"error": "会话不存在或无权访问"}, status=HTTPStatus.NOT_FOUND)
        stopped = False
        runs_lock = getattr(bridge, "_active_chat_runs_lock", None)
        runs_map = getattr(bridge, "_active_chat_runs", None)
        if runs_lock is not None and isinstance(runs_map, dict):
            with runs_lock:
                rec = runs_map.get(thr_id_st)
                if rec and rec.get("running") and str(rec.get("owner_account_id") or "") == str(owner_id_st):
                    ce = rec.get("cancel_event")
                    if ce is not None and hasattr(ce, "set"):
                        ce.set()
                        stopped = True
        return json_resp(bridge, {"ok": True, "stopped": stopped}, status=200)

    return [
        Route("/api/chat/threads", list_threads, methods=["GET"]),
        Route("/api/chat/threads", create_thread, methods=["POST"]),
        Route("/api/chat/messages", list_messages, methods=["GET"]),
        Route("/api/chat/thread/update", update_thread, methods=["POST"]),
        Route("/api/chat/thread/delete", delete_thread, methods=["POST"]),
        Route("/api/chat/optimize_prompt", optimize_prompt, methods=["POST"]),
        Route("/api/chat/messages/retry_rewind", retry_rewind, methods=["POST"]),
        Route("/api/chat/download/{fid:path}", chat_download, methods=["GET"]),
        Route("/api/chat/send", chat_send, methods=["POST"]),
        Route("/api/chat/send_stream", chat_send, methods=["POST"]),
        Route("/api/chat/stop", chat_stop, methods=["POST"]),
    ]
