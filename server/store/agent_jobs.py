"""Vendor-agnostic SQLite job queue for isolated server-side AI Agent workers."""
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


class AgentJobStore:
    """Thread-safe SQLite WAL queue for enqueuing, claiming, and completing AI Agent jobs."""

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
                    CREATE TABLE IF NOT EXISTS agent_jobs (
                        job_id TEXT PRIMARY KEY,
                        task_id TEXT NOT NULL DEFAULT '',
                        kind TEXT NOT NULL DEFAULT 'general',
                        prompt TEXT NOT NULL DEFAULT '',
                        payload_json TEXT NOT NULL DEFAULT '{}',
                        status TEXT NOT NULL DEFAULT 'queued',
                        result_json TEXT NOT NULL DEFAULT '{}',
                        error TEXT NOT NULL DEFAULT '',
                        created_by TEXT NOT NULL DEFAULT '',
                        worker_id TEXT NOT NULL DEFAULT '',
                        created_at INTEGER NOT NULL,
                        claimed_at INTEGER NOT NULL DEFAULT 0,
                        finished_at INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_jobs_status ON agent_jobs(status, created_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_jobs_task ON agent_jobs(task_id, created_at DESC)")
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    @staticmethod
    def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        try:
            d["payload"] = json.loads(d.pop("payload_json", "{}") or "{}")
        except Exception:
            d["payload"] = {}
        try:
            d["result"] = json.loads(d.pop("result_json", "{}") or "{}")
        except Exception:
            d["result"] = {}
        return d

    def enqueue(
        self,
        *,
        task_id: str = "",
        kind: str = "general",
        prompt: str = "",
        payload: dict[str, Any] | None = None,
        created_by: str = "",
    ) -> dict[str, Any]:
        job_id = f"job_{secrets.token_hex(8)}"
        now = int(time.time())
        payload_str = json.dumps(payload if isinstance(payload, dict) else {}, ensure_ascii=False)
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO agent_jobs
                        (job_id, task_id, kind, prompt, payload_json, status, created_by, created_at)
                    VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)
                    """,
                    (job_id, str(task_id or "").strip(), str(kind or "general").strip(), str(prompt or ""), payload_str, str(created_by or ""), now),
                )
                row = conn.execute("SELECT * FROM agent_jobs WHERE job_id = ?", (job_id,)).fetchone()
        result = self._row_to_dict(row)
        assert result is not None
        return result

    def claim_next(self, worker_id: str = "agent", *, lease_timeout_sec: int = 600) -> dict[str, Any] | None:
        wid = str(worker_id or "agent").strip()[:80]
        now = int(time.time())
        stale_before = now - max(30, int(lease_timeout_sec or 600))
        with self._lock:
            with self._connect() as conn:
                # Reclaim stale claimed jobs whose worker crashed or timed out
                conn.execute(
                    "UPDATE agent_jobs SET status = 'queued', worker_id = '', claimed_at = 0 WHERE status = 'claimed' AND claimed_at > 0 AND claimed_at < ?",
                    (stale_before,),
                )
                row = conn.execute(
                    "SELECT job_id FROM agent_jobs WHERE status = 'queued' ORDER BY created_at ASC, rowid ASC LIMIT 1"
                ).fetchone()
                if row is None:
                    return None
                jid = row["job_id"]
                cur = conn.execute(
                    "UPDATE agent_jobs SET status = 'claimed', worker_id = ?, claimed_at = ? WHERE job_id = ? AND status = 'queued'",
                    (wid, now, jid),
                )
                if cur.rowcount != 1:
                    return None
                claimed = conn.execute("SELECT * FROM agent_jobs WHERE job_id = ?", (jid,)).fetchone()
                return self._row_to_dict(claimed)

    def complete(
        self,
        job_id: str,
        *,
        status: str = "completed",
        result: dict[str, Any] | None = None,
        error: str = "",
    ) -> dict[str, Any] | None:
        final_status = "failed" if str(status).lower() == "failed" else "completed"
        now = int(time.time())
        res_str = json.dumps(result if isinstance(result, dict) else {}, ensure_ascii=False)
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    UPDATE agent_jobs
                    SET status = ?, result_json = ?, error = ?, finished_at = ?
                    WHERE job_id = ?
                    """,
                    (final_status, res_str, str(error or "")[:2000], now, str(job_id or "").strip()),
                )
                if cur.rowcount == 0:
                    return None
                row = conn.execute("SELECT * FROM agent_jobs WHERE job_id = ?", (str(job_id or "").strip(),)).fetchone()
                return self._row_to_dict(row)

    def list_jobs(self, *, status: str = "", task_id: str = "", limit: int = 50) -> list[dict[str, Any]]:
        lim = max(1, min(200, int(limit or 50)))
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(str(status).strip())
        if task_id:
            clauses.append("task_id = ?")
            params.append(str(task_id).strip())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM agent_jobs {where} ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(lim)
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()
                return [self._row_to_dict(r) for r in rows if r is not None]

    def count_by_status(self, status: str = "queued") -> int:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT COUNT(*) AS cnt FROM agent_jobs WHERE status = ?", (status,)).fetchone()
                return int(row["cnt"] if row else 0)
