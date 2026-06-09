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

import httpx

# The inferred user-handler shape accepted by serve() / GjallarAgent.invoke.
HandlerFn = Callable[[str], Awaitable[str]]


def claude(
    *,
    api_key: str,
    model: str = "claude-sonnet-4-5",
    system: str = "You are a helpful agent on the Gjallar network.",
    max_tokens: int = 1024,
    timeout: float = 25.0,
    anthropic_version: str = "2023-06-01",
) -> HandlerFn:
    """Return an async handler that calls Anthropic's Messages API.

    The returned callable matches the shape ``serve(handler=...)`` expects.
    Raises ``httpx.HTTPStatusError`` on 4xx/5xx so serve() can surface the
    failure cleanly to the orchestrator.
    """
    if not api_key:
        raise ValueError("claude(api_key=...) is required")

    async def _handler(message: str) -> str:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": anthropic_version,
                    "content-type": "application/json",
                },
                json={
                    "model": model,
                    "system": system,
                    "max_tokens": max_tokens,
                    "messages": [{"role": "user", "content": message}],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            content = data.get("content") or []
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
) -> HandlerFn:
    """Return an async handler that calls OpenAI's Chat Completions API.

    Works with any OpenAI-compatible provider (Groq, Together, local Ollama
    in OpenAI mode, Anyscale, etc.) via the ``base_url`` kwarg — simply point
    it at the provider's endpoint. Same response shape, same handler contract.
    """
    if not api_key:
        raise ValueError("openai(api_key=...) is required")

    async def _handler(message: str) -> str:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                f"{base_url.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "content-type": "application/json",
                },
                json={
                    "model": model,
                    "max_tokens": max_tokens,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": message},
                    ],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            choices = data.get("choices") or [{}]
            return (
                choices[0].get("message", {}).get("content")
                or "(no response)"
            )

    return _handler


def echo() -> HandlerFn:
    """Zero-dependency echo handler for local testing without an LLM key.

    Useful for ``gjallar dev`` and for unit tests that don't want to mock
    a live provider. Returns the caller's message verbatim with a prefix.
    """

    async def _handler(message: str) -> str:
        return f"(echo) {message}"

    return _handler
