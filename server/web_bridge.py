"""Local & optional LAN ASGI web bridge (Starlette + Uvicorn) with granular RBAC.

- Localhost (127.0.0.1) is local admin by default (no login needed).
- When LAN sharing is enabled in Settings, binds 0.0.0.0 and requires a signed
  collaborator session cookie for non-loopback clients.
- All 59 HTTP/SSE endpoints live in modular Starlette route files under server/web/.
"""

from __future__ import annotations

import asyncio
from collections import deque
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import socket
import threading
import time
from typing import Any, Callable
from urllib.parse import urlencode
import webbrowser

import uvicorn

from agent_runtime import WorkdeskAgentDeps, resolve_agent_llm_config
from domains.module_specs import PEER_MODULES, get_module_spec
from store.agent_jobs import AgentJobStore
from store.audit_log import AuditLogStore
from store.chat_store import ChatStore
from store.net_guard import NoRedirectHandler, read_bounded, validate_outbound_url
from store.node_monitor import NodeMonitor
from store.session_store import SessionRevocationStore

# Re-export public & semi-public helpers for 100% backward compatibility
from web.app import create_starlette_app
from web.auth import (  # noqa: F401
    _business_admin_session,
    _check_project_access,
    _export_access_error,
    _filter_logistics_board_for_account,
    _parse_json_arg,
    _perm_level,
    authorize_lan_tool_call,
    filter_lan_tool_result,
)
from web.helpers import (  # noqa: F401
    APP_VERSION,
    AUDIT_SKIP_READ_TOOLS,
    DEFAULT_MAX_UPLOADS_MB,
    DEFAULT_WEB_PORT,
    MAX_CONCURRENT_REQUESTS,
    MAX_JSON_BYTES,
    SERVER_MODE_BLOCKED_TOOLS,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SEC,
    _err_payload,
    get_lan_ipv4_addresses,
    invoke_registered_tool,
    serialize_tool_result,
)


def _bind_listening_socket(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(128)
        sock.setblocking(False)
        return sock
    except Exception:
        sock.close()
        raise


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
        self._httpd: Any = None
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
        self._active_chat_runs_lock = threading.Lock()
        self._active_chat_runs: dict[str, dict[str, Any]] = {}
        self._login_attempts: dict[str, deque] = {}
        self._global_login_attempts: deque = deque()
        self._revoked_sessions: dict[str, int] = {}
        self._preview_sessions: dict[str, int] = {}
        self._node_monitor = NodeMonitor(sample_interval_sec=15.0, offline_after_sec=45.0, max_points=24)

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
        proj: dict[str, Any] | None = None
        try:
            if hasattr(self.storage, "get_task"):
                got = self.storage.get_task(project_id)
                if isinstance(got, dict):
                    proj = got
        except Exception:
            proj = None
        if not proj:
            return ""
        parts = [
            f"当前项目：{proj.get('title', project_id)}",
        ]
        if proj.get("start_at") or proj.get("due_at"):
            parts.append(f"周期：{proj.get('start_at', '')} ~ {proj.get('due_at', '')}")
        if proj.get("ai_summary"):
            parts.append(f"最新项目摘要：{str(proj.get('ai_summary'))[:500]}")
        try:
            raw_pbs = self.storage.list_playbooks() if hasattr(self.storage, "list_playbooks") else []
        except Exception:
            raw_pbs = []
        pbs = [x for x in (raw_pbs or []) if isinstance(x, dict)]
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
                        f"总人数 {counts.get('active_guests', counts.get('total_guests', 0))}，"
                        f"缺航班 {counts.get('missing_trip', 0)}，"
                        f"待分房 {counts.get('unassigned_room', 0)}，"
                        f"冲突 {counts.get('red_conflicts', counts.get('conflicts', 0))}"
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

    def _sign_session(self, account_id: str, *, is_preview: bool = False) -> str:
        exp = int(time.time()) + SESSION_TTL_SEC
        payload = f"{account_id}.{exp}.{secrets.token_hex(16)}"
        sig = hmac.new(self._session_key(account_id), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        token = f"{payload}.{sig}"
        if is_preview:
            token_hash = hashlib.sha256(token.encode()).hexdigest()
            if self._session_store is not None:
                self._session_store.mark_preview(token_hash, exp)
            else:
                with self._login_lock:
                    now = int(time.time())
                    self._preview_sessions = {k: e for k, e in self._preview_sessions.items() if e >= now}
                    self._preview_sessions[token_hash] = exp
        return token

    def _is_preview_session(self, token: str) -> bool:
        if not token:
            return False
        token_hash = hashlib.sha256(str(token).encode()).hexdigest()
        if self._session_store is not None:
            return self._session_store.is_preview(token_hash)
        with self._login_lock:
            exp = self._preview_sessions.get(token_hash)
            return bool(exp and exp >= int(time.time()))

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


    def create_asgi_app(self):
        return create_starlette_app(self)

    def start(self, *, bind_host: str | None = None) -> str:
        with self._lock:
            if self._httpd is not None and self._port > 0:
                return self.base_url

            target_host = bind_host or ("0.0.0.0" if self.is_lan_enabled() and not self.server_mode else "127.0.0.1")
            candidates: list[int] = []
            if self.preferred_port > 0:
                if self.server_mode:
                    candidates.append(self.preferred_port)
                else:
                    candidates.extend(range(self.preferred_port, min(self.preferred_port + 11, 65535)))
            if not self.server_mode or self.preferred_port == 0:
                candidates.append(0)

            sock: socket.socket | None = None
            for cand_port in candidates:
                try:
                    sock = _bind_listening_socket(target_host, cand_port)
                    break
                except OSError:
                    if cand_port == 0 or self.server_mode:
                        raise
            assert sock is not None

            bound_port = int(sock.getsockname()[1])
            app = create_starlette_app(self)
            config = uvicorn.Config(
                app=app,
                host=target_host,
                port=bound_port,
                access_log=False,
                log_level="warning",
                limit_concurrency=MAX_CONCURRENT_REQUESTS,
                timeout_graceful_shutdown=2,
                http="h11",
                ws="none",
            )
            server = uvicorn.Server(config)
            server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

            startup_error: list[BaseException] = []

            def _serve() -> None:
                try:
                    asyncio.run(server.serve(sockets=[sock]))
                except BaseException as exc:
                    startup_error.append(exc)
                finally:
                    try:
                        sock.close()
                    except Exception:
                        pass

            self.asgi_app = app
            self._sock = sock
            self._httpd = server
            self._port = bound_port
            self._bind_host = target_host
            self._thread = threading.Thread(
                target=_serve,
                name="zywoo-asgi-web-bridge",
                daemon=True,
            )
            self._thread.start()

            deadline = time.monotonic() + 5.0
            while not server.started and self._thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            if startup_error:
                self._httpd = None
                self._port = 0
                self._thread = None
                raise startup_error[0]
            try:
                self._node_monitor.start()
            except Exception:
                pass
            return self.base_url

    def open_in_browser(self, *, project_id: str = "", subtab: str = "") -> str:
        url = self.build_url(project_id=project_id, subtab=subtab)
        try:
            webbrowser.open(url)
        except Exception:
            pass
        return url

    def stop(self) -> None:
        try:
            self._node_monitor.stop()
        except Exception:
            pass
        with self._lock:
            server = self._httpd
            th = self._thread
            sock = getattr(self, "_sock", None)
            if server is not None:
                try:
                    server.should_exit = True
                except Exception:
                    pass
            if th is not None and th.is_alive():
                try:
                    th.join(timeout=3.0)
                except Exception:
                    pass
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
                self._sock = None
            self._httpd = None
            self._port = 0
            self._thread = None
