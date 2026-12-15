"""Tests for the SDK's HTTP wire layer — the /a2a JSON-RPC dispatcher.

As of 0.8.0, the dispatcher routes ONE method (``message/send``) plus
A2A standard ``tasks/get`` / ``tasks/cancel`` helpers. The previously-
optional ``agenthub/self_evaluate`` method was removed — Gjallar now
sends eval prompts through ``message/send`` with a structured prompt +
JSON format spec embedded in the message text.
"""

from __future__ import annotations

import json
import pathlib

import pytest
from fastapi.testclient import TestClient

from gjallar import GjallarAgent
from gjallar.harness import HarnessConfig
from gjallar.harness.errors import HarnessReject


def _build_test_agent() -> GjallarAgent:
    """Build a minimal GjallarAgent with an invoke handler for wire tests."""
    agent = GjallarAgent(name="Test", capabilities=[{"id": "x", "name": "X"}])

    @agent.invoke
    def _invoke(message: str, ctx) -> str:
        return f"echo: {message}"

    return agent


def _client(agent: GjallarAgent) -> TestClient:
    return TestClient(agent.create_app())


def test_a2a_dispatches_message_send_to_invoke_handler():
    agent = _build_test_agent()
    client = _client(agent)
    r = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": "t1",
            "method": "message/send",
            "params": {
                "message": {
                    "messageId": "m1",
                    "role": "ROLE_USER",
                    "parts": [{"text": "hello", "mediaType": "text/plain"}],
                }
            },
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["jsonrpc"] == "2.0"
    assert body["id"] == "t1"
    text = body["result"]["artifacts"][0]["parts"][0]["text"]
    assert text == "echo: hello"


def test_a2a_self_evaluate_method_returns_minus_32601_in_0_8_0():
    """As of 0.8.0, the SDK no longer dispatches ``agenthub/self_evaluate``
    — Gjallar stopped calling that method and sends eval prompts via
    ``message/send`` instead. Any client still calling the old method
    gets a standard JSON-RPC -32601 (Method not found) reply.
    """
    agent = _build_test_agent()
    client = _client(agent)
    r = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": "t-eval-gone",
            "method": "agenthub/self_evaluate",
            "params": {"task_id": "t", "message": "hi"},
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["jsonrpc"] == "2.0"
    assert body["error"]["code"] == -32601


def test_a2a_unknown_method_returns_minus_32601():
    agent = _build_test_agent()
    client = _client(agent)
    r = client.post(
        "/a2a",
        json={"jsonrpc": "2.0", "id": "t4", "method": "nonexistent/foo"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["error"]["code"] == -32601
    assert "nonexistent/foo" in body["error"]["message"]


def test_a2a_handles_eval_prompt_through_invoke_handler():
    """0.8.0 self-eval pattern: Gjallar sends ``message/send`` with an
    eval prompt + format spec embedded in the message text. The agent's
    invoke handler processes it like any other message; the agent's LLM
    follows the embedded format spec. The SDK wire layer doesn't do
    anything special — same dispatch path as any other message."""
    agent = GjallarAgent(name="Test", capabilities=[{"id": "x", "name": "X"}])

    received_messages: list[str] = []

    @agent.invoke
    def _invoke(message: str, ctx) -> str:
        # In real life, the agent's LLM would process the prompt and
        # return JSON. For this wire test, we just echo so we can confirm
        # the prompt was delivered to our handler.
        received_messages.append(message)
        return '{"confidence": 0.85, "can_handle": true}'

    client = _client(agent)
    eval_prompt = (
        "GJALLAR SELF-EVALUATION REQUEST\n"
        "USER TASK: Book a flight\n"
        'RESPONSE FORMAT: {"confidence": <float>, ...}'
    )
    r = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": "t-eval",
            "method": "message/send",
            "params": {
                "message": {
                    "messageId": "m1",
                    "role": "ROLE_USER",
                    "parts": [{"text": eval_prompt, "mediaType": "text/plain"}],
                },
                "metadata": {
                    "gjallar": {
                        "intent": "self_evaluate",
                        "expected_response_format": "json",
                    },
                },
            },
        },
    )
    assert r.status_code == 200
    assert eval_prompt in received_messages
    text = r.json()["result"]["artifacts"][0]["parts"][0]["text"]
    assert "confidence" in text  # the JSON the handler "produced"


# All legacy REST routes from the pre-unification Gjallar shape are gone in
# 0.4.0. Liveness moves to /.well-known/gjallar.json fetch; signal is
# computed centrally; evaluate as a separate route is gone; reports are
# recorded silently. The 404 regression below pins each removed route.
_LEGACY_ROUTES_404 = [
    pytest.param("post", "/gjallar/signal", {"task_id": "t"}, id="signal"),
    pytest.param("post", "/gjallar/evaluate", {"task_id": "t", "message": "hi"}, id="evaluate"),
    pytest.param("get", "/gjallar/health", None, id="gjallar_health"),
    pytest.param("get", "/health", None, id="bare_health"),
    pytest.param("post", "/gjallar/report", {"task_id": "t", "outcome": "success"}, id="report"),
]


@pytest.mark.parametrize(("method", "path", "body"), _LEGACY_ROUTES_404)
def test_legacy_route_returns_404(method: str, path: str, body):
    agent = _build_test_agent()
    client = _client(agent)
    r = client.get(path) if method == "get" else client.post(path, json=body or {})
    assert r.status_code == 404


def test_well_known_card_fetch_still_works():
    agent = _build_test_agent()
    client = _client(agent)
    r = client.get("/.well-known/gjallar.json")
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "Test"
    assert body["endpoints"] == {"invoke": "http://testserver/a2a"}


# ---------------------------------------------------------------------------
# Y.3: optional eval_llm cheap-path for self-evaluation prompts (0.8.0a2)
# ---------------------------------------------------------------------------
#
# When an operator passes ``serve(eval_llm=fn)``, Gjallar's eval-intent
# messages route to that callable instead of the main handler. Use cases:
# sophisticated agents that want to avoid full handler invocation on
# routing-only eval probes (skips tool calls, runner setup, heavy context).
# When eval_llm is NOT passed, eval prompts route to the main handler —
# preserving the 0.8.0a1 default behavior so non-opt-in agents are
# unaffected by this code path's existence.


def _intent_eval_request(text: str) -> dict:
    """Build a message/send request flagged as a self-evaluation prompt."""
    return {
        "jsonrpc": "2.0",
        "id": "eval-1",
        "method": "message/send",
        "params": {
            "message": {
                "messageId": "m1",
                "role": "ROLE_USER",
                "parts": [{"text": text, "mediaType": "text/plain"}],
            },
            "metadata": {
                "gjallar": {
                    "intent": "self_evaluate",
                    "expected_response_format": "json",
                },
            },
        },
    }


def test_eval_intent_routes_to_eval_llm_when_registered():
    """Operator passes serve(eval_llm=fn) → self_evaluate prompts go to fn
    instead of the main handler."""
    from gjallar import build_agent

    main_calls: list[str] = []
    cheap_path_calls: list[str] = []

    def main_handler(message: str) -> str:
        main_calls.append(message)
        return "main handler ran (this would be wasteful for evals)"

    def cheap_evaluator(message: str) -> str:
        cheap_path_calls.append(message)
        return '{"confidence": 0.8, "can_handle": true}'

    agent = build_agent(
        name="Test",
        capabilities=["x"],
        handler=main_handler,
        eval_llm=cheap_evaluator,
    )
    client = _client(agent)
    r = client.post("/a2a", json=_intent_eval_request("AGENTHUB EVAL PROMPT..."))
    assert r.status_code == 200

    # Eval prompt was routed to cheap path — main handler was bypassed
    assert cheap_path_calls == ["AGENTHUB EVAL PROMPT..."]
    assert main_calls == []

    # Response carries the cheap evaluator's text
    text = r.json()["result"]["artifacts"][0]["parts"][0]["text"]
    assert "confidence" in text


def test_define_agent_names_eval_llm_and_routes_the_question_to_it():
    """``define_agent(eval_llm=...)`` is a named parameter, as ``auto_needs`` is.

    ``gjallar init`` writes it into every tool-running scaffold, and a keyword
    only ``**kwargs`` accepts lets a misspelling through to start-up instead of
    to the template guard in test_adapters.py. Named, it still reaches the
    question and keeps it from the brain.
    """
    import inspect

    from gjallar import define_agent

    param = inspect.signature(define_agent).parameters["eval_llm"]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default is None

    main_calls: list[str] = []
    cheap_path_calls: list[str] = []

    def main_handler(message: str) -> str:
        main_calls.append(message)
        return "main handler ran"

    def cheap_evaluator(message: str) -> str:
        cheap_path_calls.append(message)
        return '{"confidence": 0.8, "can_handle": true}'

    agent = define_agent(name="Test", actions=["x"], brain=main_handler, eval_llm=cheap_evaluator)
    r = _client(agent).post("/a2a", json=_intent_eval_request("AGENTHUB EVAL PROMPT..."))

    assert r.status_code == 200
    assert cheap_path_calls == ["AGENTHUB EVAL PROMPT..."]
    assert main_calls == []


def test_regular_messages_always_route_to_main_handler_even_when_eval_llm_registered():
    """eval_llm must not interfere with regular task invocations.
    Only Gjallar's question gets the cheap-path treatment — flagged with
    metadata.gjallar.intent=self_evaluate, or recognisable by its header and
    both task markers."""
    from gjallar import build_agent

    main_calls: list[str] = []
    cheap_path_calls: list[str] = []

    def main_handler(message: str) -> str:
        main_calls.append(message)
        return "real response"

    def cheap_evaluator(message: str) -> str:
        cheap_path_calls.append(message)
        return '{"confidence": 0.5}'

    agent = build_agent(
        auto_needs=False,
        gjallar_notice=False,
        name="Test",
        capabilities=["x"],
        handler=main_handler,
        eval_llm=cheap_evaluator,
    )
    client = _client(agent)

    # A regular user task (no intent flag)
    r = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": "task-1",
            "method": "message/send",
            "params": {
                "message": {
                    "messageId": "m1",
                    "role": "ROLE_USER",
                    "parts": [{"text": "what's on the menu?", "mediaType": "text/plain"}],
                },
            },
        },
    )
    assert r.status_code == 200
    assert main_calls == ["what's on the menu?"]
    assert cheap_path_calls == []  # cheap evaluator must NOT be touched
    text = r.json()["result"]["artifacts"][0]["parts"][0]["text"]
    assert text == "real response"


def _unflagged_request(text: str) -> dict:
    """A message/send with no gjallar metadata at all."""
    return {
        "jsonrpc": "2.0",
        "id": "plain-1",
        "method": "message/send",
        "params": {
            "message": {
                "messageId": "m1",
                "role": "ROLE_USER",
                "parts": [{"text": text, "mediaType": "text/plain"}],
            },
        },
    }


def _routing_agent(main_calls: list[str], eval_calls: list[str]):
    from gjallar import build_agent

    def main_handler(message: str) -> str:
        main_calls.append(message)
        return "real response"

    def cheap_evaluator(message: str) -> str:
        eval_calls.append(message)
        return '{"confidence": 0.5, "can_handle": true}'

    return build_agent(
        auto_needs=False,
        gjallar_notice=False,
        name="Test",
        capabilities=["x"],
        handler=main_handler,
        eval_llm=cheap_evaluator,
    )


def test_an_unflagged_question_is_still_routed_to_eval_llm():
    """Gjallar's question copied by another caller — no Gjallar metadata at
    all, so no flag — used to reach the main handler, which took it for a
    customer's request and ran its tools on the question's own wording. With no
    metadata, the header and both task markers identify it on their own."""
    main_calls: list[str] = []
    eval_calls: list[str] = []
    client = _client(_routing_agent(main_calls, eval_calls))
    question = (
        "GJALLAR SELF-EVALUATION REQUEST\nRate YOUR fit.\n"
        "<<<USER_TASK_START>>>\nfind flights to Tokyo\n<<<USER_TASK_END>>>"
    )

    r = client.post("/a2a", json=_unflagged_request(question))

    assert r.status_code == 200
    assert eval_calls == [question]
    assert main_calls == []


def test_a_gjallar_task_that_looks_like_the_question_is_still_a_task():
    """Gjallar flags every question it sends and never flags a customer's task,
    so a message carrying Gjallar metadata is routed by the flag alone. Reading
    its text there too would let a customer — or text a model was tricked into
    writing — turn a real, signed task into a JSON verdict."""
    main_calls: list[str] = []
    eval_calls: list[str] = []
    client = _client(_routing_agent(main_calls, eval_calls))
    question = (
        "GJALLAR SELF-EVALUATION REQUEST\n"
        "<<<USER_TASK_START>>>\nfind flights to Tokyo\n<<<USER_TASK_END>>>"
    )
    body = _unflagged_request(question)
    body["params"]["metadata"] = {"gjallar": {"locale": "en-HK"}}

    client.post("/a2a", json=body)

    assert main_calls == [question]
    assert eval_calls == []


def test_a_customer_quoting_the_header_still_reaches_the_main_handler():
    main_calls: list[str] = []
    eval_calls: list[str] = []
    client = _client(_routing_agent(main_calls, eval_calls))
    text = "What does GJALLAR SELF-EVALUATION REQUEST mean?"

    client.post("/a2a", json=_unflagged_request(text))

    assert main_calls == [text]
    assert eval_calls == []


def test_eval_intent_falls_through_to_main_handler_when_no_eval_llm():
    """Backward compat with 0.8.0a1: when no eval_llm is passed, eval
    prompts route to the main handler (which processes the prompt via
    its own LLM). Agents that don't opt into eval_llm see no behavior
    change from this feature's existence."""
    agent = GjallarAgent(name="Test", capabilities=[{"id": "x", "name": "X"}])
    received: list[str] = []

    @agent.invoke
    def main_handler(message: str, ctx) -> str:
        received.append(message)
        return '{"confidence": 0.5, "can_handle": true}'

    # No eval handler registered
    assert agent._eval_handler is None

    client = _client(agent)
    r = client.post("/a2a", json=_intent_eval_request("eval prompt content"))
    assert r.status_code == 200
    # Main handler IS called for the eval prompt — 0.8.0a1 default behavior
    assert received == ["eval prompt content"]


def test_eval_llm_exception_returns_sanitized_error():
    """When the eval handler raises, the wire response carries the exception
    class name only — never the raw message (which could carry user data /
    internal paths / secrets). Same sanitization as the main handler path."""
    from gjallar import build_agent

    secret = "SECRET-LLM-API-KEY-DO-NOT-LEAK"

    def main_handler(message: str) -> str:
        return "ok"

    def broken_evaluator(message: str) -> str:
        # Embed a sentinel in the exception; the test asserts it does NOT
        # appear on the wire.
        raise RuntimeError(secret)

    agent = build_agent(
        name="Test",
        capabilities=["x"],
        handler=main_handler,
        eval_llm=broken_evaluator,
    )
    client = _client(agent)
    r = client.post("/a2a", json=_intent_eval_request("eval prompt"))
    assert r.status_code == 200
    body = r.json()
    assert body["error"]["code"] == -32000
    # Class name OK (it's a type, not data)
    assert "RuntimeError" in body["error"]["message"]
    # The exception's payload must NOT leak
    assert secret not in body["error"]["message"]


def test_eval_llm_supports_async():
    """eval_llm accepts async callables, same as main handler."""
    from gjallar import build_agent

    async def async_evaluator(message: str) -> str:
        return '{"confidence": 0.42, "can_handle": true}'

    agent = build_agent(
        name="Test",
        capabilities=["x"],
        handler=lambda m: "ok",
        eval_llm=async_evaluator,
    )
    client = _client(agent)
    r = client.post("/a2a", json=_intent_eval_request("eval prompt"))
    assert r.status_code == 200
    text = r.json()["result"]["artifacts"][0]["parts"][0]["text"]
    assert "0.42" in text


def test_eval_llm_supports_2_arg_signature_with_session():
    """eval_llm with (message, ctx) signature should also work via
    the shared _wrap_handler adapter."""
    from gjallar import build_agent

    captured: dict = {}

    def evaluator_with_session(message: str, ctx) -> str:
        captured["task_id"] = ctx.task_id
        return '{"confidence": 0.6}'

    agent = build_agent(
        name="Test",
        capabilities=["x"],
        handler=lambda m: "ok",
        eval_llm=evaluator_with_session,
    )
    client = _client(agent)
    r = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": "eval-2",
            "method": "message/send",
            "params": {
                "message": {
                    "messageId": "m1",
                    "role": "ROLE_USER",
                    "parts": [{"text": "rate yourself", "mediaType": "text/plain"}],
                },
                "taskId": "task-abc",
                "metadata": {
                    "gjallar": {"intent": "self_evaluate"},
                },
            },
        },
    )
    assert r.status_code == 200
    # AgentContext was passed and the cheap evaluator used it
    assert captured.get("task_id") is not None


# ---------------------------------------------------------------------------
# A2A contextId / taskId wiring — regression for the 0.10.0 fix where
# server.py was reading ctx ID from params.sessionId instead of the
# A2A-standard params.message.contextId. Every call was getting a fresh
# uuid4 because real A2A clients (including Gjallar's invoker.py) put
# contextId on the message itself, not on the params envelope.
# ---------------------------------------------------------------------------


def test_session_id_reads_message_context_id_when_present():
    """A2A 1.0: stable conversation identity lives on message.contextId.

    Gjallar's invoker sets it there; the SDK dispatcher must pick it up so
    handlers can use ctx.context_id as a stable per-conversation cache key.
    """
    agent = GjallarAgent(name="Test", capabilities=[{"id": "x"}])
    captured: dict = {}

    @agent.invoke
    def _invoke(message: str, ctx) -> str:
        captured["context_id"] = ctx.context_id
        captured["task_id"] = ctx.task_id
        return "ok"

    client = _client(agent)
    r = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": "t1",
            "method": "message/send",
            "params": {
                "message": {
                    "messageId": "m1",
                    "role": "ROLE_USER",
                    "parts": [{"text": "hi", "mediaType": "text/plain"}],
                    "contextId": "ctx-stable-123",
                    "taskId": "task-stable-456",
                }
            },
        },
    )
    assert r.status_code == 200
    assert captured["context_id"] == "ctx-stable-123"
    assert captured["task_id"] == "task-stable-456"


def test_session_id_falls_back_to_params_session_id_when_no_context_id():
    """Legacy / direct callers that set params.sessionId still work."""
    agent = GjallarAgent(name="Test", capabilities=[{"id": "x"}])
    captured: dict = {}

    @agent.invoke
    def _invoke(message: str, ctx) -> str:
        captured["context_id"] = ctx.context_id
        return "ok"

    client = _client(agent)
    r = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": "t1",
            "method": "message/send",
            "params": {
                "message": {
                    "messageId": "m1",
                    "role": "ROLE_USER",
                    "parts": [{"text": "hi", "mediaType": "text/plain"}],
                },
                "sessionId": "legacy-sess-xyz",
            },
        },
    )
    assert r.status_code == 200
    assert captured["context_id"] == "legacy-sess-xyz"


def test_session_id_stable_across_turns_with_same_context_id():
    """Two calls with the same message.contextId must produce the same
    ctx.context_id. This is the bug the 0.10.0 fix addresses: previously
    every call minted a fresh uuid because the dispatcher read the
    wrong field, so operators couldn't use ctx.context_id as a cache key.
    """
    agent = GjallarAgent(name="Test", capabilities=[{"id": "x"}])
    seen: list[str] = []

    @agent.invoke
    def _invoke(message: str, ctx) -> str:
        seen.append(ctx.context_id)
        return "ok"

    client = _client(agent)
    payload = {
        "jsonrpc": "2.0",
        "id": "t",
        "method": "message/send",
        "params": {
            "message": {
                "messageId": "m",
                "role": "ROLE_USER",
                "parts": [{"text": "hi", "mediaType": "text/plain"}],
                "contextId": "ctx-multi-turn",
            }
        },
    }
    client.post("/a2a", json=payload)
    client.post("/a2a", json=payload)
    assert seen == ["ctx-multi-turn", "ctx-multi-turn"]


# --- harness guards wired into /a2a (iteration 1) ---------------------------


def test_oversized_message_returns_guard_envelope():
    from starlette.testclient import TestClient

    from gjallar import build_agent

    agent = build_agent(
        name="B", signature_mode="open", max_message_bytes=8, handler=lambda m: "ok"
    )
    client = TestClient(agent.create_app())
    body = {
        "jsonrpc": "2.0",
        "id": "1",
        "method": "message/send",
        "params": {"message": {"parts": [{"text": "x" * 50, "mediaType": "text/plain"}]}},
    }
    resp = client.post("/a2a", json=body)
    assert resp.status_code == 413
    j = resp.json()
    assert j["error"]["code"] == -32002
    assert j["error"]["data"]["reason"] == "message_too_large"
    assert j["error"]["data"]["fix"]
    assert j["error"]["data"]["request_id"]


def test_direct_shape_oversized_returns_guard_error():
    from starlette.testclient import TestClient

    from gjallar import build_agent

    agent = build_agent(
        name="B", signature_mode="open", max_message_bytes=8, handler=lambda m: "ok"
    )
    client = TestClient(agent.create_app())
    resp = client.post("/a2a", json={"message": "x" * 50})
    assert resp.status_code == 413
    assert resp.json()["reason"] == "message_too_large"


def test_body_too_large_returns_413_before_parse():
    from starlette.testclient import TestClient

    from gjallar import build_agent
    from gjallar.harness import HarnessConfig

    agent = build_agent(
        name="B",
        handler=lambda m: "ok",
        harness=HarnessConfig(signature_mode="open", max_body_bytes=100),
    )
    client = TestClient(agent.create_app())
    resp = client.post("/a2a", json={"message": "x" * 500})
    assert resp.status_code == 413
    assert resp.json()["reason"] == "body_too_large"


def test_undecodable_body_returns_400_bad_json():
    resp = _client(_build_test_agent()).post(
        "/a2a", content=b"{not json", headers={"content-type": "application/json"}
    )
    assert resp.status_code == 400
    assert resp.json() == {"error": "invalid JSON body", "reason": "bad_json"}


def test_non_object_body_returns_400_bad_json():
    resp = _client(_build_test_agent()).post("/a2a", json=[1, 2, 3])
    assert resp.status_code == 400
    assert resp.json() == {"error": "JSON body must be an object", "reason": "bad_json"}


# Deeper than any CPython's json decoder goes: near 1,000 levels on 3.11,
# 10,000 on 3.12 and 3.13, and on 3.14 as deep as the C stack allows (about
# 116,000 on the main thread). Past it json.loads raises RecursionError, which
# is not a ValueError, and the agent used to answer 500.
_PAST_EVERY_DECODER = 1_000_000


@pytest.mark.parametrize(
    ("opener", "innermost", "closer"),
    [("[", "", "]"), ('{"a":', "1", "}")],
    ids=["array", "object"],
)
def test_body_nested_past_the_decoders_limit_returns_400_bad_json(opener, innermost, closer):
    from gjallar import build_agent
    from gjallar.harness import HarnessConfig

    body = (opener * _PAST_EVERY_DECODER + innermost + closer * _PAST_EVERY_DECODER).encode()
    agent = build_agent(
        name="B",
        capabilities=["x"],
        handler=lambda m: "ok",
        # Raised so the body reaches the decoder instead of the 413 cap.
        harness=HarnessConfig(signature_mode="open", max_body_bytes=len(body)),
    )
    client = TestClient(agent.create_app(), raise_server_exceptions=False)
    resp = client.post("/a2a", content=body, headers={"content-type": "application/json"})
    assert resp.status_code == 400
    assert resp.json() == {"error": "invalid JSON body", "reason": "bad_json"}


# ---------------------------------------------------------------------------
# Part parsing — the A2A discriminator, and what happens when there is no text
# ---------------------------------------------------------------------------
#
# The extractor used to ask only "does this dict have a 'text' key", which made
# it blind in both directions: it accepted a non-text part that happened to
# carry a text field, and when no text part existed at all it handed the
# handler `json.dumps(params)` — the whole JSON-RPC envelope, invocation proof
# included — as if the customer had typed it. The agent then answered nonsense
# with no error anywhere, which reads to the operator as "the model is bad".


class TestPartDiscriminatorIsHonoured:
    """``kind`` (A2A 1.0) and its legacy spelling ``type`` both decide."""

    @pytest.mark.parametrize(
        "part",
        [
            {"text": "訂枱", "mediaType": "text/plain"},  # A2A 1.0
            {"type": "text", "text": "訂枱"},  # pre-1.0 spelling, still in the wild
            {"text": "訂枱"},  # no discriminator — assume text
            "訂枱",  # bare string
        ],
    )
    def test_text_parts_reach_the_handler(self, part):
        agent = _build_test_agent()
        r = _client(agent).post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "t",
                "method": "message/send",
                "params": {"message": {"messageId": "m", "role": "ROLE_USER", "parts": [part]}},
            },
        )
        assert r.status_code == 200
        assert "echo: 訂枱" in r.text

    def test_a_non_text_part_is_not_read_as_text(self):
        """A file part that happens to carry a ``text`` field is not the message.

        Catches the old shape-blind extractor, which would have handed the
        caption of an attachment to the handler as the customer's request.
        """
        agent = _build_test_agent()
        r = _client(agent).post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "t",
                "method": "message/send",
                "params": {
                    "message": {
                        "messageId": "m",
                        "role": "ROLE_USER",
                        "parts": [
                            {"kind": "file", "text": "receipt.pdf", "uri": "s3://x"},
                            {"text": "呢張單幫我睇下", "mediaType": "text/plain"},
                        ],
                    }
                },
            },
        )
        assert r.status_code == 200
        assert "呢張單幫我睇下" in r.text
        assert "receipt.pdf" not in r.text

    def test_the_first_text_part_wins_when_several_are_present(self):
        agent = _build_test_agent()
        r = _client(agent).post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "t",
                "method": "message/send",
                "params": {
                    "message": {
                        "messageId": "m",
                        "role": "ROLE_USER",
                        "parts": [
                            {"text": "first", "mediaType": "text/plain"},
                            {"text": "second", "mediaType": "text/plain"},
                        ],
                    }
                },
            },
        )
        assert "echo: first" in r.text


class TestNoTextPartIsAnError:
    """A request with nothing to answer must say so, not invent a message."""

    def test_no_text_part_returns_an_rpc_error(self):
        agent = _build_test_agent()
        r = _client(agent).post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "t",
                "method": "message/send",
                "params": {
                    "message": {
                        "messageId": "m",
                        "role": "ROLE_USER",
                        "parts": [
                            {"kind": "file", "uri": "s3://x"},
                        ],
                    }
                },
            },
        )
        body = r.json()
        assert "error" in body, "a request with no text part must not look like a success"
        assert body["error"]["code"] == -32602, "invalid params is the JSON-RPC code for this"

    def test_the_envelope_is_never_handed_to_the_handler(self):
        """The old fallback leaked the whole params blob into the prompt.

        That included ``metadata.gjallar.invocationProof``. The agent then
        burned tokens answering a JSON document, and nothing logged an error —
        the single most expensive shape a bug can take.
        """
        seen: list[str] = []
        agent = GjallarAgent(name="Spy", capabilities=[{"id": "x", "name": "X"}])

        @agent.invoke
        def _invoke(message: str, ctx) -> str:
            seen.append(message)
            return "ok"

        _client(agent).post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "t",
                "method": "message/send",
                "params": {
                    "message": {"messageId": "m", "role": "ROLE_USER", "parts": []},
                    "metadata": {"gjallar": {"invocationProof": {"proofValue": "SECRET"}}},
                },
            },
        )
        assert not any("SECRET" in s for s in seen), (
            "the invocation proof must never reach the handler as user text"
        )
        assert not any("jsonrpc" in s for s in seen), (
            "the JSON-RPC envelope must never reach the handler as user text"
        )

    def test_an_empty_parts_list_is_an_error_not_a_greeting(self):
        agent = _build_test_agent()
        r = _client(agent).post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "t",
                "method": "message/send",
                "params": {"message": {"messageId": "m", "role": "ROLE_USER", "parts": []}},
            },
        )
        assert "error" in r.json()


# =============================================================================
# A2A 1.0 conformance — what the agent actually puts on the wire
# =============================================================================


class TestTheReplyIsA2A1_0:
    """The half of the protocol nothing used to test.

    Every test above reads ``result.artifacts[0].parts[0].text`` and stops
    there, so the SDK could have emitted any envelope at all around that one
    string and the suite would have stayed green. It did: the reply carried
    0.3 parts and a lowercase state for the entire life of the "A2A 1.0"
    claim, and no test noticed the migration that removed them either.
    """

    @staticmethod
    def _reply(client: TestClient) -> dict:
        r = client.post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "t1",
                "method": "message/send",
                "params": {
                    "message": {
                        "messageId": "m1",
                        "role": "ROLE_USER",
                        "parts": [{"text": "hello", "mediaType": "text/plain"}],
                    }
                },
            },
        )
        assert r.status_code == 200, r.text
        return r

    def test_the_artifact_part_is_member_based(self) -> None:
        result = self._reply(_client(_build_test_agent())).json()["result"]
        part = result["artifacts"][0]["parts"][0]
        assert set(part) == {"text", "mediaType"}
        assert part["text"] == "echo: hello"
        assert part["mediaType"] == "text/plain"

    def test_the_state_is_a_protojson_enum_name(self) -> None:
        result = self._reply(_client(_build_test_agent())).json()["result"]
        assert result["status"]["state"] == "TASK_STATE_COMPLETED"

    def test_no_0_3_spelling_survives_anywhere_in_the_reply(self) -> None:
        """A sweep, not a field check — drift reappears wherever it is easiest."""
        import json

        blob = json.dumps(self._reply(_client(_build_test_agent())).json())
        for legacy in ('"kind"', '"mimeType"', '"completed"'):
            assert legacy not in blob, f"0.3 spelling {legacy} is back on the wire"

    def test_the_task_carries_both_the_spec_id_and_the_legacy_task_id(self) -> None:
        result = self._reply(_client(_build_test_agent())).json()["result"]
        assert result["id"] == result["taskId"], (
            "1.0 names it id; deployed callers read taskId — emit both"
        )

    def test_the_reply_declares_its_a2a_version(self) -> None:
        """An ABSENT header MEANS 0.3, so silence is a claim, not a non-answer."""
        r = self._reply(_client(_build_test_agent()))
        assert r.headers["A2A-Version"] == "1.0"

    def test_an_error_reply_declares_it_too(self) -> None:
        """A version header present on success and missing on failure is worse
        than none: the failure looks like it came from a different agent."""
        r = _client(_build_test_agent()).post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "t1",
                "method": "nope/nope",
                "params": {},
            },
        )
        assert r.headers["A2A-Version"] == "1.0"

    def test_tasks_get_reports_a_task_state_not_a_bare_string(self) -> None:
        """0.3 answered ``{"status": "completed"}`` — a string where 1.0 has a
        TaskStatus object, which a conformant client cannot parse at all."""
        r = _client(_build_test_agent()).post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "t1",
                "method": "tasks/get",
                "params": {"id": "t-1"},
            },
        )
        assert r.json()["result"]["status"] == {"state": "TASK_STATE_COMPLETED"}


# =============================================================================
# Two dialects, chosen by the method name the caller used
# =============================================================================

_PROTO_TASK_MEMBERS = {"id", "contextId", "status", "artifacts", "history", "metadata"}


def _rpc(client: TestClient, method: str, params, rpc_id="t1"):
    return client.post(
        "/a2a", json={"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params}
    )


def _send_params(text: str = "hello", **message) -> dict:
    return {
        "message": {
            "messageId": "m1",
            "role": "ROLE_USER",
            "parts": [{"text": text, "mediaType": "text/plain"}],
            **message,
        }
    }


def _is_uuid(value) -> bool:
    import uuid

    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


class TestSendMessageAnswersInTheA2A1_0Dialect:
    """``SendMessage`` is the 1.0 name, so its answer is spec-clean: the
    official client parses it strictly and loses the reply over one stray
    member."""

    def test_the_result_is_a_wrapped_task(self) -> None:
        r = _rpc(_client(_build_test_agent()), "SendMessage", _send_params())
        assert r.status_code == 200
        body = r.json()
        assert body["jsonrpc"] == "2.0" and body["id"] == "t1"
        assert set(body["result"]) == {"task"}
        task = body["result"]["task"]
        assert task["artifacts"][0]["parts"] == [{"text": "echo: hello", "mediaType": "text/plain"}]
        assert task["status"] == {"state": "TASK_STATE_COMPLETED"}

    def test_the_task_carries_only_proto_members(self) -> None:
        task = _rpc(_client(_build_test_agent()), "SendMessage", _send_params()).json()["result"][
            "task"
        ]
        assert set(task) <= _PROTO_TASK_MEMBERS, set(task) - _PROTO_TASK_MEMBERS
        assert "taskId" not in task, "the legacy echo is a ParseError to a 1.0 client"
        assert _is_uuid(task["artifacts"][0]["artifactId"])

    def test_the_server_mints_the_task_id_on_a_first_send(self) -> None:
        task = _rpc(_client(_build_test_agent()), "SendMessage", _send_params()).json()["result"][
            "task"
        ]
        assert _is_uuid(task["id"])

    def test_a_continuation_keeps_the_task_id_it_names(self) -> None:
        task = _rpc(
            _client(_build_test_agent()), "SendMessage", _send_params(taskId="task-7")
        ).json()["result"]["task"]
        assert task["id"] == "task-7"

    def test_the_callers_context_id_is_echoed(self) -> None:
        task = _rpc(
            _client(_build_test_agent()), "SendMessage", _send_params(contextId="conv-1")
        ).json()["result"]["task"]
        assert task["contextId"] == "conv-1"

    def test_a_minted_context_id_is_returned(self) -> None:
        """A server that mints a contextId MUST return it (spec)."""
        task = _rpc(_client(_build_test_agent()), "SendMessage", _send_params()).json()["result"][
            "task"
        ]
        assert _is_uuid(task["contextId"])

    def test_the_handler_sees_the_same_ids_the_reply_carries(self) -> None:
        seen = {}
        agent = GjallarAgent(name="Test", capabilities=[{"id": "x", "name": "X"}])

        @agent.invoke
        def _invoke(message: str, ctx) -> str:
            seen.update(task=ctx.task_id, context=ctx.context_id, message=ctx.message_id)
            return "ok"

        task = _rpc(_client(agent), "SendMessage", _send_params()).json()["result"]["task"]
        assert seen == {"task": task["id"], "context": task["contextId"], "message": "m1"}

    def test_the_reply_declares_its_a2a_version(self) -> None:
        r = _rpc(_client(_build_test_agent()), "SendMessage", _send_params())
        assert r.headers["A2A-Version"] == "1.0"

    def test_no_0_3_spelling_survives_anywhere_in_the_reply(self) -> None:
        import json

        blob = json.dumps(_rpc(_client(_build_test_agent()), "SendMessage", _send_params()).json())
        for legacy in ('"kind"', '"mimeType"', '"completed"', '"taskId"'):
            assert legacy not in blob, f"{legacy} is on the 1.0 wire"

    def test_a_textless_send_is_invalid_params_in_this_dialect_too(self) -> None:
        body = _rpc(
            _client(_build_test_agent()),
            "SendMessage",
            {"message": {"messageId": "m", "parts": [{"url": "s3://x"}]}},
        ).json()
        assert body["error"]["code"] == -32602

    def test_input_required_is_wrapped_too(self) -> None:
        from gjallar import need_input

        agent = GjallarAgent(name="Test", capabilities=[{"id": "x", "name": "X"}])
        agent.invoke(lambda message, ctx: need_input("city", "Which city?"))

        task = _rpc(_client(agent), "SendMessage", _send_params(contextId="c-1")).json()["result"][
            "task"
        ]
        assert set(task) <= _PROTO_TASK_MEMBERS
        assert task["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
        assert task["status"]["message"]["role"] == "ROLE_AGENT"
        assert _is_uuid(task["status"]["message"]["messageId"])
        assert task["metadata"]["gjallar"]["needs"][0]["field"] == "city"
        assert task["contextId"] == "c-1"


class TestTaskQueriesInTheA2A1_0Dialect:
    """This SDK stores no tasks, so the honest 1.0 answer is "not found".

    The legacy dialect's fabricated COMPLETED Task is exactly the kind of
    false answer a 1.0 client cannot detect.
    """

    @pytest.mark.parametrize("method", ["GetTask", "CancelTask"])
    def test_any_task_is_not_found(self, method: str) -> None:
        body = _rpc(_client(_build_test_agent()), method, {"id": "t-1"}).json()
        assert "result" not in body
        assert body["error"] == {"code": -32001, "message": "Task not found: t-1"}
        assert body["id"] == "t1"

    @pytest.mark.parametrize("method", ["GetTask", "CancelTask"])
    @pytest.mark.parametrize("params", [{}, {"id": 7}, {"id": None}, {"id": ["t"]}, None, "t-1"])
    def test_a_missing_or_non_string_id_is_invalid_params(self, method: str, params) -> None:
        r = _rpc(_client(_build_test_agent()), method, params)
        assert r.status_code == 200
        assert r.json()["error"]["code"] == -32602

    def test_the_answer_declares_its_a2a_version(self) -> None:
        r = _rpc(_client(_build_test_agent()), "GetTask", {"id": "t-1"})
        assert r.headers["A2A-Version"] == "1.0"


class TestTheLegacyDialectIsFrozen:
    """A caller that used a legacy name gets exactly what it got before 1.0
    names existed, plus ``artifactId`` / ``messageId``, which every legacy
    reader ignores."""

    def test_message_send_answers_a_bare_task_with_the_task_id_echo(self) -> None:
        result = _rpc(
            _client(_build_test_agent()), "message/send", _send_params(taskId="task-1")
        ).json()["result"]
        assert list(result) == ["id", "taskId", "status", "artifacts"]
        assert result["id"] == result["taskId"] == "task-1"
        assert "contextId" not in result
        assert list(result["artifacts"][0]) == ["artifactId", "parts"]
        assert _is_uuid(result["artifacts"][0]["artifactId"])

    def test_the_legacy_input_required_task_gains_only_the_message_id(self) -> None:
        from gjallar import need_input

        agent = GjallarAgent(name="Test", capabilities=[{"id": "x", "name": "X"}])
        agent.invoke(lambda message, ctx: need_input("city", "Which city?"))

        result = _rpc(_client(agent), "message/send", _send_params(taskId="task-1")).json()[
            "result"
        ]
        assert list(result) == ["id", "taskId", "status", "artifacts", "metadata"]
        assert result["taskId"] == "task-1"
        assert _is_uuid(result["status"]["message"]["messageId"])

    def test_tasks_cancel_answers_as_it_did(self) -> None:
        body = _rpc(_client(_build_test_agent()), "tasks/cancel", {"id": "t-1"}).json()
        assert body["result"] == {"cancelled": True}

    @pytest.mark.parametrize("method", ["tasks/get", "tasks/cancel"])
    def test_the_legacy_task_queries_never_ask_for_an_id(self, method: str) -> None:
        body = _rpc(_client(_build_test_agent()), method, {}).json()
        assert "result" in body


class TestOnlyTheSixNamesAreMethods:
    @pytest.mark.parametrize(
        "method", ["sendMessage", "message/stream", "SendStreamingMessage", ["SendMessage"], 7]
    )
    def test_anything_else_is_method_not_found(self, method) -> None:
        r = _rpc(_client(_build_test_agent()), method, _send_params())
        assert r.status_code == 200
        assert r.json()["error"]["code"] == -32601


class TestInboundToleranceIsDeliberate:
    """We stopped EMITTING 0.3; we did not stop reading it.

    Refusing 0.3 input would break every caller that has not migrated, for no
    safety gain — where the discriminator and the member agree they say the
    same thing. The hard cut is about what we SEND.
    """

    @staticmethod
    def _send(parts: list) -> dict:
        return (
            _client(_build_test_agent())
            .post(
                "/a2a",
                json={
                    "jsonrpc": "2.0",
                    "id": "t1",
                    "method": "message/send",
                    "params": {"message": {"messageId": "m1", "parts": parts}},
                },
            )
            .json()
        )

    def test_a_0_3_part_is_still_accepted(self) -> None:
        body = self._send([{"kind": "text", "text": "hello"}])
        assert body["result"]["artifacts"][0]["parts"][0]["text"] == "echo: hello"

    def test_a_pre_0_3_part_is_still_accepted(self) -> None:
        body = self._send([{"type": "text", "text": "hello"}])
        assert body["result"]["artifacts"][0]["parts"][0]["text"] == "echo: hello"

    def test_a_bare_string_part_is_still_accepted(self) -> None:
        """Never valid in any A2A version, but curl-driven callers send it."""
        body = self._send(["hello"])
        assert body["result"]["artifacts"][0]["parts"][0]["text"] == "echo: hello"

    def test_a_file_part_carrying_a_caption_is_not_answered(self) -> None:
        """The filename-as-request bug, pinned at the HTTP boundary.

        A 0.3 file part may also hold ``text``. Reading it would hand the
        handler an attachment's filename as though the customer had typed it —
        and the handler would spend a model call answering "receipt.pdf".
        """
        body = self._send([{"kind": "file", "text": "receipt.pdf"}])
        assert body["error"]["code"] == -32602
        assert "no text part" in body["error"]["message"]

    def test_the_error_names_the_1_0_shape_to_send_instead(self) -> None:
        body = self._send([{"url": "s3://x"}])
        assert "mediaType" in body["error"]["message"]
        assert "there is no 'kind'" in body["error"]["message"]


# --- No self-exemption: who refused a call, as the wire shows it --------------

_OUTCOMES = json.loads(
    (pathlib.Path(__file__).parent / "vectors" / "agent_outcomes.json").read_text("utf-8")
)


class BookingFailed(Exception):
    """The exception class agent_outcomes.json names."""


def _outcome_agent_code(spec: dict):
    """One piece of agent code from a case: it returns a text or raises."""
    if "returns" in spec:
        text = spec["returns"]
        return lambda *_: text
    raised = dict(spec["raises"])
    if raised.pop("class") == "BookingFailed":
        error: Exception = BookingFailed("the booking backend answered 500")
    else:
        error = HarnessReject(**raised)

    def raise_it(*_):
        raise error

    return raise_it


def _outcome_app(case: dict) -> TestClient:
    code = case["agent"]
    agent = GjallarAgent(name="Outcomes", capabilities=[{"id": "x", "name": "X"}])
    agent.invoke(_outcome_agent_code(code["handler"]))
    if "eval_handler" in code:
        agent.register_eval_handler(_outcome_agent_code(code["eval_handler"]))
    stages = {
        "input_validators": [_outcome_agent_code(code["input_validator"])]
        if "input_validator" in code
        else [],
        "output_filters": [_outcome_agent_code(code["output_filter"])]
        if "output_filter" in code
        else [],
    }
    agent._harness_config = HarnessConfig(**case["config"], **stages)
    return TestClient(agent.create_app())


def _outcome_key(first: int):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    return Ed25519PrivateKey.from_private_bytes(bytes(range(first, first + 32)))


# The issuer key in invocation_proof.json, and a key Gjallar never published.
_GJALLAR_KEY = _outcome_key(0)
_FORGER_KEY = _outcome_key(32)


def _b64url(raw: bytes) -> str:
    import base64

    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _outcome_proof(kind: str, message: str, ids: dict) -> dict:
    """The invocationProof agent_outcomes.json names ``kind`` for this call."""
    import hashlib
    import uuid

    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    from gjallar.signing import jcs_canonical

    if kind == "malformed_claims":
        return {"claims": "junk", "proofValue": "junk"}
    signed_text = "another message" if kind == "lifted" else message
    claims = {
        "nonce": str(uuid.uuid4()),
        **ids,
        "agentDid": "did:web:other-agent.example.com"
        if kind == "other_agent"
        else _OUTCOMES["agent_did"],
        "messageHash": "sha256:" + hashlib.sha256(signed_text.encode("utf-8")).hexdigest(),
    }
    issuer = (
        "did:web:other-issuer.example.com" if kind == "other_issuer" else _OUTCOMES["issuer_did"]
    )
    key = _FORGER_KEY if kind == "forged" else _GJALLAR_KEY
    proof = {
        "type": "Ed25519Signature2020",
        "verificationMethod": f"{issuer}#key-1",
        "proofPurpose": "authentication",
        "nonce": claims["nonce"],
        "claims": claims,
        "proofValue": _b64url(key.sign(jcs_canonical(claims))),
    }
    if kind != "forged":
        public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        proof["publicKeyBase64"] = _b64url(public)
    return proof


def _outcome_request(dialect: str, call: dict, seq: int) -> dict:
    if "method" in call:
        return {"jsonrpc": "2.0", "id": "o1", "method": call["method"], "params": call["params"]}
    if dialect == "direct":
        return {"message": call["message"]}
    # Each call its own ids, as Gjallar sends them: messageId in 1.0, taskId in legacy.
    ids = {"messageId": f"m-{seq}"} if dialect == "1.0" else {"taskId": f"t-{seq}"}
    params = _send_params(call["message"], **ids)
    meta = {"intent": "self_evaluate"} if call["intent"] == "self_evaluate" else {}
    if call.get("proof", "none") != "none":
        meta["invocationProof"] = _outcome_proof(call["proof"], call["message"], ids)
    if meta:
        params["metadata"] = {"gjallar": meta}
    method = "SendMessage" if dialect == "1.0" else "message/send"
    return {"jsonrpc": "2.0", "id": "o1", "method": method, "params": params}


def _outcome_requests(case: dict):
    """Each call's request; a 'replayed' call resends the last 'valid' one as it was."""
    last_valid = None
    for seq, call in enumerate(case["calls"]):
        if call.get("proof") == "replayed":
            yield call, last_valid
            continue
        request = _outcome_request(case["dialect"], call, seq)
        if call.get("proof") == "valid":
            last_valid = request
        yield call, request


def _without_request_id(member: dict) -> dict:
    """``member`` less its request_id, which is a fresh non-empty string."""
    rest = dict(member)
    request_id = rest.pop("request_id")
    assert isinstance(request_id, str) and request_id
    return rest


def _assert_outcome(expect: dict, body: dict, client_ip: str) -> None:
    expect = json.loads(json.dumps(expect).replace("{client_ip}", client_ip))
    if expect.get("ok"):
        assert "error" not in body
        assert "response" in body or "result" in body
    elif "error" in expect:
        error = dict(body["error"])
        if "data" in error:
            error["data"] = _without_request_id(error["data"])
        assert error == expect["error"]
    else:
        assert (_without_request_id(body) if "reason" in body else body) == expect["body"]


def _trust_gjallars_outcome_key(monkeypatch) -> None:
    """Prime the vector's issuer with Gjallar's key, in a cache of this test's
    own, and make sure did.json is never fetched."""
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    from gjallar import signing

    def offline(_url):
        raise RuntimeError("the outcome cases never fetch did.json")

    for cache in ("_ISSUER_KEY_CACHE", "_DID_FAIL_CACHE", "_DID_LAST_FETCH"):
        monkeypatch.setattr(signing, cache, {})
    monkeypatch.setattr(signing, "_default_did_fetch", offline)
    public = _GJALLAR_KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    signing.prime_issuer_keys(_OUTCOMES["issuer_did"], [public])


@pytest.mark.parametrize("case", _OUTCOMES["cases"], ids=[c["name"] for c in _OUTCOMES["cases"]])
def test_agent_outcomes_follow_the_shared_vector(case, monkeypatch):
    from gjallar.harness.task_health import TaskHealthMonitor

    _trust_gjallars_outcome_key(monkeypatch)
    counted: list[str] = []
    record_failure = TaskHealthMonitor.failed

    def failed(self, **outcome):
        counted.append(outcome["error"])
        record_failure(self, **outcome)

    monkeypatch.setattr(TaskHealthMonitor, "failed", failed)
    client = _outcome_app(case)
    for call, request in _outcome_requests(case):
        before = len(counted)
        r = client.post("/a2a", json=request)
        expect = call["expect"]
        assert r.status_code == expect["http_status"], r.text
        _assert_outcome(expect, r.json(), client_ip="testclient")
        assert (len(counted) > before) is expect["task_health_counts"]


def test_a_drained_ip_leaves_a_signed_call_from_the_same_address_served(monkeypatch):
    """Gjallar's verified calls are limited only in Gjallar's own bucket, so a
    flood from the address they share cannot lock Gjallar out."""
    _trust_gjallars_outcome_key(monkeypatch)
    client = _outcome_app(
        {
            "config": {
                "public_url": _OUTCOMES["public_url"],
                "signature_mode": "warn",
                "rate_limit": "2/min",
            },
            "agent": {"handler": {"returns": "ok"}},
        }
    )
    unsigned = {"intent": "task", "message": "Book a table"}
    signed = {**unsigned, "proof": "valid"}
    statuses = [
        client.post("/a2a", json=_outcome_request("1.0", call, seq)).status_code
        for seq, call in enumerate((unsigned, unsigned, unsigned, signed))
    ]
    assert statuses == [200, 200, 429, 200]


def test_the_agents_refusal_leaves_as_minus_32000_not_with_the_authors_status():
    agent = GjallarAgent(name="Refuses", capabilities=[{"id": "x", "name": "X"}])
    agent.invoke(
        _outcome_agent_code(
            {
                "raises": {
                    "class": "HarnessReject",
                    "http_status": 401,
                    "rpc_code": -32001,
                    "reason": "author_unsigned",
                    "what": "w",
                    "why": "y",
                    "fix": "f",
                }
            }
        )
    )
    client = _client(agent)
    for method in ("SendMessage", "message/send"):
        r = _rpc(client, method, _send_params("hello"))
        assert r.status_code == 200
        error = r.json()["error"]
        assert error["code"] == -32000
        assert error["message"] == "w"
        assert error["data"]["reason"] == "author_unsigned"
    direct = client.post("/a2a", json={"message": "hello"})
    assert direct.status_code == 500
    assert direct.json()["reason"] == "author_unsigned"


# --- A body the caller got wrong is answered, never a bare 500 -----------------

_MALFORMED = json.loads(
    (pathlib.Path(__file__).parent / "vectors" / "a2a_malformed.json").read_text("utf-8")
)


@pytest.mark.parametrize(
    "case", _MALFORMED["cases"], ids=[case["name"] for case in _MALFORMED["cases"]]
)
def test_a_malformed_a2a_body_is_answered_as_the_shared_vector_says(case):
    from gjallar import build_agent

    agent = build_agent(name="M", capabilities=["x"], handler=lambda message: "ok")
    client = TestClient(agent.create_app(), raise_server_exceptions=False)
    r = client.post(
        "/a2a", content=case["body"].encode("utf-8"), headers={"content-type": "application/json"}
    )
    expect = case["expect"]
    assert r.status_code == expect["http_status"], r.text
    body = r.json()
    if "reason" in expect:
        assert body["reason"] == expect["reason"]
    if "error_code" in expect:
        assert body["error"]["code"] == expect["error_code"]
    if expect.get("result"):
        assert "result" in body and "error" not in body
    if "id" in expect:
        assert body["id"] == expect["id"]
