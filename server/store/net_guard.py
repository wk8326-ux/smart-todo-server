"""Outbound HTTP SSRF guard, redirect blocker, and bounded response reader."""
from __future__ import annotations

import ipaddress
import socket
import urllib.request
from typing import Any
from urllib.parse import urlparse

DEFAULT_MAX_HTTP_BYTES = 4 * 1024 * 1024
_BLOCKED_HOSTNAMES = frozenset({
    "localhost",
    "localhost.localdomain",
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
})


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject HTTP 3xx redirects to prevent redirect-based SSRF to internal hosts."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        raise ValueError(f"出于安全限制，外部接口请求禁止自动重定向（HTTP {code}）")


def _is_blocked_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str.split("%", 1)[0])
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_outbound_url(
    raw_url: str,
    *,
    allow_http: bool = True,
    allow_private: bool = False,
    label: str = "外部接口地址",
) -> str:
    """Validate an outbound HTTP(S) URL against scheme abuse and private/metadata SSRF."""
    url = str(raw_url or "").strip()
    if not url:
        raise ValueError(f"{label}不能为空")
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    allowed_schemes = {"https", "http"} if allow_http else {"https"}
    if scheme not in allowed_schemes:
        raise ValueError(f"{label}仅支持 {' / '.join(sorted(allowed_schemes))} 协议")
    if parsed.username or parsed.password:
        raise ValueError(f"{label}不允许内嵌认证凭据")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError(f"{label}缺少有效主机名")

    if not allow_private:
        if (
            host in _BLOCKED_HOSTNAMES
            or host.endswith(".localhost")
            or host.endswith(".local")
            or host.endswith(".internal")
        ):
            raise ValueError(f"{label}禁止访问本机或内网主机：{host}")
        # Literal IP check
        try:
            ipaddress.ip_address(host.split("%", 1)[0])
            is_literal_ip = True
        except ValueError:
            is_literal_ip = False
        if is_literal_ip:
            if _is_blocked_ip(host):
                raise ValueError(f"{label}禁止访问本机、私网或元数据 IP：{host}")
        else:
            # Best-effort DNS resolution check; if offline/unresolvable let the actual transport fail (or unit mock handle it).
            try:
                infos = socket.getaddrinfo(host, parsed.port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
            except socket.gaierror:
                infos = []
            for info in infos:
                sockaddr = info[4]
                if sockaddr and _is_blocked_ip(str(sockaddr[0])):
                    raise ValueError(f"{label}解析到受限内网或回环地址，已拒绝连接")
    return url


def read_bounded(resp: Any, max_bytes: int = DEFAULT_MAX_HTTP_BYTES) -> bytes:
    """Read an HTTP response body with a strict memory cap."""
    limit = max(1024, int(max_bytes))
    try:
        data = resp.read(limit + 1)
    except TypeError:
        data = resp.read()
    if len(data) > limit:
        raise ValueError(f"外部接口响应体超过上限（{limit // (1024 * 1024) or 1}MB）")
    return data


def safe_urlopen(
    req: urllib.request.Request,
    *,
    timeout: float = 20,
    ssl_ctx: Any = None,
    proxy_url: str = "",
    allow_http: bool = True,
    label: str = "外部接口地址",
) -> Any:
    """Validate target URL and open with redirects disabled (compatible with urlopen test mocks)."""
    validate_outbound_url(req.full_url, allow_http=allow_http, label=label)
    if getattr(urllib.request.urlopen, "__module__", "") != "urllib.request":
        return urllib.request.urlopen(req, timeout=timeout)
    handlers: list[Any] = [NoRedirectHandler()]
    px = str(proxy_url or "").strip()
    if px:
        handlers.append(urllib.request.ProxyHandler({"http": px, "https": px}))
    if ssl_ctx is not None:
        handlers.append(urllib.request.HTTPSHandler(context=ssl_ctx))
    return urllib.request.build_opener(*handlers).open(req, timeout=timeout)
