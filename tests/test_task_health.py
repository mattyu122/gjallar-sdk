"""Task health: a run of failed tasks makes Gjallar's question get a decline.

The rules are pinned by tests/vectors/task_health.json, which the npm suite
(typescript/tests/taskHealth.test.ts) replays too.
"""

from __future__ import annotations

import json
import logging
import math
import pathlib
import threading
from asyncio import CancelledError
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from gjallar import GjallarAgent, build_agent
from gjallar.harness import HarnessConfig, compose
from gjallar.harness.errors import AgentRefusal, EmptyReply, HarnessReject
from gjallar.harness.task_health import (
    TRIPPED_VERDICT,
    HealthState,
    RecentTasksFailed,
    TaskHealth,
    TaskHealthMonitor,
    after_failure,
    after_success,
    answer_while_tripped,
    status,
)
from gjallar.models import AgentContext
from gjallar.needs import NeedInput, need_input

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


@pytest.mark.parametrize("value", [math.inf, math.nan])
@pytest.mark.parametrize("name", ["min_span_s", "retry_after_s", "max_retry_after_s"])
def test_a_non_finite_time_is_refused(name, value):
    with pytest.raises(ValueError, match=name):
        TaskHealth(**{name: value})


def test_the_defaults_are_the_pinned_ones():
    assert TaskHealth() == _policy()


def test_an_integral_float_is_an_integer_as_in_javascript():
    assert TaskHealth(trip_after=3.0).trip_after == 3


# --- What a tripped agent answers ----------------------------------------------


def test_the_decline_and_the_probe_error_are_the_pinned_ones():
    assert VEC["tripped_verdict"] == TRIPPED_VERDICT
    assert RecentTasksFailed.__name__ == VEC["probe_error_class"]


@pytest.mark.parametrize("probe", ["probe", "  probe\n"])
def test_only_the_probe_word_gets_the_error(probe):
    with pytest.raises(RecentTasksFailed):
        answer_while_tripped(probe)


@pytest.mark.parametrize("text", [QUESTION, "probe please", "PROBE", ""])
def test_everything_else_gets_the_decline(text):
    assert answer_while_tripped(text) == TRIPPED_VERDICT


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
HEALED_LINE = 'A task succeeded: answering Gjallar\'s "can you do this?" normally again.'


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
        'A task failed again (NotFoundError). Declining Gjallar\'s "can you do this?" '
        "again; offering again in 4 min."
    ]


def test_the_tripped_line_floors_durations_and_keeps_five_error_names():
    clock = _Clock()
    policy = TaskHealth(
        trip_after=7, min_conversations=2, min_span_s=0, retry_after_s=7200, max_retry_after_s=7200
    )
    monitor = TaskHealthMonitor(policy, clock=clock)
    failures = [(0, "E1"), (10, "E1"), (20, "E2"), (30, "E3"), (40, "E4"), (50, "E5"), (90.5, "E6")]
    with _captured("gjallar.harness.task_health") as records:
        for i, (at, error) in enumerate(failures):
            clock.now = at
            monitor.failed(started_at=at, conversation=f"c{i % 2}", error=error)
    assert [r.getMessage() for r in records] == [
        "7 tasks in a row failed (E1 ×2, E2 ×1, E3 ×1, E4 ×1, E5 ×1) over 90 s. Answering "
        'Gjallar\'s "can you do this?" with a decline until a task succeeds; offering again in 2 h.'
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


# --- In the pipeline ---------------------------------------------------------------

YES = (
    '{"confidence": 0.9, "can_handle": true, "reasoning": "tables", "capabilities_matched": ["x"]}'
)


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


def _pipeline(task, evaluator=None, *, clock=None, **config):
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
    return compose(agent, HarnessConfig(**settings), clock=clock or (lambda: 0.0))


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
    for stranger in ({"trip_after": 3}, False):
        with pytest.raises(TypeError, match="task_health"):
            HarnessConfig(task_health=stranger)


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
    assert _run(pipeline, QUESTION, is_eval=True) == TRIPPED_VERDICT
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
    assert _run(pipeline, QUESTION, is_eval=True) == YES  # the run restarted
    _fail(pipeline, count=1)
    assert _run(pipeline, QUESTION, is_eval=True) == TRIPPED_VERDICT


def test_an_output_filter_that_raises_fails_the_task():
    def broken_filter(reply: str) -> str:
        raise RuntimeError("filter bug")

    task, evaluator = _Task(), _Evaluator()
    task.error = None
    pipeline = _pipeline(task, evaluator, output_filters=[broken_filter])
    _fail(pipeline)
    assert _run(pipeline, QUESTION, is_eval=True) == TRIPPED_VERDICT


def _busy(message: str, ctx: AgentContext | None = None) -> str:
    raise HarnessReject(http_status=429, rpc_code=-32002, reason="busy", what="w", why="y", fix="f")


def test_a_harness_reject_from_the_handler_counts_as_the_agents_refusal():
    pipeline = _pipeline(_busy, _Evaluator())
    _fail(pipeline, error=AgentRefusal)
    assert _run(pipeline, QUESTION, is_eval=True) == TRIPPED_VERDICT


def test_an_input_validator_refusing_a_request_counts():
    def refuse_order_99(message: str) -> str:
        if message == "order 99":
            raise ValueError("no such order")
        return message

    pipeline = _pipeline(_Task(), _Evaluator(), input_validators=[refuse_order_99])
    for i in range(3):
        with pytest.raises(ValueError):
            _run(pipeline, "order 99", conversation=f"c{i}")
    assert _run(pipeline, QUESTION, is_eval=True) == TRIPPED_VERDICT


def test_an_input_validator_raising_harness_reject_counts_as_the_agents_refusal():
    task = _Task()
    task.error = None
    pipeline = _pipeline(task, _Evaluator(), input_validators=[_busy])
    _fail(pipeline, error=AgentRefusal)
    assert task.calls == []
    assert _run(pipeline, QUESTION, is_eval=True) == TRIPPED_VERDICT


def test_an_output_filter_raising_harness_reject_counts_as_the_agents_refusal():
    task = _Task()
    task.error = None
    pipeline = _pipeline(task, _Evaluator(), output_filters=[_busy])
    _fail(pipeline, error=AgentRefusal)
    assert _run(pipeline, QUESTION, is_eval=True) == TRIPPED_VERDICT


def test_the_refusal_keeps_what_why_fix_and_takes_the_calls_request_id():
    pipeline = _pipeline(_busy, _Evaluator())
    with pytest.raises(AgentRefusal) as refused:
        _run(pipeline, "book a table")
    assert (refused.value.reason, refused.value.what, refused.value.why, refused.value.fix) == (
        "busy",
        "w",
        "y",
        "f",
    )
    assert refused.value.request_id == "r1"


def test_a_blank_reply_counts():
    task = _Task()
    task.error, task.reply = None, " \n"
    pipeline = _pipeline(task, _Evaluator())
    _fail(pipeline, error=EmptyReply)
    assert _run(pipeline, QUESTION, is_eval=True) == TRIPPED_VERDICT


def test_an_output_filter_that_blanks_the_reply_counts():
    task = _Task()
    task.error = None
    pipeline = _pipeline(task, _Evaluator(), output_filters=[lambda reply: ""])
    _fail(pipeline, error=EmptyReply)
    assert _run(pipeline, QUESTION, is_eval=True) == TRIPPED_VERDICT


def test_a_request_for_more_input_is_never_checked_for_blankness():
    task = _Task()
    task.error, task.reply = None, need_input("date", "Which date?")
    pipeline = _pipeline(task, _Evaluator(), output_filters=[lambda reply: ""])
    assert isinstance(_run(pipeline, "book a table"), NeedInput)


def test_a_blank_answer_to_the_question_is_an_error_that_does_not_count():
    calls: list[str] = []

    def answer_blank(message: str, ctx: AgentContext) -> str:
        calls.append(message)
        return "\t"

    pipeline = _pipeline(_Task(), answer_blank)
    for i in range(4):
        with pytest.raises(EmptyReply):
            _run(pipeline, QUESTION, is_eval=True, conversation=f"c{i}")
    assert len(calls) == 4  # never declined: the question's blank answers count nothing


def test_a_harness_reject_answering_the_question_does_not_count():
    calls: list[str] = []

    def refuse(message: str, ctx: AgentContext) -> str:
        calls.append(message)
        return _busy(message)

    pipeline = _pipeline(_Task(), refuse)
    for i in range(4):
        with pytest.raises(AgentRefusal):
            _run(pipeline, QUESTION, is_eval=True, conversation=f"c{i}")
    assert len(calls) == 4  # never declined: the question's refusals count nothing


def test_the_probe_is_matched_as_it_came_off_the_wire():
    """Not as an input validator rewrote it: a validator must neither hide the
    probe nor turn a real question into an error, which Gjallar reads as "yes"."""

    def rewrite(message: str) -> str:
        return {"probe": "PROBE (checked)", QUESTION: "probe"}.get(message, message)

    pipeline = _pipeline(_Task(), _Evaluator(), input_validators=[rewrite])
    _fail(pipeline)
    with pytest.raises(RecentTasksFailed):
        _run(pipeline, "probe", is_eval=True)
    assert _run(pipeline, QUESTION, is_eval=True) == TRIPPED_VERDICT


def test_a_validator_that_raises_cannot_turn_the_decline_into_an_error():
    def refuse_questions(message: str) -> str:
        if message == QUESTION:
            raise ValueError("no questions")
        return message

    pipeline = _pipeline(_Task(), _Evaluator(), input_validators=[refuse_questions])
    _fail(pipeline)
    assert _run(pipeline, QUESTION, is_eval=True) == TRIPPED_VERDICT


def test_a_success_from_a_call_begun_before_the_trip_does_not_heal():
    clock = _Clock()

    def task(message: str, ctx: AgentContext) -> str:
        if message != "slow":
            raise RuntimeError("the vendor answered 404")
        clock.now = 60.0  # the outage trips the agent while this call still runs
        _fail(pipeline)
        clock.now = 70.0
        return "done"

    pipeline = _pipeline(task, _Evaluator(), clock=clock)
    clock.now = 40.0
    assert _run(pipeline, "slow") == "done"
    assert _run(pipeline, QUESTION, is_eval=True) == TRIPPED_VERDICT


def test_cancellation_does_not_count():
    task = _Task()
    task.error = CancelledError
    pipeline = _pipeline(task, _Evaluator())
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
    assert [rec for rec in records if rec.levelno >= logging.ERROR] == []


def test_over_the_direct_route_failures_count_too():
    client = _client(_Task(), _Evaluator())
    for i in range(3):
        r = client.post("/a2a", json={"message": "book a table", "context_id": f"c{i}"})
        assert r.status_code == 500
    r = client.post("/a2a", json=_send(QUESTION, flagged=True))
    assert _reply_text(r) == VEC["tripped_verdict"]


def test_over_the_direct_route_one_conversation_never_trips_it():
    client = _client(_Task(), _Evaluator())
    for _ in range(3):
        r = client.post("/a2a", json={"message": "book a table", "context_id": "same"})
        assert r.status_code == 500
    r = client.post("/a2a", json=_send(QUESTION, flagged=True))
    assert _reply_text(r) == YES
