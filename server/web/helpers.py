"""Shared HTTP/ASGI helpers, response builders, security headers & tool dispatch."""
from __future__ import annotations

import asyncio
import inspect
import json
import mimetypes
import socket
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import FileResponse, Response

APP_VERSION = "v2.0.0"
DEFAULT_MAX_UPLOADS_MB = 512
MAX_CONCURRENT_REQUESTS = 24
SERVER_MODE_BLOCKED_TOOLS = frozenset({
    "app_open_local_path",
    "app_test_reminder_toast",
    "app_open_external_url",
    "app_open_local_web",
    "app_pick_project_files",
    "app_open_gemini_terminal",
    "app_run_gemini_task",
    "app_spawn_ai_discussion",
    "app_ring_doorbell",
    "app_ring_quick_runner",
    "app_cancel_running",
    "app_scan_workspace_tables",
    "app_dispatch_logistics_note",
    "app_clean_dirty_trips_with_agy",
    "logistics_import_trips",
})
AUDIT_SKIP_READ_TOOLS = frozenset({
    "app_get_state",
    "app_get_logistics_board",
    "app_get_lan_access_config",
    "app_preview_rename_template",
})
DEFAULT_WEB_PORT = 28765
SESSION_COOKIE_NAME = "zywoo_lan_session"
SESSION_TTL_SEC = 7 * 24 * 3600
MAX_JSON_BYTES = 2 * 1024 * 1024


def get_lan_ipv4_addresses() -> list[str]:
    """Return non-loopback local IPv4 addresses for LAN sharing display."""
    ips: list[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                ips.append(ip)
        finally:
            s.close()
    except Exception:
        pass
    try:
        host = socket.gethostname()
        for info in socket.getaddrinfo(host, None, socket.AF_INET):
            ip = str(info[4][0])
            if ip and not ip.startswith("127.") and not ip.startswith("169.254.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips


def _err_payload(msg: str) -> dict[str, Any]:
    return {
        "isError": True,
        "content": [{"type": "text", "text": msg}],
        "structuredContent": None,
    }


def serialize_tool_result(res: Any) -> dict[str, Any]:
    """Convert an MCP CallToolResult (or plain dict) into JSON-serializable tool payload."""
    if isinstance(res, dict):
        return {
            "isError": bool(res.get("isError", False)),
            "content": res.get("content") or [],
            "structuredContent": res.get("structuredContent"),
        }
    is_err = bool(getattr(res, "isError", False))
    raw_content = getattr(res, "content", None) or []
    content_out: list[dict[str, Any]] = []
    for item in raw_content:
        if isinstance(item, dict):
            content_out.append(item)
        else:
            content_out.append({
                "type": str(getattr(item, "type", "text") or "text"),
                "text": str(getattr(item, "text", "") or ""),
            })
    structured = getattr(res, "structuredContent", None)
    return {
        "isError": is_err,
        "content": content_out,
        "structuredContent": structured,
    }


def invoke_registered_tool(
    tool_registry: dict[str, Callable[..., Any]],
    name: str,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Invoke a registered tool function safely by name and return serialized CallToolResult."""
    fn = tool_registry.get(name)
    if fn is None:
        return _err_payload(f"未知工具：{name}")
    raw_args = arguments if isinstance(arguments, dict) else {}
    try:
        sig = inspect.signature(fn)
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        call_kwargs = dict(raw_args) if accepts_var_kw else {k: v for k, v in raw_args.items() if k in sig.parameters}
        res = fn(**call_kwargs)
        if inspect.isawaitable(res):
            loop = asyncio.new_event_loop()
            try:
                res = loop.run_until_complete(res)
            finally:
                loop.close()
        return serialize_tool_result(res)
    except (ValueError, KeyError, FileNotFoundError, PermissionError) as exc:
        return _err_payload(str(exc))
    except Exception:
        import logging
        logging.getLogger("workdesk.web_bridge").exception("Unhandled error in tool %s", name)
        return _err_payload("服务内部错误，请稍后重试或查看服务端日志")


def is_loopback_client(request: Request) -> bool:
    ip = str(request.client.host if request.client else "")
    return ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def client_ip(bridge: Any, request: Request) -> str:
    ip = str(request.client.host if request.client else "")
    if is_loopback_client(request) and bridge.server_mode:
        real_ip = str(request.headers.get("x-real-ip") or "").strip()
        if real_ip:
            return real_ip
        xff = str(request.headers.get("x-forwarded-for") or "").strip()
        if xff:
            return xff.split(",")[-1].strip() or ip
    return ip


def is_https_req(request: Request) -> bool:
    return str(request.headers.get("x-forwarded-proto") or "").strip().lower() == "https"


def cookie_flags(bridge: Any, request: Request) -> str:
    sec = "; Secure" if bridge.server_mode or is_https_req(request) else ""
    return f"Path=/; HttpOnly; SameSite=Lax{sec}"


def apply_security_headers(bridge: Any, response: Response) -> Response:
    if "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-store"
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    if bridge.server_mode:
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


def bytes_resp(
    bridge: Any,
    body: bytes,
    content_type: str,
    status: int = 200,
    extra_headers: dict[str, str] | None = None,
) -> Response:
    headers: dict[str, str] = {"Cache-Control": "no-store"}
    if extra_headers:
        headers.update(extra_headers)
    resp = Response(content=body, status_code=status, media_type=content_type, headers=headers)
    return apply_security_headers(bridge, resp)


def json_resp(
    bridge: Any,
    payload: dict[str, Any],
    status: int = 200,
    extra_headers: dict[str, str] | None = None,
) -> Response:
    raw = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    return bytes_resp(bridge, raw, "application/json; charset=utf-8", status=status, extra_headers=extra_headers)


def file_download_resp(bridge: Any, file_path: Path, filename: str = "") -> Response:
    if not file_path.exists() or not file_path.is_file():
        return json_resp(bridge, {"error": "文件不存在"}, status=404)
    ctype = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
    encoded_name = quote(filename or file_path.name)
    resp = FileResponse(
        path=str(file_path),
        media_type=ctype,
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}",
        },
    )
    return apply_security_headers(bridge, resp)


async def read_json_body(request: Request) -> dict[str, Any] | None:
    cl_raw = request.headers.get("content-length")
    if cl_raw is not None:
        try:
            length = int(cl_raw or "0")
        except Exception:
            return None
        if length < 0 or length > MAX_JSON_BYTES:
            return None
    raw = await request.body()
    if len(raw) > MAX_JSON_BYTES:
        return None
    if not raw:
        return {}
    try:
        obj = json.loads(raw.decode("utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None
