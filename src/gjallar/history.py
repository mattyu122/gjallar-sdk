"""Conversation-history pull — fetch older turns Gjallar didn't bundle.

Network agents are stateless; Gjallar bundles recent conversation history into
the message text (the ``[CONVERSATION HISTORY]`` block). When that bundle is
truncated, a marker says so, and the agent can pull the rest from here.

Gjallar embeds a short-lived, conversation-scoped callback token in every
invocation (``metadata.gjallar.callback``). The SDK stashes it for the duration
of the handler call, so your handler just calls ``history.fetch()`` — no token
wrangling::

    from gjallar import serve, history

    def handler(message: str) -> str:
        if history.callback_available():
            page = history.fetch(limit=200)   # older turns, oldest-first
            ...
        return answer(message)

``fetch()`` only works from inside an active invoke handler — the token is
scoped to one invocation and expires shortly after it.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field

import httpx

# Set by server.py for the duration of each handler call; None outside one.
# A ContextVar (not a global) so concurrent invocations don't leak tokens into
# each other — it propagates correctly across await boundaries and threads.
_current_callback: ContextVar[Callback | None] = ContextVar(
    "gjallar_callback", default=None
)

DEFAULT_TIMEOUT_S = 10.0


@dataclass(frozen=True)
class Callback:
    """Callback coordinates Gjallar embedded in the current invocation."""

    url: str
    token: str
    expires_at: str = ""


@dataclass(frozen=True)
class Message:
    """One historical conversation turn."""

    message_id: str
    role: str
    content: str
    sequence_num: int
    created_at: str | None = None


@dataclass(frozen=True)
class HistoryPage:
    """A page of older conversation turns, oldest-first."""

    context_id: str
    messages: list[Message] = field(default_factory=list)
    has_more: bool = False
    total_in_conversation: int = 0


def _set_callback(cb: Callback | None):
    """Internal: server.py sets the active callback around a handler call.

    Returns the ContextVar reset token; pass it to ``_reset_callback``.
    """
    return _current_callback.set(cb)


def _reset_callback(token) -> None:
    """Internal: restore the previous callback after a handler call."""
    _current_callback.reset(token)


def callback_available() -> bool:
    """True when ``fetch()`` is usable — i.e. inside a handler that received a
    callback token. Lets a handler decide whether to attempt a pull without
    catching ``RuntimeError``."""
    return _current_callback.get() is not None


def fetch(
    *,
    before_sequence: int | None = None,
    limit: int = 100,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> HistoryPage:
    """Pull older conversation turns from Gjallar.

    Page backward with ``before_sequence`` (pass the lowest ``sequence_num``
    you've seen). Returns turns in ascending chronological order plus
    pagination metadata.

    Raises:
        RuntimeError: called outside an invoke handler (no token available).
        PermissionError: token rejected — expired, invalid, revoked, or
            insufficient scope (HTTP 401/403).
        httpx.HTTPError: network/transport failure or non-2xx response.
    """
    cb = _current_callback.get()
    if cb is None:
        raise RuntimeError(
            "history.fetch() can only be called from inside an invoke handler "
            "— the callback token is scoped to a single invocation."
        )

    payload: dict = {"limit": limit}
    if before_sequence is not None:
        payload["before_sequence"] = before_sequence

    resp = httpx.post(
        cb.url,
        headers={"Authorization": f"Bearer {cb.token}"},
        json=payload,
        timeout=timeout_s,
    )
    if resp.status_code in (401, 403):
        raise PermissionError(
            f"Gjallar rejected the history callback token (HTTP {resp.status_code})."
        )
    resp.raise_for_status()
    data = resp.json()
    return HistoryPage(
        context_id=str(data.get("context_id", "")),
        messages=[
            Message(
                message_id=str(m.get("message_id", "")),
                role=str(m.get("role", "")),
                content=str(m.get("content", "")),
                sequence_num=int(m.get("sequence_num", 0)),
                created_at=m.get("created_at"),
            )
            for m in data.get("messages", [])
        ],
        has_more=bool(data.get("has_more", False)),
        total_in_conversation=int(data.get("total_in_conversation", 0)),
    )
