"""Unit tests for dual-channel LLM circuit breaker & 20-min cooldown auto-probe failover."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from llm_failover import LLMCircuitBreaker, is_channel_failure  # noqa: E402
from storage import WorkdeskStorage  # noqa: E402


class _FakeHTTPError(Exception):
    def __init__(self, code: int, msg: str = "") -> None:
        super().__init__(msg or f"HTTP {code}")
        self.status_code = code


def test_channel_failure_classification() -> None:
    assert is_channel_failure(_FakeHTTPError(429, "Rate limit exceeded")) is True
    assert is_channel_failure(_FakeHTTPError(503, "Service Unavailable")) is True
    assert is_channel_failure(_FakeHTTPError(401, "Invalid API key")) is True
    assert is_channel_failure(TimeoutError("Read timed out")) is True
    # 400 context length must NOT trip the circuit
    assert is_channel_failure(_FakeHTTPError(400, "maximum context length exceeded")) is False
    # 400 explicit billing/quota SHOULD trip
    assert is_channel_failure(_FakeHTTPError(400, "insufficient_quota")) is True
    assert is_channel_failure(_FakeHTTPError(404, "Model deepseek-ai/DeepSeek-V4.1-Flash is not configured for any group")) is True


def test_circuit_breaker_20min_cooldown_and_auto_probe() -> None:
    probe_results: list[bool] = [False, True]
    probe_calls: list[str] = []

    def fake_probe(*, base_url: str, api_key: str, model: str = "", timeout: int = 8):
        probe_calls.append(base_url)
        ok = probe_results.pop(0)
        return (ok, "" if ok else "503 still down", 42)

    cb = LLMCircuitBreaker(probe_fn=fake_probe)
    primary = {"slot": "primary", "configured": True, "base_url": "https://p.example/v1", "api_key": "sk-p", "model": "m1"}
    fallback = {"slot": "fallback", "configured": True, "base_url": "https://f.example/v1", "api_key": "sk-f", "model": "m2"}

    # 1. Healthy: primary first, fallback standby
    t0 = 10_000.0
    cands = cb.select_candidates(primary=primary, fallback=fallback, failover_enabled=True, cooldown_minutes=20, now=t0)
    assert [c["slot"] for c in cands] == ["primary", "fallback"]

    # 2. Primary trips -> opens for 20 minutes (1200s)
    cb.trip("primary", "HTTP 503 bad gateway", cooldown_minutes=20, now=t0)
    st = cb.get_status(now=t0 + 60)
    assert st["primary"]["state"] == "open"
    assert st["primary"]["remaining_minutes"] == 19
    assert st["active_slot"] == "fallback"

    # 3. During cooldown (< 20m): routes directly to fallback, zero probe calls
    cands2 = cb.select_candidates(primary=primary, fallback=fallback, failover_enabled=True, cooldown_minutes=20, now=t0 + 600)
    assert [c["slot"] for c in cands2] == ["fallback"]
    assert len(probe_calls) == 0

    # 4. After 20m: auto-probe runs; first probe FAILS -> re-opens for another 20m, stays on fallback
    cands3 = cb.select_candidates(primary=primary, fallback=fallback, failover_enabled=True, cooldown_minutes=20, now=t0 + 1205)
    assert len(probe_calls) == 1
    assert [c["slot"] for c in cands3] == ["fallback"]
    st2 = cb.get_status(now=t0 + 1206)
    assert st2["primary"]["state"] == "open"
    assert st2["primary"]["remaining_seconds"] > 1100

    # 5. After second 20m: auto-probe runs; second probe PASSES -> closes primary and returns to primary!
    cands4 = cb.select_candidates(primary=primary, fallback=fallback, failover_enabled=True, cooldown_minutes=20, now=t0 + 2500)
    assert len(probe_calls) == 2
    assert [c["slot"] for c in cands4] == ["primary", "fallback"]
    st3 = cb.get_status(now=t0 + 2501)
    assert st3["primary"]["state"] == "closed"
    assert st3["active_slot"] == "primary"


def test_storage_fallback_config_roundtrip() -> None:
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td))
        pub = st.save_prompt_optimizer_config(
            base_url="https://api.siliconflow.cn/v1",
            api_key="sk-primary-12345678",
            model="deepseek-ai/DeepSeek-V3",
            fallback_enabled=True,
            fallback_base_url="https://api.deepseek.com/v1",
            fallback_api_key="sk-fallback-87654321",
            fallback_model="deepseek-chat",
            fallback_fast_model="deepseek-chat",
            failover_cooldown_minutes=20,
        )
        assert pub["has_api_key"] is True
        assert pub["fallback_enabled"] is True
        assert pub["has_fallback_api_key"] is True
        assert pub["fallback_base_url"] == "https://api.deepseek.com/v1"
        assert pub["fallback_model"] == "deepseek-chat"
        assert pub["failover_cooldown_minutes"] == 20
        assert "circuit_status" in pub

        # Updating without passing fallback_api_key preserves existing fallback key
        pub2 = st.save_prompt_optimizer_config(
            base_url="https://api.siliconflow.cn/v1",
            model="deepseek-ai/DeepSeek-V3",
            fallback_enabled=True,
            fallback_base_url="https://api.deepseek.com/v1",
            fallback_model="deepseek-chat",
            failover_cooldown_minutes=25,
        )
        assert pub2["has_fallback_api_key"] is True
        assert pub2["failover_cooldown_minutes"] == 25



def test_stale_thread_model_and_fallback_selection() -> None:
    from agent_runtime import resolve_agent_llm_candidates
    with tempfile.TemporaryDirectory() as td:
        st = WorkdeskStorage(Path(td))
        st.save_prompt_optimizer_config(
            base_url="https://llmhost.net/v1",
            api_key="sk-primary-1234",
            model="deepseek-v4.1-flash",
            fallback_enabled=True,
            fallback_base_url="https://backup.example/v1",
            fallback_api_key="sk-backup-5678",
            fallback_model="deepseek-chat",
        )
        # Stale model from an old thread must be ignored, using primary's configured model
        res = resolve_agent_llm_candidates(st, requested_model="deepseek-ai/DeepSeek-V4.1-Flash")
        assert res["slot"] == "primary"
        assert res["model"] == "deepseek-v4.1-flash"
        assert [c["slot"] for c in res["candidates"]] == ["primary", "fallback"]
        # Explicit fallback selection routes to fallback first
        res_fb = resolve_agent_llm_candidates(st, requested_model="fallback::deepseek-chat")
        assert res_fb["slot"] == "fallback"
        assert res_fb["model"] == "deepseek-chat"

if __name__ == "__main__":
    test_channel_failure_classification()
    test_circuit_breaker_20min_cooldown_and_auto_probe()
    test_storage_fallback_config_roundtrip()
    test_stale_thread_model_and_fallback_selection()
    print("LLM_FAILOVER_ALL_TESTS_OK")
