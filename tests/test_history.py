"""Tests for the conversation-history pull module (0.11.0).

Covers the pure ``history.fetch`` contract (ContextVar gating, request shape,
error mapping) and the server.py wiring that populates the ContextVar from
``metadata.gjallar.callback`` for the duration of a handler call.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from gjallar import GjallarAgent, build_agent, history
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

    monkeypatch.setattr(history.httpx, "post", fake_post)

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
        return _FakeResponse(200, {"context_id": "c", "messages": [], "has_more": False, "total_in_conversation": 0})

    monkeypatch.setattr(history.httpx, "post", fake_post)
    token = _set_callback(Callback(url="http://h/history", token="t"))
    try:
        history.fetch(limit=10)
    finally:
        _reset_callback(token)
    assert captured["json"] == {"limit": 10}  # no before_sequence key


@pytest.mark.parametrize("status", [401, 403])
def test_fetch_maps_auth_errors_to_permission_error(monkeypatch, status):
    monkeypatch.setattr(
        history.httpx, "post",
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
            "parts": [{"kind": "text", "text": "hi"}],
            "kind": "message",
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


def test_server_sets_callback_contextvar_from_metadata():
    seen = {}

    def handler(message: str) -> str:
        seen["available"] = history.callback_available()
        cb = history._current_callback.get()
        seen["token"] = cb.token if cb else None
        return "ok"

    agent = build_agent(name="T", capabilities=["x"], handler=handler)
    client = TestClient(agent.create_app())

    _post_message(client, metadata={
        "gjallar": {
            "callback": {
                "url": "http://hub/api/v1/agent-callback/history",
                "token": "tok-123",
                "expires_at": "2026-05-29T00:00:00Z",
            }
        }
    })
    assert seen["available"] is True
    assert seen["token"] == "tok-123"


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
    _post_message(client, metadata={
        "gjallar": {"callback": {"url": "http://h/history", "token": "tok-async"}}
    })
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
    _post_message(client, metadata={
        "gjallar": {"callback": {"url": "http://h/history", "token": "t"}}
    })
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
