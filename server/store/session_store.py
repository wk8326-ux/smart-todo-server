"""SQLite-backed durable session revocation store for server mode.

Persists logged-out session token hashes across service restarts so active
collaborator sessions survive restarts without ever reviving revoked tokens.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Iterator


class SessionRevocationStore:
    """Thread-safe SQLite store for revoked session token hashes."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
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
                    CREATE TABLE IF NOT EXISTS revoked_sessions (
                        token_hash TEXT PRIMARY KEY,
                        exp INTEGER NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_revoked_exp ON revoked_sessions(exp)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS preview_sessions (
                        token_hash TEXT PRIMARY KEY,
                        exp INTEGER NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_preview_exp ON preview_sessions(exp)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS login_attempts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ip TEXT NOT NULL,
                        ts REAL NOT NULL
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_login_attempts_ts ON login_attempts(ts)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_login_attempts_ip ON login_attempts(ip, ts)")
                now_f = time.time()
                conn.execute("DELETE FROM revoked_sessions WHERE exp < ?", (int(now_f),))
                conn.execute("DELETE FROM preview_sessions WHERE exp < ?", (int(now_f),))
                conn.execute("DELETE FROM login_attempts WHERE ts < ?", (now_f - 300.0,))
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    def revoke(self, token_hash: str, exp: int, now: int | None = None) -> None:
        ts = int(time.time()) if now is None else int(now)
        with self._lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM revoked_sessions WHERE exp < ?", (ts,))
                conn.execute(
                    "INSERT OR REPLACE INTO revoked_sessions (token_hash, exp) VALUES (?, ?)",
                    (token_hash, int(exp)),
                )

    def is_revoked(self, token_hash: str, now: int | None = None) -> bool:
        ts = int(time.time()) if now is None else int(now)
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT 1 FROM revoked_sessions WHERE token_hash = ? AND exp >= ? LIMIT 1",
                    (token_hash, ts),
                ).fetchone()
                return row is not None

    def record_and_allow_login(
        self,
        ip: str,
        *,
        window_sec: int = 300,
        max_per_ip: int = 10,
        max_global: int = 100,
    ) -> bool:
        now_f = time.time()
        cutoff = now_f - float(window_sec)
        ip_clean = str(ip or "")[:64]
        with self._lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM login_attempts WHERE ts < ?", (cutoff,))
                g_cnt = int(conn.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0])
                if g_cnt >= max_global:
                    return False
                ip_cnt = int(conn.execute("SELECT COUNT(*) FROM login_attempts WHERE ip = ?", (ip_clean,)).fetchone()[0])
                if ip_cnt >= max_per_ip:
                    return False
                conn.execute("INSERT INTO login_attempts (ip, ts) VALUES (?, ?)", (ip_clean, now_f))
                return True

    def mark_preview(self, token_hash: str, exp: int, now: int | None = None) -> None:
        ts = int(time.time()) if now is None else int(now)
        with self._lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM preview_sessions WHERE exp < ?", (ts,))
                conn.execute(
                    "INSERT OR REPLACE INTO preview_sessions (token_hash, exp) VALUES (?, ?)",
                    (token_hash, int(exp)),
                )

    def is_preview(self, token_hash: str, now: int | None = None) -> bool:
        ts = int(time.time()) if now is None else int(now)
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT 1 FROM preview_sessions WHERE token_hash = ? AND exp >= ? LIMIT 1",
                    (token_hash, ts),
                ).fetchone()
                return row is not None

    def prune(self, now: int | None = None) -> int:
        ts = int(time.time()) if now is None else int(now)
        with self._lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM preview_sessions WHERE exp < ?", (ts,))
                cur = conn.execute("DELETE FROM revoked_sessions WHERE exp < ?", (ts,))
                return int(cur.rowcount or 0)
