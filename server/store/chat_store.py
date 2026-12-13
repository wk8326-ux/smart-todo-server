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
    ) -> list[dict[str, Any]]:
        oid = str(owner_account_id or "").strip()
        if not oid:
            return []
        lim = max(1, min(200, int(limit or 80)))
        clauses = ["owner_account_id = ?"]
        params: list[Any] = [oid]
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
        lvl = "L0" if str(impact_level or "").upper() == "L0" else "L1"
        mods = [m for m in (affected_modules or []) if m in VALID_MODULES]
        if lvl == "L1" and not mods:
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
        dec = "rejected" if str(decision or "").lower() == "rejected" else "approved"
        now = int(time.time())
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM change_requests WHERE req_id = ?", (rid,)).fetchone()
                if row is None:
                    return None
                cr = self._cr_row(row)
                assert cr is not None
                approvals = cr["approvals"]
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
