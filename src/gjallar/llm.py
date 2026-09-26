"""Drop-in async handlers for the most common LLM providers.

These exist so first-time users never have to think about "what does the
handler look like?" They just write::

    handler=claude(api_key=os.environ["ANTHROPIC_API_KEY"])

and ``serve()`` gets a working invoke implementation without the user pulling
in another SDK. We speak the vendor REST APIs directly through httpx, which
is already a dependency, keeping the install footprint tiny.

The helpers return ``async def (message: str) -> str`` callables. ``serve()``
detects the async shape automatically; no extra wiring needed.

Auth failures, HTTP errors, and malformed payloads all bubble up as
exceptions. The server path in ``agent.py`` catches those and returns a
structured A2A failure envelope, so the user's agent never crashes the
process — it just returns an error to the caller and logs the stack trace.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from gjallar.needs import MAX_NEEDS, NEED_INPUT_TOOL_NAME, NeedInput, need_input_from_tool_call
from gjallar.tool_formats import need_input_tool_spec

# The inferred user-handler shape accepted by serve() / GjallarAgent.invoke.
# A handler may also return a NeedInput: the SDK ends the invocation asking
# for that detail (see gjallar.needs).
HandlerFn = Callable[[str], Awaitable[str | NeedInput]]

def _needs_from_tool_calls(calls: list[tuple[str, Any]]) -> NeedInput | None:
    """The needs a model asked for through the tool, or None. A malformed call
    is skipped: the model's text then stands as the reply. Past the fifth
    distinct field the rest are dropped, as the tool form drops them: a model
    that asks for six details must not turn the request into a 500."""
    found: NeedInput | None = None
    for name, arguments in calls:
        if name != NEED_INPUT_TOOL_NAME:
            continue
        try:
            one = need_input_from_tool_call(arguments)
        except ValueError:
            continue
        need = one.needs[0]
        if found is None:
            found = one
        elif len(found.needs) < MAX_NEEDS and all(n.field != need.field for n in found.needs):
            found = found.also(
                need.field, need.question, kind=need.kind, options=need.options,
            )
    return found


def claude(
    *,
    api_key: str,
    model: str = "claude-sonnet-4-5",
    system: str = "You are a helpful agent on the Gjallar network.",
    max_tokens: int = 1024,
    timeout: float = 25.0,
    anthropic_version: str = "2023-06-01",
    ask_for_details: bool = True,
) -> HandlerFn:
    """Return an async handler that calls Anthropic's Messages API.

    The returned callable matches the shape ``serve(handler=...)`` expects.
    Raises ``httpx.HTTPStatusError`` on 4xx/5xx so serve() can surface the
    failure cleanly to the orchestrator.

    ``ask_for_details`` (default on) gives the model the ``ask_for_detail``
    tool and one line of system prompt about it: when the model cannot go on
    without a detail the customer has not given, it calls the tool, and the
    invocation ends asking Gjallar for that detail (see :mod:`gjallar.needs`)
    — no wiring on the operator's side.
    """
    if not api_key:
        raise ValueError("claude(api_key=...) is required")

    # The tool's own description says when to call it; the operator's system
    # prompt is sent exactly as written.
    body_base: dict[str, Any] = {"model": model, "system": system, "max_tokens": max_tokens}
    if ask_for_details:
        body_base["tools"] = [need_input_tool_spec("anthropic")]

    async def _handler(message: str) -> str | NeedInput:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": anthropic_version,
                    "content-type": "application/json",
                },
                json={**body_base, "messages": [{"role": "user", "content": message}]},
            )
            resp.raise_for_status()
            data = resp.json()
            content = data.get("content") or []
            if ask_for_details:
                needed = _needs_from_tool_calls([
                    (str(b.get("name") or ""), b.get("input"))
                    for b in content if b.get("type") == "tool_use"
                ])
                if needed is not None:
                    return needed
            parts = [b.get("text", "") for b in content if b.get("type") == "text"]
            return "".join(parts) or "(no response)"

    return _handler


def openai(
    *,
    api_key: str,
    model: str = "gpt-4o-mini",
    system: str = "You are a helpful agent on the Gjallar network.",
    max_tokens: int = 1024,
    timeout: float = 25.0,
    base_url: str = "https://api.openai.com/v1",
    ask_for_details: bool = True,
) -> HandlerFn:
    """Return an async handler that calls OpenAI's Chat Completions API.

    Works with any OpenAI-compatible provider (Groq, Together, local Ollama
    in OpenAI mode, Anyscale, etc.) via the ``base_url`` kwarg — simply point
    it at the provider's endpoint. Same response shape, same handler contract.

    ``ask_for_details`` (default on) wires the ``ask_for_detail`` tool, as
    :func:`claude` does; a provider without tool calling ignores the field.
    """
    if not api_key:
        raise ValueError("openai(api_key=...) is required")

    body_base: dict[str, Any] = {"model": model, "max_tokens": max_tokens}
    if ask_for_details:
        body_base["tools"] = [need_input_tool_spec("openai")]

    async def _handler(message: str) -> str | NeedInput:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                f"{base_url.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "content-type": "application/json",
                },
                json={
                    **body_base,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": message},
                    ],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            choices = data.get("choices") or [{}]
            reply = choices[0].get("message", {}) or {}
            if ask_for_details:
                needed = _needs_from_tool_calls([
                    (str((c.get("function") or {}).get("name") or ""), (c.get("function") or {}).get("arguments"))
                    for c in (reply.get("tool_calls") or []) if isinstance(c, dict)
                ])
                if needed is not None:
                    return needed
            return reply.get("content") or "(no response)"

    return _handler


def echo() -> HandlerFn:
    """Zero-dependency echo handler for local testing without an LLM key.

    Useful for ``gjallar dev`` and for unit tests that don't want to mock
    a live provider. Returns the caller's message verbatim with a prefix.
    """

    async def _handler(message: str) -> str:
        return f"(echo) {message}"

    return _handler
