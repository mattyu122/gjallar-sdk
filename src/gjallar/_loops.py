"""The event loops ``async def`` handlers run on.

GjallarAgent's ``handle_invoke`` is synchronous. FastAPI calls it from inside an
async request handler, which means by the time our wrapper runs the event loop
is already live on the calling thread — ``asyncio.run()`` explodes.

We solve this once for the library: a daemon thread runs a dedicated event
loop. Async user handlers are submitted to it with ``run_coroutine_threadsafe``
and the calling thread blocks on the future. The loop starts on the first async
call, so sync-only agents pay zero cost.

There are two such loops. Every async task handler shares one; an async
``eval_llm`` runs on the other. Gjallar allows about 20 seconds for its "can you
do this?" question, and a task handler can stall the loop it runs on (ADK runs
a synchronous tool there by default: 25 s) or take every thread of that loop's
default pool (sixteen tasks in ``asyncio.to_thread`` left an evaluator none),
so the evaluator shares neither. The cost is the rule the scaffolds follow: an
async client keeps its connections on the loop that first used it, so the
evaluator uses a client of its own, never the handler's.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
from collections.abc import Awaitable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

logger = logging.getLogger(__name__)

# asyncio's own words when an object bound to one loop is used on another: an
# Event, Lock or Queue (asyncio.mixins), or a Task awaiting another loop's
# Future. The same on Python 3.11 to 3.14.
_REFUSALS = (" is bound to a different event loop", " attached to a different loop")
_CHAIN_LIMIT = 32

# In fixed words: the refusal's own text quotes the object's repr, which can
# carry what it held — a queue's items, a task's file paths.
CROSSED_LOOPS = (
    "An async client was used on two event loops. The SDK runs async task handlers "
    "on one and an async eval_llm on another, and a client's connections belong to "
    "the loop that opened them: give eval_llm a client of its own — not one a "
    "handler uses, nor one a library shares for you (openai's with_options(), "
    "openai-agents' default client, langchain-openai's cached one). Until then, "
    "calls on either side can fail or hang."
)

_announced = threading.Event()
# Reading and setting the flag as one step: a shared client under load fails
# many calls at once, and each would otherwise find it unset.
_announcing = threading.Lock()


def _refused_by_asyncio(failure: BaseException) -> bool:
    """Whether asyncio refused another loop's object anywhere in ``failure``'s chain."""
    seen: set[int] = set()
    pending = [failure]
    while pending and len(seen) < _CHAIN_LIMIT:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if type(current) is RuntimeError and str(current).endswith(_REFUSALS):
            return True
        pending.extend(e for e in (current.__cause__, current.__context__) if e is not None)
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
    return False


def _note_crossed_loops(failure: BaseException) -> None:
    """Say so when ``failure`` came from an object used on both loops.

    Once per process at WARNING, then at DEBUG. It sees only the failures
    asyncio refused: a call that hangs, or one a client's retry hid, says
    nothing.
    """
    if not _refused_by_asyncio(failure):
        return
    with _announcing:
        first = not _announced.is_set()
        _announced.set()
    logger.log(logging.WARNING if first else logging.DEBUG, CROSSED_LOOPS)


class _BackgroundLoop:
    """A persistent event loop on its own daemon thread, started on first use."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    def loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            # Recreate on THREAD death, not on `not loop.is_running()`: a loop
            # whose thread has started but not yet entered run_forever reports
            # is_running()==False, so a second concurrent first-caller would
            # create a rival loop and orphan the first (requests run in parallel
            # threadpool threads now). Thread liveness is stable from the moment
            # start() returns, and a dead thread (loop crashed/stopped) still
            # triggers recreation.
            if self._loop is None or self._thread is None or not self._thread.is_alive():
                if self._thread is not None:
                    # Every async client built on the old loop and kept — a
                    # module-level one, a cached one — fails from here on.
                    logger.warning(
                        "Event loop %s stopped, so a new one was started: async "
                        "clients kept from the old one no longer work, and calls "
                        "through them fail until you restart the agent.",
                        self._name,
                    )
                loop = asyncio.new_event_loop()
                # The same size asyncio would give it, named after the loop, so
                # a thread dump shows whose asyncio.to_thread call a thread runs.
                loop.set_default_executor(ThreadPoolExecutor(thread_name_prefix=self._name))
                self._thread = threading.Thread(
                    target=loop.run_forever, name=self._name, daemon=True
                )
                self._loop = loop
                self._thread.start()
            return self._loop

    def run(self, coro: Awaitable[Any]) -> Any:
        """Block the calling thread until ``coro`` resolves on this loop.

        Safe to call from sync code running on an event-loop thread because
        this loop is in a separate thread. Raises the coroutine's exception
        verbatim if the future fails.

        Context propagation: ``run_coroutine_threadsafe`` builds the driving
        Task on this loop's thread, which copies THAT thread's (empty) context
        — not the caller's. Without intervention, any ContextVar set on the
        request thread (e.g. the history-callback token set in ``server.py``)
        would be invisible to an ``async def`` handler, silently breaking
        ``history.fetch()`` for async handlers while it works for sync ones. We
        capture the caller's context and re-apply it inside the task so both
        shapes behave identically.
        """
        loop = self.loop()
        parent_ctx = contextvars.copy_context()

        async def _runner() -> Any:
            for var, value in parent_ctx.items():
                var.set(value)
            return await coro

        future = asyncio.run_coroutine_threadsafe(_runner(), loop)
        try:
            return future.result()
        except Exception as failure:
            _note_crossed_loops(failure)
            raise


_task_loop = _BackgroundLoop("gjallar-worker")
_eval_loop = _BackgroundLoop("gjallar-eval")
