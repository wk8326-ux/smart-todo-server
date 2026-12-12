"""SQLite-backed append-only operational audit log for multi-user server deployments."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterator

SENSITIVE_KEY_PARTS = ("password", "passwd", "token", "secret", "api_key", "apikey", "cookie", "hash", "auth")
MAX_AUDIT_ROWS = 50000


def sanitize_audit_detail(payload: Any, max_chars: int = 800) -> str:
    """Serialize tool arguments or metadata while redacting secrets and bounding size."""
    def _clean(obj: Any, depth: int = 0) -> Any:
        if depth > 3:
            return "..."
        if isinstance(obj, dict):
            out: dict[str, Any] = {}
            for k, v in list(obj.items())[:24]:
                ks = str(k)
                kl = ks.lower()
                if any(part in kl for part in SENSITIVE_KEY_PARTS):
                    out[ks] = "***"
                else:
                    out[ks] = _clean(v, depth + 1)
            return out
        if isinstance(obj, list):
            if len(obj) > 8:
                return [_clean(x, depth + 1) for x in obj[:8]] + [f"...({len(obj)} items)"]
            return [_clean(x, depth + 1) for x in obj]
        if isinstance(obj, str):
            return obj if len(obj) <= 160 else obj[:157] + "..."
        if isinstance(obj, (int, float, bool)) or obj is None:
            return obj
        return str(obj)[:120]

    try:
        raw = json.dumps(_clean(payload), ensure_ascii=False, separators=(",", ":"))
    except Exception:
        raw = str(payload)
    return raw if len(raw) <= max_chars else raw[: max_chars - 3] + "..."


class AuditLogStore:
    """Thread-safe SQLite WAL audit log with bounded retention."""

    def __init__(self, db_path: Path, max_rows: int = MAX_AUDIT_ROWS) -> None:
        self.db_path = Path(db_path)
        self.max_rows = max(100, int(max_rows))
        self._lock = threading.Lock()
        self._writes_since_prune = 0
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
                    CREATE TABLE IF NOT EXISTS audit_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts INTEGER NOT NULL,
                        actor_id TEXT NOT NULL DEFAULT '',
                        actor_name TEXT NOT NULL DEFAULT '',
                        role TEXT NOT NULL DEFAULT '',
                        ip TEXT NOT NULL DEFAULT '',
                        action TEXT NOT NULL,
                        task_id TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'ok',
                        detail TEXT NOT NULL DEFAULT '',
                        duration_ms INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_events(ts DESC)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_task ON audit_events(task_id, ts DESC)")
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    def record(
        self,
        *,
        action: str,
        status: str = "ok",
        actor_id: str = "",
        actor_name: str = "",
        role: str = "",
        ip: str = "",
        task_id: str = "",
        detail: Any = "",
        duration_ms: int = 0,
    ) -> None:
        detail_str = detail if isinstance(detail, str) else sanitize_audit_detail(detail)
        ts = int(time.time())
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO audit_events
                        (ts, actor_id, actor_name, role, ip, action, task_id, status, detail, duration_ms)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ts,
                        str(actor_id or ""),
                        str(actor_name or ""),
                        str(role or ""),
                        str(ip or ""),
                        str(action or ""),
                        str(task_id or ""),
                        str(status or "ok"),
                        detail_str[:800],
                        max(0, int(duration_ms)),
                    ),
                )
                self._writes_since_prune += 1
                if self._writes_since_prune >= 200:
                    self._writes_since_prune = 0
                    conn.execute(
                        """
                        DELETE FROM audit_events
                        WHERE id NOT IN (
                            SELECT id FROM audit_events ORDER BY id DESC LIMIT ?
                        )
                        """,
                        (self.max_rows,),
                    )

    def query(
        self,
        *,
        limit: int = 100,
        task_id: str = "",
        action: str = "",
        actor: str = "",
    ) -> list[dict[str, Any]]:
        lim = max(1, min(500, int(limit or 100)))
        clauses: list[str] = []
        params: list[Any] = []
        if task_id:
            clauses.append("task_id = ?")
            params.append(str(task_id).strip())
        if action:
            clauses.append("action = ?")
            params.append(str(action).strip())
        if actor:
            clauses.append("(actor_name = ? OR actor_id = ?)")
            params.extend([str(actor).strip(), str(actor).strip()])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM audit_events {where} ORDER BY id DESC LIMIT ?"
        params.append(lim)
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()
                return [dict(r) for r in rows]

    def count(self) -> int:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT COUNT(*) AS cnt FROM audit_events").fetchone()
                return int(row["cnt"] if row else 0)
