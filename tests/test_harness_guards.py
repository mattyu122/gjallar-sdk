"""Harness guard tests: size, rate, input, output, and the reject shape."""

from __future__ import annotations

import functools
import json
import pathlib
import sys

import pytest

from gjallar.harness import GuardContext, HarnessConfig
from gjallar.harness.errors import (
    AGENT_REFUSAL_RPC_CODE,
    EMPTY_REPLY_CLASS,
    AgentRefusal,
    EmptyReply,
    HarnessReject,
)
from gjallar.harness.guards import (
    GJALLAR_EVAL_BUCKET,
    GJALLAR_TASK_BUCKET,
    IP_BUCKET,
    InputGuard,
    OutputGuard,
    RateLimited,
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


# --- Gjallar's own rate buckets ----------------------------------------------


def test_the_bucket_names_are_the_ones_the_vector_pins():
    outcomes = json.loads(
        (pathlib.Path(__file__).parent / "vectors" / "agent_outcomes.json").read_text("utf-8")
    )
    assert outcomes["rate_buckets"] == [IP_BUCKET, GJALLAR_TASK_BUCKET, GJALLAR_EVAL_BUCKET]


def test_every_429_names_the_bucket_it_charged():
    g = RateLimitGuard(HarnessConfig(rate_limit="1/min"), clock=lambda: 0.0)
    ctx = _ctx("m", ip="9.9.9.9")
    for bucket, key in (
        (IP_BUCKET, "ip:9.9.9.9"),
        (GJALLAR_TASK_BUCKET, "gjallar:task"),
        (GJALLAR_EVAL_BUCKET, "gjallar:eval"),
    ):
        g.check(ctx, bucket)
        with pytest.raises(RateLimited) as ei:
            g.check(ctx, bucket)
        assert ei.value.bucket == bucket
        assert ei.value.http_status == 429 and ei.value.rpc_code == -32003
        assert ei.value.what == f"more than 1 calls per 60s from {key}"


def test_a_call_with_no_bucket_named_is_charged_to_its_ip():
    g = RateLimitGuard(HarnessConfig(rate_limit="1/min"), clock=lambda: 0.0)
    g.check(_ctx("m", ip="9.9.9.9"))
    with pytest.raises(RateLimited) as ei:
        g.check(_ctx("m", ip="9.9.9.9"), IP_BUCKET)
    assert ei.value.bucket == IP_BUCKET
    g.check(_ctx("m", ip="8.8.8.8"))  # another IP's bucket is its own


def test_an_unsigned_flood_leaves_gjallars_buckets_open():
    g = RateLimitGuard(HarnessConfig(rate_limit="2/min"), clock=lambda: 0.0)
    flood = _ctx("m", ip="6.6.6.6")
    g.check(flood)
    g.check(flood)
    with pytest.raises(RateLimited):
        g.check(flood)
    # Gjallar calls from the very same address still get their own budget.
    for bucket in (GJALLAR_TASK_BUCKET, GJALLAR_EVAL_BUCKET):
        g.check(flood, bucket)
        g.check(flood, bucket)


def test_the_eval_and_task_buckets_are_independent():
    g = RateLimitGuard(HarnessConfig(rate_limit="1/min"), clock=lambda: 0.0)
    g.check(_ctx("m"), GJALLAR_TASK_BUCKET)
    with pytest.raises(RateLimited):
        g.check(_ctx("m"), GJALLAR_TASK_BUCKET)
    g.check(_ctx("m"), GJALLAR_EVAL_BUCKET)
    with pytest.raises(RateLimited):
        g.check(_ctx("m"), GJALLAR_EVAL_BUCKET)
    g.check(_ctx("m"))  # and neither touched the caller's IP bucket


def test_gjallars_buckets_follow_the_same_window():
    ticks = iter([0.0, 30.0, 61.0])
    g = RateLimitGuard(HarnessConfig(rate_limit="1/min"), clock=lambda: next(ticks))
    g.check(_ctx("m"), GJALLAR_TASK_BUCKET)
    with pytest.raises(RateLimited):
        g.check(_ctx("m"), GJALLAR_TASK_BUCKET)
    g.check(_ctx("m"), GJALLAR_TASK_BUCKET)  # the first call left the window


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


# --- No self-exemption: the agent's refusals and blank replies ----------------

BLANK = json.loads(
    (pathlib.Path(__file__).parent / "vectors" / "blank_replies.json").read_text("utf-8")
)


def test_the_agents_refusal_and_blank_reply_are_not_guard_rejections():
    """A subclass would leave by HarnessReject's branch, with the author's status."""
    assert not issubclass(AgentRefusal, HarnessReject)
    assert not issubclass(EmptyReply, HarnessReject)
    assert EmptyReply.__name__ == EMPTY_REPLY_CLASS == "EmptyReply"
    assert AGENT_REFUSAL_RPC_CODE == -32000


def test_the_blank_set_is_pythons_whitespace_on_this_interpreter():
    pinned = "".join(chr(int(point[2:], 16)) for point in BLANK["blank_code_points"])
    assert pinned == BLANK["blank_characters"]
    assert "".join(c for c in map(chr, range(sys.maxunicode + 1)) if c.isspace()) == pinned


@pytest.mark.parametrize(("reply", "why"), BLANK["blank"], ids=[w for _, w in BLANK["blank"]])
def test_a_blank_reply_is_refused_after_the_filters(reply, why):
    with pytest.raises(EmptyReply):
        OutputGuard(HarnessConfig()).apply(reply)


@pytest.mark.parametrize(
    ("reply", "why"), BLANK["not_blank"], ids=[w for _, w in BLANK["not_blank"]]
)
def test_a_reply_with_anything_else_passes(reply, why):
    assert OutputGuard(HarnessConfig()).apply(reply) == reply


@pytest.mark.parametrize("case", BLANK["after_cap"], ids=[c["why"] for c in BLANK["after_cap"]])
def test_blankness_is_judged_on_what_the_cap_leaves(case):
    guard = OutputGuard(HarnessConfig(max_output_bytes=case["max_output_bytes"]))
    if case["blank"]:
        with pytest.raises(EmptyReply):
            guard.apply(case["reply"])
    else:
        assert guard.apply(case["reply"]).strip()


def test_a_filter_that_blanks_the_reply_is_refused():
    with pytest.raises(EmptyReply):
        OutputGuard(HarnessConfig(output_filters=[lambda reply: "\u3000"])).apply("ok")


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


# --- Admission: Size, Rate(unsigned), Signature, Rate(signed) ----------------

_PUBLIC_URL = "https://agent.example.com"
_AGENT_DID = "did:web:agent.example.com"
_ISSUER_METHOD = "did:web:gjallarai.com#key-1"


def _seed_key(first: int):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    return Ed25519PrivateKey.from_private_bytes(bytes(range(first, first + 32)))


_GJALLAR_KEY = _seed_key(0)
_OTHER_KEY = _seed_key(1)


def _proof(message: str, message_id: str, *, key=_GJALLAR_KEY, agent_did: str = _AGENT_DID):
    import base64
    import hashlib
    import uuid

    from gjallar.signing import jcs_canonical

    claims = {
        "nonce": str(uuid.uuid4()),
        "messageId": message_id,
        "agentDid": agent_did,
        "messageHash": "sha256:" + hashlib.sha256(message.encode("utf-8")).hexdigest(),
    }
    signature = base64.urlsafe_b64encode(key.sign(jcs_canonical(claims))).rstrip(b"=").decode()
    return {"verificationMethod": _ISSUER_METHOD, "claims": claims, "proofValue": signature}


def _pipeline(monkeypatch, **config):
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    import gjallar.signing as signing
    from gjallar import GjallarAgent
    from gjallar.harness import compose

    raw = _GJALLAR_KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    monkeypatch.setattr(signing, "resolve_issuer_keys", lambda did, **k: (raw,))
    monkeypatch.setattr(signing, "refresh_issuer_keys", lambda did, **k: ())
    agent = GjallarAgent(name="Admits", capabilities=[{"id": "x", "name": "X"}])
    agent.invoke(lambda message, ctx: "ok")
    cfg = HarnessConfig(public_url=_PUBLIC_URL, auto_recall=False, task_health=None, **config)
    return compose(agent, cfg)


_SEQ = iter(range(1_000_000))


def _call(message: str = "Book a table", proof=None, *, ip: str = "1.2.3.4") -> dict:
    """One call; ``proof`` is a factory given the message and a fresh messageId."""
    from gjallar.models import AgentContext

    message_id = f"m-{next(_SEQ)}"
    meta = {"invocationProof": proof(message, message_id)} if proof else {}
    return {
        "message": message,
        "ctx": AgentContext(context_id="c-1", task_id="t-1", message_id=message_id),
        "client_ip": ip,
        "gjallar_meta": meta,
        "request_id": "r-1",
    }


def _bucket_of(call) -> str:
    with pytest.raises(RateLimited) as ei:
        call()
    return ei.value.bucket


def test_admission_charges_a_verified_call_to_its_kinds_bucket(monkeypatch):
    p = _pipeline(monkeypatch, signature_mode="warn", rate_limit="1/min")
    assert p.admit(**_call(proof=_proof), is_eval=False) is True
    assert _bucket_of(lambda: p.admit(**_call(proof=_proof), is_eval=False)) == GJALLAR_TASK_BUCKET
    assert p.admit(**_call(proof=_proof), is_eval=True) is True
    assert _bucket_of(lambda: p.admit(**_call(proof=_proof), is_eval=True)) == GJALLAR_EVAL_BUCKET
    # None of that touched the caller's own address.
    assert p.admit(**_call(), is_eval=False) is False
    assert _bucket_of(lambda: p.admit(**_call(), is_eval=False)) == IP_BUCKET


def test_a_proof_that_does_not_verify_is_charged_to_the_ip_bucket_before_its_401(monkeypatch):
    forged = functools.partial(_proof, key=_OTHER_KEY)
    p = _pipeline(monkeypatch, rate_limit="2/min")
    for _ in range(2):
        with pytest.raises(HarnessReject) as ei:
            p.admit(**_call(proof=forged), is_eval=False)
        assert (ei.value.http_status, ei.value.reason) == (401, "invalid_signature")
    assert _bucket_of(lambda: p.admit(**_call(proof=forged), is_eval=False)) == IP_BUCKET
    assert p.admit(**_call(proof=_proof), is_eval=False) is True  # Gjallar's stays open


def test_warn_mode_charges_a_proof_that_does_not_verify_to_the_ip_bucket(monkeypatch):
    forged = functools.partial(_proof, key=_OTHER_KEY)
    p = _pipeline(monkeypatch, signature_mode="warn", rate_limit="1/min")
    assert p.admit(**_call(proof=forged), is_eval=False) is False
    assert _bucket_of(lambda: p.admit(**_call(), is_eval=False)) == IP_BUCKET


def test_open_mode_charges_every_call_to_the_ip_bucket(monkeypatch):
    p = _pipeline(monkeypatch, signature_mode="open", rate_limit="1/min")
    assert p.admit(**_call(proof=_proof), is_eval=False) is False
    assert _bucket_of(lambda: p.admit(**_call(proof=_proof), is_eval=False)) == IP_BUCKET


def test_screen_refuses_a_strict_proof_of_the_wrong_shape_without_verifying_it(monkeypatch):
    import gjallar.signing as signing

    p = _pipeline(monkeypatch, rate_limit="2/min")

    def no_keys(did, **k):
        raise AssertionError("the shape check must not resolve the issuer's keys")

    monkeypatch.setattr(signing, "resolve_issuer_keys", no_keys)
    other_agent = functools.partial(_proof, agent_did="did:web:other-agent.example.com")
    for proof, reason in ((other_agent, "agentDid mismatch"), (None, "missing_proof")):
        with pytest.raises(HarnessReject) as ei:
            p.screen(**_call(proof=proof))
        assert (ei.value.http_status, ei.value.reason) == (401, reason)
    # Both refusals were charged to the caller's IP first.
    assert _bucket_of(lambda: p.screen(**_call(proof=other_agent))) == IP_BUCKET


def test_screen_leaves_a_proof_to_verify_uncharged(monkeypatch):
    p = _pipeline(monkeypatch, signature_mode="warn", rate_limit="1/min")
    assert p.screen(**_call(proof=_proof)) is True
    assert p.screen(**_call()) is False  # the IP's one call
    assert _bucket_of(lambda: p.screen(**_call())) == IP_BUCKET


def test_screen_checks_the_size_first(monkeypatch):
    p = _pipeline(monkeypatch, max_message_bytes=4, rate_limit="1/min")
    with pytest.raises(HarnessReject) as ei:
        p.screen(**_call("too long", proof=_proof))
    assert ei.value.reason == "message_too_large"


def test_run_admits_the_call_itself_when_given_no_verdict(monkeypatch):
    p = _pipeline(monkeypatch, rate_limit="1/min")
    with pytest.raises(HarnessReject) as ei:
        p.run(**_call(), is_eval=False)
    assert ei.value.reason == "missing_proof"
    assert p.run(**_call(proof=_proof), is_eval=False) == "ok"
    # Given the verdict, run admits nothing again: the bucket is not charged twice.
    assert p.run(**_call(proof=_proof), is_eval=False, verified=True) == "ok"


# --- A lone surrogate is not a reply the wire can carry -----------------------

SURROGATES = json.loads(
    (pathlib.Path(__file__).parent / "vectors" / "lone_surrogates.json").read_text("utf-8")
)


@pytest.mark.parametrize(
    "case", SURROGATES["replies"], ids=[c["why"] for c in SURROGATES["replies"]]
)
def test_a_lone_surrogate_in_a_reply_becomes_the_replacement_character(case):
    guard = OutputGuard(HarnessConfig(max_output_bytes=case["max_output_bytes"]))
    assert guard.apply(case["reply"]) == case["expect"]


@pytest.mark.parametrize(
    "case", SURROGATES["messages"], ids=[c["why"] for c in SURROGATES["messages"]]
)
def test_a_lone_surrogate_in_a_message_counts_as_the_replacement_character(case):
    guard = SizeLimitGuard(HarnessConfig(max_message_bytes=case["max_message_bytes"]))
    if case["refused"]:
        with pytest.raises(HarnessReject):
            guard.check(_ctx(case["message"]))
    else:
        guard.check(_ctx(case["message"]))
