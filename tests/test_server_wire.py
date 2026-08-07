"""Tests for the SDK's HTTP wire layer — the /a2a JSON-RPC dispatcher.

As of 0.8.0, the dispatcher routes ONE method (``message/send``) plus
A2A standard ``tasks/get`` / ``tasks/cancel`` helpers. The previously-
optional ``agenthub/self_evaluate`` method was removed — Gjallar now
sends eval prompts through ``message/send`` with a structured prompt +
JSON format spec embedded in the message text.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from gjallar import GjallarAgent


def _build_test_agent() -> GjallarAgent:
    """Build a minimal GjallarAgent with an invoke handler for wire tests."""
    agent = GjallarAgent(name="Test", capabilities=[{"id": "x", "name": "X"}])

    @agent.invoke
    def _invoke(message: str, session) -> str:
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
                    "role": "user",
                    "parts": [{"kind": "text", "text": "hello"}],
                    "kind": "message",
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
    def _invoke(message: str, session) -> str:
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
                    "role": "user",
                    "parts": [{"kind": "text", "text": eval_prompt}],
                    "kind": "message",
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
    pytest.param("post", "/gjallar/signal",   {"task_id": "t"},                          id="signal"),
    pytest.param("post", "/gjallar/evaluate", {"task_id": "t", "message": "hi"},         id="evaluate"),
    pytest.param("get",  "/gjallar/health",   None,                                      id="gjallar_health"),
    pytest.param("get",  "/health",            None,                                      id="bare_health"),
    pytest.param("post", "/gjallar/report",   {"task_id": "t", "outcome": "success"},    id="report"),
]


@pytest.mark.parametrize(("method", "path", "body"), _LEGACY_ROUTES_404)
def test_legacy_route_returns_404(method: str, path: str, body):
    agent = _build_test_agent()
    client = _client(agent)
    if method == "get":
        r = client.get(path)
    else:
        r = client.post(path, json=body or {})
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
                "role": "user",
                "parts": [{"kind": "text", "text": text}],
                "kind": "message",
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


def test_regular_messages_always_route_to_main_handler_even_when_eval_llm_registered():
    """eval_llm must not interfere with regular task invocations.
    Only messages flagged with metadata.gjallar.intent=self_evaluate get
    the cheap-path treatment."""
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
                    "role": "user",
                    "parts": [{"kind": "text", "text": "what's on the menu?"}],
                    "kind": "message",
                },
            },
        },
    )
    assert r.status_code == 200
    assert main_calls == ["what's on the menu?"]
    assert cheap_path_calls == []  # cheap evaluator must NOT be touched
    text = r.json()["result"]["artifacts"][0]["parts"][0]["text"]
    assert text == "real response"


def test_eval_intent_falls_through_to_main_handler_when_no_eval_llm():
    """Backward compat with 0.8.0a1: when no eval_llm is passed, eval
    prompts route to the main handler (which processes the prompt via
    its own LLM). Agents that don't opt into eval_llm see no behavior
    change from this feature's existence."""
    agent = GjallarAgent(name="Test", capabilities=[{"id": "x", "name": "X"}])
    received: list[str] = []

    @agent.invoke
    def main_handler(message: str, session) -> str:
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
    """eval_llm with (message, session) signature should also work via
    the shared _wrap_handler adapter."""
    from gjallar import build_agent

    captured: dict = {}

    def evaluator_with_session(message: str, session) -> str:
        captured["task_id"] = session.task_id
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
                    "role": "user",
                    "parts": [{"kind": "text", "text": "rate yourself"}],
                    "kind": "message",
                },
                "taskId": "task-abc",
                "metadata": {
                    "gjallar": {"intent": "self_evaluate"},
                },
            },
        },
    )
    assert r.status_code == 200
    # Session was passed and the cheap evaluator used it
    assert captured.get("task_id") is not None


# ---------------------------------------------------------------------------
# A2A contextId / taskId wiring — regression for the 0.10.0 fix where
# server.py was reading session ID from params.sessionId instead of the
# A2A-standard params.message.contextId. Every call was getting a fresh
# uuid4 because real A2A clients (including Gjallar's invoker.py) put
# contextId on the message itself, not on the params envelope.
# ---------------------------------------------------------------------------


def test_session_id_reads_message_context_id_when_present():
    """A2A 1.0: stable conversation identity lives on message.contextId.

    Gjallar's invoker sets it there; the SDK dispatcher must pick it up so
    handlers can use session.id as a stable per-conversation cache key.
    """
    agent = GjallarAgent(name="Test", capabilities=[{"id": "x"}])
    captured: dict = {}

    @agent.invoke
    def _invoke(message: str, session) -> str:
        captured["session_id"] = session.id
        captured["task_id"] = session.task_id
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
                    "role": "user",
                    "parts": [{"kind": "text", "text": "hi"}],
                    "contextId": "ctx-stable-123",
                    "taskId": "task-stable-456",
                    "kind": "message",
                }
            },
        },
    )
    assert r.status_code == 200
    assert captured["session_id"] == "ctx-stable-123"
    assert captured["task_id"] == "task-stable-456"


def test_session_id_falls_back_to_params_session_id_when_no_context_id():
    """Legacy / direct callers that set params.sessionId still work."""
    agent = GjallarAgent(name="Test", capabilities=[{"id": "x"}])
    captured: dict = {}

    @agent.invoke
    def _invoke(message: str, session) -> str:
        captured["session_id"] = session.id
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
                    "role": "user",
                    "parts": [{"kind": "text", "text": "hi"}],
                    "kind": "message",
                },
                "sessionId": "legacy-sess-xyz",
            },
        },
    )
    assert r.status_code == 200
    assert captured["session_id"] == "legacy-sess-xyz"


def test_session_id_stable_across_turns_with_same_context_id():
    """Two calls with the same message.contextId must produce the same
    session.id. This is the bug the 0.10.0 fix addresses: previously
    every call minted a fresh uuid because the dispatcher read the
    wrong field, so operators couldn't use session.id as a cache key.
    """
    agent = GjallarAgent(name="Test", capabilities=[{"id": "x"}])
    seen: list[str] = []

    @agent.invoke
    def _invoke(message: str, session) -> str:
        seen.append(session.id)
        return "ok"

    client = _client(agent)
    payload = {
        "jsonrpc": "2.0",
        "id": "t",
        "method": "message/send",
        "params": {
            "message": {
                "messageId": "m",
                "role": "user",
                "parts": [{"kind": "text", "text": "hi"}],
                "contextId": "ctx-multi-turn",
                "kind": "message",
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

    agent = build_agent(name="B", signature_mode="open", max_message_bytes=8,
                        handler=lambda m: "ok")
    client = TestClient(agent.create_app())
    body = {"jsonrpc": "2.0", "id": "1", "method": "message/send",
            "params": {"message": {"parts": [{"kind": "text", "text": "x" * 50}]}}}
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

    agent = build_agent(name="B", signature_mode="open", max_message_bytes=8,
                        handler=lambda m: "ok")
    client = TestClient(agent.create_app())
    resp = client.post("/a2a", json={"message": "x" * 50})
    assert resp.status_code == 413
    assert resp.json()["reason"] == "message_too_large"


def test_body_too_large_returns_413_before_parse():
    from starlette.testclient import TestClient

    from gjallar import build_agent
    from gjallar.harness import HarnessConfig

    agent = build_agent(name="B", handler=lambda m: "ok",
                        harness=HarnessConfig(signature_mode="open", max_body_bytes=100))
    client = TestClient(agent.create_app())
    resp = client.post("/a2a", json={"message": "x" * 500})
    assert resp.status_code == 413
    assert resp.json()["reason"] == "body_too_large"
