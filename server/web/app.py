"""Starlette ASGI application factory with pure-ASGI CSRF/Origin guard & security headers."""
from __future__ import annotations

from http import HTTPStatus
import os
from typing import Any

from starlette.applications import Starlette
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from web.auth import auth_routes
from web.helpers import json_resp
from web.routes_business import business_routes
from web.routes_chat import chat_routes
from web.routes_data import data_routes
from web.routes_system import system_routes


class _PureSecurityMiddleware:
    """Zero-overhead pure ASGI middleware (preserves true SSE streaming & disconnect semantics)."""

    def __init__(self, app: ASGIApp, bridge: Any) -> None:
        self.app = app
        self.bridge = bridge

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if scope.get("method") == "POST":
            hdrs = Headers(scope=scope)
            origin = hdrs.get("origin")
            host = hdrs.get("host", "")
            is_https = str(hdrs.get("x-forwarded-proto") or "").strip().lower() == "https"
            allowed_origin = os.environ.get("WORKDESK_PUBLIC_ORIGIN", "").rstrip("/")
            expected_origin = allowed_origin or f"{'https' if is_https else 'http'}://{host}"
            if hdrs.get("sec-fetch-site") == "cross-site" or (origin and origin != expected_origin):
                resp = json_resp(self.bridge, {"error": "跨站请求已拒绝"}, status=HTTPStatus.FORBIDDEN)
                await resp(scope, receive, send)
                return
            if hdrs.get("transfer-encoding"):
                resp = json_resp(self.bridge, {"error": "不支持的请求编码"}, status=HTTPStatus.BAD_REQUEST)
                await resp(scope, receive, send)
                return

        async def _send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if "cache-control" not in headers:
                    headers["Cache-Control"] = "no-store"
                headers.setdefault("X-Content-Type-Options", "nosniff")
                if self.bridge.server_mode:
                    headers.setdefault("X-Frame-Options", "DENY")
                    headers.setdefault("Referrer-Policy", "same-origin")
            await send(message)

        await self.app(scope, receive, _send_with_headers)


def create_starlette_app(bridge: Any) -> Starlette:
    async def _not_found(request: Request, _exc: Exception) -> Response:
        return json_resp(bridge, {"error": "not_found"}, status=HTTPStatus.NOT_FOUND)

    async def _method_not_allowed(request: Request, _exc: Exception) -> Response:
        return json_resp(bridge, {"error": "not_found"}, status=HTTPStatus.NOT_FOUND)

    routes = [
        *system_routes(bridge),
        *auth_routes(bridge),
        *chat_routes(bridge),
        *business_routes(bridge),
        *data_routes(bridge),
    ]

    return Starlette(
        debug=False,
        routes=routes,
        middleware=[Middleware(_PureSecurityMiddleware, bridge=bridge)],
        exception_handlers={
            404: _not_found,
            405: _method_not_allowed,
        },
    )
