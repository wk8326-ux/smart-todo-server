"""Dual-engine web search module: Tavily primary + self-hosted SearXNG automatic fallback.

Zero third-party dependencies (stdlib urllib only). Endpoints come strictly from
administrator configuration (never from LLM tool arguments) to prevent SSRF.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from store.net_guard import NoRedirectHandler, read_bounded, validate_outbound_url

DEFAULT_SEARXNG_URL = "http://127.0.0.1:8888"
TAVILY_SEARCH_URL = "https://api.tavily.com/search"
VALID_WEB_SEARCH_MODES = ("auto", "tavily", "searxng", "off")
_VALID_TIME_RANGES = {"day", "week", "month", "year"}

_CACHE_TTL_SECONDS = 600
_CACHE_MAX_ITEMS = 128
_SEARCH_CACHE: dict[tuple[str, str, str, int], tuple[float, dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()

_VALID_HTTP_URL_RE = re.compile(r"^https?://[A-Za-z0-9.\-:\[\]%]+(?:/[^\s<>\"']*)?$", re.IGNORECASE)


def _clean_public_url(raw: Any) -> str:
    u = str(raw or "").strip()
    if not u:
        return ""
    if u.startswith("http:///") or u.startswith("https:///"):
        return ""
    if not _VALID_HTTP_URL_RE.match(u):
        return ""
    try:
        parsed = urllib.parse.urlparse(u)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or "." not in parsed.netloc:
            return ""
    except Exception:
        return ""
    return u


def _validate_searxng_base_url(raw: str) -> str:
    base = str(raw or "").strip().rstrip("/")
    if not base:
        return ""
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("SearXNG 地址须为有效的 http(s):// URL")
    host_l = parsed.hostname.lower()
    if host_l in ("127.0.0.1", "localhost", "::1"):
        return base
    validate_outbound_url(base)
    return base


def _truncate(text: Any, limit: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(s) <= limit:
        return s
    return s[: max(0, limit - 1)].rstrip() + "…"


def _call_tavily(
    query: str,
    api_key: str,
    *,
    time_range: str = "",
    max_results: int = 6,
    timeout: float = 12.0,
) -> dict[str, Any]:
    key = str(api_key or "").strip()
    if not key:
        raise ValueError("未配置 Tavily API Key")
    body: dict[str, Any] = {
        "api_key": key,
        "query": query,
        "search_depth": "basic",
        "include_answer": True,
        "include_raw_content": False,
        "max_results": max(1, min(int(max_results or 6), 10)),
    }
    tr = str(time_range or "").strip().lower()
    if tr in _VALID_TIME_RANGES:
        body["time_range"] = tr
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        TAVILY_SEARCH_URL,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "zywoo-workdesk-websearch/1.0",
        },
    )
    opener = urllib.request.build_opener(NoRedirectHandler())
    with opener.open(req, timeout=timeout) as resp:
        raw_bytes = read_bounded(resp, max_bytes=2 * 1024 * 1024)
    data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    raw_results = data.get("results") if isinstance(data.get("results"), list) else []
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for r in raw_results:
        if not isinstance(r, dict):
            continue
        url = _clean_public_url(r.get("url"))
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        domain = urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")
        items.append({
            "title": _truncate(r.get("title") or domain, 140),
            "url": url,
            "source": domain,
            "snippet": _truncate(r.get("content") or "", 420),
            "published_date": str(r.get("published_date") or "").strip(),
        })
        if len(items) >= max_results:
            break
    return {
        "ok": True,
        "engine": "tavily",
        "answer": _truncate(data.get("answer") or "", 900),
        "results": items,
    }


def _call_searxng(
    query: str,
    base_url: str,
    *,
    time_range: str = "",
    max_results: int = 6,
    timeout: float = 10.0,
) -> dict[str, Any]:
    base = _validate_searxng_base_url(base_url)
    if not base:
        raise ValueError("未配置 SearXNG 地址")
    params: dict[str, str] = {
        "q": query,
        "format": "json",
        "language": "zh-CN",
    }
    tr = str(time_range or "").strip().lower()
    if tr in _VALID_TIME_RANGES:
        params["time_range"] = tr
    qs = urllib.parse.urlencode(params)
    url = f"{base}/search?{qs}"
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Accept": "application/json",
            "User-Agent": "zywoo-workdesk-websearch/1.0",
        },
    )
    opener = urllib.request.build_opener(NoRedirectHandler())
    with opener.open(req, timeout=timeout) as resp:
        raw_bytes = read_bounded(resp, max_bytes=2 * 1024 * 1024)
    data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    raw_results = data.get("results") if isinstance(data.get("results"), list) else []
    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for r in raw_results:
        if not isinstance(r, dict):
            continue
        clean_u = _clean_public_url(r.get("url"))
        if not clean_u or clean_u in seen_urls:
            continue
        seen_urls.add(clean_u)
        domain = urllib.parse.urlparse(clean_u).netloc.lower().removeprefix("www.")
        items.append({
            "title": _truncate(r.get("title") or domain, 140),
            "url": clean_u,
            "source": domain,
            "snippet": _truncate(r.get("content") or "", 360),
            "published_date": str(r.get("publishedDate") or "").strip(),
        })
        if len(items) >= max_results:
            break
    return {
        "ok": True,
        "engine": "searxng",
        "answer": "",
        "results": items,
    }


def execute_web_search(
    *,
    query: str,
    mode: str = "auto",
    tavily_api_key: str = "",
    searxng_url: str = DEFAULT_SEARXNG_URL,
    time_range: str = "",
    max_results: int = 6,
    use_cache: bool = True,
) -> dict[str, Any]:
    q = str(query or "").strip()
    if not q:
        return {"ok": False, "error": "搜索关键词不能为空"}
    m = str(mode or "auto").strip().lower()
    if m not in VALID_WEB_SEARCH_MODES:
        m = "auto"
    if m == "off":
        return {"ok": False, "error": "管理员已关闭联网搜索功能"}

    tr = str(time_range or "").strip().lower()
    if tr not in _VALID_TIME_RANGES:
        tr = ""
    cap = max(1, min(int(max_results or 6), 10))
    t_key = str(tavily_api_key or "").strip()
    s_url = str(searxng_url or "").strip()

    cache_key = (m, q.lower(), tr, cap)
    now_ts = time.time()
    if use_cache:
        with _CACHE_LOCK:
            hit = _SEARCH_CACHE.get(cache_key)
            if hit and (now_ts - hit[0]) < _CACHE_TTL_SECONDS:
                cached_out = dict(hit[1])
                cached_out["from_cache"] = True
                return cached_out

    errors: list[str] = []
    out: dict[str, Any] | None = None
    fallback_from = ""

    if m in ("auto", "tavily") and t_key:
        try:
            out = _call_tavily(q, t_key, time_range=tr, max_results=cap)
        except Exception as exc:
            errors.append(f"Tavily: {exc}")
            if m == "auto" and s_url:
                fallback_from = "tavily"
    elif m == "tavily" and not t_key:
        errors.append("未配置 Tavily API Key")

    if out is None and m in ("auto", "searxng") and s_url:
        try:
            out = _call_searxng(q, s_url, time_range=tr, max_results=cap)
        except Exception as exc:
            errors.append(f"SearXNG: {exc}")
    elif out is None and m == "searxng" and not s_url:
        errors.append("未配置 SearXNG 地址")

    if out is None:
        return {
            "ok": False,
            "query": q,
            "error": "联网搜索失败：" + ("；".join(errors) if errors else "未配置可用搜索引擎"),
        }

    out["query"] = q
    out["count"] = len(out.get("results") or [])
    out["from_cache"] = False
    if fallback_from:
        out["fallback_from"] = fallback_from
        out["fallback_reason"] = errors[0] if errors else ""

    if use_cache and out.get("results"):
        with _CACHE_LOCK:
            if len(_SEARCH_CACHE) >= _CACHE_MAX_ITEMS:
                oldest = min(_SEARCH_CACHE.items(), key=lambda kv: kv[1][0])[0]
                _SEARCH_CACHE.pop(oldest, None)
            _SEARCH_CACHE[cache_key] = (now_ts, dict(out))

    return out


def test_web_search_engines(
    *,
    mode: str = "auto",
    tavily_api_key: str = "",
    searxng_url: str = DEFAULT_SEARXNG_URL,
    query: str = "黑河 机场",
) -> dict[str, Any]:
    """Probe configured web search engines and report per-engine connectivity & latency."""
    m = str(mode or "auto").strip().lower()
    if m not in VALID_WEB_SEARCH_MODES:
        m = "auto"
    t_key = str(tavily_api_key or "").strip()
    s_url = str(searxng_url or "").strip()
    details: dict[str, Any] = {}

    if m in ("auto", "tavily"):
        if t_key:
            t0 = time.perf_counter()
            try:
                r = _call_tavily(query, t_key, max_results=3, timeout=10.0)
                details["tavily"] = {
                    "ok": True,
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "count": len(r.get("results") or []),
                }
            except Exception as exc:
                details["tavily"] = {
                    "ok": False,
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "error": str(exc),
                }
        else:
            details["tavily"] = {"ok": False, "skipped": True, "error": "未填写 Tavily API Key"}

    if m in ("auto", "searxng"):
        if s_url:
            t0 = time.perf_counter()
            try:
                r = _call_searxng(query, s_url, max_results=3, timeout=10.0)
                details["searxng"] = {
                    "ok": True,
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "count": len(r.get("results") or []),
                }
            except Exception as exc:
                details["searxng"] = {
                    "ok": False,
                    "latency_ms": int((time.perf_counter() - t0) * 1000),
                    "error": str(exc),
                }
        else:
            details["searxng"] = {"ok": False, "skipped": True, "error": "未填写 SearXNG 地址"}

    any_ok = any(bool(v.get("ok")) for v in details.values())
    return {
        "ok": any_ok,
        "mode": m,
        "details": details,
        "error": "" if any_ok else "无可用联网搜索引擎，请检查 Key 或 SearXNG 服务",
    }
