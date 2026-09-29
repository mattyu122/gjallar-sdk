# Task Health Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Both SDKs answer Gjallar's "can you do this?" with the existing decline verdict while the agent's recent tasks keep failing, and go back to normal on the next task that succeeds.

**Architecture:** A pure state machine (a frozen state record plus an explicit time) in a new harness module per SDK, held by a monitor that the harness pipeline consults where questions and tasks part ways. Tasks report their outcome to it; a tripped agent's question gets a pre-built decline, and registration's bare `probe` gets `RecentTasksFailed`, which the server sends through its existing `-32000` path. One shared JSON vector file pins the transitions, the validation messages and the decline bytes for pytest and vitest alike.

**Tech Stack:** Python 3.11 (dataclasses, threading, FastAPI `TestClient`, pytest); TypeScript on Node (zero runtime dependencies, vitest).

**Spec:** `docs/superpowers/specs/2026-09-29-task-health-decline-design.md`

## Global Constraints

- Both SDKs in the same change; wire shapes, defaults, messages and log text identical (CLAUDE.md, "THE ONE RULE").
- No wire change: the decline is `decline_verdict(...)`'s existing shape; the probe error rides the existing `-32000 "Internal handler error (<Class>)"`.
- Defaults: `trip_after=3`, `min_conversations=2`, `min_span_s=60`, `retry_after_s=120`, `max_retry_after_s=1800`.
- Decline reasoning, verbatim: `This agent is not taking tasks right now: its recent tasks failed.`
- Probe error class: `RecentTasksFailed`. The probe is the flagged message whose stripped text is exactly `probe`.
- Validation messages exactly as pinned in `tests/vectors/task_health.json`.
- Do NOT touch `pyproject.toml`, `src/gjallar/__init__.py`'s `__version__`, `typescript/package.json`, `typescript/package-lock.json`, `typescript/src/index.ts`'s `VERSION`, `CHANGELOG.md` or `tasks/todo.md`: 0.32.0's integrator owns them.
- No `git commit` / `git push` without the owner's explicit request. Every "Checkpoint" step below records progress only.
- No new dependency in either package.
- Python runs with `PYTHONPATH=src /Users/mattyu/AgentHub/gjallar-sdk/.venv/bin/python` (imports this worktree's `src`); TypeScript uses `typescript/node_modules` symlinked from the main checkout.
- ruff: line length 100; rules E, F, I, UP, B, SIM. Files under 800 lines; functions under 50.

---

### Task 0: Worktree test environment

**Files:** none tracked (`typescript/node_modules` is git-ignored).

- [ ] **Step 1: Link the main checkout's node_modules**

Run: `ln -s /Users/mattyu/AgentHub/gjallar-sdk/typescript/node_modules typescript/node_modules`

- [ ] **Step 2: Baseline both suites before any change**

Run: `PYTHONPATH=src /Users/mattyu/AgentHub/gjallar-sdk/.venv/bin/python -m pytest tests/ -q -x`
Expected: all pass.
Run: `cd typescript && npx tsc --noEmit && npx vitest run`
Expected: typecheck clean, all pass.

---

### Task 1: Shared vectors, the Python policy and its rules

**Files:**
- Create: `tests/vectors/task_health.json`
- Modify: `tests/vectors/README.md` (append a section)
- Create: `src/gjallar/harness/task_health.py`
- Create: `tests/test_task_health.py`

**Interfaces:**
- Produces (Python, `gjallar.harness.task_health`):
  - `TaskHealth(trip_after=3, min_conversations=2, min_span_s=60.0, retry_after_s=120.0, max_retry_after_s=1800.0)` — frozen dataclass; raises `ValueError` with the pinned messages.
  - `HealthState` — frozen dataclass: `failures: int`, `conversations: frozenset[str]`, `first_failure: float`, `last_failure: float`, `tripped_at: float | None`, `cooldown: float`, `errors: tuple[tuple[str, int], ...]`.
  - `Status = Literal["healthy", "tripped", "trial"]`
  - `status(state: HealthState, now: float) -> Status`
  - `after_failure(state, policy, *, now: float, started_at: float, conversation: str, error: str) -> HealthState`
  - `after_success(state, *, started_at: float) -> HealthState`
  - `PROBE_TEXT = "probe"`, `TRIPPED_REASONING`, `TRIPPED_VERDICT: str`, `class RecentTasksFailed(Exception)`, `answer_while_tripped(message: str) -> str`
- Produces (shared): `tests/vectors/task_health.json` keys `defaults`, `tripped_verdict`, `probe_error_class`, `invalid_policies[{policy, error}]`, `scenarios[{name, policy?, steps[{at, event: fail|ok|check, conversation?, started?, expect}]}]`.

- [ ] **Step 1: Write the shared vectors**

`tests/vectors/task_health.json`:

```json
{
  "about": "Task health (0.32.0): the rules by which a run of failed tasks makes the SDK answer Gjallar's question with a decline. Replayed by tests/test_task_health.py and typescript/tests/taskHealth.test.ts. Times are seconds on a monotonic clock. A step's 'started' (when the task's call began) defaults to its 'at'. After every step the state must be 'expect'; a 'check' step changes nothing.",
  "defaults": {"trip_after": 3, "min_conversations": 2, "min_span_s": 60, "retry_after_s": 120, "max_retry_after_s": 1800},
  "tripped_verdict": "{\"confidence\": 0.0, \"can_handle\": false, \"reasoning\": \"This agent is not taking tasks right now: its recent tasks failed.\", \"capabilities_matched\": []}",
  "probe_error_class": "RecentTasksFailed",
  "invalid_policies": [
    {"policy": {"trip_after": 0}, "error": "invalid task_health.trip_after: expected an integer >= 1"},
    {"policy": {"trip_after": 2.5}, "error": "invalid task_health.trip_after: expected an integer >= 1"},
    {"policy": {"trip_after": true}, "error": "invalid task_health.trip_after: expected an integer >= 1"},
    {"policy": {"trip_after": "3"}, "error": "invalid task_health.trip_after: expected an integer >= 1"},
    {"policy": {"min_conversations": 0}, "error": "invalid task_health.min_conversations: expected an integer from 1 to trip_after"},
    {"policy": {"min_conversations": 4}, "error": "invalid task_health.min_conversations: expected an integer from 1 to trip_after"},
    {"policy": {"min_span_s": -1}, "error": "invalid task_health.min_span_s: expected a finite number >= 0"},
    {"policy": {"min_span_s": null}, "error": "invalid task_health.min_span_s: expected a finite number >= 0"},
    {"policy": {"retry_after_s": 0}, "error": "invalid task_health.retry_after_s: expected a finite number > 0"},
    {"policy": {"max_retry_after_s": 60}, "error": "invalid task_health.max_retry_after_s: expected a finite number >= retry_after_s"}
  ],
  "scenarios": [
    {"name": "one conversation never trips it", "steps": [
      {"at": 0, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 30, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 61, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 120, "event": "fail", "conversation": "c1", "expect": "healthy"}]},
    {"name": "three failures from two conversations over a minute trip it", "steps": [
      {"at": 0, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 30, "event": "fail", "conversation": "c2", "expect": "healthy"},
      {"at": 60, "event": "fail", "conversation": "c1", "expect": "tripped"}]},
    {"name": "a burst shorter than the span trips it only once the span is reached", "steps": [
      {"at": 0, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 1, "event": "fail", "conversation": "c2", "expect": "healthy"},
      {"at": 2, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 59, "event": "fail", "conversation": "c2", "expect": "healthy"},
      {"at": 60, "event": "fail", "conversation": "c1", "expect": "tripped"}]},
    {"name": "a success clears the run", "steps": [
      {"at": 0, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 30, "event": "fail", "conversation": "c2", "expect": "healthy"},
      {"at": 40, "event": "ok", "expect": "healthy"},
      {"at": 60, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 90, "event": "fail", "conversation": "c2", "expect": "healthy"},
      {"at": 100, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 121, "event": "fail", "conversation": "c2", "expect": "tripped"}]},
    {"name": "while healthy even a success begun long ago clears the run", "steps": [
      {"at": 0, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 30, "event": "fail", "conversation": "c2", "expect": "healthy"},
      {"at": 61, "event": "ok", "started": -100, "expect": "healthy"},
      {"at": 62, "event": "fail", "conversation": "c1", "expect": "healthy"}]},
    {"name": "the cooldown ends in a trial and a success heals", "steps": [
      {"at": 0, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 30, "event": "fail", "conversation": "c2", "expect": "healthy"},
      {"at": 60, "event": "fail", "conversation": "c1", "expect": "tripped"},
      {"at": 179, "event": "check", "expect": "tripped"},
      {"at": 180, "event": "check", "expect": "trial"},
      {"at": 200, "event": "ok", "started": 190, "expect": "healthy"}]},
    {"name": "a failure in a trial trips it again and doubles the cooldown", "steps": [
      {"at": 0, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 30, "event": "fail", "conversation": "c2", "expect": "healthy"},
      {"at": 60, "event": "fail", "conversation": "c1", "expect": "tripped"},
      {"at": 200, "event": "fail", "conversation": "c3", "started": 190, "expect": "tripped"},
      {"at": 439, "event": "check", "expect": "tripped"},
      {"at": 440, "event": "check", "expect": "trial"},
      {"at": 450, "event": "fail", "conversation": "c3", "started": 445, "expect": "tripped"},
      {"at": 929, "event": "check", "expect": "tripped"},
      {"at": 930, "event": "check", "expect": "trial"}]},
    {"name": "the cooldown stops doubling at its cap", "policy": {"max_retry_after_s": 300}, "steps": [
      {"at": 0, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 30, "event": "fail", "conversation": "c2", "expect": "healthy"},
      {"at": 60, "event": "fail", "conversation": "c1", "expect": "tripped"},
      {"at": 180, "event": "fail", "conversation": "c3", "expect": "tripped"},
      {"at": 420, "event": "check", "expect": "trial"},
      {"at": 420, "event": "fail", "conversation": "c3", "expect": "tripped"},
      {"at": 719, "event": "check", "expect": "tripped"},
      {"at": 720, "event": "check", "expect": "trial"}]},
    {"name": "a failure while tripped moves the trial later without doubling", "steps": [
      {"at": 0, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 30, "event": "fail", "conversation": "c2", "expect": "healthy"},
      {"at": 60, "event": "fail", "conversation": "c1", "expect": "tripped"},
      {"at": 100, "event": "fail", "conversation": "c2", "started": 90, "expect": "tripped"},
      {"at": 219, "event": "check", "expect": "tripped"},
      {"at": 220, "event": "check", "expect": "trial"}]},
    {"name": "a success from a call begun before the trip does not heal", "steps": [
      {"at": 0, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 30, "event": "fail", "conversation": "c2", "expect": "healthy"},
      {"at": 60, "event": "fail", "conversation": "c1", "expect": "tripped"},
      {"at": 70, "event": "ok", "started": 50, "expect": "tripped"},
      {"at": 80, "event": "ok", "started": 60, "expect": "healthy"}]},
    {"name": "a failure from a call begun before the trip does not move the trial", "steps": [
      {"at": 0, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 30, "event": "fail", "conversation": "c2", "expect": "healthy"},
      {"at": 60, "event": "fail", "conversation": "c1", "expect": "tripped"},
      {"at": 150, "event": "fail", "conversation": "c2", "started": 55, "expect": "tripped"},
      {"at": 180, "event": "check", "expect": "trial"}]},
    {"name": "a success after a doubled cooldown restores the first one", "steps": [
      {"at": 0, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 30, "event": "fail", "conversation": "c2", "expect": "healthy"},
      {"at": 60, "event": "fail", "conversation": "c1", "expect": "tripped"},
      {"at": 180, "event": "fail", "conversation": "c3", "expect": "tripped"},
      {"at": 420, "event": "check", "expect": "trial"},
      {"at": 430, "event": "ok", "started": 425, "expect": "healthy"},
      {"at": 500, "event": "fail", "conversation": "c1", "expect": "healthy"},
      {"at": 530, "event": "fail", "conversation": "c2", "expect": "healthy"},
      {"at": 560, "event": "fail", "conversation": "c1", "expect": "tripped"},
      {"at": 679, "event": "check", "expect": "tripped"},
      {"at": 680, "event": "check", "expect": "trial"}]},
    {"name": "trip_after 1 with one conversation and no span trips it at once", "policy": {"trip_after": 1, "min_conversations": 1, "min_span_s": 0}, "steps": [
      {"at": 0, "event": "fail", "conversation": "c1", "expect": "tripped"}]}
  ]
}
```

Append to `tests/vectors/README.md`:

```markdown

## `task_health.json`

The rules of task health (0.32.0): when a run of failed tasks makes the SDK
answer Gjallar's "can you do this?" with a decline, when it offers the agent
again, and what heals it — as timed event sequences with the state after each
step, plus the policy validation messages and the exact decline bytes. Both
`tests/test_task_health.py` and `typescript/tests/taskHealth.test.ts` replay
it, so the two SDKs cannot drift on any of them. Written by hand from the
spec (`docs/superpowers/specs/2026-09-29-task-health-decline-design.md`), not
produced by either implementation.
```

- [ ] **Step 2: Write the failing tests**

`tests/test_task_health.py`:

```python
"""Task health: a run of failed tasks makes Gjallar's question get a decline.

The rules are pinned by tests/vectors/task_health.json, which the npm suite
(typescript/tests/taskHealth.test.ts) replays too.
"""

from __future__ import annotations

import json
import math
import pathlib

import pytest

from gjallar.harness.task_health import (
    TRIPPED_VERDICT,
    HealthState,
    RecentTasksFailed,
    TaskHealth,
    after_failure,
    after_success,
    answer_while_tripped,
    status,
)

VEC = json.loads(
    (pathlib.Path(__file__).parent / "vectors" / "task_health.json").read_text(encoding="utf-8")
)

QUESTION = (
    "GJALLAR SELF-EVALUATION REQUEST\nRate YOUR fit.\n"
    "<<<USER_TASK_START>>>\nbook a table for two\n<<<USER_TASK_END>>>"
)


def _policy(overrides: dict | None = None) -> TaskHealth:
    return TaskHealth(**{**VEC["defaults"], **(overrides or {})})


# --- The rules (shared vectors) -------------------------------------------------


@pytest.mark.parametrize("scenario", VEC["scenarios"], ids=lambda s: s["name"])
def test_the_rules_follow_the_shared_scenarios(scenario):
    policy = _policy(scenario.get("policy"))
    state = HealthState()
    for step in scenario["steps"]:
        at = step["at"]
        started = step.get("started", at)
        if step["event"] == "fail":
            state = after_failure(
                state,
                policy,
                now=at,
                started_at=started,
                conversation=step["conversation"],
                error="NotFoundError",
            )
        elif step["event"] == "ok":
            state = after_success(state, started_at=started)
        assert status(state, at) == step["expect"], f"{scenario['name']} at t={at}"


@pytest.mark.parametrize("case", VEC["invalid_policies"], ids=lambda c: c["error"])
def test_a_bad_policy_is_refused_when_it_is_built(case):
    with pytest.raises(ValueError) as caught:
        _policy(case["policy"])
    assert str(caught.value) == case["error"]


@pytest.mark.parametrize("name", ["min_span_s", "retry_after_s", "max_retry_after_s"])
def test_an_infinite_time_is_refused(name):
    with pytest.raises(ValueError, match=name):
        TaskHealth(**{name: math.inf})


def test_the_defaults_are_the_pinned_ones():
    assert TaskHealth() == _policy()


def test_an_integral_float_is_an_integer_as_in_javascript():
    assert TaskHealth(trip_after=3.0).trip_after == 3


# --- What a tripped agent answers ----------------------------------------------


def test_the_decline_and_the_probe_error_are_the_pinned_ones():
    assert TRIPPED_VERDICT == VEC["tripped_verdict"]
    assert RecentTasksFailed.__name__ == VEC["probe_error_class"]


@pytest.mark.parametrize("probe", ["probe", "  probe\n"])
def test_only_the_probe_word_gets_the_error(probe):
    with pytest.raises(RecentTasksFailed):
        answer_while_tripped(probe)


@pytest.mark.parametrize("text", [QUESTION, "probe please", "PROBE", ""])
def test_everything_else_gets_the_decline(text):
    assert answer_while_tripped(text) == TRIPPED_VERDICT
```

- [ ] **Step 3: Run the tests to see them fail**

Run: `PYTHONPATH=src /Users/mattyu/AgentHub/gjallar-sdk/.venv/bin/python -m pytest tests/test_task_health.py -q`
Expected: collection error, `ModuleNotFoundError: No module named 'gjallar.harness.task_health'`.

- [ ] **Step 4: Write the module**

`src/gjallar/harness/task_health.py`:

```python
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

What counts: a task's handler, through the output filters, raising any
``Exception`` but ``HarnessReject`` is a failure; a reply or a ``NeedInput``
is a success. Guard rejections, input validators and cancellation are
neither. Once tripped, only calls that started at or after the latest trip
count, so a slow call begun before the outage cannot heal the agent. The
state lives in this process and a restart clears it: a redeploy is how an
operator fixes a removed API.
"""

from __future__ import annotations

import logging
import math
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


def _require_integer(
    name: str, value: object, rule: str, low: int, high: object = None
) -> None:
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
```


- [ ] **Step 5: Run the tests to see them pass**

Run: `PYTHONPATH=src /Users/mattyu/AgentHub/gjallar-sdk/.venv/bin/python -m pytest tests/test_task_health.py -q`
Expected: all pass.

- [ ] **Step 6: Lint**

Run: `/Users/mattyu/AgentHub/gjallar-sdk/.venv/bin/ruff check src/gjallar/harness/task_health.py tests/test_task_health.py && /Users/mattyu/AgentHub/gjallar-sdk/.venv/bin/ruff format --check src/gjallar/harness/task_health.py tests/test_task_health.py`
Expected: clean (run `ruff format` on the two files if the check fails).

- [ ] **Step 7: Checkpoint** — no commit; tick the boxes above.

---

### Task 2: The Python monitor — one shared state, one log line per change

**Files:**
- Modify: `src/gjallar/harness/task_health.py` (append the monitor and its notes)
- Modify: `tests/test_task_health.py` (append monitor tests)

**Interfaces:**
- Consumes: Task 1's `TaskHealth`, `HealthState`, `status`, `after_failure`, `after_success`.
- Produces: `TaskHealthMonitor(policy: TaskHealth, *, clock: Callable[[], float] | None = None)` with `now() -> float`, `declining() -> bool`, `failed(*, started_at: float, conversation: str, error: str) -> None`, `succeeded(*, started_at: float) -> None`. Logs on logger `gjallar.harness.task_health` at WARNING, exactly:
  - tripped: `{n} tasks in a row failed ({Name ×k, ...}) over {span}. Answering Gjallar's "can you do this?" with a decline until a task succeeds; offering again in {cooldown}.`
  - tripped again: `A task failed again ({Name}). Declining Gjallar's "can you do this?" again; offering again in {cooldown}.`
  - trial: `Offering this agent to Gjallar again after its failures: the next task decides.`
  - healed: `A task succeeded: answering Gjallar's "can you do this?" normally again.`
  - durations: whole seconds below 120 → `N s`; below 7200 → `N min` (floor); else `N h` (floor).

- [ ] **Step 1: Write the failing tests** (append to `tests/test_task_health.py`; add `import logging`, `import threading`, `from collections.abc import Iterator`, `from contextlib import contextmanager` to its imports and `TaskHealthMonitor` to the `gjallar.harness.task_health` import)

```python
# --- The monitor -----------------------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@contextmanager
def _captured(name: str) -> Iterator[list[logging.LogRecord]]:
    """This logger's records, whatever serve() did to the 'gjallar' logger's propagation."""
    handler = _Records()
    log = logging.getLogger(name)
    previous = log.level
    log.addHandler(handler)
    log.setLevel(logging.DEBUG)
    try:
        yield handler.records
    finally:
        log.removeHandler(handler)
        log.setLevel(previous)


def _trip(monitor: TaskHealthMonitor, clock: _Clock) -> None:
    for at, conversation in ((0.0, "c1"), (30.0, "c2"), (60.0, "c1")):
        clock.now = at
        monitor.failed(started_at=at, conversation=conversation, error="NotFoundError")


TRIPPED_LINE = (
    "3 tasks in a row failed (NotFoundError ×3) over 60 s. Answering Gjallar's "
    '"can you do this?" with a decline until a task succeeds; offering again in 2 min.'
)
TRIAL_LINE = "Offering this agent to Gjallar again after its failures: the next task decides."
HEALED_LINE = "A task succeeded: answering Gjallar's \"can you do this?\" normally again."


def test_the_monitor_logs_each_change_of_state_once():
    clock = _Clock()
    monitor = TaskHealthMonitor(TaskHealth(), clock=clock)
    with _captured("gjallar.harness.task_health") as records:
        _trip(monitor, clock)
        assert monitor.declining() is True
        assert monitor.declining() is True
        clock.now = 180.0
        assert monitor.declining() is False
        assert monitor.declining() is False
        monitor.succeeded(started_at=179.0)
    assert [r.getMessage() for r in records] == [TRIPPED_LINE, TRIAL_LINE, HEALED_LINE]
    assert {r.levelno for r in records} == {logging.WARNING}


def test_a_failed_trial_logs_the_longer_wait():
    clock = _Clock()
    monitor = TaskHealthMonitor(TaskHealth(), clock=clock)
    _trip(monitor, clock)
    with _captured("gjallar.harness.task_health") as records:
        clock.now = 200.0
        monitor.failed(started_at=190.0, conversation="c3", error="NotFoundError")
    assert [r.getMessage() for r in records] == [
        "A task failed again (NotFoundError). Declining Gjallar's \"can you do this?\" "
        "again; offering again in 4 min."
    ]


def test_many_threads_failing_at_once_lose_no_failure():
    monitor = TaskHealthMonitor(
        TaskHealth(trip_after=64, min_conversations=2, min_span_s=0), clock=lambda: 0.0
    )
    barrier = threading.Barrier(64)

    def fail(i: int) -> None:
        barrier.wait()
        monitor.failed(started_at=0.0, conversation=f"c{i}", error="NotFoundError")

    threads = [threading.Thread(target=fail, args=(i,)) for i in range(64)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert monitor.declining() is True
```

- [ ] **Step 2: Run them to see them fail**

Run: `PYTHONPATH=src /Users/mattyu/AgentHub/gjallar-sdk/.venv/bin/python -m pytest tests/test_task_health.py -q`
Expected: `ImportError: cannot import name 'TaskHealthMonitor'`.

- [ ] **Step 3: Append the monitor** to `src/gjallar/harness/task_health.py` (after `answer_while_tripped`), and add `import threading` and `import time` to its imports:

```python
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
_HEALED_NOTE = "A task succeeded: answering Gjallar's \"can you do this?\" normally again."


def _tripped_note(state: HealthState) -> str:
    return (
        f"{state.failures} tasks in a row failed ({_error_list(state.errors)}) "
        f"over {_duration(state.last_failure - state.first_failure)}. "
        "Answering Gjallar's \"can you do this?\" with a decline until a task succeeds; "
        f"offering again in {_duration(state.cooldown)}."
    )


def _tripped_again_note(state: HealthState, error: str) -> str:
    return (
        f"A task failed again ({error}). Declining Gjallar's \"can you do this?\" again; "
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
```

- [ ] **Step 4: Run the tests to see them pass**

Run: `PYTHONPATH=src /Users/mattyu/AgentHub/gjallar-sdk/.venv/bin/python -m pytest tests/test_task_health.py -q`
Expected: all pass.

- [ ] **Step 5: Lint** (as Task 1 Step 6). **Checkpoint** — no commit.

---

### Task 3: Wire it into the Python pipeline and server

**Files:**
- Modify: `src/gjallar/harness/__init__.py` (import; `HarnessConfig.task_health`; `compose(..., clock=None)`; `run` split into `run` / `_run_task` / `_finish`)
- Modify: `src/gjallar/server.py` (import `RecentTasksFailed`; warning instead of traceback)
- Modify: `src/gjallar/__init__.py` (export `TaskHealth`)
- Modify: `tests/test_task_health.py` (pipeline and wire tests)

**Interfaces:**
- Consumes: `TaskHealth`, `TaskHealthMonitor`, `answer_while_tripped`, `RecentTasksFailed`, `TRIPPED_VERDICT`.
- Produces: `HarnessConfig(task_health: TaskHealth | None = TaskHealth())`; `compose(agent, cfg, *, clock: Callable[[], float] | None = None)`; `gjallar.TaskHealth`.

- [ ] **Step 1: Write the failing tests** (append to `tests/test_task_health.py`; add imports `from asyncio import CancelledError`, `from fastapi.testclient import TestClient`, `from gjallar import GjallarAgent, build_agent`, `from gjallar.harness import HarnessConfig, compose`, `from gjallar.harness.errors import HarnessReject`, `from gjallar.models import AgentContext`, `from gjallar.needs import NeedInput, need_input`)

```python
# --- In the pipeline ---------------------------------------------------------------

YES = '{"confidence": 0.9, "can_handle": true, "reasoning": "tables", "capabilities_matched": ["x"]}'


class _Task:
    """A task handler that fails until told otherwise, and remembers what it got."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.error: type[BaseException] | None = RuntimeError
        self.reply: object = "done"

    def __call__(self, message: str, ctx: AgentContext) -> object:
        self.calls.append(message)
        if self.error is not None:
            raise self.error("the vendor answered 404")
        return self.reply


class _Evaluator:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, message: str, ctx: AgentContext) -> str:
        self.calls.append(message)
        return YES


def _pipeline(task, evaluator=None, **config):
    agent = GjallarAgent(name="Health", capabilities=[{"id": "x", "name": "X"}])
    agent.invoke(task)
    if evaluator is not None:
        agent.register_eval_handler(evaluator)
    settings = {
        "signature_mode": "open",
        "rate_limit": None,
        "task_health": TaskHealth(min_span_s=0),
        **config,
    }
    return compose(agent, HarnessConfig(**settings), clock=lambda: 0.0)


def _run(pipeline, message: str, *, is_eval: bool = False, conversation: str = "c1"):
    return pipeline.run(
        message=message,
        ctx=AgentContext(context_id=conversation, task_id="t1"),
        client_ip="203.0.113.7",
        gjallar_meta={},
        request_id="r1",
        is_eval=is_eval,
    )


def _fail(pipeline, count: int = 3, error: type[BaseException] = RuntimeError) -> None:
    for i in range(count):
        with pytest.raises(error):
            _run(pipeline, "book a table", conversation=f"c{i}")


def test_harness_config_carries_the_default_policy_and_refuses_a_stranger():
    assert HarnessConfig().task_health == TaskHealth()
    assert HarnessConfig(task_health=None).task_health is None
    with pytest.raises(TypeError, match="task_health"):
        HarnessConfig(task_health={"trip_after": 3})


def test_a_healthy_agent_answers_the_question_as_before():
    task, evaluator = _Task(), _Evaluator()
    pipeline = _pipeline(task, evaluator)
    _fail(pipeline, count=2)
    assert _run(pipeline, QUESTION, is_eval=True) == YES
    assert evaluator.calls == [QUESTION]


def test_a_tripped_agent_declines_without_calling_the_evaluator_or_the_handler():
    task, evaluator = _Task(), _Evaluator()
    pipeline = _pipeline(task, evaluator)
    _fail(pipeline)
    task.calls.clear()
    assert _run(pipeline, QUESTION, is_eval=True) == TRIPPED_VERDICT
    assert evaluator.calls == []
    assert task.calls == []


def test_a_tripped_agent_answers_the_probe_with_recent_tasks_failed():
    pipeline = _pipeline(_Task(), _Evaluator())
    _fail(pipeline)
    with pytest.raises(RecentTasksFailed):
        _run(pipeline, "probe", is_eval=True)


def test_without_eval_llm_the_question_no_longer_reaches_the_broken_handler():
    task = _Task()
    pipeline = _pipeline(task)
    _fail(pipeline)
    task.calls.clear()
    assert _run(pipeline, QUESTION, is_eval=True) == TRIPPED_VERDICT
    assert task.calls == []


def test_tasks_still_run_while_tripped_and_one_success_heals():
    task, evaluator = _Task(), _Evaluator()
    pipeline = _pipeline(task, evaluator)
    _fail(pipeline)
    task.error = None
    assert _run(pipeline, "book a table", conversation="c9") == "done"
    assert _run(pipeline, QUESTION, is_eval=True) == YES


def test_a_request_for_more_input_counts_as_a_success():
    task, evaluator = _Task(), _Evaluator()
    pipeline = _pipeline(task, evaluator)
    _fail(pipeline, count=2)
    task.error, task.reply = None, need_input("date", "Which date?")
    assert isinstance(_run(pipeline, "book a table"), NeedInput)
    task.error = RuntimeError
    _fail(pipeline, count=2)
    assert _run(pipeline, QUESTION, is_eval=True) == YES


def test_an_output_filter_that_raises_fails_the_task():
    def broken_filter(reply: str) -> str:
        raise RuntimeError("filter bug")

    task, evaluator = _Task(), _Evaluator()
    task.error = None
    pipeline = _pipeline(task, evaluator, output_filters=[broken_filter])
    _fail(pipeline)
    assert _run(pipeline, QUESTION, is_eval=True) == TRIPPED_VERDICT


def test_rejections_validators_and_cancellation_do_not_count():
    def reject(message: str, ctx: AgentContext) -> str:
        raise HarnessReject(
            http_status=429, rpc_code=-32002, reason="busy", what="w", why="y", fix="f"
        )

    def refuse_order_99(message: str) -> str:
        if message == "order 99":
            raise ValueError("no such order")
        return message

    evaluator = _Evaluator()
    pipeline = _pipeline(reject, evaluator, input_validators=[refuse_order_99])
    _fail(pipeline, error=HarnessReject)
    for i in range(3):
        with pytest.raises(ValueError):
            _run(pipeline, "order 99", conversation=f"c{i}")
    assert _run(pipeline, QUESTION, is_eval=True) == YES

    cancelled = _Task()
    cancelled.error = CancelledError
    pipeline = _pipeline(cancelled, evaluator)
    _fail(pipeline, error=CancelledError)
    assert _run(pipeline, QUESTION, is_eval=True) == YES


def test_task_health_none_switches_it_off():
    task, evaluator = _Task(), _Evaluator()
    pipeline = _pipeline(task, evaluator, task_health=None)
    _fail(pipeline, count=5)
    assert _run(pipeline, QUESTION, is_eval=True) == YES


# --- Over /a2a -------------------------------------------------------------------


def _client(task, evaluator=None) -> TestClient:
    agent = build_agent(
        name="Health",
        capabilities=["x"],
        handler=task,
        eval_llm=evaluator,
        harness=HarnessConfig(rate_limit=None, task_health=TaskHealth(min_span_s=0)),
    )
    return TestClient(agent.create_app())


def _send(text: str, *, flagged: bool = False, conversation: str = "c1") -> dict:
    params: dict = {
        "message": {
            "messageId": "m1",
            "role": "ROLE_USER",
            "contextId": conversation,
            "parts": [{"text": text, "mediaType": "text/plain"}],
        }
    }
    if flagged:
        params["metadata"] = {"gjallar": {"intent": "self_evaluate"}}
    return {"jsonrpc": "2.0", "id": "1", "method": "message/send", "params": params}


def _trip_over_a2a(client: TestClient) -> None:
    for i in range(3):
        r = client.post("/a2a", json=_send("book a table", conversation=f"c{i}"))
        assert r.json()["error"] == {
            "code": -32000,
            "message": "Internal handler error (RuntimeError)",
        }


def _reply_text(r) -> str:
    return r.json()["result"]["artifacts"][0]["parts"][0]["text"]


def test_over_a2a_a_tripped_agent_sends_the_decline():
    client = _client(_Task(), _Evaluator())
    _trip_over_a2a(client)
    r = client.post("/a2a", json=_send(QUESTION, flagged=True))
    assert r.status_code == 200
    assert _reply_text(r) == VEC["tripped_verdict"]


def test_over_a2a_the_probe_gets_the_handler_error_and_one_warning():
    client = _client(_Task(), _Evaluator())
    _trip_over_a2a(client)
    with _captured("gjallar.server") as records:
        r = client.post("/a2a", json=_send("probe", flagged=True))
    assert r.status_code == 200
    assert r.json()["error"] == {
        "code": -32000,
        "message": f"Internal handler error ({VEC['probe_error_class']})",
    }
    about_it = [rec for rec in records if "RecentTasksFailed" in rec.getMessage()]
    assert [rec.levelno for rec in about_it] == [logging.WARNING]
    assert about_it[0].exc_info is None


def test_over_the_direct_route_failures_count_too():
    client = _client(_Task(), _Evaluator())
    for i in range(3):
        r = client.post("/a2a", json={"message": "book a table", "context_id": f"c{i}"})
        assert r.status_code == 500
    r = client.post("/a2a", json=_send(QUESTION, flagged=True))
    assert _reply_text(r) == VEC["tripped_verdict"]
```

- [ ] **Step 2: Run them to see them fail**

Run: `PYTHONPATH=src /Users/mattyu/AgentHub/gjallar-sdk/.venv/bin/python -m pytest tests/test_task_health.py -q`
Expected: failures — `HarnessConfig` has no `task_health`, `compose` has no `clock`.

- [ ] **Step 3: `src/gjallar/harness/__init__.py`**

After `from gjallar import needs` add:

```python
from gjallar.harness.task_health import TaskHealth
```

In `HarnessConfig`, after `auto_needs: bool = False`:

```python
    # Decline Gjallar's "can you do this?" while this agent's recent tasks keep
    # failing (see gjallar.harness.task_health). None switches it off.
    task_health: TaskHealth | None = field(default_factory=TaskHealth)
```

At the end of `HarnessConfig.__post_init__`:

```python
        if self.task_health is not None and not isinstance(self.task_health, TaskHealth):
            raise TypeError(
                f"invalid task_health {self.task_health!r}: expected a TaskHealth or None"
            )
```

Replace `compose` from its signature to the end of the file with:

```python
def compose(agent, cfg: HarnessConfig, *, clock: Callable[[], float] | None = None):
    """Build the ordered guard pipeline bound to an agent + config.

    Returns an object exposing ``run(message, ctx, client_ip, gjallar_meta,
    request_id, is_eval) -> str`` that raises
    :class:`gjallar.harness.errors.HarnessReject` on a guard failure and applies
    graceful fallback if the handler raises. ``clock`` replaces the monotonic
    clock task health reads, for tests.
    """
    from gjallar.harness.errors import HarnessReject
    from gjallar.harness.guards import (
        InputGuard,
        OutputGuard,
        RateLimitGuard,
        SizeLimitGuard,
    )
    from gjallar.harness.signature import SignatureGate
    from gjallar.harness.task_health import TaskHealthMonitor, answer_while_tripped

    size = SizeLimitGuard(cfg)
    rate = RateLimitGuard(cfg)
    sig = SignatureGate(cfg, agent)
    inp = InputGuard(cfg)
    out = OutputGuard(cfg)
    health = (
        TaskHealthMonitor(cfg.task_health, clock=clock) if cfg.task_health is not None else None
    )

    class _Pipeline:
        def check_cheap(  # unchanged body, docstring kept as it is
            self,
            *,
            message,
            ctx,
            client_ip,
            gjallar_meta,
            request_id,
        ) -> None:
            ...

        def run(
            self,
            *,
            message,
            ctx,
            client_ip,
            gjallar_meta,
            request_id,
            is_eval,
            skip_cheap_guards=False,
        ):
            guard_ctx = GuardContext(
                message=message,
                agent_context=ctx,
                client_ip=client_ip,
                gjallar_meta=gjallar_meta,
                request_id=request_id,
            )
            # (the existing comment about cheap rejects and skip_cheap_guards)
            if not skip_cheap_guards:
                size.check(guard_ctx)
                rate.check(guard_ctx)
            sig.check(guard_ctx)
            guard_ctx.message = inp.apply(guard_ctx)
            # Task health: while this agent's recent tasks keep failing, the
            # question is answered here — the decline, or RecentTasksFailed for
            # registration's probe — and reaches neither eval_llm nor the handler.
            if is_eval and health is not None and health.declining():
                return answer_while_tripped(message)
            # (the existing auto-recall block, unchanged)
            text_protocol = cfg.auto_needs and not is_eval
            if text_protocol:
                guard_ctx.message = needs.with_instruction(guard_ctx.message)
            if is_eval:
                answer = (
                    agent.handle_eval_invoke
                    if agent._eval_handler is not None
                    else agent.handle_invoke
                )
                return self._finish(answer(guard_ctx.message, ctx), text_protocol)
            return self._run_task(guard_ctx.message, ctx, text_protocol)

        def _run_task(self, message, ctx, text_protocol):
            """Run a task, telling task health how it went."""
            if health is None:
                return self._finish(agent.handle_invoke(message, ctx), text_protocol)
            started_at = health.now()
            try:
                result = self._finish(agent.handle_invoke(message, ctx), text_protocol)
            except HarnessReject:
                raise
            except Exception as exc:
                health.failed(
                    started_at=started_at,
                    conversation=str(getattr(ctx, "context_id", "") or ""),
                    error=type(exc).__name__,
                )
                raise
            health.succeeded(started_at=started_at)
            return result

        def _finish(self, reply, text_protocol):
            # A need is not a reply to filter or cap — it was bounded when it
            # was built — and one recorded through the tool form outranks
            # whatever the model wrote after calling it.
            recorded = needs.take_recorded()
            if recorded is not None:
                return recorded
            if isinstance(reply, needs.NeedInput):
                return reply
            if text_protocol:
                marked = needs.parse_marked(reply)
                if marked is not None:
                    return marked
            return out.apply(reply)

    return _Pipeline()
```

(`check_cheap`'s body and the two existing comments marked above stay exactly as they are; `Callable` is already imported.)

- [ ] **Step 4: `src/gjallar/server.py`**

Imports, after `from gjallar.harness.errors import HarnessReject as _HarnessReject`:

```python
from gjallar.harness.task_health import RecentTasksFailed
```

In `_handle_message_send`, replace the body of `except Exception as e:` up to the `return JSONResponse(` with:

```python
        except Exception as e:
            if isinstance(e, RecentTasksFailed):
                # Registration's probe, answered on purpose while this agent's
                # recent tasks keep failing; the task-health log already said
                # why, so one line rather than a traceback.
                logger.warning(
                    "answered registration's probe with RecentTasksFailed | req=%s", request_id
                )
            else:
                # See note above: full traceback to logs, exception class only
                # on the wire so we don't leak handler-side detail.
                logger.exception(
                    "Agent %s failed (message/send, intent=%s) req=%s",
                    "eval handler" if is_eval and agent._eval_handler else "invoke handler",
                    "self_evaluate" if is_eval else "task",
                    request_id,
                )
```

(the `return JSONResponse({... -32000 ...})` that follows is unchanged).

- [ ] **Step 5: `src/gjallar/__init__.py`**

Change `from gjallar.harness import HarnessConfig` to `from gjallar.harness import HarnessConfig, TaskHealth`, and add `"TaskHealth",` to `__all__` right after `"HarnessConfig",`.

- [ ] **Step 6: Run the new tests, then the whole suite**

Run: `PYTHONPATH=src /Users/mattyu/AgentHub/gjallar-sdk/.venv/bin/python -m pytest tests/test_task_health.py -q`
Expected: all pass.
Run: `PYTHONPATH=src /Users/mattyu/AgentHub/gjallar-sdk/.venv/bin/python -m pytest tests/ -q`
Expected: all pass. A pre-existing test that now trips an agent by failing three tasks from two conversations within a test (default `min_span_s=60` makes that impossible in real time, so none should) would be the one to look at.

- [ ] **Step 7: Lint** — `ruff check src tests` and `ruff format --check` on the changed files. **Checkpoint** — no commit.

---

### Task 4: The TypeScript policy, rules and monitor

**Files:**
- Create: `typescript/src/harness/taskHealth.ts`
- Create: `typescript/tests/taskHealth.test.ts`

**Interfaces:**
- Produces (TS, `harness/taskHealth.ts`):
  - `class TaskHealth { tripAfter; minConversations; minSpanS; retryAfterS; maxRetryAfterS }`, `new TaskHealth(init?: TaskHealthInit)`; throws `Error` with the pinned messages (snake_case names, as Python).
  - `interface TaskHealthInit { tripAfter?; minConversations?; minSpanS?; retryAfterS?; maxRetryAfterS? }`
  - `interface HealthState { failures; conversations: readonly string[]; firstFailure; lastFailure; trippedAt: number | null; cooldown; errors: readonly (readonly [string, number])[] }`, `const HEALTHY: HealthState`
  - `type Status = "healthy" | "tripped" | "trial"`
  - `statusAt(state, now): Status`; `afterFailure(state, policy, {now, startedAt, conversation, error}): HealthState`; `afterSuccess(state, {startedAt}): HealthState`
  - `PROBE_TEXT`, `TRIPPED_REASONING`, `TRIPPED_VERDICT`, `class RecentTasksFailed extends Error`, `answerWhileTripped(message): string`
  - `class TaskHealthMonitor(policy, clock?: () => number)` with `now()`, `declining()`, `failed({startedAt, conversation, error})`, `succeeded({startedAt})`; logs through `logger.warning` the same text as Python.
  - `errorName(e: unknown): string` — the class name server.ts puts on the wire.

- [ ] **Step 1: Write the failing tests**

`typescript/tests/taskHealth.test.ts` (Task 5 appends its pipeline and wire tests to this file):

```ts
/**
 * Task health: a run of failed tasks makes Gjallar's question get a decline.
 * Mirrors ../tests/test_task_health.py; the rules, the validation messages and
 * the decline bytes come from the shared ../tests/vectors/task_health.json.
 */

import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setGjallarLogLevel } from "../src/logger.js";
import {
  HEALTHY,
  RecentTasksFailed,
  TRIPPED_VERDICT,
  TaskHealth,
  TaskHealthMonitor,
  afterFailure,
  afterSuccess,
  answerWhileTripped,
  statusAt,
} from "../src/harness/taskHealth.js";
import type { HealthState, TaskHealthInit } from "../src/harness/taskHealth.js";

interface Step {
  at: number;
  event: "fail" | "ok" | "check";
  conversation?: string;
  started?: number;
  expect: string;
}

const VEC = JSON.parse(
  readFileSync(new URL("../../tests/vectors/task_health.json", import.meta.url), "utf-8"),
) as {
  defaults: Record<string, unknown>;
  tripped_verdict: string;
  probe_error_class: string;
  invalid_policies: { policy: Record<string, unknown>; error: string }[];
  scenarios: { name: string; policy?: Record<string, unknown>; steps: Step[] }[];
};

const CAMEL: Record<string, keyof TaskHealthInit> = {
  trip_after: "tripAfter",
  min_conversations: "minConversations",
  min_span_s: "minSpanS",
  retry_after_s: "retryAfterS",
  max_retry_after_s: "maxRetryAfterS",
};

function policy(overrides: Record<string, unknown> = {}): TaskHealth {
  const init: Record<string, unknown> = {};
  for (const [key, value] of Object.entries({ ...VEC.defaults, ...overrides })) {
    init[CAMEL[key]] = value;
  }
  return new TaskHealth(init as TaskHealthInit);
}

const QUESTION =
  "GJALLAR SELF-EVALUATION REQUEST\nRate YOUR fit.\n" +
  "<<<USER_TASK_START>>>\nbook a table for two\n<<<USER_TASK_END>>>";

beforeEach(() => {
  setGjallarLogLevel("warning");
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("task health rules (shared vectors)", () => {
  for (const scenario of VEC.scenarios) {
    it(scenario.name, () => {
      const rules = policy(scenario.policy);
      let state: HealthState = HEALTHY;
      for (const step of scenario.steps) {
        const startedAt = step.started ?? step.at;
        if (step.event === "fail") {
          state = afterFailure(state, rules, {
            now: step.at,
            startedAt,
            conversation: step.conversation ?? "",
            error: "NotFoundError",
          });
        } else if (step.event === "ok") {
          state = afterSuccess(state, { startedAt });
        }
        expect(statusAt(state, step.at), `${scenario.name} at t=${step.at}`).toBe(step.expect);
      }
    });
  }

  for (const c of VEC.invalid_policies) {
    it(`refuses ${JSON.stringify(c.policy)} when it is built`, () => {
      expect(() => policy(c.policy)).toThrow(new Error(c.error));
    });
  }

  it("refuses an infinite time", () => {
    for (const key of ["minSpanS", "retryAfterS", "maxRetryAfterS"] as const) {
      expect(() => new TaskHealth({ [key]: Infinity })).toThrow(/task_health\./);
    }
  });

  it("has the pinned defaults", () => {
    expect({ ...new TaskHealth() }).toEqual({ ...policy() });
  });
});

describe("what a tripped agent answers", () => {
  it("is the pinned decline, and the pinned error class", () => {
    expect(TRIPPED_VERDICT).toBe(VEC.tripped_verdict);
    expect(new RecentTasksFailed().name).toBe(VEC.probe_error_class);
    expect(RecentTasksFailed.name).toBe(VEC.probe_error_class);
  });

  it("gives only the probe word the error", () => {
    expect(() => answerWhileTripped("probe")).toThrow(RecentTasksFailed);
    expect(() => answerWhileTripped("  probe\n")).toThrow(RecentTasksFailed);
    for (const text of [QUESTION, "probe please", "PROBE", ""]) {
      expect(answerWhileTripped(text)).toBe(TRIPPED_VERDICT);
    }
  });
});

describe("TaskHealthMonitor", () => {
  const TRIPPED_LINE =
    "[gjallar] 3 tasks in a row failed (NotFoundError ×3) over 60 s. Answering Gjallar's " +
    '"can you do this?" with a decline until a task succeeds; offering again in 2 min.';
  const TRIAL_LINE =
    "[gjallar] Offering this agent to Gjallar again after its failures: the next task decides.";
  const HEALED_LINE =
    '[gjallar] A task succeeded: answering Gjallar\'s "can you do this?" normally again.';

  function trip(monitor: TaskHealthMonitor, setNow: (t: number) => void): void {
    for (const [at, conversation] of [
      [0, "c1"],
      [30, "c2"],
      [60, "c1"],
    ] as const) {
      setNow(at);
      monitor.failed({ startedAt: at, conversation, error: "NotFoundError" });
    }
  }

  it("logs each change of state once", () => {
    let now = 0;
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const monitor = new TaskHealthMonitor(new TaskHealth(), () => now);
    trip(monitor, (t) => {
      now = t;
    });
    expect(monitor.declining()).toBe(true);
    expect(monitor.declining()).toBe(true);
    now = 180;
    expect(monitor.declining()).toBe(false);
    expect(monitor.declining()).toBe(false);
    monitor.succeeded({ startedAt: 179 });
    expect(warn.mock.calls.map((call) => call[0])).toEqual([TRIPPED_LINE, TRIAL_LINE, HEALED_LINE]);
  });

  it("logs the longer wait after a failed trial", () => {
    let now = 0;
    const monitor = new TaskHealthMonitor(new TaskHealth(), () => now);
    trip(monitor, (t) => {
      now = t;
    });
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    now = 200;
    monitor.failed({ startedAt: 190, conversation: "c3", error: "NotFoundError" });
    expect(warn.mock.calls.map((call) => call[0])).toEqual([
      '[gjallar] A task failed again (NotFoundError). Declining Gjallar\'s "can you do this?" ' +
        "again; offering again in 4 min.",
    ]);
  });
});
```

- [ ] **Step 2: Run them to see them fail**

Run: `cd typescript && npx vitest run tests/taskHealth.test.ts`
Expected: FAIL — cannot resolve `../src/harness/taskHealth.js`.

- [ ] **Step 3: Write the module**

`typescript/src/harness/taskHealth.ts`:

```ts
/**
 * Task health: decline Gjallar's question while this agent's recent tasks
 * keep failing (Python: `gjallar.harness.task_health`).
 *
 * With `evalLlm` a cheap model answers Gjallar's "can you do this?" and the
 * main handler never sees it, so a handler that has broken for good — the
 * vendor removed the API it calls — leaves an agent that answers "yes",
 * passes registration and fails every task. The SDK keeps the run of tasks
 * that failed in a row. Once `tripAfter` of them, from `minConversations`
 * conversations, span at least `minSpanS` seconds, the agent is tripped:
 * Gjallar's question gets a decline at once, from neither the model nor the
 * handler, and registration's bare `probe` gets `RecentTasksFailed`, which
 * the server sends as its usual `-32000` handler error. Tasks still run, and
 * one that succeeds heals the agent. `retryAfterS` after the last failure it
 * answers normally again and the next task decides; a failure then doubles
 * the wait, up to `maxRetryAfterS`.
 *
 * A run in time, not the error's type, because a 404 is what a removed API
 * answers and also what a customer asking for a missing order causes. A
 * decline, not an error, because Gjallar reads an error, a timeout or a
 * verdict-less reply as "yes, 50% sure". Every thrown value but a
 * `HarnessReject` from the handler (or an output filter) is a failure; a
 * reply or a `NeedInput` is a success. Once tripped, only calls that started
 * at or after the latest trip count. State lives in this process; a restart
 * clears it. The rules are pinned by ../../tests/vectors/task_health.json.
 */

import { declineVerdict, pyStrip } from "../evaluation.js";
import { logger } from "../logger.js";

export type Status = "healthy" | "tripped" | "trial";

/** Registration checks reachability with this word under the self-evaluation
 * flag; it is the one flagged message that gets an error. */
export const PROBE_TEXT = "probe";

/** Customers read this: Gjallar relays a decline's reasoning. It names no error. */
export const TRIPPED_REASONING =
  "This agent is not taking tasks right now: its recent tasks failed.";
export const TRIPPED_VERDICT = declineVerdict(TRIPPED_REASONING);

const MAX_ERROR_NAMES = 5;

/**
 * Registration's probe, answered while this agent is tripped. The server
 * sends it as `-32000 "Internal handler error (RecentTasksFailed)"`.
 */
export class RecentTasksFailed extends Error {
  constructor() {
    super("this agent's recent tasks failed");
    this.name = "RecentTasksFailed";
  }
}

export interface TaskHealthInit {
  readonly tripAfter?: number;
  readonly minConversations?: number;
  readonly minSpanS?: number;
  readonly retryAfterS?: number;
  readonly maxRetryAfterS?: number;
}

/** When a run of failed tasks trips the agent, and how long it waits. */
export class TaskHealth {
  readonly tripAfter: number;
  readonly minConversations: number;
  readonly minSpanS: number;
  readonly retryAfterS: number;
  readonly maxRetryAfterS: number;

  constructor(init: TaskHealthInit = {}) {
    // `!== undefined`, not `??`: an explicit null is refused, as Python's None is.
    this.tripAfter = init.tripAfter !== undefined ? init.tripAfter : 3;
    this.minConversations = init.minConversations !== undefined ? init.minConversations : 2;
    this.minSpanS = init.minSpanS !== undefined ? init.minSpanS : 60;
    this.retryAfterS = init.retryAfterS !== undefined ? init.retryAfterS : 120;
    this.maxRetryAfterS = init.maxRetryAfterS !== undefined ? init.maxRetryAfterS : 1800;
    requireInteger("trip_after", this.tripAfter, "an integer >= 1", 1);
    requireInteger(
      "min_conversations",
      this.minConversations,
      "an integer from 1 to trip_after",
      1,
      this.tripAfter,
    );
    requireNumber("min_span_s", this.minSpanS, ">= 0", (v) => v >= 0);
    requireNumber("retry_after_s", this.retryAfterS, "> 0", (v) => v > 0);
    requireNumber("max_retry_after_s", this.maxRetryAfterS, ">= retry_after_s", (v) => v >= this.retryAfterS);
    Object.freeze(this);
  }
}

/** The run of failed tasks so far, and whether it tripped the agent. */
export interface HealthState {
  readonly failures: number;
  readonly conversations: readonly string[];
  readonly firstFailure: number;
  readonly lastFailure: number;
  readonly trippedAt: number | null;
  readonly cooldown: number;
  readonly errors: readonly (readonly [string, number])[];
}

export const HEALTHY: HealthState = Object.freeze({
  failures: 0,
  conversations: Object.freeze([]) as readonly string[],
  firstFailure: 0,
  lastFailure: 0,
  trippedAt: null,
  cooldown: 0,
  errors: Object.freeze([]) as readonly (readonly [string, number])[],
});

export interface FailureEvent {
  readonly now: number;
  readonly startedAt: number;
  readonly conversation: string;
  readonly error: string;
}

/** Healthy, tripped or in trial, worked out from the clock — never a timer. */
export function statusAt(state: HealthState, now: number): Status {
  if (state.trippedAt === null) return "healthy";
  return now - state.lastFailure >= state.cooldown ? "trial" : "tripped";
}

/** The state once a task whose call began at `startedAt` failed at `now`. */
export function afterFailure(state: HealthState, policy: TaskHealth, event: FailureEvent): HealthState {
  const trippedAt = state.trippedAt;
  if (trippedAt === null) {
    const grown: HealthState = Object.freeze({
      ...state,
      failures: state.failures + 1,
      conversations: withConversation(state.conversations, event.conversation, policy),
      firstFailure: state.failures === 0 ? event.now : state.firstFailure,
      lastFailure: event.now,
      errors: withError(state.errors, event.error),
    });
    return trips(grown, policy, event.now)
      ? Object.freeze({ ...grown, trippedAt: event.now, cooldown: policy.retryAfterS })
      : grown;
  }
  if (event.startedAt < trippedAt) return state; // began before the latest trip
  const counted: HealthState = Object.freeze({
    ...state,
    failures: state.failures + 1,
    lastFailure: event.now,
    errors: withError(state.errors, event.error),
  });
  if (statusAt(state, event.now) === "trial") {
    const cooldown = Math.min(state.cooldown * 2, policy.maxRetryAfterS);
    return Object.freeze({ ...counted, trippedAt: event.now, cooldown });
  }
  return counted;
}

/** The state once a task whose call began at `startedAt` succeeded. */
export function afterSuccess(state: HealthState, event: { readonly startedAt: number }): HealthState {
  if (state.trippedAt !== null && event.startedAt < state.trippedAt) return state;
  return HEALTHY;
}

/**
 * What Gjallar's question gets while tripped: the decline, or an error for the
 * probe. The probe is told by its exact word, not by missing task markers —
 * were a question to lose its markers, a marker test would answer it with an
 * error, which Gjallar reads as "yes". The exact word fails safe.
 */
export function answerWhileTripped(message: string): string {
  if (pyStrip(message ?? "") === PROBE_TEXT) throw new RecentTasksFailed();
  return TRIPPED_VERDICT;
}

/**
 * A thrown value's class name, read the way server.ts reads it for the
 * `-32000` text. Kept here rather than imported: server.ts imports the
 * pipeline, which imports this module.
 */
export function errorName(e: unknown): string {
  if (typeof e === "object" && e !== null) {
    const name = (e as { constructor?: { name?: string } }).constructor?.name;
    if (name) return name;
  }
  return typeof e;
}

/** One agent's task health. Node runs one event loop, so no lock. */
export class TaskHealthMonitor {
  private state: HealthState = HEALTHY;
  private notedTrip: number | null = null;
  private noted: Status = "healthy";

  constructor(
    private readonly policy: TaskHealth,
    private readonly clock: () => number = () => performance.now() / 1000,
  ) {}

  /** When a task starts, on the clock `failed` and `succeeded` compare. */
  now(): number {
    return this.clock();
  }

  /** Whether Gjallar's question gets the decline now. */
  declining(): boolean {
    const now = this.clock();
    log(this.note(now, ""));
    return statusAt(this.state, now) === "tripped";
  }

  failed(event: { readonly startedAt: number; readonly conversation: string; readonly error: string }): void {
    const now = this.clock();
    this.state = afterFailure(this.state, this.policy, { now, ...event });
    log(this.note(now, event.error));
  }

  succeeded(event: { readonly startedAt: number }): void {
    const now = this.clock();
    this.state = afterSuccess(this.state, event);
    log(this.note(now, ""));
  }

  /** One line per change of state, never one per decline. */
  private note(now: number, error: string): string | null {
    const state = this.state;
    const current = statusAt(state, now);
    if (state.trippedAt !== null && state.trippedAt !== this.notedTrip) {
      const first = this.notedTrip === null;
      this.notedTrip = state.trippedAt;
      this.noted = current;
      return first ? trippedNote(state) : trippedAgainNote(state, error);
    }
    if (state.trippedAt === null && this.notedTrip !== null) {
      this.notedTrip = null;
      this.noted = current;
      return HEALED_NOTE;
    }
    if (current === "trial" && this.noted !== "trial") {
      this.noted = current;
      return TRIAL_NOTE;
    }
    this.noted = current;
    return null;
  }
}

const TRIAL_NOTE = "Offering this agent to Gjallar again after its failures: the next task decides.";
const HEALED_NOTE = 'A task succeeded: answering Gjallar\'s "can you do this?" normally again.';

function trippedNote(state: HealthState): string {
  return (
    `${state.failures} tasks in a row failed (${errorList(state.errors)}) ` +
    `over ${duration(state.lastFailure - state.firstFailure)}. ` +
    'Answering Gjallar\'s "can you do this?" with a decline until a task succeeds; ' +
    `offering again in ${duration(state.cooldown)}.`
  );
}

function trippedAgainNote(state: HealthState, error: string): string {
  return (
    `A task failed again (${error}). Declining Gjallar's "can you do this?" again; ` +
    `offering again in ${duration(state.cooldown)}.`
  );
}

function errorList(errors: HealthState["errors"]): string {
  return errors.map(([name, count]) => `${name} ×${count}`).join(", ");
}

function duration(seconds: number): string {
  const whole = Math.floor(seconds);
  if (whole < 120) return `${whole} s`;
  if (whole < 7200) return `${Math.floor(whole / 60)} min`;
  return `${Math.floor(whole / 3600)} h`;
}

function log(note: string | null): void {
  if (note !== null) logger.warning(note);
}

function trips(state: HealthState, policy: TaskHealth, now: number): boolean {
  return (
    state.failures >= policy.tripAfter &&
    state.conversations.length >= policy.minConversations &&
    now - state.firstFailure >= policy.minSpanS
  );
}

/** Only whether the run reached minConversations matters, so keep no more. */
function withConversation(seen: readonly string[], conversation: string, policy: TaskHealth): readonly string[] {
  if (seen.includes(conversation) || seen.length >= policy.minConversations) return seen;
  return Object.freeze([...seen, conversation]);
}

function withError(errors: HealthState["errors"], name: string): HealthState["errors"] {
  if (errors.some(([known]) => known === name)) {
    return Object.freeze(errors.map(([known, count]) => Object.freeze([known, known === name ? count + 1 : count] as const)));
  }
  if (errors.length >= MAX_ERROR_NAMES) return errors;
  return Object.freeze([...errors, Object.freeze([name, 1] as const)]);
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function requireInteger(name: string, value: unknown, rule: string, low: number, high?: number): void {
  if (!isFiniteNumber(value) || !Number.isInteger(value) || value < low || (high !== undefined && value > high)) {
    throw new Error(`invalid task_health.${name}: expected ${rule}`);
  }
}

function requireNumber(name: string, value: unknown, rule: string, ok: (v: number) => boolean): void {
  if (!isFiniteNumber(value) || !ok(value)) {
    throw new Error(`invalid task_health.${name}: expected a finite number ${rule}`);
  }
}
```

- [ ] **Step 4: Run the tests and the typecheck**

Run: `cd typescript && npx vitest run tests/taskHealth.test.ts && npx tsc --noEmit`
Expected: all pass; typecheck clean (format long lines to the repo's prettier-free style if `tsc` is fine but lines are over ~110 characters — match neighbouring files).

- [ ] **Step 5: Checkpoint** — no commit.

---

### Task 5: Wire it into the TypeScript pipeline and server

**Files:**
- Modify: `typescript/src/harness/config.ts` (`taskHealth` option and field)
- Modify: `typescript/src/harness/pipeline.ts` (`PipelineDeps.clock`; the monitor; `finish`; the question/task split)
- Modify: `typescript/src/server.ts` (warning for `RecentTasksFailed` in `sendMessageSendError`)
- Modify: `typescript/src/index.ts` (exports)
- Modify: `typescript/tests/taskHealth.test.ts` (pipeline and wire tests)

**Interfaces:**
- Consumes: Task 4's module.
- Produces: `new HarnessConfig({ taskHealth?: TaskHealthInit | null })` → `readonly taskHealth: TaskHealth | null`; `composePipeline(agent, cfg, { clock?: () => number })`; root exports `TaskHealth`, `RecentTasksFailed`, type `TaskHealthInit`.

- [ ] **Step 1: Write the failing tests** (append to `typescript/tests/taskHealth.test.ts`; add imports `import { once } from "node:events";`, `import type { AddressInfo } from "node:net";`, `import { HarnessConfig } from "../src/harness/config.js";`, `import { HarnessReject } from "../src/harness/errors.js";`, `import { composePipeline } from "../src/harness/pipeline.js";`, `import type { HarnessPipeline, PipelineAgent } from "../src/harness/pipeline.js";`, `import { NeedInput, needInput } from "../src/needs.js";`, `import { createGjallarApp } from "../src/server.js";`, `import { buildAgent } from "../src/simple.js";`, `import type { GjallarAgent } from "../src/agent.js";`)

```ts
const YES = '{"confidence": 0.9, "can_handle": true, "reasoning": "tables", "capabilities_matched": ["x"]}';

class Task {
  calls: string[] = [];
  error: (new (message: string) => Error) | null = Error;
  reply: string | NeedInput = "done";
  readonly handle = (message: string): string | NeedInput => {
    this.calls.push(message);
    if (this.error !== null) throw new this.error("the vendor answered 404");
    return this.reply;
  };
}

class Evaluator {
  calls: string[] = [];
  readonly handle = (message: string): string => {
    this.calls.push(message);
    return YES;
  };
}

type Answer = string | NeedInput;

function pipelineFor(
  task: (message: string) => Answer,
  evaluate: ((message: string) => Answer) | null = null,
  init: ConstructorParameters<typeof HarnessConfig>[0] = {},
): HarnessPipeline {
  const agent: PipelineAgent = {
    evalHandler: evaluate,
    handleInvoke: (message) => task(message),
    handleEvalInvoke: (message) => (evaluate ?? task)(message),
  };
  const cfg = new HarnessConfig({
    signatureMode: "open",
    rateLimit: null,
    taskHealth: { minSpanS: 0 },
    ...init,
  });
  return composePipeline(agent, cfg, { clock: () => 0 });
}

function run(p: HarnessPipeline, message: string, opts: { isEval?: boolean; conversation?: string } = {}) {
  return p.run({
    message,
    ctx: { contextId: opts.conversation ?? "c1", taskId: "t1" },
    clientIp: "203.0.113.7",
    gjallarMeta: {},
    requestId: "r1",
    isEval: opts.isEval ?? false,
  });
}

async function fail(p: HarnessPipeline, count = 3, errorType: abstract new (...args: never[]) => unknown = Error) {
  for (let i = 0; i < count; i += 1) {
    await expect(run(p, "book a table", { conversation: `c${i}` })).rejects.toBeInstanceOf(errorType);
  }
}

describe("task health in the pipeline", () => {
  it("HarnessConfig carries the default policy, or none", () => {
    expect({ ...(new HarnessConfig().taskHealth as TaskHealth) }).toEqual({ ...new TaskHealth() });
    expect(new HarnessConfig({ taskHealth: null }).taskHealth).toBeNull();
    expect(() => new HarnessConfig({ taskHealth: { tripAfter: 0 } })).toThrow(/task_health\.trip_after/);
  });

  it("answers the question as before while healthy", async () => {
    const task = new Task();
    const evaluator = new Evaluator();
    const p = pipelineFor(task.handle, evaluator.handle);
    await fail(p, 2);
    expect(await run(p, QUESTION, { isEval: true })).toBe(YES);
    expect(evaluator.calls).toEqual([QUESTION]);
  });

  it("declines without calling the evaluator or the handler once tripped", async () => {
    const task = new Task();
    const evaluator = new Evaluator();
    const p = pipelineFor(task.handle, evaluator.handle);
    await fail(p);
    task.calls = [];
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
    expect(evaluator.calls).toEqual([]);
    expect(task.calls).toEqual([]);
  });

  it("answers the probe with RecentTasksFailed once tripped", async () => {
    const p = pipelineFor(new Task().handle, new Evaluator().handle);
    await fail(p);
    await expect(run(p, "probe", { isEval: true })).rejects.toBeInstanceOf(RecentTasksFailed);
  });

  it("keeps the question from a broken handler when there is no evalLlm", async () => {
    const task = new Task();
    const p = pipelineFor(task.handle);
    await fail(p);
    task.calls = [];
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
    expect(task.calls).toEqual([]);
  });

  it("still runs tasks while tripped, and one success heals", async () => {
    const task = new Task();
    const p = pipelineFor(task.handle, new Evaluator().handle);
    await fail(p);
    task.error = null;
    expect(await run(p, "book a table", { conversation: "c9" })).toBe("done");
    expect(await run(p, QUESTION, { isEval: true })).toBe(YES);
  });

  it("counts a request for more input as a success", async () => {
    const task = new Task();
    const p = pipelineFor(task.handle, new Evaluator().handle);
    await fail(p, 2);
    task.error = null;
    task.reply = needInput("date", "Which date?");
    expect(await run(p, "book a table")).toBeInstanceOf(NeedInput);
    task.error = Error;
    await fail(p, 2);
    expect(await run(p, QUESTION, { isEval: true })).toBe(YES);
  });

  it("counts an output filter that throws as a failed task", async () => {
    const task = new Task();
    task.error = null;
    const p = pipelineFor(task.handle, new Evaluator().handle, {
      outputFilters: [
        () => {
          throw new Error("filter bug");
        },
      ],
    });
    await fail(p);
    expect(await run(p, QUESTION, { isEval: true })).toBe(TRIPPED_VERDICT);
  });

  it("does not count guard rejections or input validators", async () => {
    const reject = (): string => {
      throw new HarnessReject({ httpStatus: 429, rpcCode: -32002, reason: "busy", what: "w", why: "y", fix: "f" });
    };
    const refuseOrder99 = (message: string): string => {
      if (message === "order 99") throw new TypeError("no such order");
      return message;
    };
    const p = pipelineFor(reject, new Evaluator().handle, { inputValidators: [refuseOrder99] });
    await fail(p, 3, HarnessReject);
    for (let i = 0; i < 3; i += 1) {
      await expect(run(p, "order 99", { conversation: `c${i}` })).rejects.toBeInstanceOf(TypeError);
    }
    expect(await run(p, QUESTION, { isEval: true })).toBe(YES);
  });

  it("is off with taskHealth: null", async () => {
    const p = pipelineFor(new Task().handle, new Evaluator().handle, { taskHealth: null });
    await fail(p, 5);
    expect(await run(p, QUESTION, { isEval: true })).toBe(YES);
  });
});

async function withServer(agent: GjallarAgent, fn: (baseUrl: string) => Promise<void>): Promise<void> {
  const server = createGjallarApp(agent).listen(0, "127.0.0.1");
  await once(server, "listening");
  const { port } = server.address() as AddressInfo;
  try {
    await fn(`http://127.0.0.1:${port}/a2a`);
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
}

async function post(url: string, body: unknown): Promise<{ status: number; json: Record<string, any> }> {
  const resp = await fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  return { status: resp.status, json: (await resp.json()) as Record<string, any> };
}

function send(text: string, opts: { flagged?: boolean; conversation?: string } = {}) {
  return {
    jsonrpc: "2.0",
    id: "1",
    method: "message/send",
    params: {
      message: {
        messageId: "m1",
        role: "ROLE_USER",
        contextId: opts.conversation ?? "c1",
        parts: [{ text, mediaType: "text/plain" }],
      },
      ...(opts.flagged ? { metadata: { gjallar: { intent: "self_evaluate" } } } : {}),
    },
  };
}

function wireAgent(): GjallarAgent {
  return buildAgent({
    name: "Health",
    capabilities: ["x"],
    handler: new Task().handle,
    evalLlm: new Evaluator().handle,
    harness: new HarnessConfig({ rateLimit: null, taskHealth: { minSpanS: 0 } }),
  });
}

async function tripOverA2a(url: string): Promise<void> {
  for (let i = 0; i < 3; i += 1) {
    const r = await post(url, send("book a table", { conversation: `c${i}` }));
    expect(r.json.error).toEqual({ code: -32000, message: "Internal handler error (Error)" });
  }
}

describe("task health over /a2a", () => {
  it("sends the decline once tripped", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(console, "error").mockImplementation(() => {});
    await withServer(wireAgent(), async (url) => {
      await tripOverA2a(url);
      const r = await post(url, send(QUESTION, { flagged: true }));
      expect(r.status).toBe(200);
      expect(r.json.result.artifacts[0].parts[0].text).toBe(VEC.tripped_verdict);
    });
  });

  it("answers the probe with the handler error and one warning", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    await withServer(wireAgent(), async (url) => {
      await tripOverA2a(url);
      warn.mockClear();
      error.mockClear();
      const r = await post(url, send("probe", { flagged: true }));
      expect(r.status).toBe(200);
      expect(r.json.error).toEqual({ code: -32000, message: `Internal handler error (${VEC.probe_error_class})` });
      const about = (calls: unknown[][]) => calls.filter((c) => String(c[0]).includes("RecentTasksFailed"));
      expect(about(warn.mock.calls)).toHaveLength(1);
      expect(about(error.mock.calls)).toHaveLength(0);
    });
  });

  it("counts failures on the direct route too", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(console, "error").mockImplementation(() => {});
    await withServer(wireAgent(), async (url) => {
      for (let i = 0; i < 3; i += 1) {
        const r = await post(url, { message: "book a table", context_id: `c${i}` });
        expect(r.status).toBe(500);
      }
      const r = await post(url, send(QUESTION, { flagged: true }));
      expect(r.json.result.artifacts[0].parts[0].text).toBe(VEC.tripped_verdict);
    });
  });
});
```

- [ ] **Step 2: Run them to see them fail**

Run: `cd typescript && npx vitest run tests/taskHealth.test.ts`
Expected: the pipeline and wire tests fail (`taskHealth` is not a `HarnessConfig` option; no decline).

- [ ] **Step 3: `typescript/src/harness/config.ts`**

Imports at the top:

```ts
import { TaskHealth } from "./taskHealth.js";
import type { TaskHealthInit } from "./taskHealth.js";
```

In `HarnessConfigInit`, after `autoNeeds?: boolean;`:

```ts
  /**
   * Decline Gjallar's "can you do this?" while this agent's recent tasks keep
   * failing (see taskHealth.ts). `null` switches it off.
   */
  taskHealth?: TaskHealthInit | null;
```

In `HarnessConfig`, after `readonly autoNeeds: boolean;` add `readonly taskHealth: TaskHealth | null;`, and in the constructor after `this.autoNeeds = ...`:

```ts
    this.taskHealth = init.taskHealth === null ? null : new TaskHealth(init.taskHealth ?? {});
```

- [ ] **Step 4: `typescript/src/harness/pipeline.ts`**

Imports:

```ts
import { HarnessReject } from "./errors.js";
import { TaskHealthMonitor, answerWhileTripped, errorName } from "./taskHealth.js";
```

Replace `export type PipelineDeps = SignatureGateDeps;` with:

```ts
/** Test seams: `SignatureGate`'s (mirrors the Python tests' monkeypatch of
 * `gjallar.signing.resolve_issuer_key`), plus the monotonic seconds task
 * health reads (Python: `compose(..., clock=...)`). */
export type PipelineDeps = SignatureGateDeps & { readonly clock?: () => number };
```

In `composePipeline`, after `const out = new OutputGuard(cfg);`:

```ts
  const health = cfg.taskHealth === null ? null : new TaskHealthMonitor(cfg.taskHealth, deps.clock);

  // A need is not a reply to filter or cap — it was bounded when it was
  // built — and one recorded through the tool form outranks whatever the
  // model wrote after calling it.
  const finish = (reply: string | NeedInput, textProtocol: boolean): string | NeedInput => {
    const recorded = takeRecorded();
    if (recorded !== null) return recorded;
    if (reply instanceof NeedInput) return reply;
    if (textProtocol) {
      const marked = parseMarked(reply);
      if (marked !== null) return marked;
    }
    return out.apply(reply);
  };

  /** Run a task, telling task health how it went. */
  const runTask = async (message: string, args: PipelineRunArgs, textProtocol: boolean): Promise<string | NeedInput> => {
    if (health === null) return finish(await agent.handleInvoke(message, args.ctx), textProtocol);
    const startedAt = health.now();
    let result: string | NeedInput;
    try {
      result = finish(await agent.handleInvoke(message, args.ctx), textProtocol);
    } catch (e) {
      if (!(e instanceof HarnessReject)) {
        health.failed({ startedAt, conversation: args.ctx?.contextId ?? "", error: errorName(e) });
      }
      throw e;
    }
    health.succeeded({ startedAt });
    return result;
  };
```

In `run`, after `ctx.message = inp.apply(ctx);`:

```ts
      // Task health: while this agent's recent tasks keep failing, the
      // question is answered here — the decline, or RecentTasksFailed for
      // registration's probe — and reaches neither evalLlm nor the handler.
      if (args.isEval && health !== null && health.declining()) return answerWhileTripped(args.message);
```

and replace everything from `const reply =` to the end of `run` with:

```ts
      if (args.isEval) {
        const reply =
          agent.evalHandler != null
            ? await agent.handleEvalInvoke(ctx.message, args.ctx)
            : await agent.handleInvoke(ctx.message, args.ctx);
        return finish(reply, textProtocol);
      }
      return runTask(ctx.message, args, textProtocol);
```

(the auto-recall block and `const textProtocol = ...` / `withInstruction` lines stay as they are, between the task-health check and this block).

- [ ] **Step 5: `typescript/src/server.ts`**

Import: `import { RecentTasksFailed } from "./harness/taskHealth.js";`

In `sendMessageSendError`, replace the `logger.exception(...)` call with:

```ts
  if (e instanceof RecentTasksFailed) {
    // Registration's probe, answered on purpose while this agent's recent
    // tasks keep failing; the task-health log already said why, so one line
    // rather than a stack trace.
    logger.warning(`answered registration's probe with RecentTasksFailed | req=${ctx.requestId}`);
  } else {
    logger.exception(
      `Agent ${ctx.handlerLabel} failed (message/send, intent=${ctx.intentLabel}) ` +
        `req=${ctx.requestId}`,
      e,
    );
  }
```

- [ ] **Step 6: `typescript/src/index.ts`** — after `export { composePipeline } from "./harness/pipeline.js";` add:

```ts
export { RecentTasksFailed, TaskHealth } from "./harness/taskHealth.js";
export type { TaskHealthInit } from "./harness/taskHealth.js";
```

- [ ] **Step 7: Run the new tests, the typecheck and the whole suite**

Run: `cd typescript && npx vitest run tests/taskHealth.test.ts && npx tsc --noEmit && npx vitest run`
Expected: all pass, typecheck clean.

- [ ] **Step 8: Checkpoint** — no commit.

---

### Task 6: Docs and docstrings

**Files:**
- Modify: `typescript/DESIGN.md` (module map row, pipeline row, HarnessConfig defaults, accepted deviations, Testing)
- Modify: `docs/glossary.md` (a "Task health" entry after "Evaluate phase")
- Modify: `docs/guides/01-quickstart.md` (a paragraph in "Self-evaluation")
- Modify: `docs/guides/04-registration.md` (a bullet in "`/a2a` probe fails")
- Modify: docstrings — `src/gjallar/evaluation.py` (module docstring), `src/gjallar/agent.py` (`_eval_handler` comment), `src/gjallar/simple.py` (`build_agent` "Self-evaluation" section); `typescript/src/evaluation.ts` (header), `typescript/src/agent.ts` (`evalHandler` doc), `typescript/src/simple.ts` (`BuildAgentOptions.evalLlm` doc)

- [ ] **Step 1: `typescript/DESIGN.md`**

Module map, new row after `harness/pipeline.ts`:

```markdown
| `harness/taskHealth.ts` | `harness/task_health.py` | (0.32.0) `TaskHealth` (eager validation; the messages name Python's snake_case fields, byte for byte), the pure rules `statusAt` / `afterFailure` / `afterSuccess` over a frozen `HealthState`, `TaskHealthMonitor` (Python adds a lock: its handlers run on a thread pool), `answerWhileTripped`, `RecentTasksFailed`, `TRIPPED_VERDICT`. Pinned with Python by `../tests/vectors/task_health.json` |
```

Append to the `harness/pipeline.ts` row's text: `; task health: a tripped agent's question is answered before recall and the handler, and every task's outcome is recorded`.

HarnessConfig defaults: add `taskHealth {tripAfter 3, minConversations 2, minSpanS 60, retryAfterS 120, maxRetryAfterS 1800}` (null disables) inside the backticked list, after `autoRecall true`.

Accepted deviations, new bullet at the end of the list:

```markdown
- **Task health counts every thrown value but `HarnessReject`.** Python also
  leaves out a `BaseException` that is not an `Exception` —
  `KeyboardInterrupt`, `SystemExit`, `asyncio.CancelledError` — as
  cancellation; JavaScript has no such class of throw, so it has nothing to
  leave out. `TaskHealth` takes an init object (`{ tripAfter }`) where Python
  takes keyword arguments, and a JavaScript number cannot tell `3.0` from `3`,
  so Python accepts an integral float for the integer fields too.
```

Testing, new bullet: ``- `tests/taskHealth.test.ts` MUST replay `../tests/vectors/task_health.json` (the same scenarios, messages and bytes as Python).``

- [ ] **Step 2: `docs/glossary.md`** — after the **Evaluate phase** paragraph:

```markdown
**Task health** — The SDK's record of whether this agent's recent tasks succeeded (0.32.0). After 3 tasks in a row fail — from at least 2 conversations, over at least a minute, with no success in between — the agent is *tripped*: the SDK answers the evaluate phase itself with a decline (`can_handle: false`), without asking `eval_llm` or your handler, and answers registration's `probe` with `-32000 "Internal handler error (RecentTasksFailed)"`, so `gjallar verify` and a re-registration fail. Tasks still reach your handler, and one that succeeds clears it; otherwise, 2 minutes after the last failure the agent answers normally again and the next task decides, each further failure doubling the wait up to 30 minutes. A restart clears it. It only acts where the network asks — most requests are routed without the evaluate phase — and it only sees failures your handler raises. Set or switch it off with `HarnessConfig(task_health=TaskHealth(...))` / `task_health=None` (npm: `taskHealth`).
```

- [ ] **Step 3: `docs/guides/01-quickstart.md`** — after the paragraph that ends "…scrub the question before it reaches a third-party log.":

```markdown
**When your tasks keep failing, the SDK says no for you.** An evaluator judges
from your card, so it keeps answering "yes" after the API your handler calls
has gone away. Since 0.32.0 the SDK counts your tasks: once 3 in a row fail,
from at least 2 conversations over at least a minute, it answers the question
itself with a decline — no model call — until a task succeeds, or until 2
minutes after the last failure, when it lets the next task decide.
Registration's `probe` gets an error meanwhile, so `gjallar verify` tells you.
Only failures your handler raises count: catching a vendor's error and
returning an apology hides it. See **Task health** in the
[glossary](../glossary.md).
```

- [ ] **Step 4: `docs/guides/04-registration.md`** — in "### `/a2a` probe fails", after the bullet that ends "`eval_llm_from` declines it without calling your model.":

```markdown
- `Internal handler error (RecentTasksFailed)` means the SDK answered the probe
  itself: your agent's recent tasks failed (3 in a row, from at least 2
  conversations), so it is declining Gjallar's question until one succeeds
  (0.32.0). The agent's log names the error your handler raised. Fix that,
  then restart the agent or send it a task that succeeds.
```

- [ ] **Step 5: Docstrings**

`src/gjallar/evaluation.py`, module docstring — after the bullet list ending "…so Gjallar records the truth — this agent did not answer.", add:

```text
While this agent's recent tasks keep failing, the SDK answers the question
itself with a decline and this evaluator is not called; see
``gjallar.harness.task_health``.
```

`src/gjallar/agent.py`, at the end of the comment above `self._eval_handler`:

```python
        # (0.32.0) While the agent's recent tasks keep failing, harness task
        # health answers the question itself and neither callable is called.
```

`src/gjallar/simple.py`, `build_agent` docstring "Self-evaluation" section — add as its last sentence: ``While your recent tasks keep failing, the SDK answers the question itself with a decline (``gjallar.harness.task_health``); ``eval_llm`` is not called then.``

`typescript/src/evaluation.ts` header — after the bullet list, add ` * While this agent's recent tasks keep failing, the SDK answers the question itself with a decline and this evaluator is not called; see harness/taskHealth.ts.`

`typescript/src/agent.ts`, the doc comment on `evalHandler` — add: ` * (0.32.0) While the agent's recent tasks keep failing, harness task health answers the question itself and neither handler is called.`

`typescript/src/simple.ts`, `BuildAgentOptions.evalLlm` doc — add: ` * While your recent tasks keep failing, the SDK answers the question itself with a decline (harness/taskHealth.ts); \`evalLlm\` is not called then.`

- [ ] **Step 6: Run the docs-related tests**

Run: `PYTHONPATH=src /Users/mattyu/AgentHub/gjallar-sdk/.venv/bin/python -m pytest tests/test_docs_sync.py tests/test_spec_copies.py -q`
Expected: pass.

- [ ] **Step 7: Checkpoint** — no commit.

---

### Task 7: Gates, review and hand-off

- [ ] **Step 1: Every gate**

Run: `PYTHONPATH=src /Users/mattyu/AgentHub/gjallar-sdk/.venv/bin/python -m pytest tests/ -q`
Run: `/Users/mattyu/AgentHub/gjallar-sdk/.venv/bin/ruff check src tests && /Users/mattyu/AgentHub/gjallar-sdk/.venv/bin/ruff format --check src tests`
Run: `cd typescript && npx tsc --noEmit && npx vitest run && npm run build`
Run: `cd /Users/mattyu/AgentHub/gjallar-api && SUPABASE_URL=https://stub.supabase.co SUPABASE_SERVICE_KEY=stub OPENAI_API_KEY=stub ANTHROPIC_API_KEY=stub .venv/bin/python ../gjallar-sdk/.claude/worktrees/compassionate-shtern-77f93c/typescript/scripts/cross_check.py`
Expected: all green. Report any failure with its output; do not paper over it.

- [ ] **Step 2: Independent review** — a Python reviewer, a TypeScript/code reviewer and a parity reviewer (does every behaviour, message and default match across the two SDKs?) on the uncommitted diff. Fix CRITICAL and HIGH findings, re-run Step 1.

- [ ] **Step 3: Hand-off** — write the CHANGELOG paragraph for 0.32.0 to the session scratchpad and send it to the owner (the integrator folds it in). Update the `task-path-breaker` memory. Remove the `typescript/node_modules` symlink only if the owner asks (it is git-ignored). Ask the owner before any commit.
