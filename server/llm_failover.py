"""Dual-channel LLM API circuit breaker & automatic failover with cooldown probing.

Supports mutual Primary <-> Fallback failover:
- Channel-level errors (401/403/408/429/5xx, timeout, network) trip the failing slot's
  circuit breaker for `cooldown_minutes` (default 20 minutes) and immediately fail over
  to the standby slot so the active agent turn continues without losing progress.
- Request-level errors (e.g. 400 context length exceeded) do NOT trip the circuit.
- While a slot is open (< cooldown), traffic routes directly to the healthy slot.
- Once cooldown expires, a lightweight probe automatically tests the tripped slot
  (both lazily on demand and via a low-frequency background watchdog):
  - Probe succeeds -> slot closes and primary automatically resumes.
  - Probe fails -> cooldown extends for another `cooldown_minutes`.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

from store.net_guard import read_bounded, safe_urlopen

logger = logging.getLogger("workdesk.llm_failover")

DEFAULT_COOLDOWN_MINUTES = 20
_RETRYABLE_STATUS_CODES = {401, 402, 403, 404, 408, 429, 500, 502, 503, 504, 520, 521, 522, 524}
_NON_TRIP_PATTERNS = (
    "context_length_exceeded",
    "maximum context length",
    "context length",
    "too many tokens",
    "prompt is too long",
    "input is too long",
    "invalid_request_error",
    "outputtokenlimitexceeded",
)
_TRIP_PATTERNS = (
    "429",
    "rate limit",
    "rate_limit",
    "too many requests",
    "insufficient_quota",
    "quota",
    "401",
    "403",
    "unauthorized",
    "invalid api key",
    "invalid_api_key",
    "authentication",
    "500",
    "502",
    "503",
    "504",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
    "overloaded",
    "timed out",
    "timeout",
    "connection error",
    "connecterror",
    "remoteprotocolerror",
    "network",
    "dns",
    "eof",
    "connection reset",
    "model_not_found",
    "modelnotfounderror",
    "not configured for any group",
    "no available channel",
)


@dataclass
class SlotCircuit:
    slot: str
    state: str = "closed"  # "closed" | "open"
    opened_at: float = 0.0
    opened_until: float = 0.0
    cooldown_seconds: int = DEFAULT_COOLDOWN_MINUTES * 60
    last_error: str = ""
    last_probe_at: float = 0.0
    last_probe_ok: bool | None = None
    fail_count: int = 0
    probing: bool = False


def resolve_models_endpoint(base_url: str) -> str:
    raw = (base_url or "").strip().rstrip("/")
    if not raw:
        return ""
    if raw.endswith("/chat/completions"):
        return raw[: -len("/chat/completions")] + "/models"
    if raw.endswith("/v1") or re.search(r"/v\d+$", raw):
        return f"{raw}/models"
    return f"{raw}/v1/models"


def resolve_chat_endpoint(base_url: str) -> str:
    raw = (base_url or "").strip().rstrip("/")
    if not raw:
        return ""
    if raw.endswith("/chat/completions"):
        return raw
    if raw.endswith("/v1") or re.search(r"/v\d+$", raw):
        return f"{raw}/chat/completions"
    return f"{raw}/v1/chat/completions"


def is_channel_failure(exc: BaseException) -> bool:
    """Return True if exc indicates an upstream channel/provider outage worth tripping failover."""
    name = type(exc).__name__.lower()
    if any(k in name for k in ("timeout", "connect", "network", "protocol", "apiconnection", "ratelimit", "authentication", "internalserver")):
        return True
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if status is None:
        resp = getattr(exc, "response", None)
        if resp is not None:
            status = getattr(resp, "status_code", None)
    try:
        status_int = int(status) if status is not None else 0
    except (TypeError, ValueError):
        status_int = 0
    raw = f"{type(exc).__name__}: {exc}".lower()
    if status_int == 400:
        # 400 is usually context length or bad request; only trip if explicitly quota/billing
        return any(k in raw for k in ("insufficient_quota", "billing", "balance", "arrears", "overdue"))
    if status_int in _RETRYABLE_STATUS_CODES:
        return True
    if any(p in raw for p in _NON_TRIP_PATTERNS) and not any(k in raw for k in ("insufficient_quota", "rate limit", "429")):
        return False
    return any(p in raw for p in _TRIP_PATTERNS)


def probe_llm_endpoint_sync(
    *,
    base_url: str,
    api_key: str,
    model: str = "",
    timeout: int = 8,
) -> tuple[bool, str, int]:
    """Lightweight health probe: try GET /models first, fallback to 1-token chat completion."""
    clean_url = (base_url or "").strip()
    clean_key = (api_key or "").strip()
    if not clean_url or not clean_key:
        return False, "未配置 API 地址或密钥", 0
    is_srv = os.environ.get("WORKDESK_SERVER_MODE", "").strip() == "1"
    t0 = time.monotonic()

    # 1. Zero-token GET /models probe
    models_url = resolve_models_endpoint(clean_url)
    try:
        req = urllib.request.Request(
            models_url,
            headers={"Authorization": f"Bearer {clean_key}"},
            method="GET",
        )
        with safe_urlopen(req, timeout=timeout, allow_http=not is_srv, label="模型探活接口") as resp:
            read_bounded(resp, max_bytes=256 * 1024)
            return True, "", int((time.monotonic() - t0) * 1000)
    except urllib.error.HTTPError as exc:
        if exc.code not in (404, 405, 501):
            err_body = exc.read(512).decode("utf-8", errors="replace")[:200]
            return False, f"HTTP {exc.code}: {err_body or exc.reason}", int((time.monotonic() - t0) * 1000)
    except Exception as exc:
        return False, str(exc)[:220], int((time.monotonic() - t0) * 1000)

    # 2. Fallback to minimal 1-token POST /chat/completions if /models is unsupported
    chat_url = resolve_chat_endpoint(clean_url)
    payload = {
        "model": (model or "gpt-4o-mini").strip(),
        "messages": [{"role": "user", "content": "ok"}],
        "max_tokens": 1,
        "temperature": 0.0,
    }
    try:
        req = urllib.request.Request(
            chat_url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {clean_key}",
            },
            method="POST",
        )
        with safe_urlopen(req, timeout=timeout, allow_http=not is_srv, label="模型探活接口") as resp:
            read_bounded(resp, max_bytes=256 * 1024)
            return True, "", int((time.monotonic() - t0) * 1000)
    except urllib.error.HTTPError as exc:
        err_body = exc.read(512).decode("utf-8", errors="replace")[:200]
        return False, f"HTTP {exc.code}: {err_body or exc.reason}", int((time.monotonic() - t0) * 1000)
    except Exception as exc:
        return False, str(exc)[:220], int((time.monotonic() - t0) * 1000)


class LLMCircuitBreaker:
    """Thread-safe dual-slot circuit breaker with automatic cooldown recovery probing."""

    def __init__(self, probe_fn: Callable[..., tuple[bool, str, int]] | None = None) -> None:
        self._lock = threading.RLock()
        self._slots: dict[str, SlotCircuit] = {
            "primary": SlotCircuit(slot="primary"),
            "fallback": SlotCircuit(slot="fallback"),
        }
        self._probe_fn = probe_fn or probe_llm_endpoint_sync
        self._watchdog_started = False
        self._config_provider: Callable[[], dict[str, Any]] | None = None

    def attach_config_provider(self, provider: Callable[[], dict[str, Any]]) -> None:
        """Attach a callback returning current primary/fallback configs and start background probe watchdog."""
        with self._lock:
            self._config_provider = provider
            if not self._watchdog_started:
                self._watchdog_started = True
                t = threading.Thread(target=self._watchdog_loop, daemon=True, name="llm-failover-watchdog")
                t.start()

    def _watchdog_loop(self) -> None:
        while True:
            time.sleep(30.0)
            try:
                self.probe_expired_slots()
            except Exception:
                logger.exception("LLM failover watchdog tick failed")

    def probe_expired_slots(self, *, now: float | None = None) -> dict[str, bool]:
        """Auto-probe any open slot whose cooldown has expired."""
        provider = self._config_provider
        if provider is None:
            return {}
        try:
            cfg = provider() or {}
        except Exception:
            return {}
        if not cfg.get("fallback_enabled"):
            return {}
        cooldown_min = max(1, min(1440, int(cfg.get("failover_cooldown_minutes") or DEFAULT_COOLDOWN_MINUTES)))
        results: dict[str, bool] = {}
        now_ts = time.time() if now is None else float(now)
        for slot in ("primary", "fallback"):
            slot_cfg = cfg.get(slot) or {}
            if not (slot_cfg.get("base_url") and slot_cfg.get("api_key")):
                continue
            should_probe = False
            with self._lock:
                sc = self._slots[slot]
                if sc.state == "open" and now_ts >= sc.opened_until and not sc.probing:
                    sc.probing = True
                    should_probe = True
            if should_probe:
                ok = self._run_probe(
                    slot=slot,
                    base_url=str(slot_cfg.get("base_url") or ""),
                    api_key=str(slot_cfg.get("api_key") or ""),
                    model=str(slot_cfg.get("model") or ""),
                    cooldown_minutes=cooldown_min,
                    now=now_ts,
                )
                results[slot] = ok
        return results

    def _run_probe(
        self,
        *,
        slot: str,
        base_url: str,
        api_key: str,
        model: str,
        cooldown_minutes: int,
        now: float | None = None,
    ) -> bool:
        try:
            ok, err, latency_ms = self._probe_fn(base_url=base_url, api_key=api_key, model=model, timeout=8)
        except Exception as exc:
            ok, err, latency_ms = False, str(exc)[:220], 0
        now_ts = time.time() if now is None else float(now)
        with self._lock:
            sc = self._slots[slot]
            sc.probing = False
            sc.last_probe_at = now_ts
            sc.last_probe_ok = ok
            if ok:
                sc.state = "closed"
                sc.opened_at = 0.0
                sc.opened_until = 0.0
                sc.last_error = ""
                sc.fail_count = 0
                logger.info("LLM slot=%s auto-probe PASSED (%dms); circuit closed", slot, latency_ms)
            else:
                cooldown_sec = max(60, int(cooldown_minutes) * 60)
                sc.state = "open"
                sc.opened_at = now_ts
                sc.opened_until = now_ts + cooldown_sec
                sc.cooldown_seconds = cooldown_sec
                sc.last_error = err or "探活失败"
                sc.fail_count += 1
                logger.warning("LLM slot=%s auto-probe FAILED (%s); re-opened for %dm", slot, sc.last_error, cooldown_minutes)
        return ok

    def probe_now(
        self,
        *,
        slot: str,
        base_url: str,
        api_key: str,
        model: str = "",
        cooldown_minutes: int = DEFAULT_COOLDOWN_MINUTES,
    ) -> dict[str, Any]:
        """Manual or on-demand immediate probe of a specific slot."""
        if slot not in self._slots:
            return {"ok": False, "slot": slot, "error": "未知线路"}
        with self._lock:
            self._slots[slot].probing = True
        ok = self._run_probe(
            slot=slot,
            base_url=base_url,
            api_key=api_key,
            model=model,
            cooldown_minutes=cooldown_minutes,
        )
        status = self.get_status()
        return {
            "ok": ok,
            "slot": slot,
            "error": "" if ok else status[slot]["last_error"],
            "circuit_status": status,
        }

    def trip(
        self,
        slot: str,
        error_msg: str,
        *,
        cooldown_minutes: int = DEFAULT_COOLDOWN_MINUTES,
        now: float | None = None,
    ) -> None:
        if slot not in self._slots:
            return
        now_ts = time.time() if now is None else float(now)
        cooldown_sec = max(60, int(cooldown_minutes or DEFAULT_COOLDOWN_MINUTES) * 60)
        with self._lock:
            sc = self._slots[slot]
            sc.state = "open"
            sc.opened_at = now_ts
            sc.opened_until = now_ts + cooldown_sec
            sc.cooldown_seconds = cooldown_sec
            sc.last_error = str(error_msg or "上游调用失败")[:240]
            sc.fail_count += 1
            sc.probing = False
            logger.warning("LLM circuit OPENED slot=%s cooldown=%dm err=%s", slot, cooldown_minutes, sc.last_error)

    def record_success(self, slot: str) -> None:
        if slot not in self._slots:
            return
        with self._lock:
            sc = self._slots[slot]
            if sc.state != "closed" or sc.fail_count:
                logger.info("LLM circuit CLOSED slot=%s after successful request", slot)
            sc.state = "closed"
            sc.opened_at = 0.0
            sc.opened_until = 0.0
            sc.last_error = ""
            sc.fail_count = 0
            sc.probing = False

    def reset(self, slot: str | None = None) -> None:
        with self._lock:
            targets = [slot] if (slot and slot in self._slots) else list(self._slots.keys())
            for s in targets:
                self._slots[s] = SlotCircuit(slot=s)

    def get_status(self, *, now: float | None = None) -> dict[str, Any]:
        now_ts = time.time() if now is None else float(now)
        with self._lock:
            out: dict[str, Any] = {}
            for s, sc in self._slots.items():
                rem = max(0, int(round(sc.opened_until - now_ts))) if sc.state == "open" else 0
                out[s] = {
                    "state": sc.state,
                    "remaining_seconds": rem,
                    "remaining_minutes": (rem + 59) // 60 if rem > 0 else 0,
                    "cooldown_minutes": max(1, sc.cooldown_seconds // 60),
                    "last_error": sc.last_error,
                    "fail_count": sc.fail_count,
                    "last_probe_at": int(sc.last_probe_at) if sc.last_probe_at else 0,
                    "last_probe_ok": sc.last_probe_ok,
                    "probing": sc.probing,
                }
            # Determine currently preferred active slot
            p_open = out["primary"]["state"] == "open" and out["primary"]["remaining_seconds"] > 0
            f_open = out["fallback"]["state"] == "open" and out["fallback"]["remaining_seconds"] > 0
            out["active_slot"] = "fallback" if (p_open and not f_open) else "primary"
            return out

    def select_candidates(
        self,
        *,
        primary: dict[str, Any],
        fallback: dict[str, Any] | None,
        failover_enabled: bool,
        cooldown_minutes: int = DEFAULT_COOLDOWN_MINUTES,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        """Return ordered candidate configs to attempt for the current request.

        - If primary is closed -> [primary, fallback] (when fallback is enabled & ready).
        - If primary is open & cooldown NOT expired -> [fallback] (skip primary completely).
        - If primary is open & cooldown EXPIRED -> run lightweight probe on primary:
            * probe ok -> [primary, fallback]
            * probe fail -> renew cooldown and return [fallback]
        - Mutual backup: if fallback is also open while primary is open, still allow last-resort retry.
        """
        p_ok = bool(primary and primary.get("configured"))
        f_ok = bool(failover_enabled and fallback and fallback.get("configured"))
        if not p_ok and not f_ok:
            return [primary] if primary else []
        if not f_ok:
            return [primary]
        if not p_ok:
            return [fallback]  # type: ignore[list-item]

        now_ts = time.time() if now is None else float(now)

        # Check primary state
        primary_need_probe = False
        primary_skip = False
        fallback_skip = False
        with self._lock:
            ps = self._slots["primary"]
            fs = self._slots["fallback"]
            if ps.state == "open":
                if now_ts < ps.opened_until:
                    primary_skip = True
                elif not ps.probing:
                    ps.probing = True
                    primary_need_probe = True
                else:
                    # Another request is already probing primary; route smoothly to fallback
                    primary_skip = True
            if fs.state == "open" and now_ts < fs.opened_until:
                fallback_skip = True

        if primary_need_probe:
            probe_ok = self._run_probe(
                slot="primary",
                base_url=str(primary.get("base_url") or ""),
                api_key=str(primary.get("api_key") or ""),
                model=str(primary.get("model") or ""),
                cooldown_minutes=cooldown_minutes,
                now=now_ts,
            )
            primary_skip = not probe_ok

        if not primary_skip:
            return [primary] if fallback_skip else [primary, fallback]  # type: ignore[list-item]

        # Primary is in cooldown (or just failed probe): use fallback!
        if not fallback_skip:
            return [fallback]  # type: ignore[list-item]

        # Both primary and fallback are open: try fallback first (or whichever expires sooner), then primary
        return [fallback, primary]  # type: ignore[list-item]


LLM_CIRCUIT_BREAKER = LLMCircuitBreaker()
