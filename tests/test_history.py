"""Tests for the conversation-history pull module (0.11.0).

Covers the pure ``history.fetch`` contract (ContextVar gating, request shape,
error mapping) and the server.py wiring that populates the ContextVar from
``metadata.gjallar.callback`` for the duration of a handler call.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from gjallar import AgentContext, HarnessConfig, build_agent, history
from gjallar.history import Callback, _reset_callback, _set_callback


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self) -> dict:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


# ---------------------------------------------------------------------------
# fetch() ContextVar gating
# ---------------------------------------------------------------------------


def test_fetch_outside_handler_raises():
    """No active callback → fetch() refuses with a clear RuntimeError."""
    assert history.callback_available() is False
    with pytest.raises(RuntimeError, match="inside an invoke handler"):
        history.fetch()


def test_callback_available_reflects_contextvar():
    token = _set_callback(Callback(url="http://x/history", token="t"))
    try:
        assert history.callback_available() is True
    finally:
        _reset_callback(token)
    assert history.callback_available() is False


# ---------------------------------------------------------------------------
# fetch() request shape + response parsing
# ---------------------------------------------------------------------------


def test_fetch_posts_token_and_parses(monkeypatch):
    captured = {}

    def fake_post(url, headers=None, json=None, timeout=None):  # noqa: A002
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        return _FakeResponse(
            200,
            {
                "context_id": "conv-1",
                "messages": [
                    {
                        "message_id": "m1",
                        "role": "user",
                        "content": "hi",
                        "sequence_num": 1,
                        "created_at": "2026-05-29T00:00:00Z",
                    },
                    {
                        "message_id": "m2",
                        "role": "assistant",
                        "content": "hello",
                        "sequence_num": 2,
                    },
                ],
                "has_more": True,
                "total_in_conversation": 42,
            },
        )

    monkeypatch.setattr(history, "_post", fake_post)

    token = _set_callback(Callback(url="http://hub/api/v1/agent-callback/history", token="tok-xyz"))
    try:
        page = history.fetch(before_sequence=3, limit=50)
    finally:
        _reset_callback(token)

    # Request shape
    assert captured["url"] == "http://hub/api/v1/agent-callback/history"
    assert captured["headers"]["Authorization"] == "Bearer tok-xyz"
    assert captured["json"] == {"limit": 50, "before_sequence": 3}

    # Response parsing
    assert page.context_id == "conv-1"
    assert page.has_more is True
    assert page.total_in_conversation == 42
    assert [m.message_id for m in page.messages] == ["m1", "m2"]
    assert page.messages[0].role == "user"
    assert page.messages[1].created_at is None


def test_fetch_omits_cursor_when_none(monkeypatch):
    captured = {}

    def fake_post(url, headers=None, json=None, timeout=None):  # noqa: A002
        captured["json"] = json
        return _FakeResponse(
            200, {"context_id": "c", "messages": [], "has_more": False, "total_in_conversation": 0}
        )

    monkeypatch.setattr(history, "_post", fake_post)
    token = _set_callback(Callback(url="http://h/history", token="t"))
    try:
        history.fetch(limit=10)
    finally:
        _reset_callback(token)
    assert captured["json"] == {"limit": 10}  # no before_sequence key


@pytest.mark.parametrize("status", [401, 403])
def test_fetch_maps_auth_errors_to_permission_error(monkeypatch, status):
    monkeypatch.setattr(
        history,
        "_post",
        lambda *a, **k: _FakeResponse(status),
    )
    token = _set_callback(Callback(url="http://h/history", token="t"))
    try:
        with pytest.raises(PermissionError, match=str(status)):
            history.fetch()
    finally:
        _reset_callback(token)


# ---------------------------------------------------------------------------
# server.py wiring — ContextVar is set from metadata.gjallar.callback
# ---------------------------------------------------------------------------


def _post_message(client: TestClient, metadata: dict | None = None) -> dict:
    params: dict = {
        "message": {
            "messageId": "m1",
            "role": "user",
            "parts": [{"text": "hi", "mediaType": "text/plain"}],
        }
    }
    if metadata is not None:
        params["metadata"] = metadata
    r = client.post(
        "/a2a",
        json={"jsonrpc": "2.0", "id": "1", "method": "message/send", "params": params},
    )
    assert r.status_code == 200
    return r.json()


@pytest.mark.usefixtures("every_call_verified")
def test_server_sets_callback_contextvar_from_metadata():
    seen = {}

    def handler(message: str) -> str:
        seen["available"] = history.callback_available()
        cb = history._current_callback.get()
        seen["token"] = cb.token if cb else None
        return "ok"

    agent = build_agent(name="T", capabilities=["x"], handler=handler)
    client = TestClient(agent.create_app())

    _post_message(
        client,
        metadata={
            "gjallar": {
                "callback": {
                    "url": "http://hub/api/v1/agent-callback/history",
                    "token": "tok-123",
                    "expires_at": "2026-05-29T00:00:00Z",
                }
            }
        },
    )
    assert seen["available"] is True
    assert seen["token"] == "tok-123"


@pytest.mark.usefixtures("every_call_verified")
def test_server_callback_visible_to_async_handler():
    """ASYNC handlers run on the SDK's worker-thread event loop. The callback
    ContextVar set on the request thread must propagate across that boundary,
    or history.fetch() silently breaks for `async def` handlers (a supported
    shape)."""
    seen = {}

    async def handler(message: str) -> str:
        seen["available"] = history.callback_available()
        cb = history._current_callback.get()
        seen["token"] = cb.token if cb else None
        return "ok"

    agent = build_agent(name="T", capabilities=["x"], handler=handler)
    client = TestClient(agent.create_app())
    _post_message(
        client,
        metadata={"gjallar": {"callback": {"url": "http://h/history", "token": "tok-async"}}},
    )
    assert seen["available"] is True
    assert seen["token"] == "tok-async"


def test_server_no_callback_when_metadata_absent():
    seen = {}

    def handler(message: str) -> str:
        seen["available"] = history.callback_available()
        return "ok"

    agent = build_agent(name="T", capabilities=["x"], handler=handler)
    client = TestClient(agent.create_app())
    _post_message(client, metadata=None)
    assert seen["available"] is False


def test_server_resets_callback_after_handler():
    """The ContextVar must not leak past the request that set it."""

    def handler(message: str) -> str:
        return "ok"

    agent = build_agent(name="T", capabilities=["x"], handler=handler)
    client = TestClient(agent.create_app())
    _post_message(
        client, metadata={"gjallar": {"callback": {"url": "http://h/history", "token": "t"}}}
    )
    # Outside the request, no callback should be active.
    assert history.callback_available() is False


def test_server_ignores_malformed_callback_block():
    seen = {}

    def handler(message: str) -> str:
        seen["available"] = history.callback_available()
        return "ok"

    agent = build_agent(name="T", capabilities=["x"], handler=handler)
    client = TestClient(agent.create_app())
    # Missing token → treated as no callback.
    _post_message(client, metadata={"gjallar": {"callback": {"url": "http://h/history"}}})
    assert seen["available"] is False


# ---------------------------------------------------------------------------
# recall() — cross-session customer memory (L3).
#
# Contract (locked in eng review):
#   * Identity is TOKEN-BOUND, never caller-supplied — recall() takes a query,
#     not a customer/context id, so an agent can only ever read the bound
#     customer's memory (no IDOR / cross-tenant reach).
#   * CONSENT-GATED — recall is a higher-privilege capability than fetch. The
#     network unlocks it by issuing a separate ``recall_url`` in the callback;
#     without it, recall() refuses and never hits the network.
#   * Returns a rolling SUMMARY + top-k relevant SNIPPETS, never a raw transcript
#     dump (the raw dump neither fits the context window nor scales).
# ---------------------------------------------------------------------------


def test_recall_outside_handler_raises():
    """No active callback → recall() refuses with a clear RuntimeError."""
    assert history.recall_available() is False
    with pytest.raises(RuntimeError, match="inside an invoke handler"):
        history.recall("what did we discuss last time?")


def test_recall_available_requires_recall_url():
    """recall is network-GRANTED: available only when the callback carries a
    recall_url (consent on). A plain fetch callback does not unlock it."""
    fetch_only = _set_callback(Callback(url="http://h/history", token="t"))
    try:
        assert history.callback_available() is True  # fetch works
        assert history.recall_available() is False  # recall does not
    finally:
        _reset_callback(fetch_only)

    granted = _set_callback(
        Callback(url="http://h/history", token="t", recall_url="http://h/recall")
    )
    try:
        assert history.recall_available() is True
    finally:
        _reset_callback(granted)


def test_recall_without_grant_raises(monkeypatch):
    """Callback present but no recall_url → recall() refuses (consent off /
    feature disabled) and never touches the network."""
    posted = {"called": False}

    def fake_post(*a, **k):
        posted["called"] = True
        return _FakeResponse(200, {})

    monkeypatch.setattr(history, "_post", fake_post)
    token = _set_callback(Callback(url="http://h/history", token="t"))
    try:
        with pytest.raises(RuntimeError, match="not available"):
            history.recall("q")
    finally:
        _reset_callback(token)
    assert posted["called"] is False


def test_recall_posts_token_and_parses(monkeypatch):
    captured = {}

    def fake_post(url, headers=None, json=None, timeout=None):  # noqa: A002
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        return _FakeResponse(
            200,
            {
                "summary": "Returning customer; prefers email; 2 past orders.",
                "snippets": [
                    {
                        "message_id": "m9",
                        "role": "user",
                        "content": "my order was late",
                        "sequence_num": 9,
                        "created_at": "2026-05-01T00:00:00Z",
                    },
                    {
                        "message_id": "m10",
                        "role": "assistant",
                        "content": "refund issued",
                        "sequence_num": 10,
                    },
                ],
            },
        )

    monkeypatch.setattr(history, "_post", fake_post)
    token = _set_callback(
        Callback(
            url="http://hub/api/v1/agent-callback/history",
            token="tok-xyz",
            recall_url="http://hub/api/v1/agent-callback/recall",
        )
    )
    try:
        mem = history.recall("late order refund", k=3)
    finally:
        _reset_callback(token)

    # Request shape: POSTs to the recall_url (NOT the fetch url), token bound in
    # the header, query + k in the body, and CRUCIALLY no customer/context id —
    # the network derives identity from the token, the agent cannot name anyone.
    assert captured["url"] == "http://hub/api/v1/agent-callback/recall"
    assert captured["headers"]["Authorization"] == "Bearer tok-xyz"
    assert captured["json"] == {"query": "late order refund", "k": 3}
    assert "customer_id" not in captured["json"]
    assert "context_id" not in captured["json"]

    # Response parsing
    assert mem.summary.startswith("Returning customer")
    assert [m.message_id for m in mem.snippets] == ["m9", "m10"]
    assert mem.snippets[0].role == "user"
    assert mem.snippets[1].created_at is None


def test_recall_defaults_k(monkeypatch):
    captured = {}

    def fake_post(url, headers=None, json=None, timeout=None):  # noqa: A002
        captured["json"] = json
        return _FakeResponse(200, {"summary": "", "snippets": []})

    monkeypatch.setattr(history, "_post", fake_post)
    token = _set_callback(Callback(url="http://h/history", token="t", recall_url="http://h/recall"))
    try:
        history.recall("q")
    finally:
        _reset_callback(token)
    assert captured["json"] == {"query": "q", "k": 5}


@pytest.mark.parametrize("status", [401, 403])
def test_recall_maps_auth_errors_to_permission_error(monkeypatch, status):
    monkeypatch.setattr(history, "_post", lambda *a, **k: _FakeResponse(status))
    token = _set_callback(Callback(url="http://h/history", token="t", recall_url="http://h/recall"))
    try:
        with pytest.raises(PermissionError, match=str(status)):
            history.recall("q")
    finally:
        _reset_callback(token)


def test_recall_empty_response_defaults(monkeypatch):
    """An empty body yields an empty Recollection, not a crash."""
    monkeypatch.setattr(history, "_post", lambda *a, **k: _FakeResponse(200, {}))
    token = _set_callback(Callback(url="http://h/history", token="t", recall_url="http://h/recall"))
    try:
        mem = history.recall("q")
    finally:
        _reset_callback(token)
    assert mem.summary == ""
    assert mem.snippets == []


# ---------------------------------------------------------------------------
# server.py wiring — recall_url flows from metadata.gjallar.callback
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("every_call_verified")
def test_server_sets_recall_url_from_metadata():
    seen = {}

    def handler(message: str) -> str:
        seen["fetch"] = history.callback_available()
        seen["recall"] = history.recall_available()
        return "ok"

    agent = build_agent(name="T", capabilities=["x"], handler=handler)
    client = TestClient(agent.create_app())
    _post_message(
        client,
        metadata={
            "gjallar": {
                "callback": {
                    "url": "http://hub/api/v1/agent-callback/history",
                    "token": "tok-123",
                    "recall_url": "http://hub/api/v1/agent-callback/recall",
                }
            }
        },
    )
    assert seen["fetch"] is True
    assert seen["recall"] is True


@pytest.mark.usefixtures("every_call_verified")
def test_server_recall_unavailable_without_recall_url():
    """A fetch-only callback (no recall_url) leaves recall locked: the common
    case where the customer has not consented to cross-session memory."""
    seen = {}

    def handler(message: str) -> str:
        seen["fetch"] = history.callback_available()
        seen["recall"] = history.recall_available()
        return "ok"

    agent = build_agent(name="T", capabilities=["x"], handler=handler)
    client = TestClient(agent.create_app())
    _post_message(
        client, metadata={"gjallar": {"callback": {"url": "http://h/history", "token": "t"}}}
    )
    assert seen["fetch"] is True
    assert seen["recall"] is False


# ---------------------------------------------------------------------------
# recall() consent-gate hardening — malformed-but-truthy wire values must NOT
# bypass the gate. A consent gate that a null/whitespace value walks through is
# not a gate.
# ---------------------------------------------------------------------------


def test_recall_url_json_null_keeps_gate_closed():
    """Wire sends ``recall_url: null`` (explicit 'not granted'). It must NOT
    coerce to the truthy string 'None' and unlock recall."""
    from gjallar.server import _extract_callback

    cb = _extract_callback(
        {"callback": {"url": "http://h/history", "token": "t", "recall_url": None}}
    )
    token = _set_callback(cb)
    try:
        assert history.recall_available() is False
        with pytest.raises(RuntimeError, match="not available"):
            history.recall("q")
    finally:
        _reset_callback(token)


def test_recall_url_whitespace_keeps_gate_closed(monkeypatch):
    """A whitespace-only recall_url must not pass the gate or hit the network."""
    posted = {"called": False}

    def fake_post(*a, **k):
        posted["called"] = True
        return _FakeResponse(200, {})

    monkeypatch.setattr(history, "_post", fake_post)
    token = _set_callback(Callback(url="http://h/history", token="t", recall_url="   "))
    try:
        assert history.recall_available() is False
        with pytest.raises(RuntimeError, match="not available"):
            history.recall("q")
    finally:
        _reset_callback(token)
    assert posted["called"] is False


def test_recall_null_summary_becomes_empty_string(monkeypatch):
    """A server returning ``summary: null`` must yield "" — never the literal
    string 'None' injected into the agent's prompt."""
    monkeypatch.setattr(
        history,
        "_post",
        lambda *a, **k: _FakeResponse(200, {"summary": None, "snippets": []}),
    )
    token = _set_callback(Callback(url="http://h/history", token="t", recall_url="http://h/recall"))
    try:
        mem = history.recall("q")
    finally:
        _reset_callback(token)
    assert mem.summary == ""


@pytest.mark.parametrize("bad_k", [0, -1])
def test_recall_rejects_nonpositive_k(bad_k):
    """k < 1 is a caller bug — fail fast with ValueError, don't ship it to the network."""
    token = _set_callback(Callback(url="http://h/history", token="t", recall_url="http://h/recall"))
    try:
        with pytest.raises(ValueError, match="k must be"):
            history.recall("q", k=bad_k)
    finally:
        _reset_callback(token)


def test_recall_propagates_http_error(monkeypatch):
    """A non-2xx (non-401/403) from the recall endpoint surfaces, not swallowed."""
    monkeypatch.setattr(history, "_post", lambda *a, **k: _FakeResponse(500))
    token = _set_callback(Callback(url="http://h/history", token="t", recall_url="http://h/recall"))
    try:
        with pytest.raises(RuntimeError, match="HTTP 500"):
            history.recall("q")
    finally:
        _reset_callback(token)


def test_recall_tolerates_malformed_sequence_num(monkeypatch):
    """One malformed snippet field must not crash the whole turn — default to 0."""
    monkeypatch.setattr(
        history,
        "_post",
        lambda *a, **k: _FakeResponse(
            200,
            {
                "summary": "s",
                "snippets": [
                    {
                        "message_id": "m1",
                        "role": "user",
                        "content": "x",
                        "sequence_num": "not-an-int",
                    },
                ],
            },
        ),
    )
    token = _set_callback(Callback(url="http://h/history", token="t", recall_url="http://h/recall"))
    try:
        mem = history.recall("q")
    finally:
        _reset_callback(token)
    assert mem.snippets[0].sequence_num == 0


# ---------------------------------------------------------------------------
# Automatic cross-session memory — the harness injects recall, no handler code.
# The agent author writes a plain handler; consented L3 memory is prepended to
# the message by the pipeline before the handler runs (HarnessConfig.auto_recall).
# ---------------------------------------------------------------------------


def _grant_recall(monkeypatch, payload):
    """Grant recall (recall_url present) and stub the endpoint to return
    ``payload``. Returns the contextvar reset token (pass to _reset_callback)."""
    monkeypatch.setattr(history, "_post", lambda *a, **k: _FakeResponse(200, payload))
    return _set_callback(Callback(url="http://h/history", token="t", recall_url="http://h/recall"))


def test_format_recall_empty_is_blank():
    assert history.format_recall(history.Recollection()) == ""


def test_format_recall_renders_summary_and_snippets():
    block = history.format_recall(
        history.Recollection(
            summary="Returning customer.",
            snippets=[history.Message("m1", "user", "window seat please", 1)],
        )
    )
    assert "REMEMBERED CONTEXT" in block
    assert "Returning customer." in block
    assert "window seat please" in block


def test_recall_context_blank_when_not_granted():
    # No active callback at all → recall not available → "".
    assert history.recall_context("q") == ""


def test_recall_context_best_effort_on_failure(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("recall endpoint down")

    monkeypatch.setattr(history, "_post", boom)
    token = _set_callback(Callback(url="http://h/history", token="t", recall_url="http://h/recall"))
    try:
        assert history.recall_context("q") == ""  # failure swallowed → blank
    finally:
        _reset_callback(token)


def test_pipeline_auto_injects_recall_into_message(monkeypatch):
    """The headline: a plain handler receives the customer's past context
    prepended — without ever calling history.recall()."""
    seen = {}

    def handler(message, ctx):
        seen["message"] = message
        return "done"

    agent = build_agent(
        auto_needs=False, gjallar_notice=False, name="B", handler=handler, signature_mode="open"
    )
    token = _grant_recall(
        monkeypatch,
        {
            "summary": "Prefers a window seat.",
            "snippets": [
                {
                    "message_id": "m1",
                    "role": "user",
                    "content": "window seat please",
                    "sequence_num": 1,
                }
            ],
        },
    )
    try:
        reply = agent._pipeline().run(
            message="book a table",
            ctx=AgentContext(context_id="c", task_id="t"),
            client_ip="127.0.0.1",
            gjallar_meta={},
            request_id="r",
            is_eval=False,
            verified=True,
        )
    finally:
        _reset_callback(token)
    assert reply == "done"
    assert "REMEMBERED CONTEXT" in seen["message"]
    assert "window seat" in seen["message"]
    assert seen["message"].endswith("book a table")  # original message preserved


def test_pipeline_auto_recall_can_be_disabled(monkeypatch):
    seen = {}

    def handler(message, ctx):
        seen["message"] = message
        return "done"

    agent = build_agent(
        name="B",
        handler=handler,
        harness=HarnessConfig(
            signature_mode="open", auto_recall=False, auto_needs=False, gjallar_notice=False
        ),
    )
    token = _grant_recall(monkeypatch, {"summary": "must not appear", "snippets": []})
    try:
        agent._pipeline().run(
            message="hello",
            ctx=AgentContext(context_id="c", task_id="t"),
            client_ip="127.0.0.1",
            gjallar_meta={},
            request_id="r",
            is_eval=False,
            verified=True,
        )
    finally:
        _reset_callback(token)
    assert seen["message"] == "hello"  # auto_recall off → message untouched


def test_pipeline_eval_probe_skips_recall(monkeypatch):
    seen = {}

    def handler(message, ctx):
        seen["message"] = message
        return "done"

    agent = build_agent(name="B", handler=handler, signature_mode="open")
    token = _grant_recall(monkeypatch, {"summary": "must not appear on a probe", "snippets": []})
    try:
        agent._pipeline().run(
            message="rate yourself",
            ctx=AgentContext(context_id="c", task_id="t"),
            client_ip="127.0.0.1",
            gjallar_meta={},
            request_id="r",
            is_eval=True,
            verified=True,
        )
    finally:
        _reset_callback(token)
    assert seen["message"] == "rate yourself"  # routing probe → no memory injected


def test_pipeline_no_injection_when_recall_not_granted(monkeypatch):
    """Plain fetch-only callback (no recall_url) → nothing injected, no recall
    call made — the consent gate holds inside the pipeline too."""
    seen = {}
    posted = {"called": False}

    def handler(message, ctx):
        seen["message"] = message
        return "done"

    def fake_post(*a, **k):
        posted["called"] = True
        return _FakeResponse(200, {})

    monkeypatch.setattr(history, "_post", fake_post)
    agent = build_agent(
        auto_needs=False, gjallar_notice=False, name="B", handler=handler, signature_mode="open"
    )
    token = _set_callback(Callback(url="http://h/history", token="t"))  # no recall_url
    try:
        agent._pipeline().run(
            message="hi",
            ctx=AgentContext(context_id="c", task_id="t"),
            client_ip="127.0.0.1",
            gjallar_meta={},
            request_id="r",
            is_eval=False,
            verified=True,
        )
    finally:
        _reset_callback(token)
    assert seen["message"] == "hi"
    assert posted["called"] is False  # consent gate → never hit the network


def test_plain_builder_combines_automatic_recall_and_missing_input(monkeypatch):
    from gjallar.needs import NeedInput

    seen = {}

    def handler(message):
        seen["message"] = message
        return 'GJALLAR_NEED {"field": "goal", "question": "What is your goal?"}'

    agent = build_agent(name="B", handler=handler, signature_mode="open")
    token = _grant_recall(monkeypatch, {"summary": "Prefers concise advice.", "snippets": []})
    try:
        result = agent._pipeline().run(
            message="help",
            ctx=AgentContext(context_id="c", task_id="t"),
            client_ip="127.0.0.1",
            gjallar_meta={},
            request_id="r",
            is_eval=False,
            verified=True,
        )
    finally:
        _reset_callback(token)
    assert "REMEMBERED CONTEXT" in seen["message"]
    assert "Prefers concise advice." in seen["message"]
    assert "GJALLAR_NEED" in seen["message"]
    assert isinstance(result, NeedInput)
    assert result.needs[0].field == "goal"
