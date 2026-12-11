#!/usr/bin/env python3
"""Standalone headless web server entry point for zywoo-workdesk (Server Edition)."""
from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SERVER_DIR = ROOT_DIR / "server"
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

os.environ["WORKDESK_SERVER_MODE"] = "1"

from storage import WorkdeskStorage  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="zywoo工作节点 独立服务器版 (Server Edition)")
    parser.add_argument("--host", default=os.environ.get("WORKDESK_HOST", "127.0.0.1"), help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("WORKDESK_PORT", "8765")), help="Bind port (default: 8765)")
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("WORKDESK_DATA_DIR", str(ROOT_DIR / "data")),
        help="Persistent data directory (default: <root>/data)",
    )
    parser.add_argument("--html-path", default=str(ROOT_DIR / "dist" / "app.html"), help="Built dist/app.html path")
    parser.add_argument("--init-admin", default="", help="Initialize or reset admin username and exit")
    parser.add_argument("--init-password", default="", help="Password for --init-admin")
    parser.add_argument("--init-display-name", default="系统管理员", help="Display name for --init-admin")
    args = parser.parse_args()

    data_dir = Path(args.data_dir).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    html_path = Path(args.html_path).resolve()

    if args.init_admin:
        storage = WorkdeskStorage(data_dir)
        pw = args.init_password or os.environ.get("WORKDESK_ADMIN_PASSWORD", "")
        if not pw:
            print("ERROR: --init-password (or WORKDESK_ADMIN_PASSWORD) is required with --init-admin", file=sys.stderr)
            return 2
        storage.ensure_admin_account(args.init_admin, pw, display_name=args.init_display_name)
        print(f"[OK] Admin account '{args.init_admin}' initialized in {data_dir}")
        return 0

    from main import create_server  # noqa: E402
    mcp, storage = create_server(data_dir=data_dir, html_path=html_path, web_port=args.port)

    # Ensure at least one admin account exists if env vars are supplied
    env_admin = os.environ.get("WORKDESK_ADMIN_USER", "").strip()
    env_pw = os.environ.get("WORKDESK_ADMIN_PASSWORD", "").strip()
    if env_admin and env_pw:
        cfg = storage.get_lan_access_config(include_hashes=False)
        if not any(a.get("role") == "admin" for a in cfg.get("accounts", [])):
            storage.ensure_admin_account(env_admin, env_pw)
            print(f"[OK] Bootstrapped admin account '{env_admin}' from environment")

    web_bridge = getattr(mcp, "_web_bridge")
    web_bridge.server_mode = True
    url = web_bridge.start(bind_host=args.host)
    print(f"[zywoo-workdesk-server] Listening on {url} (data_dir={data_dir}, server_mode=True)", flush=True)

    stop_evt = threading.Event()

    def _on_signal(signum: int, _frame: object) -> None:
        print(f"[zywoo-workdesk-server] Received signal {signum}, shutting down...", flush=True)
        stop_evt.set()

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    try:
        while not stop_evt.is_set():
            stop_evt.wait(1.0)
    finally:
        try:
            web_bridge.stop()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
