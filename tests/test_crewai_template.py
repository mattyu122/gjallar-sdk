"""The CrewAI entry file ``gjallar init`` writes, run the way customers reach it: several at once.

The SDK runs up to 64 handlers at a time (GJALLAR_HANDLER_CONCURRENCY), every
async one on the same event loop, so the one crew the entry file imports
serves requests that overlap. A crew runs one kickoff at a time: on crewai
1.15.23 a second raises "Executor is already running" from the agent's
executor, and 4 of 5 concurrent tasks failed on a freshly scaffolded agent.

``_Crew`` stands in for crewai so these run without it installed. It keeps the
two things the handler has to live with, both seen on the real package against
a local mock of the model: one kickoff per crew at a time, run on a worker
thread as ``kickoff_async`` does, and ``copy()``.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import sys
import threading
from types import ModuleType, SimpleNamespace

import pytest

from gjallar import cli


class _Crew:
    """A crewai ``Crew`` as the entry file sees it."""

    def __init__(
        self,
        *,
        overlap: threading.Barrier | None = None,
        started: threading.Event | None = None,
        release: threading.Event | None = None,
    ) -> None:
        self.copies: list[_Crew] = []
        self.kickoffs = 0
        self._overlap = overlap
        self._started = started
        self._release = release
        self._running = False
        self._state = threading.Lock()

    def copy(self) -> _Crew:
        crew = _Crew(overlap=self._overlap, started=self._started, release=self._release)
        self.copies.append(crew)
        return crew

    async def kickoff_async(self, inputs: dict[str, str]) -> SimpleNamespace:
        # crewai: ``await asyncio.to_thread(self.kickoff, inputs, input_files)``
        return await asyncio.to_thread(self._kickoff, inputs)

    def _kickoff(self, inputs: dict[str, str]) -> SimpleNamespace:
        with self._state:
            if self._running:
                raise RuntimeError(
                    "Executor is already running. "
                    "Cannot invoke the same executor instance concurrently."
                )
            self._running = True
            self.kickoffs += 1
        try:
            message = inputs["user_message"]
            if self._overlap is not None:
                self._overlap.wait(timeout=5)
            if message == "HOLD" and self._started and self._release:
                self._started.set()
                self._release.wait(timeout=5)
            if message == "FAIL":
                raise ConnectionError("the model provider is down")
            return SimpleNamespace(raw=f"answer to {message}")
        finally:  # crewai's executor, too, is free again however its run ended
            with self._state:
                self._running = False


def _module(name: str, **attrs: object) -> ModuleType:
    module = ModuleType(name)
    module.__dict__.update(attrs)
    return module


def _load_entry_file(tmp_path, monkeypatch, crew: _Crew) -> ModuleType:
    """Write the entry file with the real CLI and import it, ``crew`` as the operator's."""
    target = tmp_path / "project"
    target.mkdir()
    monkeypatch.chdir(target)
    argv = [
        "init",
        "--framework",
        "crewai",
        "--name",
        "Support Desk",
        "--description",
        "Answers customers.",
        "--industry",
        "support",
    ]
    assert cli.main(argv) == 0

    monkeypatch.setitem(sys.modules, "crewai", _module("crewai", LLM=object))
    # The import the operator fills in: TODO (1 of 2) points it at their crew.
    monkeypatch.setitem(sys.modules, "YOUR_MODULE", _module("YOUR_MODULE", YOUR_AGENT_VAR=crew))
    monkeypatch.syspath_prepend(str(target))  # so the file's own bootstrap adds nothing
    spec = importlib.util.spec_from_file_location("crewai_entry", target / "gjallar_deploy.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_requests_that_overlap_each_get_their_own_answer(tmp_path, monkeypatch):
    """Five at once, all five in flight together, each answered with its own message.

    The barrier holds every kickoff until all five run, so a handler that made
    requests take turns fails here as surely as one that shared the crew.
    """
    crew = _Crew(overlap=threading.Barrier(5))
    module = _load_entry_file(tmp_path, monkeypatch, crew)

    async def five_at_once() -> list[object]:
        calls = (module.handler(f"MSG-{i}") for i in range(5))
        return await asyncio.gather(*calls, return_exceptions=True)

    assert asyncio.run(five_at_once()) == [f"answer to MSG-{i}" for i in range(5)]


def test_the_operators_crew_itself_never_runs(tmp_path, monkeypatch):
    """Only copies run. crewai writes a request's message into the crew's tasks,
    and ``copy()`` copies the tasks as they stand: a copy of a crew that has run
    answered that run's customer, not the next one (crewai 1.15.23)."""
    crew = _Crew()
    module = _load_entry_file(tmp_path, monkeypatch, crew)

    for i in range(3):
        assert asyncio.run(module.handler(f"MSG-{i}")) == f"answer to MSG-{i}"

    assert crew.kickoffs == 0
    assert sum(copy.kickoffs for copy in crew.copies) == 3


def test_a_copy_is_made_only_when_every_copy_is_busy(tmp_path, monkeypatch):
    """Requests one after another share one copy.

    Building a crew runs crewai's knowledge ingestion again: with
    ``knowledge_sources`` on the crew, each copy re-embedded them three times
    by its first kickoff, and the source's chunk list, shared by every copy,
    grew each time.
    """
    crew = _Crew()
    module = _load_entry_file(tmp_path, monkeypatch, crew)

    for i in range(3):
        asyncio.run(module.handler(f"MSG-{i}"))

    assert len(crew.copies) == 1


def test_a_copy_still_running_for_a_cancelled_request_is_not_handed_out(tmp_path, monkeypatch):
    """Cancelling the caller does not stop the kickoff's worker thread.

    That copy stays busy until its run ends, so the next request must not
    take it: it would raise "Executor is already running".
    """
    started, release = threading.Event(), threading.Event()
    crew = _Crew(started=started, release=release)
    module = _load_entry_file(tmp_path, monkeypatch, crew)

    async def cancel_one_then_ask_again() -> str:
        held = asyncio.create_task(module.handler("HOLD"))
        assert await asyncio.to_thread(started.wait, 5), "the held kickoff never started"
        held.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await held
        try:
            return await module.handler("MSG-2")
        finally:
            release.set()

    assert asyncio.run(cancel_one_then_ask_again()) == "answer to MSG-2"


def test_a_copy_whose_run_failed_serves_the_next_request(tmp_path, monkeypatch):
    """A kickoff that raised has ended, so its copy is idle again.

    Dropped instead, every failed request would make the next one build a
    copy, re-embedding the crew's knowledge — and in an outage every request
    fails. On crewai 1.15.23 a copy whose run hit a provider 500 answered the
    next requests correctly.
    """
    crew = _Crew()
    module = _load_entry_file(tmp_path, monkeypatch, crew)

    with pytest.raises(ConnectionError):
        asyncio.run(module.handler("FAIL"))

    assert asyncio.run(module.handler("MSG-2")) == "answer to MSG-2"
    assert len(crew.copies) == 1
