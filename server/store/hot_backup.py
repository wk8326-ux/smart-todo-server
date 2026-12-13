"""Zero-downtime online backup for JSON, uploads, and SQLite WAL databases."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import sqlite3
import tarfile
import tempfile
import time


SQLITE_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def _backup_sqlite_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=15.0)
    try:
        dst_conn = sqlite3.connect(str(dst), timeout=15.0)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


def create_hot_backup(
    data_dir: Path,
    backups_dir: Path,
    *,
    keep_days: int = 14,
    tmp_dir: Path | None = None,
) -> Path:
    """Create a consistent tar.gz snapshot of data_dir without stopping the server."""
    data_dir = Path(data_dir).resolve()
    backups_dir = Path(backups_dir).resolve()
    backups_dir.mkdir(parents=True, exist_ok=True)
    if not data_dir.exists():
        raise FileNotFoundError(f"data_dir does not exist: {data_dir}")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive = backups_dir / f"workdesk_data_{stamp}.tar.gz"
    part = backups_dir / f"workdesk_data_{stamp}.tar.gz.part"
    tmp_base = Path(tmp_dir).resolve() if tmp_dir is not None else (backups_dir / ".tmp")
    tmp_base.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="workdesk_hot_bak_", dir=str(tmp_base)) as td:
        stage_root = Path(td) / "data"
        stage_root.mkdir(parents=True, exist_ok=True)

        for item in sorted(data_dir.rglob("*")):
            rel = item.relative_to(data_dir)
            if any(item.name.endswith(suf) for suf in SQLITE_SIDECAR_SUFFIXES):
                continue
            dst = stage_root / rel
            if item.is_dir():
                dst.mkdir(parents=True, exist_ok=True)
                continue
            if not item.is_file():
                continue
            if item.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
                _backup_sqlite_file(item, dst)
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, dst)

        with tarfile.open(part, "w:gz") as tf:
            tf.add(stage_root, arcname="data")
        os.replace(part, archive)
        try:
            os.chmod(archive, 0o600)
        except OSError:
            pass

    if keep_days > 0:
        cutoff = time.time() - keep_days * 86400
        for old in backups_dir.glob("workdesk_data_*.tar.gz"):
            try:
                if old != archive and old.stat().st_mtime < cutoff:
                    old.unlink()
            except OSError:
                pass

    return archive


def main() -> int:
    parser = argparse.ArgumentParser(description="Zero-downtime online backup for zywoo-workdesk data/")
    parser.add_argument("--data-dir", required=True, help="Path to data directory")
    parser.add_argument("--backups-dir", required=True, help="Path to backups output directory")
    parser.add_argument("--keep-days", type=int, default=14, help="Retention period in days (default: 14)")
    parser.add_argument("--tmp-dir", default="", help="Staging temp directory (defaults to <backups-dir>/.tmp)")
    args = parser.parse_args()
    tmp_arg = Path(args.tmp_dir) if str(args.tmp_dir or "").strip() else None
    out = create_hot_backup(Path(args.data_dir), Path(args.backups_dir), keep_days=args.keep_days, tmp_dir=tmp_arg)
    print(f"Hot backup created: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
