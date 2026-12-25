"""SQLite WAL store for multi-user isolated chat threads, messages, and cross-module change requests."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time
from typing import Any, Iterator

VALID_SCOPES = {"ephemeral", "project"}
VALID_EFFORTS = {"fast", "balanced", "deep"}
VALID_MODULES = {"master", "trips", "transfers", "rooms", "meals", "overview"}


class ChatStore:
    """Thread-safe SQLite WAL store enforcing per-user thread isolation and shared project collaboration."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS chat_threads (
                        thread_id TEXT PRIMARY KEY,
                        scope TEXT NOT NULL DEFAULT 'ephemeral',
                        project_id TEXT NOT NULL DEFAULT '',
                        owner_account_id TEXT NOT NULL,
                        owner_username TEXT NOT NULL DEFAULT '',
                        title TEXT NOT NULL DEFAULT '新对话',
                        model TEXT NOT NULL DEFAULT '',
                        effort TEXT NOT NULL DEFAULT 'balanced',
                        created_at INTEGER NOT NULL,
                        updated_at INTEGER NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_chat_threads_owner ON chat_threads(owner_account_id, scope, updated_at DESC)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_chat_threads_proj ON chat_threads(owner_account_id, project_id, updated_at DESC)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS chat_messages (
                        msg_id TEXT PRIMARY KEY,
                        thread_id TEXT NOT NULL,
                        role TEXT NOT NULL,
                        content TEXT NOT NULL DEFAULT '',
                        attachments_json TEXT NOT NULL DEFAULT '[]',
                        tool_calls_json TEXT NOT NULL DEFAULT '[]',
                        model TEXT NOT NULL DEFAULT '',
                        effort TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'done',
                        created_at INTEGER NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_chat_messages_thread ON chat_messages(thread_id, created_at ASC)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS change_requests (
                        req_id TEXT PRIMARY KEY,
                        project_id TEXT NOT NULL,
                        thread_id TEXT NOT NULL DEFAULT '',
                        proposer_id TEXT NOT NULL DEFAULT '',
                        proposer_name TEXT NOT NULL DEFAULT '',
                        target_entity TEXT NOT NULL DEFAULT '',
                        summary TEXT NOT NULL DEFAULT '',
                        impact_level TEXT NOT NULL DEFAULT 'L1',
                        affected_modules_json TEXT NOT NULL DEFAULT '[]',
                        approvals_json TEXT NOT NULL DEFAULT '[]',
                        status TEXT NOT NULL DEFAULT 'pending',
                        created_at INTEGER NOT NULL,
                        updated_at INTEGER NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_change_requests_proj ON change_requests(project_id, updated_at DESC)"
                )
                # Idempotent column migration for thread compaction summaries
                t_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(chat_threads)").fetchall()}
                if "summary_text" not in t_cols:
                    conn.execute("ALTER TABLE chat_threads ADD COLUMN summary_text TEXT NOT NULL DEFAULT ''")
                if "summary_msg_count" not in t_cols:
                    conn.execute("ALTER TABLE chat_threads ADD COLUMN summary_msg_count INTEGER NOT NULL DEFAULT 0")
                if "archived" not in t_cols:
                    conn.execute("ALTER TABLE chat_threads ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS token_usage_logs (
                        log_id TEXT PRIMARY KEY,
                        account_id TEXT NOT NULL DEFAULT '',
                        username TEXT NOT NULL DEFAULT '',
                        project_id TEXT NOT NULL DEFAULT '',
                        thread_id TEXT NOT NULL DEFAULT '',
                        model TEXT NOT NULL DEFAULT '',
                        effort TEXT NOT NULL DEFAULT '',
                        call_kind TEXT NOT NULL DEFAULT 'chat',
                        input_tokens INTEGER NOT NULL DEFAULT 0,
                        output_tokens INTEGER NOT NULL DEFAULT 0,
                        cached_tokens INTEGER NOT NULL DEFAULT 0,
                        total_tokens INTEGER NOT NULL DEFAULT 0,
                        requests INTEGER NOT NULL DEFAULT 1,
                        tool_calls INTEGER NOT NULL DEFAULT 0,
                        latency_ms INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'ok',
                        created_at INTEGER NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_token_usage_created ON token_usage_logs(created_at DESC)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_token_usage_account ON token_usage_logs(account_id, created_at DESC)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS agent_tool_traces (
                        trace_id TEXT PRIMARY KEY,
                        thread_id TEXT NOT NULL DEFAULT '',
                        turn_id TEXT NOT NULL DEFAULT '',
                        account_id TEXT NOT NULL DEFAULT '',
                        project_id TEXT NOT NULL DEFAULT '',
                        tool_name TEXT NOT NULL,
                        args_preview TEXT NOT NULL DEFAULT '',
                        result_bytes INTEGER NOT NULL DEFAULT 0,
                        latency_ms INTEGER NOT NULL DEFAULT 0,
                        is_error INTEGER NOT NULL DEFAULT 0,
                        error_msg TEXT NOT NULL DEFAULT '',
                        created_at INTEGER NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_tool_traces_created ON agent_tool_traces(created_at DESC)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_tool_traces_thread ON agent_tool_traces(thread_id, created_at DESC)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS agent_turn_logs (
                        turn_id TEXT PRIMARY KEY,
                        thread_id TEXT NOT NULL DEFAULT '',
                        account_id TEXT NOT NULL DEFAULT '',
                        project_id TEXT NOT NULL DEFAULT '',
                        user_prompt_preview TEXT NOT NULL DEFAULT '',
                        model TEXT NOT NULL DEFAULT '',
                        slot TEXT NOT NULL DEFAULT 'primary',
                        failover_switched INTEGER NOT NULL DEFAULT 0,
                        effort TEXT NOT NULL DEFAULT 'balanced',
                        tool_count INTEGER NOT NULL DEFAULT 0,
                        tool_names_json TEXT NOT NULL DEFAULT '[]',
                        input_tokens INTEGER NOT NULL DEFAULT 0,
                        output_tokens INTEGER NOT NULL DEFAULT 0,
                        cached_tokens INTEGER NOT NULL DEFAULT 0,
                        latency_ms INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'done',
                        error_code TEXT NOT NULL DEFAULT '',
                        error_msg TEXT NOT NULL DEFAULT '',
                        created_at INTEGER NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_turn_logs_created ON agent_turn_logs(created_at DESC)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_turn_logs_status ON agent_turn_logs(status, created_at DESC)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS reconcile_jobs (
                        job_id TEXT PRIMARY KEY,
                        thread_id TEXT NOT NULL DEFAULT '',
                        account_id TEXT NOT NULL DEFAULT '',
                        project_id TEXT NOT NULL DEFAULT '',
                        source TEXT NOT NULL DEFAULT 'attachment',
                        filename TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'staged',
                        payload_json TEXT NOT NULL,
                        applied_result_json TEXT NOT NULL DEFAULT '',
                        created_at INTEGER NOT NULL,
                        applied_at INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_reconcile_jobs_acct ON reconcile_jobs(account_id, project_id, created_at DESC)"
                )
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    @staticmethod
    def _thread_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    @staticmethod
    def _msg_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        try:
            d["attachments"] = json.loads(d.pop("attachments_json", "[]") or "[]")
        except Exception:
            d["attachments"] = []
        try:
            d["tool_calls"] = json.loads(d.pop("tool_calls_json", "[]") or "[]")
        except Exception:
            d["tool_calls"] = []
        return d

    def update_message(
        self,
        msg_id: str,
        *,
        content: str | None = None,
        status: str | None = None,
        tool_calls: list[Any] | None = None,
    ) -> dict[str, Any] | None:
        mid = str(msg_id or "").strip()
        if not mid:
            return None
        sets: list[str] = []
        params: list[Any] = []
        if content is not None:
            sets.append("content = ?")
            params.append(str(content))
        if status is not None:
            sets.append("status = ?")
            params.append(str(status).strip() or "done")
        if tool_calls is not None:
            sets.append("tool_calls_json = ?")
            params.append(json.dumps(tool_calls, ensure_ascii=False))
        if not sets:
            return None
        params.append(mid)
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(f"UPDATE chat_messages SET {', '.join(sets)} WHERE msg_id = ?", params)
                if cur.rowcount == 0:
                    return None
                row = conn.execute("SELECT * FROM chat_messages WHERE msg_id = ?", (mid,)).fetchone()
                return self._msg_row(row)

    @staticmethod
    def _cr_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        try:
            d["affected_modules"] = json.loads(d.pop("affected_modules_json", "[]") or "[]")
        except Exception:
            d["affected_modules"] = []
        try:
            d["approvals"] = json.loads(d.pop("approvals_json", "[]") or "[]")
        except Exception:
            d["approvals"] = []
        return d

    def create_thread(
        self,
        *,
        owner_account_id: str,
        owner_username: str = "",
        scope: str = "ephemeral",
        project_id: str = "",
        title: str = "",
        model: str = "",
        effort: str = "balanced",
    ) -> dict[str, Any]:
        sc = scope if scope in VALID_SCOPES else "ephemeral"
        pid = str(project_id or "").strip() if sc == "project" else ""
        if sc == "project" and not pid:
            sc = "ephemeral"
        eff = effort if effort in VALID_EFFORTS else "balanced"
        tid = f"thr_{secrets.token_hex(8)}"
        now = int(time.time())
        clean_title = str(title or "").strip()[:120] or ("项目新对话" if sc == "project" else "新临时对话")
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO chat_threads
                        (thread_id, scope, project_id, owner_account_id, owner_username, title, model, effort, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tid,
                        sc,
                        pid,
                        str(owner_account_id).strip(),
                        str(owner_username or "").strip()[:80],
                        clean_title,
                        str(model or "").strip()[:120],
                        eff,
                        now,
                        now,
                    ),
                )
                row = conn.execute("SELECT * FROM chat_threads WHERE thread_id = ?", (tid,)).fetchone()
        out = self._thread_row(row)
        assert out is not None
        return out

    def get_thread(self, thread_id: str, *, owner_account_id: str) -> dict[str, Any] | None:
        tid = str(thread_id or "").strip()
        oid = str(owner_account_id or "").strip()
        if not tid or not oid:
            return None
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM chat_threads WHERE thread_id = ? AND owner_account_id = ?",
                    (tid, oid),
                ).fetchone()
                return self._thread_row(row)

    def list_threads(
        self,
        *,
        owner_account_id: str,
        scope: str = "",
        project_id: str = "",
        limit: int = 80,
        include_archived: bool = False,
    ) -> list[dict[str, Any]]:
        oid = str(owner_account_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(200, int(limit or 80)))
        clauses = ["owner_account_id = ?"]
        params: list[Any] = [oid]
        if not include_archived:
            clauses.append("COALESCE(archived, 0) = 0")
        if scope in VALID_SCOPES:
            clauses.append("scope = ?")
            params.append(scope)
        if project_id:
            clauses.append("project_id = ?")
            params.append(str(project_id).strip())
        sql = f"SELECT * FROM chat_threads WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC, rowid DESC LIMIT ?"
        params.append(lim)
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()
                return [dict(r) for r in rows]

    def update_thread(
        self,
        thread_id: str,
        *,
        owner_account_id: str,
        title: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        archived: bool | None = None,
    ) -> dict[str, Any] | None:
        tid = str(thread_id or "").strip()
        oid = str(owner_account_id or "").strip()
        updates: list[str] = []
        params: list[Any] = []
        if title is not None:
            t = str(title).strip()[:120]
            if t:
                updates.append("title = ?")
                params.append(t)
        if model is not None:
            updates.append("model = ?")
            params.append(str(model).strip()[:120])
        if effort is not None and effort in VALID_EFFORTS:
            updates.append("effort = ?")
            params.append(effort)
        if archived is not None:
            updates.append("archived = ?")
            params.append(1 if bool(archived) else 0)
        if not updates:
            return self.get_thread(tid, owner_account_id=oid)
        updates.append("updated_at = ?")
        params.append(int(time.time()))
        params.extend([tid, oid])
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    f"UPDATE chat_threads SET {', '.join(updates)} WHERE thread_id = ? AND owner_account_id = ?",
                    params,
                )
                if cur.rowcount == 0:
                    return None
                row = conn.execute(
                    "SELECT * FROM chat_threads WHERE thread_id = ? AND owner_account_id = ?",
                    (tid, oid),
                ).fetchone()
                return self._thread_row(row)

    def delete_thread(self, thread_id: str, *, owner_account_id: str) -> bool:
        tid = str(thread_id or "").strip()
        oid = str(owner_account_id or "").strip()
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    "DELETE FROM chat_threads WHERE thread_id = ? AND owner_account_id = ?",
                    (tid, oid),
                )
                if cur.rowcount == 0:
                    return False
                conn.execute("DELETE FROM chat_messages WHERE thread_id = ?", (tid,))
                return True

    def add_message(
        self,
        thread_id: str,
        *,
        owner_account_id: str,
        role: str,
        content: str,
        attachments: list[dict[str, Any]] | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        model: str = "",
        effort: str = "",
        status: str = "done",
    ) -> dict[str, Any] | None:
        tid = str(thread_id or "").strip()
        oid = str(owner_account_id or "").strip()
        now = int(time.time())
        mid = f"msg_{secrets.token_hex(8)}"
        att_str = json.dumps(attachments if isinstance(attachments, list) else [], ensure_ascii=False)
        tc_str = json.dumps(tool_calls if isinstance(tool_calls, list) else [], ensure_ascii=False)
        with self._lock:
            with self._connect() as conn:
                thr = conn.execute(
                    "SELECT thread_id, title FROM chat_threads WHERE thread_id = ? AND owner_account_id = ?",
                    (tid, oid),
                ).fetchone()
                if thr is None:
                    return None
                conn.execute(
                    """
                    INSERT INTO chat_messages
                        (msg_id, thread_id, role, content, attachments_json, tool_calls_json, model, effort, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        mid,
                        tid,
                        str(role or "user")[:20],
                        str(content or ""),
                        att_str,
                        tc_str,
                        str(model or "")[:120],
                        str(effort or "")[:20],
                        str(status or "done")[:24],
                        now,
                    ),
                )
                # Auto-title untitled thread on first user message
                new_title = thr["title"]
                if role == "user" and new_title in {"新临时对话", "项目新对话", "新对话"}:
                    snippet = " ".join(str(content or "").split())[:26]
                    if snippet:
                        new_title = snippet
                conn.execute(
                    "UPDATE chat_threads SET title = ?, updated_at = ? WHERE thread_id = ?",
                    (new_title, now, tid),
                )
                row = conn.execute("SELECT * FROM chat_messages WHERE msg_id = ?", (mid,)).fetchone()
                return self._msg_row(row)

    def rewind_for_retry(
        self,
        thread_id: str,
        message_id: str,
        *,
        owner_account_id: str,
    ) -> dict[str, Any] | None:
        """Remove the latest user turn (that user message + any trailing assistant/error reply)
        so the caller can cleanly re-run the prompt from scratch without duplicate history."""
        tid = str(thread_id or "").strip()
        mid = str(message_id or "").strip()
        if not tid or not mid:
            return None
        with self._connect() as conn:
            thr = conn.execute(
                "SELECT thread_id FROM chat_threads WHERE thread_id = ? AND owner_account_id = ?",
                (tid, owner_account_id),
            ).fetchone()
            if not thr:
                return None
            target = conn.execute(
                "SELECT rowid, * FROM chat_messages WHERE thread_id = ? AND msg_id = ? AND role = 'user'",
                (tid, mid),
            ).fetchone()
            if not target:
                return None
            target_rowid = int(target["rowid"])
            newer_user = conn.execute(
                "SELECT 1 FROM chat_messages WHERE thread_id = ? AND role = 'user' AND rowid > ? LIMIT 1",
                (tid, target_rowid),
            ).fetchone()
            if newer_user:
                return {"error": "仅支持重试最近一条用户消息"}
            user_msg = self._msg_row(target)
            cur = conn.execute(
                "DELETE FROM chat_messages WHERE thread_id = ? AND rowid >= ?",
                (tid, target_rowid),
            )
            deleted = int(cur.rowcount or 0)
            conn.execute(
                "UPDATE chat_threads SET updated_at = ? WHERE thread_id = ?",
                (int(time.time()), tid),
            )
            return {
                "user_message": user_msg,
                "deleted_count": deleted,
            }

    def list_messages(self, thread_id: str, *, owner_account_id: str, limit: int = 200) -> list[dict[str, Any]] | None:
        tid = str(thread_id or "").strip()
        oid = str(owner_account_id or "").strip()
        lim = max(1, min(500, int(limit or 200)))
        with self._lock:
            with self._connect() as conn:
                thr = conn.execute(
                    "SELECT thread_id FROM chat_threads WHERE thread_id = ? AND owner_account_id = ?",
                    (tid, oid),
                ).fetchone()
                if thr is None:
                    return None
                rows = conn.execute(
                    "SELECT * FROM chat_messages WHERE thread_id = ? ORDER BY created_at ASC, rowid ASC LIMIT ?",
                    (tid, lim),
                ).fetchall()
                return [self._msg_row(r) for r in rows if r is not None]

    # ---------- Cross-module Change Requests (Platform Collaboration Feed) ----------

    def create_change_request(
        self,
        *,
        project_id: str,
        proposer_id: str,
        proposer_name: str,
        target_entity: str,
        summary: str,
        impact_level: str = "L1",
        affected_modules: list[str] | None = None,
        thread_id: str = "",
    ) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        raw_lvl = str(impact_level or "").strip().upper()
        if raw_lvl == "L0":
            lvl = "L0"
        elif raw_lvl == "NOTIFY":
            lvl = "NOTIFY"
        else:
            lvl = "L1"
        mods = [m for m in (affected_modules or []) if m in VALID_MODULES]
        if lvl in {"L1", "NOTIFY"} and not mods:
            mods = ["trips"]
        now = int(time.time())
        rid = f"cr_{secrets.token_hex(6)}"
        approvals = [
            {
                "module": m,
                "status": "approved" if lvl == "L0" else "pending",
                "approver": "系统静默生效" if lvl == "L0" else "",
                "note": "",
                "updated_at": now if lvl == "L0" else 0,
            }
            for m in mods
        ]
        status = "auto_applied" if lvl == "L0" else "pending"
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO change_requests
                        (req_id, project_id, thread_id, proposer_id, proposer_name, target_entity, summary, impact_level, affected_modules_json, approvals_json, status, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rid,
                        pid,
                        str(thread_id or "").strip(),
                        str(proposer_id or "").strip(),
                        str(proposer_name or "").strip()[:80],
                        str(target_entity or "").strip()[:120],
                        str(summary or "").strip()[:1000],
                        lvl,
                        json.dumps(mods, ensure_ascii=False),
                        json.dumps(approvals, ensure_ascii=False),
                        status,
                        now,
                        now,
                    ),
                )
                row = conn.execute("SELECT * FROM change_requests WHERE req_id = ?", (rid,)).fetchone()
        out = self._cr_row(row)
        assert out is not None
        return out

    def get_change_request(self, req_id: str) -> dict[str, Any] | None:
        rid = str(req_id or "").strip()
        if not rid:
            return None
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM change_requests WHERE req_id = ?", (rid,)).fetchone()
                return self._cr_row(row)

    def list_change_requests(self, *, project_id: str = "", status: str = "", limit: int = 60) -> list[dict[str, Any]]:
        lim = max(1, min(200, int(limit or 60)))
        clauses: list[str] = []
        params: list[Any] = []
        if project_id:
            clauses.append("project_id = ?")
            params.append(str(project_id).strip())
        if status:
            clauses.append("status = ?")
            params.append(str(status).strip())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM change_requests {where} ORDER BY updated_at DESC, rowid DESC LIMIT ?"
        params.append(lim)
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()
                return [self._cr_row(r) for r in rows if r is not None]

    def decide_change_request(
        self,
        req_id: str,
        *,
        module: str,
        decision: str,
        approver_name: str,
        note: str = "",
    ) -> dict[str, Any] | None:
        rid = str(req_id or "").strip()
        mod = str(module or "").strip()
        dec = str(decision or '').lower()
        if dec not in {'approved', 'rejected', 'acknowledged'}:
            raise ValueError('无效跟进决定')
        now = int(time.time())
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM change_requests WHERE req_id = ?", (rid,)).fetchone()
                if row is None:
                    return None
                cr = self._cr_row(row)
                assert cr is not None
                approvals = cr["approvals"]
                if cr['status'] in {'approved','rejected','auto_applied'}:
                    return cr
                matched = False
                for item in approvals:
                    if item.get("module") == mod:
                        item["status"] = dec
                        item["approver"] = str(approver_name or "").strip()[:80]
                        item["note"] = str(note or "").strip()[:300]
                        item["updated_at"] = now
                        matched = True
                        break
                if not matched:
                    return None
                if any(a.get("status") == "rejected" for a in approvals):
                    overall = "rejected"
                elif all(a.get("status") == "approved" for a in approvals):
                    overall = "approved"
                else:
                    overall = "pending"
                conn.execute(
                    "UPDATE change_requests SET approvals_json = ?, status = ?, updated_at = ? WHERE req_id = ?",
                    (json.dumps(approvals, ensure_ascii=False), overall, now, rid),
                )
                updated = conn.execute("SELECT * FROM change_requests WHERE req_id = ?", (rid,)).fetchone()
                return self._cr_row(updated)

    def update_thread_summary(
        self,
        thread_id: str,
        *,
        summary_text: str,
        summary_msg_count: int,
    ) -> None:
        tid = str(thread_id or "").strip()
        if not tid:
            return
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE chat_threads SET summary_text = ?, summary_msg_count = ? WHERE thread_id = ?",
                    (str(summary_text or "")[:6000], max(0, int(summary_msg_count or 0)), tid),
                )

    def reserve_token_budget(self, *, account_id: str, limit: int, input_estimate: int,
                             output_limit: int, **metadata: Any) -> tuple[str, int]:
        """Reserve before sending, atomically across connections/processes. Pending rows fail closed after crashes."""
        now = int(time.time())
        day_start = ((now + 8 * 3600) // 86400) * 86400 - 8 * 3600
        lid = f"tok_{now}_{secrets.token_hex(8)}"
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            used = conn.execute(
                "SELECT COALESCE(SUM(total_tokens),0) FROM token_usage_logs WHERE account_id=? AND created_at>=? AND created_at<?",
                (account_id, day_start, day_start + 86400),
            ).fetchone()[0]
            if limit > 0:
                output_limit = min(output_limit, limit - used - input_estimate)
                if output_limit < 1:
                    return "", 0
            reserved = input_estimate + output_limit if limit > 0 else 0
            conn.execute(
                """INSERT INTO token_usage_logs
                   (log_id,account_id,username,project_id,thread_id,model,effort,call_kind,
                    total_tokens,requests,status,created_at) VALUES (?,?,?,?,?,?,?,?,?,1,'reserved',?)""",
                (lid, account_id, str(metadata.get('username') or '')[:80],
                 str(metadata.get('project_id') or '')[:80], str(metadata.get('thread_id') or '')[:80],
                 str(metadata.get('model') or '')[:120], str(metadata.get('effort') or '')[:32],
                 str(metadata.get('call_kind') or 'chat')[:32], reserved, now),
            )
        return lid, output_limit

    def settle_token_budget(self, log_id: str, *, usage: dict[str, int], status: str,
                            complete: bool, latency_ms: int = 0) -> None:
        """Unknown/partial usage retains the reservation, never making failed retries free."""
        with self._lock, self._connect() as conn:
            conn.execute(
                """UPDATE token_usage_logs SET input_tokens=?, output_tokens=?, cached_tokens=?,
                   total_tokens=CASE WHEN ? THEN ? ELSE MAX(total_tokens, ?) END,
                   tool_calls=?, latency_ms=?, status=? WHERE log_id=?""",
                (usage['input_tokens'], usage['output_tokens'], usage['cached_tokens'], complete,
                 usage['total_tokens'], usage['total_tokens'], usage['tool_calls'], latency_ms,
                 status if complete else 'estimated_' + status, log_id),
            )

    def record_token_usage(
        self,
        *,
        account_id: str = "",
        username: str = "",
        project_id: str = "",
        thread_id: str = "",
        model: str = "",
        effort: str = "",
        call_kind: str = "chat",
        input_tokens: int = 0,
        output_tokens: int = 0,
        cached_tokens: int = 0,
        total_tokens: int | None = None,
        requests: int = 1,
        tool_calls: int = 0,
        latency_ms: int = 0,
        status: str = "ok",
    ) -> dict[str, Any]:
        in_tok = max(0, int(input_tokens or 0))
        out_tok = max(0, int(output_tokens or 0))
        cache_tok = max(0, int(cached_tokens or 0))
        tot_tok = max(0, int(total_tokens)) if total_tokens is not None else (in_tok + out_tok)
        now = int(time.time())
        lid = f"tok_{now}_{secrets.token_hex(4)}"
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO token_usage_logs
                        (log_id, account_id, username, project_id, thread_id, model, effort, call_kind,
                         input_tokens, output_tokens, cached_tokens, total_tokens, requests, tool_calls,
                         latency_ms, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        lid,
                        str(account_id or "").strip()[:80],
                        str(username or "").strip()[:80],
                        str(project_id or "").strip()[:80],
                        str(thread_id or "").strip()[:80],
                        str(model or "").strip()[:120],
                        str(effort or "").strip()[:32],
                        str(call_kind or "chat").strip()[:32],
                        in_tok,
                        out_tok,
                        cache_tok,
                        tot_tok,
                        max(0, int(requests or 0)),
                        max(0, int(tool_calls or 0)),
                        max(0, int(latency_ms or 0)),
                        str(status or "ok").strip()[:32],
                        now,
                    ),
                )
        return {
            "log_id": lid,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "cached_tokens": cache_tok,
            "total_tokens": tot_tok,
            "requests": max(0, int(requests or 0)),
            "tool_calls": max(0, int(tool_calls or 0)),
            "latency_ms": max(0, int(latency_ms or 0)),
            "status": str(status or "ok"),
            "created_at": now,
        }

    def get_token_usage_summary(
        self,
        *,
        accounts: list[dict[str, Any]] | None = None,
        recent_limit: int = 30,
    ) -> dict[str, Any]:
        now = int(time.time())
        # Asia/Shanghai day boundary (UTC+8)
        shanghai_offset = 8 * 3600
        day_start = ((now + shanghai_offset) // 86400) * 86400 - shanghai_offset
        week_start = day_start - 6 * 86400
        acc_meta: dict[str, dict[str, Any]] = {}
        for a in accounts or []:
            if isinstance(a, dict) and a.get("id"):
                aid = str(a["id"])
                acc_meta[aid] = {
                    "account_id": aid,
                    "username": str(a.get("username") or ""),
                    "display_name": str(a.get("display_name") or a.get("username") or aid),
                    "role": str(a.get("role") or "member"),
                    "ai_access": str(a.get("ai_access") or ("propose" if a.get("role") == "admin" else "read")),
                    "daily_token_warn": max(0, int(a.get("daily_token_warn") or 0)),
                    "daily_token_limit": max(0, int(a.get("daily_token_limit", 200000))),
                }

        with self._lock:
            with self._connect() as conn:
                row_all = conn.execute(
                    """
                    SELECT
                        COALESCE(SUM(CASE WHEN created_at >= ? THEN total_tokens ELSE 0 END), 0) AS today_tokens,
                        COALESCE(SUM(CASE WHEN created_at >= ? THEN cached_tokens ELSE 0 END), 0) AS today_cached,
                        COALESCE(SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END), 0) AS today_calls,
                        COALESCE(SUM(CASE WHEN created_at >= ? THEN total_tokens ELSE 0 END), 0) AS week_tokens,
                        COALESCE(SUM(total_tokens), 0) AS total_tokens,
                        COALESCE(SUM(cached_tokens), 0) AS total_cached,
                        COUNT(*) AS total_calls
                    FROM token_usage_logs
                    """,
                    (day_start, day_start, day_start, week_start),
                ).fetchone()

                per_rows = conn.execute(
                    """
                    SELECT
                        account_id,
                        MAX(username) AS last_username,
                        COALESCE(SUM(CASE WHEN created_at >= ? THEN total_tokens ELSE 0 END), 0) AS today_tokens,
                        COALESCE(SUM(CASE WHEN created_at >= ? THEN cached_tokens ELSE 0 END), 0) AS today_cached,
                        COALESCE(SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END), 0) AS today_calls,
                        COALESCE(SUM(CASE WHEN created_at >= ? THEN total_tokens ELSE 0 END), 0) AS week_tokens,
                        COALESCE(SUM(total_tokens), 0) AS total_tokens,
                        COUNT(*) AS total_calls,
                        MAX(created_at) AS last_used_at
                    FROM token_usage_logs
                    GROUP BY account_id
                    ORDER BY today_tokens DESC, total_tokens DESC
                    """,
                    (day_start, day_start, day_start, week_start),
                ).fetchall()

                recent_rows = conn.execute(
                    "SELECT * FROM token_usage_logs ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (max(1, min(int(recent_limit or 30), 100)),),
                ).fetchall()

        by_acc_map: dict[str, dict[str, Any]] = {}
        for aid, meta in acc_meta.items():
            by_acc_map[aid] = {
                **meta,
                "today_tokens": 0,
                "today_cached": 0,
                "today_calls": 0,
                "week_tokens": 0,
                "total_tokens": 0,
                "total_calls": 0,
                "last_used_at": 0,
                "warn_exceeded": False,
            }
        for r in per_rows:
            d = dict(r)
            aid = str(d.get("account_id") or "")
            entry = by_acc_map.get(aid)
            if entry is None:
                entry = {
                    "account_id": aid,
                    "username": str(d.get("last_username") or aid or "unknown"),
                    "display_name": str(d.get("last_username") or aid or "unknown"),
                    "role": "admin" if aid == "local_admin" else "member",
                    "ai_access": "propose" if aid == "local_admin" else "read",
                    "daily_token_warn": 0,
                    "daily_token_limit": 200000,
                }
                by_acc_map[aid] = entry
            entry["today_tokens"] = int(d.get("today_tokens") or 0)
            entry["today_cached"] = int(d.get("today_cached") or 0)
            entry["today_calls"] = int(d.get("today_calls") or 0)
            entry["week_tokens"] = int(d.get("week_tokens") or 0)
            entry["total_tokens"] = int(d.get("total_tokens") or 0)
            entry["total_calls"] = int(d.get("total_calls") or 0)
            entry["last_used_at"] = int(d.get("last_used_at") or 0)
            warn = int(entry.get("daily_token_warn") or 0)
            entry["warn_exceeded"] = bool(warn > 0 and entry["today_tokens"] >= warn)

        for entry in by_acc_map.values():
            limit = entry["daily_token_limit"]
            entry["limit_exceeded"] = bool(limit > 0 and entry["today_tokens"] >= limit)

        by_account = sorted(
            by_acc_map.values(),
            key=lambda x: (x["today_tokens"], x["total_tokens"], x["username"]),
            reverse=True,
        )
        totals = dict(row_all) if row_all is not None else {
            "today_tokens": 0,
            "today_cached": 0,
            "today_calls": 0,
            "week_tokens": 0,
            "total_tokens": 0,
            "total_cached": 0,
            "total_calls": 0,
        }
        return {
            "totals": {k: int(v or 0) for k, v in totals.items()},
            "by_account": by_account,
            "recent": [dict(r) for r in recent_rows],
            "day_start": day_start,
        }

    # ------------------------------------------------------------------
    # Agent Tool Traces (Observability)
    # ------------------------------------------------------------------
    def record_tool_trace(
        self,
        *,
        thread_id: str = "",
        turn_id: str = "",
        account_id: str = "",
        project_id: str = "",
        tool_name: str,
        args_preview: str = "",
        result_bytes: int = 0,
        latency_ms: int = 0,
        is_error: bool = False,
        error_msg: str = "",
    ) -> str:
        now = int(time.time())
        tid = f"trc_{now}_{secrets.token_hex(6)}"
        import re as _re
        def _mask_pii(val: Any) -> str:
            s = str(val or "")
            s = _re.sub(r"(?<!\d)(\d{6})\d{8}(\d{3}[\dXx])(?!\d)", r"\1********\2", s)
            s = _re.sub(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)", r"\1****\2", s)
            return s
        masked_args = _mask_pii(args_preview)[:400]
        masked_err = _mask_pii(error_msg)[:300]
        with self._lock, self._connect() as conn:
            conn.execute(
                """INSERT INTO agent_tool_traces
                   (trace_id, thread_id, turn_id, account_id, project_id, tool_name,
                    args_preview, result_bytes, latency_ms, is_error, error_msg, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    tid,
                    str(thread_id or "")[:80],
                    str(turn_id or "")[:80],
                    str(account_id or "")[:80],
                    str(project_id or "")[:80],
                    str(tool_name or "")[:80],
                    masked_args,
                    max(0, int(result_bytes or 0)),
                    max(0, int(latency_ms or 0)),
                    1 if is_error else 0,
                    masked_err,
                    now,
                ),
            )
        return tid

    def list_tool_traces(
        self,
        *,
        limit: int = 50,
        thread_id: str = "",
        only_errors: bool = False,
    ) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit or 50), 200))
        clauses: list[str] = []
        params: list[Any] = []
        if thread_id:
            clauses.append("thread_id = ?")
            params.append(str(thread_id))
        if only_errors:
            clauses.append("is_error = 1")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM agent_tool_traces {where} ORDER BY created_at DESC LIMIT ?"
        params.append(lim)
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def record_turn_log(
        self,
        *,
        turn_id: str,
        thread_id: str = "",
        account_id: str = "",
        project_id: str = "",
        user_prompt_preview: str = "",
        model: str = "",
        slot: str = "primary",
        failover_switched: bool = False,
        effort: str = "balanced",
        tool_names: list[str] | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cached_tokens: int = 0,
        latency_ms: int = 0,
        status: str = "done",
        error_code: str = "",
        error_msg: str = "",
    ) -> str:
        import re as _re
        now = int(time.time())
        tid = str(turn_id or f"turn_{now}_{secrets.token_hex(4)}")[:80]
        masked_prompt = _re.sub(r"(?<!\d)\d{17}[\dXx](?!\d)", "******************", str(user_prompt_preview or ""))
        masked_prompt = _re.sub(r"(?<!\d)1[3-9]\d{9}(?!\d)", "1**********", masked_prompt)[:240]
        tnames = [str(x)[:64] for x in (tool_names or []) if x]
        with self._lock, self._connect() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO agent_turn_logs
                   (turn_id, thread_id, account_id, project_id, user_prompt_preview,
                    model, slot, failover_switched, effort, tool_count, tool_names_json,
                    input_tokens, output_tokens, cached_tokens, latency_ms,
                    status, error_code, error_msg, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    tid,
                    str(thread_id or "")[:80],
                    str(account_id or "")[:80],
                    str(project_id or "")[:80],
                    masked_prompt,
                    str(model or "")[:120],
                    str(slot or "primary")[:24],
                    1 if failover_switched else 0,
                    str(effort or "balanced")[:24],
                    len(tnames),
                    json.dumps(tnames, ensure_ascii=False),
                    max(0, int(input_tokens or 0)),
                    max(0, int(output_tokens or 0)),
                    max(0, int(cached_tokens or 0)),
                    max(0, int(latency_ms or 0)),
                    str(status or "done")[:32],
                    str(error_code or "")[:64],
                    str(error_msg or "")[:300],
                    now,
                ),
            )
        return tid

    def get_agent_observability_report(
        self,
        *,
        days: int = 7,
        status: str = "all",
        limit: int = 100,
        thread_id: str = "",
        msg_id: str = "",
    ) -> dict[str, Any]:
        tid_f = str(thread_id or "").strip()
        mid_f = str(msg_id or "").strip()
        days_n = max(1, min(int(days or 7), 365 if (tid_f or mid_f) else 90))
        lim = max(1, min(int(limit or 100), 500))
        since_ts = int(time.time()) - days_n * 86400
        thread_meta: dict[str, Any] | None = None
        thread_messages: list[dict[str, Any]] = []
        single_user_msg: dict[str, Any] | None = None
        single_asst_msg: dict[str, Any] | None = None

        with self._lock, self._connect() as conn:
            if mid_f and not tid_f:
                mrow_tid = conn.execute(
                    "SELECT thread_id FROM chat_messages WHERE msg_id = ?",
                    (mid_f,),
                ).fetchone()
                if mrow_tid:
                    tid_f = str(mrow_tid["thread_id"] or "").strip()

            clauses = []
            params: list[Any] = []
            if tid_f:
                clauses.append("thread_id = ?")
                params.append(tid_f)
            else:
                clauses.append("created_at >= ?")
                params.append(since_ts)
            st_f = str(status or "all").strip().lower()
            if st_f and st_f != "all":
                if st_f == "error":
                    clauses.append("status != 'done'")
                else:
                    clauses.append("status = ?")
                    params.append(st_f)
            where = "WHERE " + " AND ".join(clauses)
            order_dir = "ASC" if tid_f else "DESC"

            turn_rows = conn.execute(
                f"SELECT * FROM agent_turn_logs {where} ORDER BY created_at {order_dir} LIMIT ?",
                [*params, lim],
            ).fetchall()

            if tid_f:
                trow = conn.execute(
                    "SELECT thread_id, scope, project_id, owner_username, title, model, effort, created_at, updated_at FROM chat_threads WHERE thread_id = ?",
                    (tid_f,),
                ).fetchone()
                if trow:
                    thread_meta = dict(trow)
                mrows = conn.execute(
                    "SELECT msg_id, role, content, attachments_json, tool_calls_json, model, effort, status, created_at FROM chat_messages WHERE thread_id = ? ORDER BY created_at ASC, rowid ASC LIMIT 300",
                    (tid_f,),
                ).fetchall()
                parsed_msgs: list[dict[str, Any]] = []
                for mr in mrows:
                    md = dict(mr)
                    md["content"] = str(md.get("content") or "")[:16000 if mid_f else 8000]
                    raw_att = md.pop("attachments_json", "[]")
                    raw_tc = md.pop("tool_calls_json", "[]")
                    if mid_f:
                        try:
                            atts = json.loads(raw_att or "[]")
                            md["attachments"] = [
                                {k: a.get(k) for k in ("name", "size", "mime") if k in a}
                                for a in (atts if isinstance(atts, list) else [])
                                if isinstance(a, dict)
                            ]
                        except Exception:
                            md["attachments"] = []
                        try:
                            tcs = json.loads(raw_tc or "[]")
                            md["tool_calls"] = tcs if isinstance(tcs, list) else []
                        except Exception:
                            md["tool_calls"] = []
                    parsed_msgs.append(md)

                if mid_f:
                    asst_idx = next((i for i, m in enumerate(parsed_msgs) if str(m.get("msg_id") or "") == mid_f), -1)
                    if asst_idx >= 0:
                        single_asst_msg = parsed_msgs[asst_idx]
                        for j in range(asst_idx - 1, -1, -1):
                            if parsed_msgs[j].get("role") == "user":
                                single_user_msg = parsed_msgs[j]
                                break
                        thread_messages = [m for m in (single_user_msg, single_asst_msg) if m is not None]
                        # Match the single agent_turn_logs row belonging to this exact turn
                        asst_ts = int(single_asst_msg.get("created_at") or 0)
                        user_ts = int((single_user_msg or {}).get("created_at") or asst_ts)
                        in_window = [
                            r for r in turn_rows
                            if (user_ts - 2) <= int(r["created_at"] or 0) <= (asst_ts + 15)
                        ]
                        matched_turn_row = None
                        if in_window:
                            matched_turn_row = min(in_window, key=lambda r: abs(int(r["created_at"] or 0) - asst_ts))
                        elif turn_rows:
                            # Fallback by ordinal assistant index if counts match, else nearest within 120s
                            asst_ordinal = sum(1 for m in parsed_msgs[: asst_idx + 1] if m.get("role") == "assistant") - 1
                            nearest = min(turn_rows, key=lambda r: abs(int(r["created_at"] or 0) - asst_ts))
                            if abs(int(nearest["created_at"] or 0) - asst_ts) <= 120:
                                matched_turn_row = nearest
                            elif 0 <= asst_ordinal < len(turn_rows):
                                matched_turn_row = turn_rows[asst_ordinal]
                        turn_rows = [matched_turn_row] if matched_turn_row is not None else []
                    else:
                        thread_messages = []
                        turn_rows = []
                else:
                    thread_messages = parsed_msgs

            turn_ids = [str(r["turn_id"]) for r in turn_rows]
            traces_by_turn: dict[str, list[dict[str, Any]]] = {}
            if turn_ids:
                ph = ",".join("?" for _ in turn_ids)
                tr_rows = conn.execute(
                    f"SELECT * FROM agent_tool_traces WHERE turn_id IN ({ph}) ORDER BY created_at ASC",
                    turn_ids,
                ).fetchall()
                for tr in tr_rows:
                    d = dict(tr)
                    traces_by_turn.setdefault(str(d.get("turn_id") or ""), []).append(d)

            if mid_f:
                if turn_ids:
                    agg_where = "WHERE turn_id = ?"
                    agg_params: tuple[Any, ...] = (turn_ids[0],)
                    tool_where = "WHERE turn_id = ?"
                    tool_params: tuple[Any, ...] = (turn_ids[0],)
                else:
                    agg_where = "WHERE 1 = 0"
                    agg_params = ()
                    tool_where = "WHERE 1 = 0"
                    tool_params = ()
            elif tid_f:
                agg_where = "WHERE thread_id = ?"
                agg_params = (tid_f,)
                tool_where = "WHERE turn_id IN (SELECT turn_id FROM agent_turn_logs WHERE thread_id = ?)"
                tool_params = (tid_f,)
            else:
                agg_where = "WHERE created_at >= ?"
                agg_params = (since_ts,)
                tool_where = "WHERE created_at >= ?"
                tool_params = (since_ts,)

            agg_row = conn.execute(
                f"""SELECT
                     COUNT(*) AS total_turns,
                     SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END) AS success_turns,
                     SUM(CASE WHEN status != 'done' THEN 1 ELSE 0 END) AS error_turns,
                     SUM(CASE WHEN failover_switched = 1 THEN 1 ELSE 0 END) AS failover_turns,
                     AVG(tool_count) AS avg_tools,
                     AVG(latency_ms) AS avg_latency_ms,
                     SUM(input_tokens) AS sum_in,
                     SUM(output_tokens) AS sum_out,
                     SUM(cached_tokens) AS sum_cached
                   FROM agent_turn_logs {agg_where}""",
                agg_params,
            ).fetchone()
            tool_rows = conn.execute(
                f"""SELECT
                     tool_name,
                     COUNT(*) AS calls,
                     SUM(is_error) AS errors,
                     ROUND(AVG(latency_ms), 1) AS avg_ms,
                     ROUND(AVG(result_bytes), 0) AS avg_bytes
                   FROM agent_tool_traces
                   {tool_where}
                   GROUP BY tool_name
                   ORDER BY calls DESC
                   LIMIT 20""",
                tool_params,
            ).fetchall()

        sum_in = int((agg_row["sum_in"] if agg_row else 0) or 0)
        sum_cached = int((agg_row["sum_cached"] if agg_row else 0) or 0)
        turns_out = []
        for r in turn_rows:
            d = dict(r)
            try:
                d["tool_names"] = json.loads(d.pop("tool_names_json", "[]") or "[]")
            except Exception:
                d["tool_names"] = []
            d["tool_traces"] = traces_by_turn.get(str(d["turn_id"]), [])
            turns_out.append(d)

        out: dict[str, Any] = {
            "days": days_n,
            "summary": {
                "total_turns": int((agg_row["total_turns"] if agg_row else 0) or 0),
                "success_turns": int((agg_row["success_turns"] if agg_row else 0) or 0),
                "error_turns": int((agg_row["error_turns"] if agg_row else 0) or 0),
                "failover_turns": int((agg_row["failover_turns"] if agg_row else 0) or 0),
                "avg_tools_per_turn": round(float((agg_row["avg_tools"] if agg_row else 0) or 0.0), 2),
                "avg_latency_ms": int(round(float((agg_row["avg_latency_ms"] if agg_row else 0) or 0.0))),
                "total_input_tokens": sum_in,
                "total_output_tokens": int((agg_row["sum_out"] if agg_row else 0) or 0),
                "total_cached_tokens": sum_cached,
                "cache_hit_rate": round(sum_cached / sum_in, 4) if sum_in > 0 else 0.0,
            },
            "top_tools": [dict(r) for r in tool_rows],
            "turns": turns_out,
        }
        if tid_f:
            out["thread_id"] = tid_f
            out["thread"] = thread_meta
            out["messages"] = thread_messages
        if mid_f:
            out["single_turn"] = True
            out["msg_id"] = mid_f
            out["user_message"] = single_user_msg
            out["assistant_message"] = single_asst_msg
        return out

    # ------------------------------------------------------------------
    # Reconcile Staging Jobs (Snapshot Handle + Natural Idempotency)
    # ------------------------------------------------------------------
    def create_reconcile_job(
        self,
        *,
        thread_id: str = "",
        account_id: str = "",
        project_id: str = "",
        source: str = "attachment",
        filename: str = "",
        payload: dict[str, Any],
    ) -> str:
        now = int(time.time())
        jid = f"rec_{now}_{secrets.token_hex(6)}"
        pjson = json.dumps(payload, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            conn.execute(
                """INSERT INTO reconcile_jobs
                   (job_id, thread_id, account_id, project_id, source, filename,
                    status, payload_json, applied_result_json, created_at, applied_at)
                   VALUES (?,?,?,?,?,?,'staged',?,'',?,0)""",
                (
                    jid,
                    str(thread_id or "")[:80],
                    str(account_id or "")[:80],
                    str(project_id or "")[:80],
                    str(source or "attachment")[:32],
                    str(filename or "")[:200],
                    pjson,
                    now,
                ),
            )
        return jid

    def get_reconcile_job(self, job_id: str, *, account_id: str = "") -> dict[str, Any] | None:
        jid = str(job_id or "").strip()
        if not jid:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM reconcile_jobs WHERE job_id = ?", (jid,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        if account_id and d.get("account_id") and d["account_id"] != account_id:
            return None
        try:
            d["payload"] = json.loads(d.pop("payload_json", "{}") or "{}")
        except Exception:
            d["payload"] = {}
        try:
            ar = d.pop("applied_result_json", "") or ""
            d["applied_result"] = json.loads(ar) if ar else None
        except Exception:
            d["applied_result"] = None
        return d

    def mark_reconcile_job_applied(self, job_id: str, *, result: dict[str, Any]) -> bool:
        now = int(time.time())
        rjson = json.dumps(result, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """UPDATE reconcile_jobs
                   SET status = 'applied', applied_result_json = ?, applied_at = ?
                   WHERE job_id = ? AND status = 'staged'""",
                (rjson, now, str(job_id)),
            )
            return cur.rowcount > 0
