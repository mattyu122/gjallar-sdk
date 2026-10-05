"""Tests for llm.py — Claude / OpenAI / echo handler factories.

Uses httpx MockTransport so tests are hermetic: no network access, no real
API keys required. We assert request shape (URL, headers, body) and response
extraction, which is all the factories actually own.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from gjallar import llm as llm_module
from gjallar.llm import claude, echo, openai


def _install_mock_async_client(monkeypatch, handler) -> None:
    """Patch the httpx.AsyncClient reference inside gjallar.llm only.

    We capture the original class and re-use it inside the replacement so
    there's no recursion. Patching only the llm module's reference keeps
    other tests (and the real server) unaffected.
    """
    original = httpx.AsyncClient

    def _factory(**kwargs):
        # The caller may already set a timeout; forward it. Never accept an
        # incoming transport kwarg — we always substitute ours.
        kwargs.pop("transport", None)
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(llm_module.httpx, "AsyncClient", _factory)


# ---------------------------------------------------------------------------
# echo() — the zero-dep local-dev handler
# ---------------------------------------------------------------------------


def test_echo_handler_returns_prefixed_string():
    handler = echo()
    result = asyncio.run(handler("hello"))
    assert result == "(echo) hello"


# ---------------------------------------------------------------------------
# claude() — Anthropic Messages API
# ---------------------------------------------------------------------------


def _claude_ok_response(text: str = "hello from claude") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-4-5",
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn",
        },
    )


def test_claude_requires_api_key():
    with pytest.raises(ValueError, match="api_key"):
        claude(api_key="")


def test_claude_sends_messages_api_request(monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return _claude_ok_response("hi")

    _install_mock_async_client(monkeypatch, handler)

    llm = claude(api_key="test-key", model="claude-x", system="SYS", max_tokens=7)
    result = asyncio.run(llm("book a table"))
    assert result == "hi"
    assert captured["url"] == "https://api.anthropic.com/v1/messages"
    assert captured["headers"]["x-api-key"] == "test-key"
    assert captured["headers"]["anthropic-version"] == "2023-06-01"
    body = captured["body"]
    assert body["model"] == "claude-x"
    assert body["system"] == "SYS"
    assert body["max_tokens"] == 7
    assert body["messages"] == [{"role": "user", "content": "book a table"}]


def test_claude_concatenates_multiple_text_blocks(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "content": [
                    {"type": "text", "text": "part1 "},
                    {"type": "text", "text": "part2"},
                    {"type": "image", "text": "ignored"},
                ]
            },
        )

    _install_mock_async_client(monkeypatch, handler)

    llm = claude(api_key="k")
    assert asyncio.run(llm("x")) == "part1 part2"


def test_claude_raises_on_http_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "unauthorized"}})

    _install_mock_async_client(monkeypatch, handler)

    llm = claude(api_key="bad")
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(llm("x"))


# ---------------------------------------------------------------------------
# openai() — Chat Completions API
# ---------------------------------------------------------------------------


def test_openai_requires_api_key():
    with pytest.raises(ValueError, match="api_key"):
        openai(api_key="")


def test_openai_sends_chat_completions_request(monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "yo from gpt"}}]},
        )

    _install_mock_async_client(monkeypatch, handler)

    llm = openai(api_key="sk-test", model="gpt-x", system="SYS", max_tokens=9)
    result = asyncio.run(llm("ping"))
    assert result == "yo from gpt"
    assert captured["url"].endswith("/chat/completions")
    assert captured["auth"] == "Bearer sk-test"
    body = captured["body"]
    assert body["model"] == "gpt-x"
    assert body["max_tokens"] == 9
    assert body["messages"][0] == {"role": "system", "content": "SYS"}
    assert body["messages"][1] == {"role": "user", "content": "ping"}


def test_openai_respects_custom_base_url(monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    _install_mock_async_client(monkeypatch, handler)

    llm = openai(api_key="k", base_url="https://groq.example/v1/")
    asyncio.run(llm("x"))
    assert captured["url"] == "https://groq.example/v1/chat/completions"


def test_openai_falls_back_on_missing_content(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{}]})

    _install_mock_async_client(monkeypatch, handler)

    llm = openai(api_key="k")
    assert asyncio.run(llm("x")) == "(no response)"


# ---------------------------------------------------------------------------
# The SDK's own brains carry the ask_for_detail tool — no wiring needed
# ---------------------------------------------------------------------------


def _claude_tool_use_response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "content": [
                {"type": "text", "text": "Let me check."},
                {
                    "type": "tool_use",
                    "id": "tu_1",
                    "name": "ask_for_detail",
                    "input": {
                        "field": "city",
                        "question": "Which city?",
                        "options": ["Tokyo", "Osaka"],
                    },
                },
            ],
        },
    )


def test_claude_carries_the_tool_and_a_call_ends_the_turn_asking(monkeypatch):
    from gjallar.needs import NeedInput

    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return _claude_tool_use_response()

    _install_mock_async_client(monkeypatch, handler)
    result = asyncio.run(claude(api_key="k", system="SYS")("hotel please"))

    assert captured["body"]["tools"][0]["name"] == "ask_for_detail"
    assert captured["body"]["system"] == "SYS", "the operator's prompt is sent as written"
    assert isinstance(result, NeedInput)
    assert result.needs[0].options == ("Tokyo", "Osaka")


def test_claude_without_the_tool_sends_none(monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return _claude_ok_response("hi")

    _install_mock_async_client(monkeypatch, handler)
    assert asyncio.run(claude(api_key="k", ask_for_details=False)("hi")) == "hi"
    assert "tools" not in captured["body"]


def test_claude_a_malformed_tool_call_fails_instead_of_hiding_behind_text(monkeypatch):
    from gjallar.needs import NeedInputValidationError

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "content": [
                    {"type": "text", "text": "Which city?"},
                    {
                        "type": "tool_use",
                        "id": "tu_1",
                        "name": "ask_for_detail",
                        "input": {"field": "Bad Field"},
                    },
                ]
            },
        )

    _install_mock_async_client(monkeypatch, handler)
    with pytest.raises(NeedInputValidationError) as exc:
        asyncio.run(claude(api_key="k")("hotel"))
    assert exc.value.parameter == "question"
    assert exc.value.issue == "required"


def test_claude_six_details_fail_instead_of_silently_dropping_one(monkeypatch):
    """An invalid batch fails as a whole instead of asking a partial question."""
    from gjallar.needs import MAX_NEEDS, NeedInputValidationError

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "content": [
                    {
                        "type": "tool_use",
                        "id": f"tu_{i}",
                        "name": "ask_for_detail",
                        "input": {"field": f"detail_{i}", "question": f"Detail {i}?"},
                    }
                    for i in range(MAX_NEEDS + 1)
                ]
            },
        )

    _install_mock_async_client(monkeypatch, handler)
    with pytest.raises(NeedInputValidationError) as exc:
        asyncio.run(claude(api_key="k")("hotel"))
    assert exc.value.parameter == "needs"
    assert exc.value.issue == "too_many"


def test_openai_carries_the_tool_and_a_call_ends_the_turn_asking(monkeypatch):
    from gjallar.needs import NeedInput

    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "c1",
                                    "type": "function",
                                    "function": {
                                        "name": "ask_for_detail",
                                        "arguments": '{"field": "check_in", "question": "When?"}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )

    _install_mock_async_client(monkeypatch, handler)
    result = asyncio.run(openai(api_key="k", system="SYS")("hotel please"))

    assert captured["body"]["tools"][0]["function"]["name"] == "ask_for_detail"
    assert captured["body"]["messages"][0] == {"role": "system", "content": "SYS"}
    assert isinstance(result, NeedInput) and result.needs[0].field == "check_in"
