"""Task health: decline Gjallar's question while this agent's recent tasks keep failing.

Before Gjallar routes some tasks it asks each candidate agent "can you do
this?". With ``eval_llm`` a cheap model answers and the main handler never
sees the question, so a handler that has broken for good — the vendor removed
the API it calls, and every call now fails — leaves an agent that answers
"yes", passes registration, and fails every task it is given.

So the SDK keeps the run of tasks that failed in a row. Once ``trip_after`` of
them, from ``min_conversations`` different conversations, span at least
``min_span_s`` seconds, the agent is *tripped*: Gjallar's question gets a
decline at once, from neither the model nor the handler, and registration's
bare ``probe`` gets ``RecentTasksFailed``, which the server sends as its usual
``-32000`` handler error, so ``gjallar verify`` and a re-registration fail.
Tasks still run while tripped, and one that succeeds heals the agent. Once
``retry_after_s`` has passed since the last failure the agent answers
normally again and the next task decides; a failure then doubles the wait,
up to ``max_retry_after_s``.

Why a run in time and not the error's type: a 404 is what a removed API
answers, and also what a customer asking for an order that does not exist
causes. What tells them apart is whether a task succeeds in between.

Why a decline, and not an error or silence: Gjallar drops an agent from a
round only when the agent itself answers ``can_handle: false``. It reads an
error, a timeout or a reply with no verdict as "yes, 50% sure", so that one
outage does not drop an agent.

What counts: everything the agent's own code does on a task, from the first
input validator through recall, the handler and the last output filter. Any
``Exception`` it raises is a failure, a ``HarnessReject`` included (it leaves
as an ``AgentRefusal``), and so is a reply left blank after the filters and
the cap (``EmptyReply``); a reply or a ``NeedInput`` is a success. Only the
SDK's own guards (size, rate, signature) and cancellation are neither: Gjallar
treats every agent as an untrusted third party, so nothing the agent's code
raises can keep a failed task from counting. Gjallar's question is never
counted, whatever answers it. Once tripped, only calls that started at or
after the latest trip count, so a slow call begun before the outage cannot
heal the agent. The state lives in this process and a restart clears it: a
redeploy is how an operator fixes a removed API.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal

from gjallar.evaluation import decline_verdict

logger = logging.getLogger(__name__)

Status = Literal["healthy", "tripped", "trial"]

# Registration checks reachability by sending this word under the
# self-evaluation flag. It is the one flagged message that gets an error.
PROBE_TEXT = "probe"

# Customers read this: Gjallar's orchestrator relays a decline's reasoning and
# its transparency drawer shows it. So it names no error.
TRIPPED_REASONING = "This agent is not taking tasks right now: its recent tasks failed."
TRIPPED_VERDICT = decline_verdict(TRIPPED_REASONING)

_MAX_ERROR_NAMES = 5


class RecentTasksFailed(Exception):
    """Registration's probe, answered while this agent is tripped.

    The server sends it as ``-32000 "Internal handler error
    (RecentTasksFailed)"``, which fails registration and ``gjallar verify`` as
    the probe did when it still reached a failing handler.
    """


@dataclass(frozen=True)
class TaskHealth:
    """When a run of failed tasks trips the agent, and how long it waits."""

    trip_after: int = 3
    min_conversations: int = 2
    min_span_s: float = 60.0
    retry_after_s: float = 120.0
    max_retry_after_s: float = 1800.0

    def __post_init__(self) -> None:
        # At construction, as rate_limit is: a bad value found on the first
        # failure would surface as a handler error that never names it.
        _require_integer("trip_after", self.trip_after, "an integer >= 1", 1)
        _require_integer(
            "min_conversations",
            self.min_conversations,
            "an integer from 1 to trip_after",
            1,
            self.trip_after,
        )
        _require_number("min_span_s", self.min_span_s, ">= 0", lambda v: v >= 0)
        _require_number("retry_after_s", self.retry_after_s, "> 0", lambda v: v > 0)
        _require_number(
            "max_retry_after_s",
            self.max_retry_after_s,
            ">= retry_after_s",
            lambda v: v >= self.retry_after_s,
        )


@dataclass(frozen=True)
class HealthState:
    """The run of failed tasks so far, and whether it tripped the agent."""

    failures: int = 0
    conversations: frozenset[str] = frozenset()
    first_failure: float = 0.0
    last_failure: float = 0.0
    tripped_at: float | None = None
    cooldown: float = 0.0
    errors: tuple[tuple[str, int], ...] = ()


def status(state: HealthState, now: float) -> Status:
    """Healthy, tripped or in trial, worked out from the clock — never a timer."""
    if state.tripped_at is None:
        return "healthy"
    return "trial" if now - state.last_failure >= state.cooldown else "tripped"


def after_failure(
    state: HealthState,
    policy: TaskHealth,
    *,
    now: float,
    started_at: float,
    conversation: str,
    error: str,
) -> HealthState:
    """The state once a task whose call began at ``started_at`` failed at ``now``."""
    tripped_at = state.tripped_at
    if tripped_at is None:
        grown = replace(
            state,
            failures=state.failures + 1,
            conversations=_with_conversation(state.conversations, conversation, policy),
            first_failure=now if state.failures == 0 else state.first_failure,
            last_failure=now,
            errors=_with_error(state.errors, error),
        )
        if _trips(grown, policy, now):
            return replace(grown, tripped_at=now, cooldown=policy.retry_after_s)
        return grown
    if started_at < tripped_at:
        return state  # began before the latest trip: it says nothing about now
    counted = replace(
        state,
        failures=state.failures + 1,
        last_failure=now,
        errors=_with_error(state.errors, error),
    )
    if status(state, now) == "trial":
        cooldown = min(state.cooldown * 2, policy.max_retry_after_s)
        return replace(counted, tripped_at=now, cooldown=cooldown)
    return counted


def after_success(state: HealthState, *, started_at: float) -> HealthState:
    """The state once a task whose call began at ``started_at`` succeeded."""
    if state.tripped_at is not None and started_at < state.tripped_at:
        return state  # began before the latest trip: it says nothing about now
    return HealthState()


def answer_while_tripped(message: str) -> str:
    """What Gjallar's question gets while tripped: the decline, or an error for the probe.

    The probe is told by its exact word, not by the question's missing task
    markers. The question's wording is not a wire contract, and were a
    question ever to lose its markers, a marker test would answer it with an
    error — which Gjallar reads as "yes". The exact word fails safe: at worst
    the probe gets the decline, and passes.
    """
    if (message or "").strip() == PROBE_TEXT:
        raise RecentTasksFailed("this agent's recent tasks failed")
    return TRIPPED_VERDICT


class TaskHealthMonitor:
    """One agent's task health, shared by the threads its requests run on."""

    def __init__(self, policy: TaskHealth, *, clock: Callable[[], float] | None = None) -> None:
        self._policy = policy
        self._clock = clock or time.monotonic
        # Handlers run on up to 64 worker threads (server.py), and each
        # outcome replaces the state as a whole.
        self._lock = threading.Lock()
        self._state = HealthState()
        self._noted_trip: float | None = None
        self._noted: Status = "healthy"

    def now(self) -> float:
        """When a task starts, on the clock ``failed`` and ``succeeded`` compare."""
        return self._clock()

    def declining(self) -> bool:
        """Whether Gjallar's question gets the decline now."""
        with self._lock:
            now = self._clock()
            note = self._note(now, "")
            tripped = status(self._state, now) == "tripped"
        _log(note)
        return tripped

    def failed(self, *, started_at: float, conversation: str, error: str) -> None:
        with self._lock:
            now = self._clock()
            self._state = after_failure(
                self._state,
                self._policy,
                now=now,
                started_at=started_at,
                conversation=conversation,
                error=error,
            )
            note = self._note(now, error)
        _log(note)

    def succeeded(self, *, started_at: float) -> None:
        with self._lock:
            now = self._clock()
            self._state = after_success(self._state, started_at=started_at)
            note = self._note(now, "")
        _log(note)

    def _note(self, now: float, error: str) -> str | None:
        # One line per change of state, never one per decline. The caller
        # holds the lock and logs the line after releasing it.
        state = self._state
        current = status(state, now)
        if state.tripped_at is not None and state.tripped_at != self._noted_trip:
            first = self._noted_trip is None
            self._noted_trip, self._noted = state.tripped_at, current
            return _tripped_note(state) if first else _tripped_again_note(state, error)
        if state.tripped_at is None and self._noted_trip is not None:
            self._noted_trip, self._noted = None, current
            return _HEALED_NOTE
        if current == "trial" and self._noted != "trial":
            self._noted = current
            return _TRIAL_NOTE
        self._noted = current
        return None


_TRIAL_NOTE = "Offering this agent to Gjallar again after its failures: the next task decides."
_HEALED_NOTE = 'A task succeeded: answering Gjallar\'s "can you do this?" normally again.'


def _tripped_note(state: HealthState) -> str:
    return (
        f"{state.failures} tasks in a row failed ({_error_list(state.errors)}) "
        f"over {_duration(state.last_failure - state.first_failure)}. "
        'Answering Gjallar\'s "can you do this?" with a decline until a task succeeds; '
        f"offering again in {_duration(state.cooldown)}."
    )


def _tripped_again_note(state: HealthState, error: str) -> str:
    return (
        f'A task failed again ({error}). Declining Gjallar\'s "can you do this?" again; '
        f"offering again in {_duration(state.cooldown)}."
    )


def _error_list(errors: tuple[tuple[str, int], ...]) -> str:
    return ", ".join(f"{name} ×{count}" for name, count in errors)


def _duration(seconds: float) -> str:
    whole = math.floor(seconds)
    if whole < 120:
        return f"{whole} s"
    if whole < 7200:
        return f"{whole // 60} min"
    return f"{whole // 3600} h"


def _log(note: str | None) -> None:
    if note is not None:
        logger.warning(note)


def _trips(state: HealthState, policy: TaskHealth, now: float) -> bool:
    return (
        state.failures >= policy.trip_after
        and len(state.conversations) >= policy.min_conversations
        and now - state.first_failure >= policy.min_span_s
    )


def _with_conversation(
    seen: frozenset[str], conversation: str, policy: TaskHealth
) -> frozenset[str]:
    # Only whether the run reached min_conversations matters, so keep no more.
    if conversation in seen or len(seen) >= policy.min_conversations:
        return seen
    return seen | {conversation}


def _with_error(errors: tuple[tuple[str, int], ...], name: str) -> tuple[tuple[str, int], ...]:
    counts = dict(errors)
    if name in counts:
        counts[name] += 1
    elif len(counts) < _MAX_ERROR_NAMES:
        counts[name] = 1
    return tuple(counts.items())


def _require_integer(name: str, value: object, rule: str, low: int, high: object = None) -> None:
    whole = _is_number(value) and (isinstance(value, int) or float(value).is_integer())
    if not whole or value < low or (high is not None and value > high):  # type: ignore[operator]
        raise ValueError(f"invalid task_health.{name}: expected {rule}")


def _require_number(name: str, value: object, rule: str, ok: Callable[[float], bool]) -> None:
    if not _is_number(value) or not ok(value):  # type: ignore[arg-type]
        raise ValueError(f"invalid task_health.{name}: expected a finite number {rule}")


def _is_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    return isinstance(value, int) or math.isfinite(value)
