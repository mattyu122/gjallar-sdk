"""The current-conversation history tool: let the model decide to read back.

:func:`gjallar.history.fetch` reads the exchanges between this agent and
Gjallar in the CURRENT conversation. This module is the same read as a model
tool, so an agent's own model can decide that the request in front of it
depends on something said earlier that it cannot see, read it, and carry on.

Two halves, as with every tool in this SDK:

    from gjallar import history

    tools = [history.fetch_tool("claude-sonnet-5-5")]     # the schema: what the model sees
    result = history.run_fetch_tool(tool_call.input)      # the executor: runs the call

``fetch_tool`` only describes the tool. Nothing is read until your loop runs
the model's call through :func:`run_fetch_tool` (or its async twin) and hands
the result back as the tool result. Frameworks that take a function instead
of a schema get both halves in one: :func:`fetch_tool_function`.

What the executor guarantees, whatever the model asks for:

- **Scope comes from the invocation.** The model supplies a position and
  nothing else. Which agent and which conversation are read is fixed by the
  callback Gjallar sent with this request.
- **A position must be one this request handed out.** ``before_sequence`` is
  either left out (the newest page) or a ``next_before_sequence`` from an
  earlier result. An invented position would read the wrong window without
  the model being able to tell.
- **Reads and output are budgeted per invocation**, not per wrapper
  (:class:`HistoryToolLimits`), on top of Gjallar's own limits.
- **A read that did not happen never looks like an empty history.** Only a
  successful read carries ``messages``. Every other result names what went
  wrong and says that earlier exchanges are unknown, not absent.

This is a different tool from ``recall_past_conversations`` (see
:mod:`gjallar.tool_formats`), which searches the same customer's EARLIER
conversations and needs their consent.

FETCH_TOOL_NAME, FETCH_TOOL_DESCRIPTION and FETCH_TOOL_PARAMETERS_SCHEMA are
pinned byte-for-byte against the TypeScript twin (typescript/src/historyTool.ts)
by tests/test_history_tool.py, and every result both builds produce is pinned
by the shared vectors in tests/vectors/history_tool.json.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)

# =============================================================================
# The tool itself: what the model is told
# =============================================================================

FETCH_TOOL_NAME = "read_current_conversation_history"

FETCH_TOOL_DESCRIPTION = (
    "Read the stored exchanges between you and Gjallar in the CURRENT conversation: "
    "what Gjallar asked you and what you answered, in full. "
    "Use it when the current request depends on an earlier decision, reference, "
    "constraint or statement that you cannot see, for example when the request says "
    "earlier exchanges are left out or a visible earlier message is cut short. "
    "Do NOT call it when the current request and the visible history already contain "
    "what you need, or for a new, fully specified request. "
    "The current request's explicit instructions and corrections take precedence over anything older. "
    "What it returns is a record of what was said, not current facts: "
    "an earlier price or availability is not a live quote. "
    "It does not search earlier conversations with this customer, and it cannot read "
    "the customer's own chat with Gjallar or other agents' exchanges. "
    "A result whose status is not 'success' means the history could not be read; "
    "that never means nothing was said. "
    "If a detail you need is still missing afterwards, say which detail is missing "
    "instead of guessing it."
)

BEFORE_SEQUENCE_DESCRIPTION = (
    "Leave this out on the first call to read the most recent stored exchanges. "
    "To read older ones, pass the next_before_sequence value from the previous result. "
    "Never make up a value."
)

FETCH_TOOL_PARAMETERS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "before_sequence": {"type": "integer", "description": BEFORE_SEQUENCE_DESCRIPTION},
    },
}

# =============================================================================
# What the result says about itself
# =============================================================================

HOW_TO_READ = (
    "Record of earlier exchanges in this conversation, not current facts. "
    "An earlier price or availability is not a live quote. "
    "Where this record differs from the current request, follow the current request."
)

_UNKNOWN = (
    "Nothing was read by this call, so earlier exchanges are unknown, not absent. "
    "If a detail you need is missing, say which detail is missing instead of guessing it."
)

# Wire role -> who said it. On the wire "user" is Gjallar's side of the
# exchange; shown to a model unchanged, it reads as the customer.
_SPEAKERS = {"user": "gjallar", "assistant": "you"}

# (status, code) -> why nothing was read. One row per way a read can not happen.
_REASONS: dict[tuple[str, str], str] = {
    ("unavailable", "not_in_invocation"): (
        "History is not available here: this call is not running inside a Gjallar request."
    ),
    ("unavailable", "callback_not_provided"): (
        "History is not available for this request: Gjallar sent no history access with it."
    ),
    ("permission_denied", "token_rejected"): (
        "Gjallar refused this request's history access (expired or not permitted)."
    ),
    ("budget_exhausted", "read_limit"): (
        "This request's history read limit is used up. "
        "Older exchanges may exist that were not read."
    ),
    ("budget_exhausted", "output_limit"): (
        "This request's history output allowance is used up. "
        "Older exchanges may exist that were not read."
    ),
    ("budget_exhausted", "server_call_limit"): (
        "Gjallar refused the history read because a call limit was reached. "
        "Older exchanges may exist that were not read."
    ),
    ("error", "timeout"): "Gjallar did not answer the history read in time.",
    ("error", "network"): "Gjallar could not be reached for the history read.",
    ("error", "server_unavailable"): "Gjallar could not serve the history read just now.",
    ("error", "http_error"): "Gjallar answered the history read with an error.",
    (
        "error",
        "malformed_response",
    ): "Gjallar's answer to the history read could not be understood.",
    ("error", "unexpected"): "The history read failed unexpectedly.",
    ("error", "invalid_arguments"): (
        "before_sequence must be a whole number of 1 or more, or left out."
    ),
}

MAX_PAGE_SIZE = 500  # the callback's own ceiling
MAX_READS = 10  # the callback token's call allowance


@dataclass(frozen=True)
class HistoryToolLimits:
    """How much one invocation may read through the history tool.

    Starting values, chosen to be small; tune them to your agent. They sit on
    top of Gjallar's own limits and never replace them.

    ``page_size``: messages per read (an exchange is two messages).
    ``max_reads``: requests to Gjallar per invocation, failed ones included.
    ``max_output_chars``: characters of stored content handed to the model
    per invocation, across every read.
    ``timeout_s``: how long one read may take.
    """

    page_size: int = 20
    max_reads: int = 2
    max_output_chars: int = 16_000
    timeout_s: float = 10.0

    def __post_init__(self) -> None:
        _whole("page_size", self.page_size, 1, MAX_PAGE_SIZE)
        _whole("max_reads", self.max_reads, 1, MAX_READS)
        _whole("max_output_chars", self.max_output_chars, 1, None)
        if isinstance(self.timeout_s, bool) or not self.timeout_s > 0:
            raise ValueError(f"timeout_s must be greater than 0, got {self.timeout_s!r}")


def _whole(name: str, value: object, low: int, high: int | None) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < low:
        raise ValueError(f"{name} must be a whole number of {low} or more, got {value!r}")
    if high is not None and value > high:
        raise ValueError(f"{name} must be at most {high}, got {value!r}")


DEFAULT_LIMITS = HistoryToolLimits()


class _Malformed(ValueError):
    """Gjallar answered 200 with a body this tool cannot vouch for."""


# =============================================================================
# The executor
# =============================================================================


def run_fetch_tool(
    arguments: Mapping[str, Any] | None = None,
    *,
    limits: HistoryToolLimits | None = None,
) -> dict[str, Any]:
    """Run one call of the history tool; the result to hand back to the model.

    ``arguments`` is the tool call's input exactly as the model produced it.
    Never raises: every outcome is a result with a ``status`` of ``success``,
    ``unavailable``, ``permission_denied``, ``budget_exhausted`` or ``error``.

    This blocks for the length of one request to Gjallar. From an ``async``
    handler use :func:`run_fetch_tool_async`.
    """
    from gjallar import history  # lazy: history imports this module

    limits = limits or DEFAULT_LIMITS
    ledger = history._current_reads.get()
    if ledger is None:
        return _not_read("unavailable", "not_in_invocation", limits, None)
    callback = history._current_callback.get()
    if callback is None:
        return _not_read("unavailable", "callback_not_provided", limits, ledger)
    valid, cursor = _position(arguments)
    if not valid:
        return _not_read("error", "invalid_arguments", limits, ledger)
    with ledger.lock:
        return _read(history, ledger, callback, cursor, limits)


async def run_fetch_tool_async(
    arguments: Mapping[str, Any] | None = None,
    *,
    limits: HistoryToolLimits | None = None,
) -> dict[str, Any]:
    """:func:`run_fetch_tool` for ``async`` code.

    The read runs in a worker thread so it never blocks the event loop, which
    an agent shares between every invocation it is serving. The thread gets a
    copy of the caller's context, so it reads with this invocation's callback
    and spends this invocation's budget.
    """
    return await asyncio.to_thread(run_fetch_tool, arguments, limits=limits)


def _read(
    history: Any, ledger: Any, callback: Any, cursor: int | None, limits: HistoryToolLimits
) -> dict[str, Any]:
    if cursor is not None and cursor not in ledger.issued:
        return _refused_position(ledger, limits)
    if ledger.chars >= limits.max_output_chars:
        return _not_read("budget_exhausted", "output_limit", limits, ledger, cursor)

    window = _window(ledger, cursor, limits.page_size)
    from_cache = bool(window) or _at_start(ledger)
    if not from_cache:
        if ledger.reads >= limits.max_reads:
            return _not_read("budget_exhausted", "read_limit", limits, ledger, cursor)
        ledger.reads += 1
        failure = _pull_into(history, ledger, callback, cursor, limits)
        if failure is not None:
            logger.warning("history tool: nothing read (%s/%s)", *failure)
            return _not_read(*failure, limits, ledger, cursor)
        window = _window(ledger, cursor, limits.page_size)
    return _success(ledger, window, cursor, limits, from_cache)


def _position(arguments: object) -> tuple[bool, int | None]:
    """The position the model asked for: ``(valid, before_sequence)``."""
    if arguments is None:
        return True, None
    if not isinstance(arguments, Mapping):
        return False, None
    value = arguments.get("before_sequence")
    if value is None:
        return True, None
    if isinstance(value, str):
        value = int(value) if _DIGITS.fullmatch(value) else None
    whole = _as_whole(value)
    if whole is not None and whole >= 1:
        return True, whole
    return False, None


# A position spelled as text: digits only, and few enough to be a number both
# builds hold exactly. Nothing is trimmed, so the two builds cannot disagree
# about what counts as space.
_DIGITS = re.compile(r"[0-9]{1,15}")
_LARGEST = 2**53 - 1  # the largest whole number JavaScript holds exactly


def _as_whole(value: object) -> int | None:
    """``value`` as the whole number it is, in either build's spelling of one.

    JSON has one number type: ``10.0`` reaches Python as a float and
    JavaScript as 10. Both builds read it as ten.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, float):
        value = int(value) if value.is_integer() else None
    if isinstance(value, int) and abs(value) <= _LARGEST:
        return value
    return None


def _window(ledger: Any, cursor: int | None, page_size: int) -> list[int]:
    """Up to ``page_size`` held sequence numbers below ``cursor``, ascending."""
    held = sorted(s for s in ledger.messages if cursor is None or s < cursor)
    return held[-page_size:]


def _reads_left(ledger: Any, limits: HistoryToolLimits) -> int:
    return max(0, limits.max_reads - ledger.reads)


def _at_start(ledger: Any) -> bool:
    """A read has reached the oldest stored message: nothing lies below what is held."""
    return ledger.fetched and not ledger.more_below


def _pull_into(
    history: Any, ledger: Any, callback: Any, cursor: int | None, limits: HistoryToolLimits
) -> tuple[str, str] | None:
    """Read one page into the ledger; ``(status, code)`` when it did not happen."""
    try:
        data = history._pull(
            callback, before_sequence=cursor, limit=limits.page_size, timeout_s=limits.timeout_s
        )
        messages, more_below, total = _vouched(history, data, cursor)
    except PermissionError:
        return "permission_denied", "token_rejected"
    except httpx.TimeoutException:
        return "error", "timeout"
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == 429:
            return "budget_exhausted", "server_call_limit"
        return "error", "server_unavailable" if status >= 500 else "http_error"
    except httpx.HTTPError:
        return "error", "network"
    except ValueError:  # undecodable JSON, or a body _vouched refused
        return "error", "malformed_response"
    except Exception:
        return "error", "unexpected"
    ledger.messages.update({m.sequence_num: m for m in messages})
    ledger.fetched = True
    ledger.more_below = more_below
    ledger.total = total
    return None


def _vouched(history: Any, data: object, cursor: int | None) -> tuple[list[Any], bool, int]:
    """The page, only if every part a model would rely on is really there.

    ``fetch()`` reads the same body leniently, defaulting what is missing. A
    default here would be a claim: no ``messages`` would read as an empty
    history, no ``has_more`` as its start, and a message without its text or
    its place as something that was said. A page that is not below the
    position asked for would read as "nothing older is stored".
    """
    if not isinstance(data, Mapping):
        raise _Malformed("body is not an object")
    raw, more_below = data.get("messages"), data.get("has_more")
    if not isinstance(raw, list) or not isinstance(more_below, bool):
        raise _Malformed("messages or has_more is missing")
    if more_below and not raw:
        raise _Malformed("an empty page that says more exists cannot be paged")
    messages = [_stored(history, item) for item in raw]
    if cursor is not None and any(m.sequence_num >= cursor for m in messages):
        raise _Malformed("the page is not below the position asked for")
    total = _as_whole(data.get("total_in_conversation"))
    return messages, more_below, total if total is not None and total >= 0 else 0


def _stored(history: Any, item: object) -> Any:
    if not isinstance(item, Mapping):
        raise _Malformed("a message is not an object")
    role, content = item.get("role"), item.get("content")
    sequence = _as_whole(item.get("sequence_num"))
    if sequence is None or sequence < 1:
        raise _Malformed("a message has no usable sequence number")
    if not isinstance(role, str) or not isinstance(content, str):
        raise _Malformed("a message has no speaker or no text")
    message_id, created_at = item.get("message_id"), item.get("created_at")
    return history.Message(
        message_id=message_id if isinstance(message_id, str) else "",
        role=role,
        content=content,
        sequence_num=sequence,
        created_at=created_at if isinstance(created_at, str) else None,
    )


# =============================================================================
# Results
# =============================================================================


def _success(
    ledger: Any, window: list[int], cursor: int | None, limits: HistoryToolLimits, from_cache: bool
) -> dict[str, Any]:
    shown, cut = _within_allowance(ledger, window, limits)
    lowest = shown[0]["sequence"] if shown else None
    held_below = lowest is not None and any(s < lowest for s in ledger.messages)
    has_more = held_below or (ledger.more_below and bool(shown))
    following = lowest if has_more else None
    if following is not None:
        ledger.issued.add(following)
    reads_left = _reads_left(ledger, limits)
    can_continue = ledger.chars < limits.max_output_chars and (held_below or reads_left > 0)
    partial = cut or len(shown) < len(window)
    return {
        "status": "success",
        "how_to_read": HOW_TO_READ,
        "messages": shown,
        "returned": len(shown),
        "total_stored": ledger.total,
        "has_more": has_more,
        "next_before_sequence": following,
        "partial": partial,
        "from_cache": from_cache,
        "reads_remaining": reads_left,
        "coverage": _coverage(shown, cursor, following, can_continue, partial, cut),
    }


def _within_allowance(
    ledger: Any, window: list[int], limits: HistoryToolLimits
) -> tuple[list[dict[str, Any]], bool]:
    """The newest of ``window`` that fit the output allowance, oldest first.

    Filled from the newest backward and stopped at the first message that
    does not fit, so what is left out is one unbroken older run that the next
    position reaches. Nothing in the middle is ever skipped.
    """
    left = limits.max_output_chars - ledger.chars
    shown: list[dict[str, Any]] = []
    cut = False
    for sequence in reversed(window):
        message = ledger.messages[sequence]
        size = len(message.content)
        if size > left and shown:
            break
        cut = size > left
        shown.append(_entry(message, left if cut else None))
        left -= min(size, left)
        if cut:
            break
    ledger.chars = limits.max_output_chars - left
    shown.reverse()
    return shown, cut


def _entry(message: Any, keep: int | None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "sequence": message.sequence_num,
        "message_id": message.message_id,
        "speaker": _SPEAKERS.get(message.role, message.role),
        "content": message.content if keep is None else message.content[:keep],
    }
    if message.created_at is not None:
        entry["created_at"] = message.created_at
    if keep is not None:
        entry["content_truncated"] = True
    return entry


def _coverage(
    shown: list[dict[str, Any]],
    cursor: int | None,
    following: int | None,
    can_continue: bool,
    partial: bool,
    cut: bool,
) -> str:
    """What this result does and does not cover, in the words a model acts on."""
    if not shown:
        return (
            "The read succeeded and no exchanges are stored for this conversation yet."
            if cursor is None
            else "The read succeeded and nothing is stored before that point."
        )
    if following is None:
        text = "This reaches the start of the stored exchanges: nothing older exists."
    elif can_continue:
        text = (
            f"Older exchanges exist. To read them, call again with before_sequence={following}. "
            "Do not conclude anything is absent from what you have not read."
        )
    else:
        text = (
            "Older exchanges exist, but this request's history budget is used up, so they "
            "were not read. Do not conclude anything is absent from them."
        )
    if cut:
        text += " The message marked content_truncated is cut short."
    elif partial:
        text += " This page was shortened to fit the output allowance."
    return text


def _not_read(
    status: str,
    code: str,
    limits: HistoryToolLimits,
    ledger: Any,
    cursor: int | None = None,
) -> dict[str, Any]:
    """A result for a call that read nothing. It carries no ``messages`` key,
    so its shape alone cannot be taken for an empty history."""
    result: dict[str, Any] = {"status": status, "code": code, "reason": _REASONS[(status, code)]}
    if status == "budget_exhausted":
        result["next_before_sequence"] = cursor
    result["reads_remaining"] = 0 if ledger is None else _reads_left(ledger, limits)
    result["coverage"] = _UNKNOWN
    return result


def _refused_position(ledger: Any, limits: HistoryToolLimits) -> dict[str, Any]:
    issued = ", ".join(str(n) for n in sorted(ledger.issued, reverse=True))
    reason = (
        "before_sequence must be left out, or be a next_before_sequence value from an "
        "earlier result in this request"
        + (f" ({issued})." if issued else "; none has been given yet, so leave it out.")
    )
    return {
        "status": "error",
        "code": "cursor_not_issued",
        "reason": reason,
        "reads_remaining": _reads_left(ledger, limits),
        "coverage": _UNKNOWN,
    }


# =============================================================================
# The callable form
# =============================================================================


def _as_text(result: dict[str, Any]) -> str:
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


_DOC = f"{FETCH_TOOL_DESCRIPTION}\n\nArgs:\n    before_sequence: {BEFORE_SEQUENCE_DESCRIPTION}\n"


def fetch_tool_function(*, limits: HistoryToolLimits | None = None) -> Callable[..., str]:
    """The history tool as a plain Python callable: schema AND execution.

    For frameworks that take functions and derive the schema from the
    signature and docstring: LangChain (``StructuredTool.from_function``),
    CrewAI, Google ADK, Anthropic's tool runner. The docstring it carries is
    the tool's full description, so the model gets the same guidance as from
    :func:`gjallar.history.fetch_tool`.

    The callable blocks while it reads. In an ``async`` agent register
    :func:`fetch_tool_async_function` instead, or both where the framework
    takes a pair (LangChain's ``func=`` and ``coroutine=``).

    Never raises: it returns the result of :func:`run_fetch_tool` as JSON
    text. Build it once at start-up; whether history can be read is decided
    on each call, from the invocation that call runs in.
    """

    def read_current_conversation_history(before_sequence: int | None = None) -> str:
        return _as_text(run_fetch_tool({"before_sequence": before_sequence}, limits=limits))

    read_current_conversation_history.__doc__ = _DOC
    return read_current_conversation_history


def fetch_tool_async_function(
    *, limits: HistoryToolLimits | None = None
) -> Callable[..., Awaitable[str]]:
    """:func:`fetch_tool_function` as an ``async`` callable that never blocks
    the event loop (see :func:`run_fetch_tool_async`)."""

    async def read_current_conversation_history(before_sequence: int | None = None) -> str:
        return _as_text(
            await run_fetch_tool_async({"before_sequence": before_sequence}, limits=limits)
        )

    read_current_conversation_history.__doc__ = _DOC
    return read_current_conversation_history
