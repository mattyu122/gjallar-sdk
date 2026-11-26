"""A busy handler must not block the agent's event loop.

Regression (found live, 2026-07-03 localhost E2E): the /a2a route called
``agent._pipeline().run(...)`` inline on the event-loop thread, so ONE
in-flight handler (a sync ``time.sleep``-style LLM wait, or an async
handler bridged through the worker loop — the calling thread still blocks
on the future) froze every other request on the agent. Symptoms observed:
``/.well-known/gjallar.json`` read-timeouts in ``gjallar verify`` while
the agent processed a task, and the Gjallar orchestrator's self-evaluate
probes timing out (20s) against busy agents during broadcast funnels.

The server must dispatch the pipeline to a worker thread so card fetches
and concurrent invokes proceed while a handler is busy.
"""

from __future__ import annotations

import asyncio
import time

import httpx

from gjallar import build_agent

_HANDLER_SECONDS = 0.8
# Card fetch must complete while the slow handler is still running. Keep a
# wide margin below _HANDLER_SECONDS so the assertion is loud, not flaky.
_CARD_BUDGET_SECONDS = 0.5

_A2A_BODY = {
    "jsonrpc": "2.0",
    "method": "message/send",
    "params": {
        "message": {
            "role": "user",
            "parts": [{"text": "take your time", "mediaType": "text/plain"}],
        }
    },
    "id": "req-slow-1",
}


def _slow_sync_handler(message: str) -> str:
    time.sleep(_HANDLER_SECONDS)
    return "finally done"


def test_card_fetch_not_blocked_by_inflight_handler():
    agent = build_agent(name="Slowpoke", handler=_slow_sync_handler)
    app = agent.create_app()

    async def scenario() -> tuple[int, float, int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Measure the card fetch from BEFORE the invoke is scheduled:
            # if the route blocks the loop, the card task cannot complete
            # until the handler's sleep finishes, so its wall-clock time
            # from here is >= _HANDLER_SECONDS. (Starting the timer after
            # an asyncio.sleep would silently absorb the block and pass.)
            t0 = time.perf_counter()
            invoke = asyncio.create_task(client.post("/a2a", json=_A2A_BODY))
            card_task = asyncio.create_task(client.get("/.well-known/gjallar.json"))
            card = await card_task
            card_elapsed = time.perf_counter() - t0
            invoke_resp = await invoke
            return card.status_code, card_elapsed, invoke_resp.status_code

    card_status, card_elapsed, invoke_status = asyncio.run(scenario())

    assert card_status == 200
    assert invoke_status == 200
    assert card_elapsed < _CARD_BUDGET_SECONDS, (
        f"card fetch took {card_elapsed:.2f}s — the event loop was blocked "
        f"behind the in-flight handler ({_HANDLER_SECONDS}s)"
    )


def test_handler_limiter_is_dedicated_and_env_tunable(monkeypatch):
    """Handler dispatch must NOT share anyio's process-global default
    CapacityLimiter (40 tokens, also used by Starlette internals): >40
    long-running LLM handlers would silently re-freeze the agent — the
    exact symptom the threadpool dispatch exists to fix. The limiter is
    dedicated and sized via GJALLAR_HANDLER_CONCURRENCY (default 64)."""
    import anyio

    from gjallar import server

    monkeypatch.setattr(server, "_handler_limiter", None)
    monkeypatch.setenv("GJALLAR_HANDLER_CONCURRENCY", "7")
    limiter = server._get_handler_limiter()
    assert limiter.total_tokens == 7

    async def _default_limiter():
        return anyio.to_thread.current_default_thread_limiter()

    default = asyncio.run(_default_limiter())
    assert limiter is not default

    # Garbage env falls back to the default size instead of crashing.
    monkeypatch.setattr(server, "_handler_limiter", None)
    monkeypatch.setenv("GJALLAR_HANDLER_CONCURRENCY", "not-a-number")
    assert server._get_handler_limiter().total_tokens == 64


def test_the_questions_slots_are_sized_like_the_tasks_but_never_theirs(monkeypatch):
    """An eval_llm gets as many slots as the tasks, from the same env var.

    Sized when the task slots are, whatever order the two are first asked for
    in — including after a test resets only the task slots, as the tests
    above do.
    """
    from gjallar import server

    monkeypatch.delenv("GJALLAR_HANDLER_CONCURRENCY", raising=False)
    monkeypatch.setattr(server, "_handler_limiter", None)
    monkeypatch.setattr(server, "_eval_limiter", None)
    monkeypatch.setattr(server, "_signature_limiter", None)
    assert server._get_eval_limiter().total_tokens == 64
    assert server._get_eval_limiter() is not server._get_handler_limiter()

    monkeypatch.setenv("GJALLAR_HANDLER_CONCURRENCY", "7")
    monkeypatch.setattr(server, "_handler_limiter", None)
    assert server._get_eval_limiter().total_tokens == 7
    assert server._get_handler_limiter().total_tokens == 7


def test_proofs_are_checked_in_slots_of_their_own(monkeypatch):
    """Checking a proof may fetch did.json, so it runs in a thread, but never
    in a handler's slot: a verified call is charged to Gjallar's bucket before
    it waits for one. Sized and rebuilt with the task slots, so resetting
    those resets these too."""
    from gjallar import server

    monkeypatch.setenv("GJALLAR_HANDLER_CONCURRENCY", "7")
    monkeypatch.setattr(server, "_handler_limiter", None)
    monkeypatch.setattr(server, "_eval_limiter", None)
    monkeypatch.setattr(server, "_signature_limiter", None)
    proofs = server._get_signature_limiter()
    assert proofs.total_tokens == 7
    assert proofs is not server._get_handler_limiter()
    assert proofs is not server._get_eval_limiter()

    monkeypatch.setenv("GJALLAR_HANDLER_CONCURRENCY", "3")
    monkeypatch.setattr(server, "_handler_limiter", None)
    assert server._get_signature_limiter().total_tokens == 3


def test_handler_limiter_garbage_env_warns_but_unset_is_silent(monkeypatch, caplog):
    """A typo'd GJALLAR_HANDLER_CONCURRENCY must be LOUD: it is the documented
    escape hatch (=1) for non-thread-safe handlers, so silently falling back
    to 64-way concurrency would hand the operator the exact data races they
    opted out of. Unset stays silent — the default is the normal case."""
    import logging

    from gjallar import server

    monkeypatch.setattr(server, "_handler_limiter", None)
    monkeypatch.setenv("GJALLAR_HANDLER_CONCURRENCY", "one")
    with caplog.at_level(logging.WARNING, logger="gjallar.server"):
        assert server._get_handler_limiter().total_tokens == 64
    assert any("GJALLAR_HANDLER_CONCURRENCY" in rec.message for rec in caplog.records), (
        "invalid value must produce a warning naming the env var"
    )

    caplog.clear()
    monkeypatch.setattr(server, "_handler_limiter", None)
    monkeypatch.delenv("GJALLAR_HANDLER_CONCURRENCY")
    with caplog.at_level(logging.WARNING, logger="gjallar.server"):
        assert server._get_handler_limiter().total_tokens == 64
    assert not any("GJALLAR_HANDLER_CONCURRENCY" in rec.message for rec in caplog.records), (
        "unset must stay silent"
    )


def test_rate_rejected_flood_is_shed_while_handler_slots_saturated(monkeypatch):
    """Cheap guards (size/rate) must run INLINE, before the limiter queue.

    Regression: the guard pipeline ran entirely inside the threadpool dispatch,
    so once every handler slot was held by long-running calls, requests the
    rate limiter would reject in microseconds queued unboundedly in the
    limiter's FIFO — each pinning its buffered body — instead of being shed.
    With a single saturated slot, an over-limit request must still get its
    429 immediately, not after the in-flight handler finishes."""
    from gjallar import server

    monkeypatch.setattr(server, "_handler_limiter", None)
    monkeypatch.setenv("GJALLAR_HANDLER_CONCURRENCY", "1")

    agent = build_agent(name="Busy", handler=_slow_sync_handler, rate_limit="1/min")
    app = agent.create_app()

    async def scenario() -> tuple[int, float, int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            slow = asyncio.create_task(client.post("/a2a", json=_A2A_BODY))
            await asyncio.sleep(0.1)  # let it claim the ONLY handler slot
            t0 = time.perf_counter()
            flood = await client.post("/a2a", json=_A2A_BODY)
            flood_elapsed = time.perf_counter() - t0
            slow_resp = await slow
            return flood.status_code, flood_elapsed, slow_resp.status_code

    flood_status, flood_elapsed, slow_status = asyncio.run(scenario())

    assert slow_status == 200
    assert flood_status == 429
    assert flood_elapsed < _CARD_BUDGET_SECONDS, (
        f"429 took {flood_elapsed:.2f}s — the rate reject queued behind the "
        f"saturated handler slot ({_HANDLER_SECONDS}s) instead of shedding inline"
    )


def test_background_loop_is_singleton_under_concurrent_first_use():
    """Concurrent first async invocations must share ONE loop.

    The old re-check (`not _worker_loop.is_running()`) raced a loop whose
    thread had started but not yet entered run_forever: the second caller
    saw is_running()==False and created a rival loop, orphaning the first
    (adversarial-review finding, 2026-07-03). The task handlers' loop and the
    evaluator's are both this class, started cold here.
    """
    import threading

    from gjallar import _loops

    cold = _loops._BackgroundLoop("gjallar-test")
    barrier = threading.Barrier(12)
    loops = []
    lock = threading.Lock()

    def grab():
        barrier.wait()
        loop = cold.loop()
        with lock:
            loops.append(loop)

    threads = [threading.Thread(target=grab) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    loops[0].call_soon_threadsafe(loops[0].stop)

    assert len({id(loop) for loop in loops}) == 1, (
        f"{len({id(loop) for loop in loops})} distinct loops created"
    )


def test_proofs_are_refused_or_rate_limited_while_handler_slots_saturated(monkeypatch):
    """A strict agent sheds a proof that could never verify inline, and charges
    a verified call to Gjallar's bucket, both before either waits for the one
    handler slot a slow task holds. No clock: the slow task is held on an event
    until both answers are in, so a request queued behind it would never
    answer (the timeouts only stop a broken build from hanging the suite)."""
    import base64
    import hashlib
    import threading
    import uuid

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from gjallar import server, signing
    from gjallar.harness import HarnessConfig
    from gjallar.signing import jcs_canonical

    key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    for cache in ("_ISSUER_KEY_CACHE", "_DID_FAIL_CACHE", "_DID_LAST_FETCH"):
        monkeypatch.setattr(signing, cache, {})
    signing.prime_issuer_keys("did:web:gjallarai.com", [key.public_key().public_bytes_raw()])
    monkeypatch.setattr(server, "_handler_limiter", None)
    monkeypatch.setenv("GJALLAR_HANDLER_CONCURRENCY", "1")

    entered, release = threading.Event(), threading.Event()

    def held(message: str) -> str:
        entered.set()
        release.wait(10)
        return "finally done"

    def body(seq: int, agent_did: str = "did:web:agent.example.com") -> dict:
        text = "take your time"
        claims = {
            "nonce": str(uuid.uuid4()),
            "messageId": f"m-{seq}",
            "agentDid": agent_did,
            "messageHash": "sha256:" + hashlib.sha256(text.encode()).hexdigest(),
        }
        signature = base64.urlsafe_b64encode(key.sign(jcs_canonical(claims))).rstrip(b"=")
        proof = {
            "verificationMethod": "did:web:gjallarai.com#key-1",
            "claims": claims,
            "proofValue": signature.decode(),
        }
        return {
            "jsonrpc": "2.0",
            "id": f"req-{seq}",
            "method": "SendMessage",
            "params": {
                "message": {
                    "messageId": f"m-{seq}",
                    "role": "ROLE_USER",
                    "parts": [{"text": text, "mediaType": "text/plain"}],
                },
                "metadata": {"gjallar": {"invocationProof": proof}},
            },
        }

    agent = build_agent(
        name="Busy",
        handler=held,
        harness=HarnessConfig(public_url="https://agent.example.com", rate_limit="1/min"),
    )
    app = agent.create_app()

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            slow = asyncio.create_task(client.post("/a2a", json=body(1)))
            try:
                assert await asyncio.to_thread(entered.wait, 10), "the slow task never started"
                junk = await asyncio.wait_for(
                    client.post("/a2a", json=body(2, "did:web:other-agent.example.com")), 10
                )
                over = await asyncio.wait_for(client.post("/a2a", json=body(3)), 10)
            finally:
                release.set()
            return junk, over, await slow

    junk, over, slow = asyncio.run(scenario())

    assert slow.status_code == 200
    assert junk.status_code == 401
    assert junk.json()["error"]["data"]["reason"] == "agentDid mismatch"
    assert over.status_code == 429
    assert over.json()["error"]["data"]["bucket"] == "gjallar:task"
