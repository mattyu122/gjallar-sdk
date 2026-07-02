"""Harness guard tests: size, rate, input, output, and the reject shape."""

from __future__ import annotations

import pytest

from gjallar.harness import GuardContext, HarnessConfig
from gjallar.harness.errors import HarnessReject
from gjallar.harness.guards import (
    InputGuard,
    OutputGuard,
    RateLimitGuard,
    SizeLimitGuard,
)


def _ctx(message: str, *, ip: str = "1.2.3.4", session=None) -> GuardContext:
    return GuardContext(
        message=message, session=session, client_ip=ip, gjallar_meta={}, request_id="r1"
    )


# --- Task 8: HarnessReject ---------------------------------------------------


def test_harness_reject_carries_what_why_fix():
    e = HarnessReject(
        http_status=413, rpc_code=-32002, reason="too_large",
        what="message exceeds 256KB", why="memory/cost DoS risk",
        fix="reduce message size or raise max_message_bytes", request_id="r1",
    )
    assert e.http_status == 413
    assert e.reason == "too_large"
    assert e.what and e.why and e.fix
    assert e.request_id == "r1"


# --- Task 9: size ------------------------------------------------------------


def test_size_guard_rejects_oversized():
    guard = SizeLimitGuard(HarnessConfig(max_message_bytes=10))
    with pytest.raises(HarnessReject) as ei:
        guard.check(_ctx("x" * 11))
    assert ei.value.http_status == 413
    assert ei.value.reason == "message_too_large"


def test_size_guard_allows_within_limit_and_disable():
    SizeLimitGuard(HarnessConfig(max_message_bytes=10)).check(_ctx("short"))
    SizeLimitGuard(HarnessConfig(max_message_bytes=None)).check(_ctx("x" * 10_000))


# --- Task 10: rate -----------------------------------------------------------


def test_rate_guard_blocks_after_budget_and_keys_by_ip_when_no_context():
    guard = RateLimitGuard(HarnessConfig(rate_limit="2/min"), clock=lambda: 0.0)
    ctx = _ctx("m", ip="9.9.9.9")
    guard.check(ctx)
    guard.check(ctx)
    with pytest.raises(HarnessReject) as ei:
        guard.check(ctx)
    assert ei.value.http_status == 429
    assert ei.value.reason == "rate_limited"


def test_rate_guard_disabled_when_none():
    g = RateLimitGuard(HarnessConfig(rate_limit=None))
    for _ in range(1000):
        g.check(_ctx("m"))


def test_rate_guard_window_expiry_lets_calls_through():
    ticks = iter([0.0, 0.0, 120.0])  # third call is past a 60s window
    g = RateLimitGuard(HarnessConfig(rate_limit="2/min"), clock=lambda: next(ticks))
    ctx = _ctx("m", ip="5.5.5.5")
    g.check(ctx)
    g.check(ctx)
    g.check(ctx)  # window expired → allowed, no raise


# --- Task 11: input / output -------------------------------------------------


def test_input_guard_runs_validators():
    g = InputGuard(HarnessConfig(input_validators=[lambda s: s.strip().upper()]))
    assert g.apply(_ctx("  hi ")) == "HI"


def test_output_guard_caps_and_filters():
    g = OutputGuard(HarnessConfig(max_output_bytes=5, output_filters=[lambda s: s.replace("x", "y")]))
    assert g.apply("xxxxxxxxxx") == "yyyyy"  # filtered then truncated to 5 bytes


def test_output_guard_no_cap_passthrough():
    g = OutputGuard(HarnessConfig(max_output_bytes=None))
    assert g.apply("a" * 1000) == "a" * 1000


# --- Red-team fixes: rate-limit key + bounded nonce cache --------------------


def test_rate_guard_not_bypassed_by_rotating_context_same_ip():
    from gjallar.models import Session

    g = RateLimitGuard(HarnessConfig(rate_limit="2/min"), clock=lambda: 0.0)
    # Same IP, a DIFFERENT (attacker-rotatable) contextId each call — must still
    # be limited, because the bucket is keyed on IP, not contextId.
    g.check(GuardContext("m", Session(id="ctx0"), "7.7.7.7", {}, "r"))
    g.check(GuardContext("m", Session(id="ctx1"), "7.7.7.7", {}, "r"))
    with pytest.raises(HarnessReject):
        g.check(GuardContext("m", Session(id="ctxN"), "7.7.7.7", {}, "r"))


def test_rate_guard_key_space_is_bounded():
    g = RateLimitGuard(HarnessConfig(rate_limit="100/min"), clock=lambda: 0.0, max_keys=4)
    for i in range(50):  # 50 distinct IPs, cap is 4
        g.check(GuardContext("m", None, f"10.0.0.{i}", {}, "r"))
    assert len(g._hits) <= 4


def test_nonce_cache_evicts_after_ttl():
    from gjallar.harness.signature import NonceCache

    ticks = iter([0.0, 0.0, 400.0])
    cache = NonceCache(ttl_s=300, clock=lambda: next(ticks))
    cache.add("n1")            # t=0
    assert "n1" in cache       # t=0 → present
    assert "n1" not in cache   # t=400 > ttl → evicted


def test_nonce_cache_max_size_bounds_memory():
    from gjallar.harness.signature import NonceCache

    cache = NonceCache(ttl_s=10_000, max_size=3, clock=lambda: 0.0)
    for i in range(10):
        cache.add(f"n{i}")
    assert len(cache._d) == 3
