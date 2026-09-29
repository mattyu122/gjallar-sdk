"""A client used on both event loops is named in the log, once, in fixed words.

Async task handlers run on one event loop and an async ``eval_llm`` on another
(tests/test_evaluation_concurrency.py). An async HTTP client keeps its
connections, and the asyncio objects that guard them, on the loop that opened
them, and its pool hands an idle connection to whichever loop asks next. So a
client the handler and the evaluator share fails on the other loop — or hangs,
which nothing can see. Where asyncio itself refused ("... is bound to a
different event loop"), the SDK says what happened and what to do: the error
alone names neither the client nor the evaluator, and the OpenAI SDK reports it
as ``Connection error.``. It never logs the error's own text, which can quote
what the loop-bound object held.

These tests share a real ``httpx.AsyncClient`` — the transport inside
``AsyncOpenAI`` — against a local keep-alive server.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import httpx
import pytest

from gjallar import _loops, build_agent, eval_llm_from, server
from gjallar.evaluation import EVALUATION_UNAVAILABLE, PROBE_HEADER, TASK_END, TASK_START

_VERDICT = json.dumps(
    {"can_handle": True, "confidence": 0.8, "capabilities_matched": [], "reasoning": "fits"}
)
_QUESTION = f"{PROBE_HEADER}\nRate your fit.\n{TASK_START}\nBook a table.\n{TASK_END}\nJSON only."
_NAMED = "two event loops"


class _KeepAlive(BaseHTTPRequestHandler):
    """A model endpoint that keeps each connection open for the next request."""

    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's name
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def model_url() -> Iterator[str]:
    endpoint = ThreadingHTTPServer(("127.0.0.1", 0), _KeepAlive)
    threading.Thread(target=endpoint.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{endpoint.server_address[1]}"
    endpoint.shutdown()
    endpoint.server_close()


@pytest.fixture(autouse=True)
def _fresh_process(monkeypatch):
    """Each test is a process that has not named the problem yet, with default slots."""
    monkeypatch.setattr(_loops, "_announced", threading.Event(), raising=False)
    monkeypatch.delenv("GJALLAR_HANDLER_CONCURRENCY", raising=False)
    monkeypatch.setattr(server, "_handler_limiter", None)
    monkeypatch.setattr(server, "_eval_limiter", None)


def _message(text: str, *, question: bool) -> dict:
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
            "metadata": {"gjallar": {"intent": "self_evaluate"}} if question else {},
        },
    }


def _shared_client_agent(model_url: str) -> tuple[object, httpx.AsyncClient]:
    """An agent whose handler and ask both call the model through one client."""
    shared = httpx.AsyncClient(base_url=model_url)  # a module-level client in a scaffold

    async def handler(message: str) -> str:
        (await shared.post("/v1/chat/completions", json={})).raise_for_status()
        return "task done"

    async def ask(system: str, prompt: str) -> str:
        (await shared.post("/v1/chat/completions", json={})).raise_for_status()
        return _VERDICT

    agent = build_agent(
        name="Shared",
        handler=handler,
        eval_llm=eval_llm_from(ask, ["reservations"]),
        rate_limit=None,
    )
    return agent, shared


def _send(agent: object, *messages: dict) -> list[httpx.Response]:
    """Send ``messages`` one after another, as a caller waiting for each reply would."""

    async def main() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=agent.create_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return [await client.post("/a2a", json=message) for message in messages]

    return asyncio.run(main())


def _text(response: httpx.Response) -> str:
    return response.json()["result"]["artifacts"][0]["parts"][0]["text"]


def _named(records: list[logging.LogRecord], level: int = logging.WARNING) -> list[str]:
    return [r.getMessage() for r in records if r.levelno == level and _NAMED in r.getMessage()]


def test_a_question_on_a_client_the_task_opened_is_named(model_url, caplog):
    """The task leaves its connection idle in the pool; the question picks it up."""
    agent, _ = _shared_client_agent(model_url)

    with caplog.at_level(logging.DEBUG, logger="gjallar"):
        task, question = _send(
            agent, _message("Book a table.", question=False), _message(_QUESTION, question=True)
        )

    assert _text(task) == "task done"
    assert _text(question) == EVALUATION_UNAVAILABLE
    [warning] = _named(caplog.records)
    assert "eval_llm" in warning
    assert "different event loop" not in warning, "the error's own text is never logged"


def test_a_task_on_a_client_the_question_opened_is_named(model_url, caplog):
    """The other way round: the customer's task fails, and the log says why."""
    agent, _ = _shared_client_agent(model_url)

    with caplog.at_level(logging.DEBUG, logger="gjallar"):
        question, task = _send(
            agent, _message(_QUESTION, question=True), _message("Book a table.", question=False)
        )

    assert '"can_handle": true' in _text(question)
    assert "error" in task.json(), task.text
    assert len(_named(caplog.records)) == 1


def test_the_problem_is_named_once_then_quietly(model_url, caplog):
    agent, _ = _shared_client_agent(model_url)
    task, question = _message("Book a table.", question=False), _message(_QUESTION, question=True)

    with caplog.at_level(logging.DEBUG, logger="gjallar"):
        _send(agent, task, question, task, question)

    assert len(_named(caplog.records)) == 1
    assert _named(caplog.records, logging.DEBUG), "later ones stay in the debug log"


def _asyncio_refusal() -> RuntimeError:
    """asyncio's own error for an object bound to one loop, awaited on another."""
    bound = asyncio.Event()

    async def bind() -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(bound.wait(), 0.001)

    async def use() -> None:
        await bound.wait()

    asyncio.run(bind())
    try:
        asyncio.run(use())
    except RuntimeError as refusal:
        return refusal
    raise AssertionError("asyncio accepted an object bound to another loop")


class APIConnectionError(Exception):
    """How the OpenAI SDK reports it: "Connection error.", from the refusal."""


class _LookAlike(RuntimeError):
    pass


def _cycle() -> Exception:
    first, second = ValueError("a"), ValueError("b")
    first.__context__, second.__context__ = second, first
    return first


def _wrapped(refusal: RuntimeError) -> Exception:
    try:
        raise APIConnectionError("Connection error.") from refusal
    except APIConnectionError as wrapped:
        return wrapped


_REFUSAL = _asyncio_refusal()


@pytest.mark.parametrize(
    ("failure", "named"),
    [
        (_wrapped(_REFUSAL), True),
        (ExceptionGroup("several", [ValueError("x"), _wrapped(_REFUSAL)]), True),
        (ValueError("the model said no"), False),
        (RuntimeError("Event loop is closed"), False),
        (_LookAlike(str(_REFUSAL)), False),
        (_cycle(), False),
    ],
    ids=["wrapped", "in a group", "other error", "closed loop", "look-alike", "cycle"],
)
def test_only_asyncio_refusing_the_other_loop_is_named(failure, named, caplog):
    async def ask(system: str, prompt: str) -> str:
        raise failure

    evaluate = eval_llm_from(ask, ["reservations"])

    with caplog.at_level(logging.DEBUG, logger="gjallar"):
        reply = asyncio.run(evaluate(_QUESTION))

    assert reply == EVALUATION_UNAVAILABLE
    assert bool(_named(caplog.records)) is named


class _SlowToAnswer(threading.Event):
    """A flag that takes a moment to read, so threads can all read it before any sets it."""

    def is_set(self) -> bool:
        answer = super().is_set()
        time.sleep(0.05)
        return answer


def test_calls_failing_at_once_are_named_once(monkeypatch, caplog):
    """A shared client under load fails many calls together — still one warning."""
    monkeypatch.setattr(_loops, "_announced", _SlowToAnswer())
    together = threading.Barrier(4)

    def fail() -> None:
        together.wait()
        _loops._note_crossed_loops(_wrapped(_REFUSAL))

    with caplog.at_level(logging.DEBUG, logger="gjallar"):
        threads = [threading.Thread(target=fail) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    assert len(_named(caplog.records)) == 1
    assert len(_named(caplog.records, logging.DEBUG)) == 3
