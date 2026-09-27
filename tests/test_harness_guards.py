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


def _ctx(message: str, *, ip: str = "1.2.3.4", ctx=None) -> GuardContext:
    return GuardContext(
        message=message, agent_context=ctx, client_ip=ip, gjallar_meta={}, request_id="r1"
    )


# --- Task 8: HarnessReject ---------------------------------------------------


def test_harness_reject_carries_what_why_fix():
    e = HarnessReject(
        http_status=413,
        rpc_code=-32002,
        reason="too_large",
        what="message exceeds 256KB",
        why="memory/cost DoS risk",
        fix="reduce message size or raise max_message_bytes",
        request_id="r1",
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
    g = OutputGuard(
        HarnessConfig(max_output_bytes=5, output_filters=[lambda s: s.replace("x", "y")])
    )
    assert g.apply("xxxxxxxxxx") == "yyyyy"  # filtered then truncated to 5 bytes


def test_output_guard_no_cap_passthrough():
    g = OutputGuard(HarnessConfig(max_output_bytes=None))
    assert g.apply("a" * 1000) == "a" * 1000


# --- Red-team fixes: rate-limit key + bounded nonce cache --------------------


def test_rate_guard_not_bypassed_by_rotating_context_same_ip():
    from gjallar.models import AgentContext

    g = RateLimitGuard(HarnessConfig(rate_limit="2/min"), clock=lambda: 0.0)
    # Same IP, a DIFFERENT (attacker-rotatable) contextId each call — must still
    # be limited, because the bucket is keyed on IP, not contextId.
    g.check(GuardContext("m", AgentContext(context_id="ctx0"), "7.7.7.7", {}, "r"))
    g.check(GuardContext("m", AgentContext(context_id="ctx1"), "7.7.7.7", {}, "r"))
    with pytest.raises(HarnessReject):
        g.check(GuardContext("m", AgentContext(context_id="ctxN"), "7.7.7.7", {}, "r"))


def test_rate_guard_key_space_is_bounded():
    g = RateLimitGuard(HarnessConfig(rate_limit="100/min"), clock=lambda: 0.0, max_keys=4)
    for i in range(50):  # 50 distinct IPs, cap is 4
        g.check(GuardContext("m", None, f"10.0.0.{i}", {}, "r"))
    assert len(g._hits) <= 4


def test_nonce_cache_evicts_after_ttl():
    from gjallar.harness.signature import NonceCache

    ticks = iter([0.0, 0.0, 400.0])
    cache = NonceCache(ttl_s=300, clock=lambda: next(ticks))
    cache.add("n1")  # t=0
    assert "n1" in cache  # t=0 → present
    assert "n1" not in cache  # t=400 > ttl → evicted


def test_nonce_cache_max_size_bounds_memory():
    from gjallar.harness.signature import NonceCache

    cache = NonceCache(ttl_s=10_000, max_size=3, clock=lambda: 0.0)
    for i in range(10):
        cache.add(f"n{i}")
    assert len(cache._d) == 3


# ---------------------------------------------------------------------------
# NonceCache — thread safety under concurrent requests
# ---------------------------------------------------------------------------
#
# server.py dispatches pipeline.run via run_in_threadpool, so SignatureGate's
# shared NonceCache is hit from many threads at once. The replay check must be
# a single atomic step: the old `if nonce in cache: ... cache.add(nonce)`
# sequence let N simultaneous replays of one captured proof ALL pass
# (adversarial-review finding, 2026-07-03).


def test_nonce_cache_add_if_absent_semantics():
    from gjallar.harness.signature import NonceCache

    cache = NonceCache(ttl_s=300)
    assert cache.add_if_absent("n-1") is True
    assert cache.add_if_absent("n-1") is False  # replay
    assert "n-1" in cache


def test_nonce_cache_add_if_absent_is_atomic_across_threads():
    import threading

    from gjallar.harness.signature import NonceCache

    cache = NonceCache(ttl_s=300)
    barrier = threading.Barrier(16)
    winners: list[bool] = []
    lock = threading.Lock()

    def race():
        barrier.wait()
        won = cache.add_if_absent("same-nonce")
        with lock:
            winners.append(won)

    threads = [threading.Thread(target=race) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert winners.count(True) == 1, f"replay accepted {winners.count(True)} times"


def test_nonce_cache_concurrent_eviction_does_not_crash():
    """_evict's iterate-and-pop raced across threads (StopIteration -> 500)."""
    import threading

    from gjallar.harness.signature import NonceCache

    cache = NonceCache(ttl_s=1, max_size=8)
    errors: list[Exception] = []

    def hammer(worker: int):
        try:
            for i in range(500):
                cache.add_if_absent(f"w{worker}-n{i}")
                _ = f"w{worker}-n{i}" in cache
        except Exception as exc:  # noqa: BLE001 — the test is the assertion
            errors.append(exc)

    threads = [threading.Thread(target=hammer, args=(w,)) for w in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"concurrent eviction raised: {errors[:3]}"


# --- Config validation: fail at construction, not first request --------------


def test_rate_limit_day_unit_uses_86400s_window():
    """'10/day' must mean 10 per DAY — the old parser silently fell back to a
    60s window for unknown units, making the limit 1440x more permissive."""
    from gjallar.harness import _parse_rate

    assert _parse_rate("10/day") == (10, 86400.0)


def test_rate_limit_unknown_unit_rejected_at_config_time():
    with pytest.raises(ValueError, match="rate_limit"):
        HarnessConfig(rate_limit="10/fortnight")


def test_rate_limit_malformed_spec_rejected_at_config_time():
    """A typo'd spec used to pass serve() startup and then 500 EVERY request
    from inside the lazily-built pipeline, never mentioning rate_limit."""
    with pytest.raises(ValueError, match="rate_limit"):
        HarnessConfig(rate_limit="60 per min")


def test_rate_limit_nonpositive_count_rejected_at_config_time():
    with pytest.raises(ValueError, match="rate_limit"):
        HarnessConfig(rate_limit="0/min")


def test_public_url_without_scheme_rejected_at_config_time():
    """A scheme-less public_url flips auto→strict while deriving an EMPTY
    agentDid, so strict rejects every legitimate proof (silent self-DoS)."""
    with pytest.raises(ValueError, match="public_url"):
        HarnessConfig(public_url="bella-italia.fly.dev")


def test_public_url_with_scheme_accepted():
    cfg = HarnessConfig(public_url="https://bella-italia.fly.dev")
    assert cfg.public_url == "https://bella-italia.fly.dev"
