"""Conversation-history pull: read this agent's earlier exchanges with Gjallar.

Network agents are stateless. With each request Gjallar sends the latest few
exchanges between itself and this agent, shortened, as text above the new
message (its "What we said before" section). When older exchanges exist it
says so with one line, ``(Earlier exchanges are left out.)``, and the agent
can read the stored ones from here: what Gjallar asked and what this agent
answered, in full. The customer's own chat with Gjallar and other agents'
exchanges are never part of it.

Gjallar embeds a short-lived callback token in every invocation
(``metadata.gjallar.callback``), bound to this agent and this conversation.
The SDK stashes it for the duration of the handler call, so your handler just
calls ``history.fetch()`` with no token wrangling::

    from gjallar import serve, history

    def handler(message: str) -> str:
        if history.callback_available():
            page = history.fetch(limit=200)   # stored exchanges, oldest-first
            ...
        return answer(message)

``fetch()`` only works from inside an active invoke handler: the token is
scoped to one invocation and expires shortly after it.

To let your MODEL decide when an earlier exchange is worth reading, give it
the tool form instead: ``history.fetch_tool(target)`` is the schema, and
``history.run_fetch_tool(arguments)`` or ``history.fetch_tool_function()``
runs the model's call within a small per-request budget (see
:mod:`gjallar.history_tool`).

For an agent that talks to the same customer many times, ``fetch()`` (THIS
conversation) isn't enough. Cross-session recall retrieves
bounded snippets from this customer's earlier conversations with THIS agent.
The network grants a ``recall_url`` only after account-level consent (off by
default), with customer and agent scope bound into the callback token. The
current network implementation ranks a bounded recent candidate set by lexical
PostgreSQL search, not embeddings; ``summary`` is empty. Global preference
memories and other agents' conversations are excluded. Retrieval takes a
query, never a customer id. These network changes require deployment and the
consent migration; SDK support alone does not make recall available.

**You normally don't call this yourself.** When the network grants recall, the
harness retrieves the relevant memory and prepends it to the message *before*
your handler runs — the agent "just knows" the customer's past, no boilerplate
(see ``HarnessConfig.auto_recall``, on by default). Just write your handler::

    from gjallar import serve

    def handler(message: str) -> str:   # past context already prepended
        return answer(message)

Opt out with ``build_agent(harness=HarnessConfig(auto_recall=False))`` and call
``recall()`` yourself only when you need the structured result or a custom
query::

    from gjallar import history

    def handler(message: str) -> str:
        if history.recall_available():                  # network granted L3
            mem = history.recall(message, k=5)          # query, NOT an id
            ...
        return answer(message)
"""

from __future__ import annotations

import json as _json
import logging
import threading
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

import httpx

from gjallar.consent import read_capped

logger = logging.getLogger(__name__)

# Set by server.py for the duration of each handler call; None outside one.
# A ContextVar (not a global) so concurrent invocations don't leak tokens into
# each other — it propagates correctly across await boundaries and threads.
_current_callback: ContextVar[Callback | None] = ContextVar("gjallar_callback", default=None)

DEFAULT_TIMEOUT_S = 10.0

# What a callback may answer: above the largest page the network sends (500
# messages of 8,000 characters), and a bound on what an endpoint the network
# named can make this agent hold.
MAX_CALLBACK_BODY_BYTES = 16 * 1024 * 1024

_warned_unverified_callback = False


class CallbackBodyTooLarge(ValueError):
    """A callback answered a body over :data:`MAX_CALLBACK_BODY_BYTES`."""


@dataclass(frozen=True)
class _Reply:
    """A callback's answer, read once and no further than the cap."""

    response: httpx.Response
    body: bytes

    @property
    def status_code(self) -> int:
        return self.response.status_code

    def raise_for_status(self) -> None:
        self.response.raise_for_status()

    def json(self) -> Any:
        return _json.loads(self.body)


def _post(url: str, *, headers: dict, json: dict, timeout: float) -> _Reply:
    """POST to a callback. A redirect is never followed (httpx's default) and
    is refused by ``raise_for_status`` like any non-2xx; the body is read only
    as far as :data:`MAX_CALLBACK_BODY_BYTES`."""
    with httpx.stream(
        "POST", url, headers=headers, json=json, timeout=timeout, follow_redirects=False
    ) as response:
        body = read_capped(response, MAX_CALLBACK_BODY_BYTES)
    if body is None:
        raise CallbackBodyTooLarge(f"a callback answered over {MAX_CALLBACK_BODY_BYTES} bytes")
    return _Reply(response, body)


@dataclass(frozen=True)
class Callback:
    """Callback coordinates Gjallar embedded in the current invocation.

    ``url`` + ``token`` back :func:`fetch` (L2 — this agent's stored exchanges
    with Gjallar in THIS conversation).
    ``recall_url`` is set ONLY when the network grants L3 cross-session memory
    (the customer consented). It backs :func:`recall`; absent ⇒ recall is locked.
    """

    url: str
    token: str
    expires_at: str = ""
    recall_url: str = ""


@dataclass(frozen=True)
class Message:
    """One stored message. From :func:`fetch`, ``role`` is ``"user"`` for what
    Gjallar asked this agent and ``"assistant"`` for what this agent answered."""

    message_id: str
    role: str
    content: str
    sequence_num: int
    created_at: str | None = None


@dataclass(frozen=True)
class HistoryPage:
    """A page of this agent's stored exchanges with Gjallar, oldest-first."""

    context_id: str
    messages: list[Message] = field(default_factory=list)
    has_more: bool = False
    total_in_conversation: int = 0


@dataclass
class _ReadLedger:
    """What the history tool has read during one invocation.

    The server opens one beside the callback, so a budget belongs to the
    invocation and not to whichever tool wrapper happened to be called: a
    second wrapper finds the same count, and the next invocation finds a new
    one. The handler runs in a copied context, so this is one object changed
    in place under its lock, never a value rebound inside that context.

    ``messages`` is always one unbroken run of stored messages ending at the
    newest, because a read only ever continues from the oldest message
    already held.
    """

    reads: int = 0
    chars: int = 0
    messages: dict[int, Message] = field(default_factory=dict)
    fetched: bool = False
    more_below: bool = False
    total: int = 0
    issued: set[int] = field(default_factory=set)
    lock: threading.Lock = field(default_factory=threading.Lock)


# None outside an invocation; set (with or without a callback) inside one.
_current_reads: ContextVar[_ReadLedger | None] = ContextVar("gjallar_history_reads", default=None)


@dataclass(frozen=True)
class Recollection:
    """Cross-session memory for the bound customer (L3).

    The wire shape has an optional ``summary`` and bounded message ``snippets``.
    The current network returns an empty summary and lexical-ranked snippets
    from earlier sessions between the bound customer and this agent only.
    The scoped callback excludes other customers, agents and global preferences.
    Compatible networks may populate the summary; the SDK does not generate it.
    """

    summary: str = ""
    snippets: list[Message] = field(default_factory=list)


def _set_callback(cb: Callback | None):
    """Internal: server.py sets the active callback around a handler call.

    Returns the reset token; pass it to ``_reset_callback``. Every invocation
    gets a read ledger of its own, whether or not Gjallar sent a callback.
    """
    return _current_callback.set(cb), _current_reads.set(_ReadLedger())


def _reset_callback(token) -> None:
    """Internal: restore the previous callback after a handler call."""
    callback_token, reads_token = token
    _current_reads.reset(reads_token)
    _current_callback.reset(callback_token)


def _withdraw_unless_verified(verified: bool):
    """Internal: the harness withdraws the callback from a call nobody vouched for.

    The callback is a capability the network grants, so it is usable only when
    the call's invocation proof was verified. Anyone can send an unverified
    call (warn and open mode let it in), and its callback names the URLs this
    agent would POST its bearer token to. Withdrawn, the handler sees what it
    sees when Gjallar sent no callback. Returns what ``_restore_callback``
    needs, or None when nothing was withdrawn.
    """
    if verified or _current_callback.get() is None:
        return None
    _warn_once_callback_ignored()
    return _current_callback.set(None)


def _restore_callback(withdrawn) -> None:
    """Internal: undo ``_withdraw_unless_verified``."""
    if withdrawn is not None:
        _current_callback.reset(withdrawn)


def _warn_once_callback_ignored() -> None:
    global _warned_unverified_callback
    if _warned_unverified_callback:
        return
    _warned_unverified_callback = True
    logger.warning(
        "[gjallar] ignored the history/recall callback on a call whose signature was not "
        "verified: history.fetch(), the history tool and automatic recall work only on "
        "verified calls. For Gjallar's calls to verify, set GJALLAR_PUBLIC_URL (or "
        "public_url=) to this agent's public base URL, not its card URL, and do not use "
        "signature mode open."
    )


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
    """Read this agent's stored exchanges with Gjallar in the current conversation.

    Without ``before_sequence`` this is the newest page. Page backward by
    passing the lowest ``sequence_num`` you've seen. Messages come back in
    ascending order plus pagination metadata. It reads neither the customer's
    own chat with Gjallar nor other agents' exchanges.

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
    data = _pull(cb, before_sequence=before_sequence, limit=limit, timeout_s=timeout_s)
    return HistoryPage(
        context_id=str(data.get("context_id", "")),
        messages=_parse_messages(data.get("messages", [])),
        has_more=bool(data.get("has_more", False)),
        total_in_conversation=int(data.get("total_in_conversation", 0)),
    )


def _pull(cb: Callback, *, before_sequence: int | None, limit: int, timeout_s: float) -> Any:
    """One request to the history callback; the decoded body as Gjallar sent it.

    ``fetch()`` reads that body leniently. The history tool reads it strictly
    (:mod:`gjallar.history_tool`), because a body it cannot vouch for must not
    reach a model looking like an empty history.
    """
    payload: dict = {"limit": limit}
    if before_sequence is not None:
        payload["before_sequence"] = before_sequence

    resp = _post(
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
    return resp.json()


def _as_int(value: object, default: int = 0) -> int:
    """Coerce a wire value to int, defaulting on malformed/absent input rather
    than crashing the whole turn over one bad field in a list of turns."""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _parse_messages(raw: object) -> list[Message]:
    """Parse a JSON list of turns into ``Message`` objects.

    Shared by :func:`fetch` (``messages``) and :func:`recall` (``snippets``) —
    both are the same wire shape, so one parser keeps them in lockstep. Skips
    non-dict entries and tolerates a malformed ``sequence_num`` (defaults to 0)
    rather than crashing on one bad item.
    """
    out: list[Message] = []
    for m in raw if isinstance(raw, list) else []:
        if not isinstance(m, dict):
            continue
        out.append(
            Message(
                message_id=str(m.get("message_id", "")),
                role=str(m.get("role", "")),
                content=str(m.get("content", "")),
                sequence_num=_as_int(m.get("sequence_num")),
                created_at=m.get("created_at"),
            )
        )
    return out


def recall_available() -> bool:
    """True when :func:`recall` is usable — i.e. inside a handler whose callback
    carries a network-issued ``recall_url`` (the customer consented to
    cross-session memory). Lets a handler decide whether to attempt L3 recall
    without catching the RuntimeError."""
    cb = _current_callback.get()
    # ``.strip()`` so a malformed-but-truthy value (whitespace) can't masquerade
    # as a granted recall_url — the gate must agree with recall()'s own check.
    return cb is not None and bool(cb.recall_url.strip())


def recall(
    query: str,
    *,
    k: int = 5,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> Recollection:
    """Recall cross-session memory for the bound customer (L3).

    Returns bounded snippets from the consenting customer's earlier sessions
    with this agent. The current network uses lexical PostgreSQL ranking over a
    bounded recent set and returns an empty ``summary``. Customer and agent
    identity are bound into the scoped callback token: ``recall`` takes a
    ``query``, never a customer/context id. Other agents' conversations and
    global preference memories are excluded.

    Raises:
        ValueError: ``k`` is less than 1.
        RuntimeError: called outside an invoke handler (no token), OR the network
            did not grant recall for this conversation (no ``recall_url`` —
            consent off or the feature is disabled). Guard with
            :func:`recall_available` to avoid the second case.
        PermissionError: token rejected — expired, invalid, revoked, or
            insufficient scope (HTTP 401/403).
        httpx.HTTPError: network/transport failure or non-2xx response.
    """
    cb = _current_callback.get()
    if cb is None:
        raise RuntimeError(
            "history.recall() can only be called from inside an invoke handler "
            "— the callback token is scoped to a single invocation."
        )
    if k < 1:
        raise ValueError(f"k must be >= 1, got {k}")
    # Strip so a whitespace-only / null-coerced recall_url can't slip past the
    # consent gate; the same stripped value is what we POST to.
    recall_url = cb.recall_url.strip()
    if not recall_url:
        raise RuntimeError(
            "history.recall() is not available for this conversation: the network "
            "did not grant cross-session memory (consent off or feature disabled). "
            "Guard with history.recall_available() before calling."
        )

    resp = _post(
        recall_url,
        headers={"Authorization": f"Bearer {cb.token}"},
        json={"query": query, "k": k},
        timeout=timeout_s,
    )
    if resp.status_code in (401, 403):
        raise PermissionError(
            f"Gjallar rejected the recall callback token (HTTP {resp.status_code})."
        )
    resp.raise_for_status()
    data = resp.json()
    return Recollection(
        # ``or ""`` so a JSON null summary becomes "", never the string "None".
        summary=str(data.get("summary") or ""),
        snippets=_parse_messages(data.get("snippets", [])),
    )


def format_recall(recollection: Recollection) -> str:
    """Render recalled cross-session memory as a compact, model-readable context
    block suitable for prepending to the agent's message.

    Returns ``""`` when there is nothing to inject (no summary and no snippets),
    so the harness can call it unconditionally. This mirrors how the network
    bundles the conversation so far into the message for the *current*
    conversation — the same idea, applied to *cross-session* memory.
    """
    if not recollection.summary and not recollection.snippets:
        return ""
    lines = ["[REMEMBERED CONTEXT — from this customer's earlier conversations]"]
    if recollection.summary:
        lines.append(recollection.summary)
    snippet_lines = [f"- {m.content}" for m in recollection.snippets if m.content]
    if snippet_lines:
        lines.append("Relevant past snippets:")
        lines.extend(snippet_lines)
    return "\n".join(lines)


def recall_context(query: str, *, k: int = 5) -> str:
    """Best-effort cross-session memory as a ready-to-prepend context block.

    This is the **automatic** path the harness uses: it checks consent
    (:func:`recall_available`), runs :func:`recall`, and formats the result —
    returning ``""`` whenever recall isn't granted, the lookup fails, or there is
    nothing to recall. It NEVER raises, so the harness can inject memory
    unconditionally without risking the turn. Call :func:`recall` directly only
    if you want the structured :class:`Recollection` or a custom query / ``k``.
    """
    if not recall_available():
        return ""
    try:
        recollection = recall(query, k=k)
    except Exception as exc:
        # Memory is an enhancement, never a hard dependency: a flaky recall
        # endpoint must not fail an otherwise-serviceable turn. Logged (not
        # swallowed silently) so operators can see when memory is degraded.
        logger.warning("auto-recall skipped — recall lookup failed: %r", exc)
        return ""
    return format_recall(recollection)


# Re-exported here because this is the namespace developers already know from
# recall()/format_recall(); the implementation lives in tool_formats.py to keep
# each module within the size budget. The F401 suppressions are the point:
# these imports ARE the public API of this namespace, not leftovers — ruff's
# autofix once deleted them and took history.recall_tool down with it.
from gjallar.history_tool import (  # noqa: E402
    FETCH_TOOL_NAME,  # noqa: F401
    HistoryToolLimits,  # noqa: F401
    fetch_tool_async_function,  # noqa: F401
    fetch_tool_function,  # noqa: F401
    run_fetch_tool,  # noqa: F401
    run_fetch_tool_async,  # noqa: F401
)
from gjallar.tool_formats import (  # noqa: E402
    PROVIDER_FORMATS,  # noqa: F401
    fetch_tool,  # noqa: F401
    recall_tool,  # noqa: F401
    recall_tool_function,  # noqa: F401
)
