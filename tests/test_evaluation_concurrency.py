"""Gjallar's "can you do this?" question must not wait behind the agent's tasks.

Gjallar allows about 20 seconds for the self-evaluation round, and a busy agent
is exactly the one whose answer matters. The evaluator used to share three
things with the customer tasks it was being asked about, and each one held the
answer back while tasks ran (measured 2026-09-29 with google-adk 2.10.0 and
boto3 1.43 against local mocks):

- the one event loop every ``async def`` handler runs on. ADK's default runs a
  synchronous tool on that loop, and a 25-second tool held an async evaluator
  25 seconds;
- that loop's default thread pool, ``min(32, CPUs + 4)`` threads. Sixteen
  Bedrock tasks, each waiting in ``asyncio.to_thread``, left an async evaluator
  no thread: it answered "unavailable" after its own 10-second deadline, having
  made no model call;
- the handler slots ``GJALLAR_HANDLER_CONCURRENCY`` counts. With every slot
  held by a task, the question queued until one finished, whatever kind of
  function answered it.

An evaluator registered with ``eval_llm`` has its own of each now. The question
still goes through the task's slots when no ``eval_llm`` is registered: then
the handler answers it, and ``GJALLAR_HANDLER_CONCURRENCY=1`` promises the
handler never runs twice at once.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import uuid4

import httpx
import pytest

from gjallar import _loops, build_agent, server

_EVAL_REPLY = "the evaluator answered"
# A task blocks or holds its resource at least this long. The question must be
# answered well inside it, so a question that waited for the task fails loudly.
_TASK_SECONDS = 1.5
_ANSWER_BUDGET_SECONDS = 0.5
# How long a held task waits to be released before giving up on its own, so a
# regression fails the test instead of hanging it.
_HOLD_CAP_SECONDS = 2.0


@pytest.fixture(autouse=True)
def _fresh_handler_slots(monkeypatch):
    """Every test builds its slots from its own environment, not a previous test's."""
    monkeypatch.delenv("GJALLAR_HANDLER_CONCURRENCY", raising=False)
    monkeypatch.setattr(server, "_handler_limiter", None)
    monkeypatch.setattr(server, "_eval_limiter", None, raising=False)


@pytest.fixture
def one_slot(monkeypatch):
    """``GJALLAR_HANDLER_CONCURRENCY=1``: the escape hatch for a handler that is not thread-safe."""
    monkeypatch.setenv("GJALLAR_HANDLER_CONCURRENCY", "1")


def _message(text: str, *, question: bool) -> dict:
    metadata = {"gjallar": {"intent": "self_evaluate"}} if question else {}
    return {
        "jsonrpc": "2.0",
        "id": uuid4().hex[:8],
        "method": "message/send",
        "params": {
            "message": {
                "messageId": uuid4().hex[:8],
                "role": "ROLE_USER",
                "parts": [{"text": text, "mediaType": "text/plain"}],
            },
            "metadata": metadata,
        },
    }


def _task() -> dict:
    return _message("Book a table for two at seven.", question=False)


def _question() -> dict:
    return _message("Can you do this task?", question=True)


def _reply_text(response: httpx.Response) -> str:
    assert response.status_code == 200, response.text
    return response.json()["result"]["artifacts"][0]["parts"][0]["text"]


def _run(agent: Any, scenario: Callable[[httpx.AsyncClient], Awaitable[Any]]) -> Any:
    async def main() -> Any:
        transport = httpx.ASGITransport(app=agent.create_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await scenario(client)

    return asyncio.run(main())


async def _timed(request: Awaitable[httpx.Response]) -> tuple[httpx.Response, float]:
    start = time.perf_counter()
    response = await request
    return response, time.perf_counter() - start


def _sync_evaluator(message: str) -> str:
    return _EVAL_REPLY


async def _async_evaluator(message: str) -> str:
    await asyncio.sleep(0)
    return _EVAL_REPLY


def test_async_evaluator_answers_while_a_task_handler_blocks_the_event_loop():
    """A task handler that blocks its event loop must not hold the question.

    Nothing an ``async def`` handler does can be trusted not to block the loop
    it runs on — ADK runs a synchronous tool there by default — so the
    evaluator must not run on that loop.
    """
    tool_running = threading.Event()

    async def handler(message: str) -> str:
        tool_running.set()
        time.sleep(_TASK_SECONDS)  # a synchronous tool, run on the event loop
        return "task done"

    agent = build_agent(name="Busy", handler=handler, eval_llm=_async_evaluator, rate_limit=None)

    async def scenario(client: httpx.AsyncClient) -> tuple[httpx.Response, float]:
        task = asyncio.create_task(client.post("/a2a", json=_task()))
        assert await asyncio.to_thread(tool_running.wait, 5), "the task never started"
        answered = await _timed(client.post("/a2a", json=_question()))
        assert _reply_text(await task) == "task done"
        return answered

    response, elapsed = _run(agent, scenario)

    assert _reply_text(response) == _EVAL_REPLY
    assert elapsed < _ANSWER_BUDGET_SECONDS, (
        f"the question was answered after {elapsed:.2f}s: it waited behind a task "
        f"handler blocking the event loop for {_TASK_SECONDS}s"
    )


def test_async_evaluator_gets_a_thread_while_tasks_hold_every_pool_thread():
    """Tasks waiting in ``asyncio.to_thread`` must not leave the evaluator no thread.

    A synchronous client in an ``async def`` goes through ``asyncio.to_thread``
    — and so does asyncio's own DNS lookup for every new connection — so the
    evaluator needs threads the task handlers cannot take.
    """
    # asyncio's default executor is a ThreadPoolExecutor of the default size,
    # which this Python version computes from its CPU count.
    with ThreadPoolExecutor() as probe:
        pool_size = probe._max_workers
    lock = threading.Lock()
    holding = 0
    pool_full = threading.Event()
    release = threading.Event()

    def hold_a_thread() -> None:
        nonlocal holding
        with lock:
            holding += 1
            if holding == pool_size:
                pool_full.set()
        release.wait(_HOLD_CAP_SECONDS)

    async def handler(message: str) -> str:
        await asyncio.to_thread(hold_a_thread)  # a synchronous client's slow call
        return "task done"

    async def evaluator(message: str) -> str:
        return await asyncio.to_thread(lambda: _EVAL_REPLY)

    agent = build_agent(name="Busy", handler=handler, eval_llm=evaluator, rate_limit=None)

    async def scenario(client: httpx.AsyncClient) -> tuple[httpx.Response, float]:
        tasks = [asyncio.create_task(client.post("/a2a", json=_task())) for _ in range(pool_size)]
        assert await asyncio.to_thread(pool_full.wait, 10), "the tasks never filled the pool"
        answered = await _timed(client.post("/a2a", json=_question()))
        release.set()
        for response in await asyncio.gather(*tasks):
            assert _reply_text(response) == "task done"
        return answered

    response, elapsed = _run(agent, scenario)

    assert _reply_text(response) == _EVAL_REPLY
    assert elapsed < _ANSWER_BUDGET_SECONDS, (
        f"the question was answered after {elapsed:.2f}s: {pool_size} tasks held every "
        f"thread of the pool the evaluator's asyncio.to_thread needed"
    )


@pytest.mark.parametrize("evaluator", [_sync_evaluator, _async_evaluator], ids=["def", "async def"])
def test_evaluator_answers_while_a_task_holds_the_only_handler_slot(one_slot, evaluator):
    """``GJALLAR_HANDLER_CONCURRENCY`` bounds the tasks; it must not queue the question.

    With the slots shared, one slot meant no answer until the running task
    finished — tens of seconds for a model with tools.
    """
    task_running = threading.Event()
    release = threading.Event()

    def handler(message: str) -> str:
        task_running.set()
        release.wait(_HOLD_CAP_SECONDS)
        return "task done"

    agent = build_agent(name="Busy", handler=handler, eval_llm=evaluator, rate_limit=None)

    async def scenario(client: httpx.AsyncClient) -> tuple[httpx.Response, float]:
        task = asyncio.create_task(client.post("/a2a", json=_task()))
        assert await asyncio.to_thread(task_running.wait, 5), "the task never started"
        answered = await _timed(client.post("/a2a", json=_question()))
        release.set()
        assert _reply_text(await task) == "task done"
        return answered

    response, elapsed = _run(agent, scenario)

    assert _reply_text(response) == _EVAL_REPLY
    assert elapsed < _ANSWER_BUDGET_SECONDS, (
        f"the question was answered after {elapsed:.2f}s: it queued for the handler "
        f"slot a task was holding"
    )


def test_every_evaluation_runs_on_one_loop_and_never_the_handlers():
    """The contract an async client in ``ask`` depends on.

    A client keeps its connections on the loop that first used it. The
    scaffolds build the evaluator's client once, on first use, which works
    only if every evaluation runs on the same loop — and spares the handler's
    client only if that loop is not the handler's. Task handlers keep one loop
    of their own for the same reason.
    """
    handler_loops: list[asyncio.AbstractEventLoop] = []
    evaluator_loops: list[asyncio.AbstractEventLoop] = []

    async def handler(message: str) -> str:
        handler_loops.append(asyncio.get_running_loop())
        return "task done"

    async def evaluator(message: str) -> str:
        evaluator_loops.append(asyncio.get_running_loop())
        return _EVAL_REPLY

    agent = build_agent(name="Loops", handler=handler, eval_llm=evaluator, rate_limit=None)

    async def scenario(client: httpx.AsyncClient) -> None:
        for request in (_task(), _question(), _task(), _question()):
            _reply_text(await client.post("/a2a", json=request))

    _run(agent, scenario)

    assert len(evaluator_loops) == 2 and evaluator_loops[0] is evaluator_loops[1]
    assert len(handler_loops) == 2 and handler_loops[0] is handler_loops[1]
    assert evaluator_loops[0] is not handler_loops[0]


def test_a_loop_started_again_says_so(caplog):
    """When that contract breaks, the log says so.

    A loop whose thread ended (an ``ask`` let SystemExit through, say) is
    replaced on the next call, and every client kept from the old one fails
    from then on.
    """
    background = _loops._BackgroundLoop("gjallar-test")

    def still_running() -> bool:
        return any(thread.name == "gjallar-test" for thread in threading.enumerate())

    with caplog.at_level(logging.WARNING, logger="gjallar"):
        first = background.loop()
        assert not caplog.records, "a first start is not news"
        first.call_soon_threadsafe(first.stop)
        deadline = time.monotonic() + 5
        while still_running() and time.monotonic() < deadline:
            time.sleep(0.01)
        second = background.loop()
    second.call_soon_threadsafe(second.stop)

    assert second is not first
    [warning] = [record.getMessage() for record in caplog.records]
    assert "gjallar-test" in warning and "restart" in warning


class _TurnTaking:
    """A callable that records how many of its calls ever overlapped.

    The first call waits for ``release``; every later call returns at once.
    """

    def __init__(self, reply: str) -> None:
        self._reply = reply
        self._lock = threading.Lock()
        self._active = 0
        self.peak = 0
        self.calls = 0
        self.first_call_running = threading.Event()
        self.release = threading.Event()

    def __call__(self, message: str) -> str:
        with self._lock:
            self._active += 1
            self.calls += 1
            self.peak = max(self.peak, self._active)
            first = self.calls == 1
        try:
            if first:
                self.first_call_running.set()
                self.release.wait(_HOLD_CAP_SECONDS)
            return self._reply
        finally:
            with self._lock:
                self._active -= 1


def _second_call_while_first_holds(
    agent: Any, subject: _TurnTaking, first: dict, second: dict
) -> int:
    """Start ``second`` while ``first`` holds ``subject``; how many calls had begun before release."""

    async def scenario(client: httpx.AsyncClient) -> int:
        held = asyncio.create_task(client.post("/a2a", json=first))
        assert await asyncio.to_thread(subject.first_call_running.wait, 5), "never started"
        waiting = asyncio.create_task(client.post("/a2a", json=second))
        await asyncio.sleep(_ANSWER_BUDGET_SECONDS)
        calls_before_release = subject.calls
        subject.release.set()
        await held
        await waiting
        return calls_before_release

    return _run(agent, scenario)


def test_the_question_takes_its_turn_when_the_handler_answers_it(one_slot):
    """Without ``eval_llm`` the handler answers the question, and one slot means one call.

    Giving the question a lane of its own here would run a handler its
    operator declared not thread-safe twice at once.
    """
    handler = _TurnTaking("handled")
    agent = build_agent(name="Serial", handler=handler, rate_limit=None)

    calls_before_release = _second_call_while_first_holds(agent, handler, _task(), _question())

    assert calls_before_release == 1, "the question reached the handler while a task held it"
    assert handler.peak == 1
    assert handler.calls == 2


def test_questions_take_turns_on_one_slot(one_slot):
    """One slot still means one evaluator call at a time: it may not be thread-safe either."""
    evaluator = _TurnTaking(_EVAL_REPLY)
    agent = build_agent(
        name="Serial", handler=lambda message: "handled", eval_llm=evaluator, rate_limit=None
    )

    calls_before_release = _second_call_while_first_holds(
        agent, evaluator, _question(), _question()
    )

    assert calls_before_release == 1, "two questions ran the evaluator at once"
    assert evaluator.peak == 1
    assert evaluator.calls == 2
