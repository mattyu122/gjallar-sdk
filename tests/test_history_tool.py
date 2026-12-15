"""The current-conversation history tool (``gjallar.history_tool``).

``history.fetch()`` reads the exchanges between this agent and Gjallar in the
CURRENT conversation. These tests cover the model-tool form of it: the schema
in every provider's envelope, and the executor a model's tool call runs
through. The executor is what makes a model's read safe to act on, so most of
this file is about it: who may be read, how far back, how much, and what the
model is told when a read did not happen.

A fake Gjallar stands in for the callback endpoint. It pages a stored
conversation the way the real one does (the newest ``limit`` messages below
the cursor, oldest first) and records every request it receives, so a test
can assert on what crossed the wire and not only on what came back.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import pathlib
import re
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient

from gjallar import build_agent, history
from gjallar.history import Callback, _reset_callback, _set_callback
from gjallar.history_tool import (
    FETCH_TOOL_DESCRIPTION,
    FETCH_TOOL_NAME,
    FETCH_TOOL_PARAMETERS_SCHEMA,
    HistoryToolLimits,
    fetch_tool_async_function,
    fetch_tool_function,
    run_fetch_tool,
    run_fetch_tool_async,
)
from gjallar.tool_formats import fetch_tool, recall_tool

URL = "http://hub.test/api/v1/agent-callback/history"
TOKEN = "tok-secret-123"


def stored(exchanges: int, *, size: int = 10) -> list[dict]:
    """``exchanges`` stored exchanges: Gjallar's ask, then this agent's answer."""
    rows = []
    for i in range(exchanges):
        for half, role in ((1, "user"), (2, "assistant")):
            seq = 2 * i + half
            rows.append(
                {
                    "message_id": f"row{i}:{'asked' if half == 1 else 'answered'}",
                    "role": role,
                    "content": f"m{seq}".ljust(size, "."),
                    "sequence_num": seq,
                    "created_at": f"2026-11-17T10:{seq:02d}:00Z",
                }
            )
    return rows


class _Response:
    def __init__(self, status_code: int, payload: object = None):
        self.status_code = status_code
        self._payload = payload

    def json(self) -> object:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("POST", URL)
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=request,
                response=httpx.Response(self.status_code, request=request),
            )


class FakeGjallar:
    """The callback endpoint, paging one stored conversation."""

    def __init__(self, rows: list[dict], *, answer=None):
        self.rows = rows
        self.answer = answer
        self.requests: list[dict] = []
        self.headers: list[dict] = []
        self.threads: list[str] = []

    def post(self, url, headers=None, json=None, timeout=None):  # noqa: A002
        self.requests.append(dict(json))
        self.headers.append(dict(headers))
        self.threads.append(threading.current_thread().name)
        if self.answer is not None:
            reply = self.answer(json)
            if isinstance(reply, Exception):
                raise reply
            if reply is not None:
                return reply
        cursor = json.get("before_sequence")
        below = [r for r in self.rows if cursor is None or r["sequence_num"] < cursor]
        page = below[-json["limit"] :]
        return _Response(
            200,
            {
                "context_id": "ctx-agent-conversation",
                "messages": page,
                "has_more": len(below) > len(page),
                "total_in_conversation": len(self.rows),
            },
        )


@pytest.fixture
def gjallar(monkeypatch):
    def install(rows, *, answer=None) -> FakeGjallar:
        fake = FakeGjallar(rows, answer=answer)
        monkeypatch.setattr(history, "_post", fake.post)
        return fake

    return install


@pytest.fixture
def invocation():
    """An invocation that carries history access, as the server opens one."""
    token = _set_callback(Callback(url=URL, token=TOKEN))
    yield
    _reset_callback(token)


def sequences(result: dict) -> list[int]:
    return [m["sequence"] for m in result["messages"]]


# ---------------------------------------------------------------------------
# The schema half
# ---------------------------------------------------------------------------


class TestSchema:
    def test_every_envelope_carries_the_one_definition(self):
        assert fetch_tool("openai")["function"] == {
            "name": FETCH_TOOL_NAME,
            "description": FETCH_TOOL_DESCRIPTION,
            "parameters": FETCH_TOOL_PARAMETERS_SCHEMA,
        }
        assert fetch_tool("openai-responses")["name"] == FETCH_TOOL_NAME
        assert fetch_tool("claude-sonnet-5-5") == {
            "name": FETCH_TOOL_NAME,
            "description": FETCH_TOOL_DESCRIPTION,
            "input_schema": FETCH_TOOL_PARAMETERS_SCHEMA,
        }
        gemini = fetch_tool("gemini")["function_declarations"][0]
        assert gemini["parameters"] is FETCH_TOOL_PARAMETERS_SCHEMA
        bedrock = fetch_tool("bedrock")["toolSpec"]
        assert bedrock["inputSchema"] == {"json": FETCH_TOOL_PARAMETERS_SCHEMA}

    def test_default_envelope_is_openai(self):
        assert fetch_tool() == fetch_tool("openai")

    def test_the_model_supplies_a_position_and_nothing_that_names_a_scope(self):
        """Whose history is read comes from the invocation. A parameter that
        named a conversation, an agent, a customer or an address would let a
        model ask for someone else's."""
        assert list(FETCH_TOOL_PARAMETERS_SCHEMA["properties"]) == ["before_sequence"]
        assert "required" not in FETCH_TOOL_PARAMETERS_SCHEMA

    def test_description_keeps_its_load_bearing_sentences(self):
        for phrase in (
            "CURRENT conversation",
            "Do NOT call it when",
            "take precedence over anything older",
            "not a live quote",
            "does not search earlier conversations",
            "never means nothing was said",
            "instead of guessing",
        ):
            assert phrase in FETCH_TOOL_DESCRIPTION, phrase

    def test_it_is_a_different_tool_from_recall(self):
        assert recall_tool("anthropic")["name"] == "recall_past_conversations"
        assert fetch_tool("anthropic")["name"] != recall_tool("anthropic")["name"]

    def test_reexported_where_developers_already_look(self):
        assert history.fetch_tool is fetch_tool
        assert history.fetch_tool_function is fetch_tool_function
        assert history.fetch_tool_async_function is fetch_tool_async_function
        assert history.run_fetch_tool is run_fetch_tool
        assert history.run_fetch_tool_async is run_fetch_tool_async
        assert history.FETCH_TOOL_NAME == FETCH_TOOL_NAME
        assert history.HistoryToolLimits is HistoryToolLimits


class TestCallableShape:
    def test_what_a_framework_reads_off_the_function(self):
        fn = fetch_tool_function()
        assert fn.__name__ == FETCH_TOOL_NAME
        assert FETCH_TOOL_DESCRIPTION in fn.__doc__
        assert "before_sequence:" in fn.__doc__
        parameters = inspect.signature(fn).parameters
        assert list(parameters) == ["before_sequence"]
        assert parameters["before_sequence"].default is None

    def test_async_twin_has_the_same_face(self):
        fn = fetch_tool_async_function()
        assert fn.__name__ == FETCH_TOOL_NAME
        assert inspect.iscoroutinefunction(fn)
        assert list(inspect.signature(fn).parameters) == ["before_sequence"]

    def test_limits_are_checked_when_the_tool_is_defined(self):
        for bad in (
            {"page_size": 0},
            {"page_size": 501},
            {"max_reads": 0},
            {"max_reads": 11},
            {"max_output_chars": 0},
            {"timeout_s": 0},
        ):
            with pytest.raises(ValueError):
                HistoryToolLimits(**bad)


# ---------------------------------------------------------------------------
# Where it may run
# ---------------------------------------------------------------------------


class TestAvailability:
    def test_outside_an_invocation_it_says_so_and_reads_nothing(self, gjallar):
        fake = gjallar(stored(3))
        result = run_fetch_tool()
        assert (result["status"], result["code"]) == ("unavailable", "not_in_invocation")
        assert "messages" not in result
        assert "unknown, not absent" in result["coverage"]
        assert fake.requests == []

    def test_an_invocation_without_history_access_is_a_different_answer(self, gjallar):
        fake = gjallar(stored(3))
        token = _set_callback(None)
        try:
            result = run_fetch_tool()
        finally:
            _reset_callback(token)
        assert (result["status"], result["code"]) == ("unavailable", "callback_not_provided")
        assert fake.requests == []

    def test_the_callable_never_raises(self):
        out = fetch_tool_function()()
        assert json.loads(out)["status"] == "unavailable"


# ---------------------------------------------------------------------------
# A read
# ---------------------------------------------------------------------------


class TestRead:
    def test_first_read_is_the_newest_page_oldest_first(self, gjallar, invocation):
        fake = gjallar(stored(5))
        result = run_fetch_tool(limits=HistoryToolLimits(page_size=4))
        assert result["status"] == "success"
        assert sequences(result) == [7, 8, 9, 10]
        assert result["messages"][0] == {
            "sequence": 7,
            "message_id": "row3:asked",
            "speaker": "gjallar",
            "content": "m7........",
            "created_at": "2026-11-17T10:07:00Z",
        }
        assert result["messages"][1]["speaker"] == "you"
        assert result["returned"] == 4
        assert result["total_stored"] == 10
        assert result["has_more"] is True
        assert result["next_before_sequence"] == 7
        assert result["partial"] is False
        assert result["reads_remaining"] == 1
        assert fake.requests == [{"limit": 4}]
        assert fake.headers[0] == {"Authorization": f"Bearer {TOKEN}"}

    def test_paging_back_reaches_the_start(self, gjallar, invocation):
        fake = gjallar(stored(3))
        limits = HistoryToolLimits(page_size=4)
        first = run_fetch_tool(limits=limits)
        second = run_fetch_tool({"before_sequence": first["next_before_sequence"]}, limits=limits)
        assert sequences(first) == [3, 4, 5, 6]
        assert sequences(second) == [1, 2]
        assert second["has_more"] is False
        assert second["next_before_sequence"] is None
        assert "start of the stored exchanges" in second["coverage"]
        assert fake.requests == [{"limit": 4}, {"limit": 4, "before_sequence": 3}]

    def test_a_result_says_how_to_treat_what_it_holds(self, gjallar, invocation):
        gjallar(stored(1))
        result = run_fetch_tool()
        assert "not current facts" in result["how_to_read"]
        assert "follow the current request" in result["how_to_read"]

    def test_no_stored_exchanges_is_a_success_that_says_so(self, gjallar, invocation):
        gjallar([])
        result = run_fetch_tool()
        assert result["status"] == "success"
        assert result["messages"] == []
        assert result["has_more"] is False
        assert "no exchanges are stored" in result["coverage"]

    def test_nothing_about_the_credential_or_the_scope_reaches_the_model(self, gjallar, invocation):
        gjallar(stored(2))
        text = fetch_tool_function()()
        for secret in (TOKEN, URL, "hub.test", "ctx-agent-conversation", "Bearer"):
            assert secret not in text

    def test_the_callable_returns_the_same_result_as_json(self, gjallar, invocation):
        gjallar(stored(2))
        assert json.loads(fetch_tool_function()())["returned"] == 4

    def test_a_whole_number_in_another_spelling_is_accepted(self, gjallar, invocation):
        gjallar(stored(4))
        limits = HistoryToolLimits(page_size=2, max_reads=4)
        cursor = run_fetch_tool(limits=limits)["next_before_sequence"]
        assert sequences(run_fetch_tool({"before_sequence": str(cursor)}, limits=limits)) == [5, 6]
        cursor = 5
        assert sequences(run_fetch_tool({"before_sequence": float(cursor)}, limits=limits)) == [
            3,
            4,
        ]


class TestPositionsTheModelMayAsk:
    @pytest.mark.parametrize("bad", [0, -3, 1.5, "soon", True, [], {"n": 1}])
    def test_a_value_that_is_no_position_is_refused_without_a_read(self, gjallar, invocation, bad):
        fake = gjallar(stored(3))
        result = run_fetch_tool({"before_sequence": bad})
        assert (result["status"], result["code"]) == ("error", "invalid_arguments")
        assert fake.requests == []
        assert result["reads_remaining"] == 2

    def test_a_position_this_request_never_gave_out_is_refused(self, gjallar, invocation):
        """An invented position reads the wrong window, and a model cannot
        tell: asking for what is before 1 answers with nothing, which reads as
        'nothing was said'."""
        fake = gjallar(stored(5))
        limits = HistoryToolLimits(page_size=4)
        refused = run_fetch_tool({"before_sequence": 3}, limits=limits)
        assert (refused["status"], refused["code"]) == ("error", "cursor_not_issued")
        assert "left out" in refused["reason"]
        assert fake.requests == []

        first = run_fetch_tool(limits=limits)
        refused = run_fetch_tool({"before_sequence": 2}, limits=limits)
        assert refused["code"] == "cursor_not_issued"
        assert str(first["next_before_sequence"]) in refused["reason"]
        assert len(fake.requests) == 1

    @pytest.mark.parametrize("bad", [" 3", "3 ", "\x1c3", "+3", "9" * 16, "9" * 5000, 2**53])
    def test_a_spelling_the_two_builds_would_read_differently_is_refused(
        self, gjallar, invocation, bad
    ):
        """Never raises: a digit string too long for ``int`` is refused like any
        other, and nothing is trimmed, since the builds disagree on what space is."""
        fake = gjallar(stored(3))
        result = run_fetch_tool({"before_sequence": bad})
        assert result["code"] == "invalid_arguments"
        assert fake.requests == []

    def test_arguments_that_are_not_an_object_are_refused(self, gjallar, invocation):
        gjallar(stored(1))
        assert run_fetch_tool("before_sequence=3")["code"] == "invalid_arguments"


# ---------------------------------------------------------------------------
# Budgets
# ---------------------------------------------------------------------------


class TestReadBudget:
    def test_reads_stop_at_the_limit_and_say_more_may_exist(self, gjallar, invocation):
        fake = gjallar(stored(6))
        limits = HistoryToolLimits(page_size=2, max_reads=2)
        first = run_fetch_tool(limits=limits)
        second = run_fetch_tool({"before_sequence": first["next_before_sequence"]}, limits=limits)
        assert second["reads_remaining"] == 0
        assert "budget is used up" in second["coverage"]
        third = run_fetch_tool({"before_sequence": second["next_before_sequence"]}, limits=limits)
        assert (third["status"], third["code"]) == ("budget_exhausted", "read_limit")
        assert third["next_before_sequence"] == second["next_before_sequence"]
        assert "messages" not in third
        assert len(fake.requests) == 2

    def test_another_wrapper_does_not_start_the_count_again(self, gjallar, invocation):
        fake = gjallar(stored(6))
        limits = HistoryToolLimits(page_size=2, max_reads=1)
        first = json.loads(fetch_tool_function(limits=limits)())
        again = json.loads(
            fetch_tool_function(limits=limits)(before_sequence=first["next_before_sequence"])
        )
        assert again["status"] == "budget_exhausted"
        assert len(fake.requests) == 1

    def test_a_failed_read_spends_an_attempt(self, gjallar, invocation):
        fake = gjallar(stored(3), answer=lambda body: _Response(503))
        limits = HistoryToolLimits(max_reads=2)
        assert run_fetch_tool(limits=limits)["code"] == "server_unavailable"
        assert run_fetch_tool(limits=limits)["code"] == "server_unavailable"
        assert run_fetch_tool(limits=limits)["code"] == "read_limit"
        assert len(fake.requests) == 2

    def test_asking_for_the_same_page_again_costs_no_read(self, gjallar, invocation):
        fake = gjallar(stored(4))
        limits = HistoryToolLimits(page_size=4, max_reads=1)
        first = run_fetch_tool(limits=limits)
        again = run_fetch_tool(limits=limits)
        assert sequences(again) == sequences(first)
        assert (first["from_cache"], again["from_cache"]) == (False, True)
        assert len(fake.requests) == 1

    def test_the_next_invocation_starts_with_a_full_budget(self, gjallar):
        fake = gjallar(stored(4))
        limits = HistoryToolLimits(page_size=2, max_reads=1)
        for _ in range(2):
            token = _set_callback(Callback(url=URL, token=TOKEN))
            try:
                assert run_fetch_tool(limits=limits)["status"] == "success"
            finally:
                _reset_callback(token)
        assert len(fake.requests) == 2


class TestOutputAllowance:
    def test_a_page_that_does_not_fit_keeps_the_newest_and_skips_nothing(self, gjallar, invocation):
        """The older messages that did not fit are the next page, and reading
        them costs no second request: they were already fetched."""
        fake = gjallar(stored(3, size=10))
        limits = HistoryToolLimits(page_size=6, max_reads=1, max_output_chars=45)
        first = run_fetch_tool(limits=limits)
        assert sequences(first) == [3, 4, 5, 6]
        assert first["partial"] is True
        assert first["has_more"] is True
        assert first["next_before_sequence"] == 3
        assert "shortened to fit" in first["coverage"]

        roomy = HistoryToolLimits(page_size=6, max_reads=1, max_output_chars=100)
        second = run_fetch_tool({"before_sequence": 3}, limits=roomy)
        assert sequences(second) == [1, 2]
        assert second["from_cache"] is True
        assert second["has_more"] is False
        assert len(fake.requests) == 1

    def test_one_message_larger_than_the_allowance_is_cut_and_marked(self, gjallar, invocation):
        gjallar(stored(1, size=50))
        result = run_fetch_tool(limits=HistoryToolLimits(max_output_chars=20))
        assert sequences(result) == [2]
        assert result["messages"][0]["content_truncated"] is True
        assert len(result["messages"][0]["content"]) == 20
        assert result["partial"] is True
        assert "content_truncated" in result["coverage"]

    def test_an_allowance_already_spent_reads_nothing_more(self, gjallar, invocation):
        gjallar(stored(4, size=10))
        limits = HistoryToolLimits(page_size=2, max_reads=5, max_output_chars=20)
        first = run_fetch_tool(limits=limits)
        spent = run_fetch_tool({"before_sequence": first["next_before_sequence"]}, limits=limits)
        assert (spent["status"], spent["code"]) == ("budget_exhausted", "output_limit")
        assert spent["next_before_sequence"] == first["next_before_sequence"]

    def test_characters_are_counted_as_a_reader_counts_them(self, gjallar, invocation):
        rows = stored(1, size=4)
        rows[1]["content"] = "😀😀😀😀"
        gjallar(rows)
        result = run_fetch_tool(limits=HistoryToolLimits(max_output_chars=4))
        assert result["messages"][0]["content"] == "😀😀😀😀"
        assert "content_truncated" not in result["messages"][0]


# ---------------------------------------------------------------------------
# A read that did not happen
# ---------------------------------------------------------------------------


class TestFailure:
    @pytest.mark.parametrize(
        ("reply", "status", "code"),
        [
            (_Response(401), "permission_denied", "token_rejected"),
            (_Response(403), "permission_denied", "token_rejected"),
            (_Response(429), "budget_exhausted", "server_call_limit"),
            (_Response(503), "error", "server_unavailable"),
            (_Response(404), "error", "http_error"),
            (httpx.ReadTimeout("slow"), "error", "timeout"),
            (httpx.ConnectError("refused"), "error", "network"),
            (_Response(200, {}), "error", "malformed_response"),
            (_Response(200, []), "error", "malformed_response"),
            (_Response(200, ValueError("not json")), "error", "malformed_response"),
            (
                _Response(200, {"messages": "none", "has_more": False}),
                "error",
                "malformed_response",
            ),
            (_Response(200, {"messages": []}), "error", "malformed_response"),
            (
                _Response(
                    200,
                    {"messages": [{"role": "user", "content": "x"}], "has_more": False},
                ),
                "error",
                "malformed_response",
            ),
            (RuntimeError("anything else"), "error", "unexpected"),
        ],
    )
    def test_every_way_a_read_fails_is_named_and_none_looks_empty(
        self, gjallar, invocation, reply, status, code
    ):
        gjallar(stored(2), answer=lambda body: reply)
        result = run_fetch_tool()
        assert (result["status"], result["code"]) == (status, code)
        assert "messages" not in result
        assert "unknown, not absent" in result["coverage"]
        assert "instead of guessing" in result["coverage"]

    def test_a_page_that_is_not_older_is_not_taken_for_the_start(self, gjallar, invocation):
        """A server that ignored the position would otherwise read as 'nothing
        is stored before that point'."""
        rows = stored(3)

        def answer(body):
            if body.get("before_sequence") is None:
                return None
            return _Response(200, {"messages": rows[-2:], "has_more": False})

        gjallar(rows, answer=answer)
        limits = HistoryToolLimits(page_size=2)
        first = run_fetch_tool(limits=limits)
        second = run_fetch_tool({"before_sequence": first["next_before_sequence"]}, limits=limits)
        assert (second["status"], second["code"]) == ("error", "malformed_response")
        assert "messages" not in second

    def test_whole_numbers_the_server_spells_as_decimals_are_whole(self, gjallar, invocation):
        body = {
            "messages": [{"role": "user", "content": "x", "sequence_num": 3.0}],
            "has_more": True,
            "total_in_conversation": 4.0,
        }
        gjallar([], answer=lambda request: _Response(200, body))
        result = run_fetch_tool()
        assert (sequences(result), result["total_stored"]) == ([3], 4)
        assert result["next_before_sequence"] == 3

    def test_a_failure_is_logged_without_the_credential(self, gjallar, invocation, caplog):
        gjallar(stored(2), answer=lambda body: httpx.ConnectError(f"{URL} {TOKEN}"))
        with caplog.at_level(logging.DEBUG):
            result = fetch_tool_function()()
        assert json.loads(result)["code"] == "network"
        assert "network" in caplog.text
        for secret in (TOKEN, URL, "hub.test"):
            assert secret not in caplog.text
            assert secret not in result


# ---------------------------------------------------------------------------
# One invocation never sees another's
# ---------------------------------------------------------------------------


def _envelope(token: str | None) -> dict:
    params: dict = {
        "message": {
            "messageId": "m1",
            "role": "user",
            "parts": [{"text": "hi", "mediaType": "text/plain"}],
        }
    }
    if token is not None:
        params["metadata"] = {"gjallar": {"callback": {"url": URL, "token": token}}}
    return {"jsonrpc": "2.0", "id": "1", "method": "message/send", "params": params}


def _answer(client: TestClient, token: str | None) -> dict:
    response = client.post("/a2a", json=_envelope(token))
    assert response.status_code == 200
    return json.loads(_first_text(response.json()["result"]))


def _first_text(node: object) -> str:
    """The first text part anywhere in an A2A result."""
    if isinstance(node, dict):
        if isinstance(node.get("text"), str):
            return node["text"]
        node = list(node.values())
    if isinstance(node, list):
        for child in node:
            found = _first_text(child)
            if found:
                return found
    return ""


@pytest.mark.usefixtures("every_call_verified")
class TestThroughTheServer:
    def test_a_sync_handler_reads_with_its_own_invocations_token(self, gjallar):
        fake = gjallar(stored(2))
        agent = build_agent(
            name="T", capabilities=["x"], handler=lambda message: fetch_tool_function()()
        )
        result = _answer(TestClient(agent.create_app()), "tok-a")
        assert result["status"] == "success"
        assert fake.headers[0] == {"Authorization": "Bearer tok-a"}

    def test_an_async_handler_reads_off_the_event_loop(self, gjallar):
        """A blocking read on the shared worker loop would stall every other
        invocation for as long as Gjallar takes to answer."""
        fake = gjallar(stored(2))
        seen = {}

        async def handler(message: str) -> str:
            seen["loop_thread"] = threading.current_thread().name
            return await fetch_tool_async_function()()

        agent = build_agent(name="T", capabilities=["x"], handler=handler)
        result = _answer(TestClient(agent.create_app()), "tok-async")
        assert result["status"] == "success"
        assert fake.headers[0] == {"Authorization": "Bearer tok-async"}
        assert fake.threads[0] != seen["loop_thread"]

    def test_a_request_without_history_access_gets_the_truth(self, gjallar):
        fake = gjallar(stored(2))
        agent = build_agent(
            name="T", capabilities=["x"], handler=lambda message: fetch_tool_function()()
        )
        result = _answer(TestClient(agent.create_app()), None)
        assert (result["status"], result["code"]) == ("unavailable", "callback_not_provided")
        assert fake.requests == []

    def test_budgets_do_not_carry_from_one_request_to_the_next(self, gjallar):
        fake = gjallar(stored(2))
        tool = fetch_tool_function(limits=HistoryToolLimits(max_reads=1))
        agent = build_agent(name="T", capabilities=["x"], handler=lambda message: tool())
        client = TestClient(agent.create_app())
        assert _answer(client, "tok-1")["status"] == "success"
        assert _answer(client, "tok-2")["status"] == "success"
        assert [h["Authorization"] for h in fake.headers] == ["Bearer tok-1", "Bearer tok-2"]

    def test_invocations_running_at_once_keep_their_own_token_and_budget(self, gjallar):
        fake = gjallar(stored(2))
        together = threading.Barrier(4)
        tool = fetch_tool_function(limits=HistoryToolLimits(max_reads=1))

        def handler(message: str) -> str:
            together.wait(timeout=10)
            first = json.loads(tool())
            second = json.loads(tool())
            return json.dumps([first["from_cache"], second["from_cache"]])

        agent = build_agent(name="T", capabilities=["x"], handler=handler)
        client = TestClient(agent.create_app())
        with ThreadPoolExecutor(max_workers=4) as pool:
            answers = list(pool.map(lambda i: _answer(client, f"tok-{i}"), range(4)))
        assert answers == [[False, True]] * 4
        assert sorted(h["Authorization"] for h in fake.headers) == [
            f"Bearer tok-{i}" for i in range(4)
        ]


class TestAcrossThreads:
    def test_the_async_executor_carries_the_invocation_into_its_thread(self, gjallar):
        fake = gjallar(stored(2))

        async def scenario() -> dict:
            token = _set_callback(Callback(url=URL, token="tok-thread"))
            try:
                return await run_fetch_tool_async()
            finally:
                _reset_callback(token)

        result = asyncio.run(scenario())
        assert result["status"] == "success"
        assert fake.headers[0] == {"Authorization": "Bearer tok-thread"}
        assert fake.threads[0] != threading.current_thread().name

    def test_a_thread_started_without_the_invocation_reads_nothing(self, gjallar, invocation):
        """A bare thread pool does not carry the invocation. The honest answer
        there is 'not available', never another invocation's history."""
        fake = gjallar(stored(2))
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(run_fetch_tool).result()
        assert (result["status"], result["code"]) == ("unavailable", "not_in_invocation")
        assert fake.requests == []

    def test_reads_made_at_once_share_one_budget(self, gjallar, invocation):
        fake = gjallar(stored(4))
        limits = HistoryToolLimits(page_size=8, max_reads=1)

        async def scenario() -> list[dict]:
            return await asyncio.gather(*(run_fetch_tool_async(limits=limits) for _ in range(5)))

        results = asyncio.run(scenario())
        assert [r["status"] for r in results] == ["success"] * 5
        assert len(fake.requests) == 1


# ---------------------------------------------------------------------------
# One tool, two languages
# ---------------------------------------------------------------------------

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_TS_TWIN = _ROOT / "typescript" / "src" / "historyTool.ts"
_VECTORS = _ROOT / "tests" / "vectors" / "history_tool.json"


def _ts_string(name: str) -> str:
    source = _TS_TWIN.read_text(encoding="utf-8")
    m = re.search(rf'\b{name} =([\s\S]*?";)', source)
    assert m, f"{name} not found in historyTool.ts"
    parts = re.findall(r'"([^"]*)"', m.group(1))
    assert parts
    return "".join(parts)


class TestCrossBuildParity:
    def test_name(self):
        assert _ts_string("FETCH_TOOL_NAME") == FETCH_TOOL_NAME

    def test_description(self):
        assert _ts_string("FETCH_TOOL_DESCRIPTION") == FETCH_TOOL_DESCRIPTION

    def test_parameter_description(self):
        assert (
            _ts_string("BEFORE_SEQUENCE_DESCRIPTION")
            == FETCH_TOOL_PARAMETERS_SCHEMA["properties"]["before_sequence"]["description"]
        )

    def test_schema_shape(self):
        source = _TS_TWIN.read_text(encoding="utf-8")
        assert re.search(
            r"export const FETCH_TOOL_PARAMETERS_SCHEMA = \{\s*"
            r'type: "object",\s*properties: \{\s*before_sequence: '
            r'\{ type: "integer", description: BEFORE_SEQUENCE_DESCRIPTION \},\s*\},\s*'
            r"\} as const;",
            source,
        )
        assert FETCH_TOOL_PARAMETERS_SCHEMA["properties"]["before_sequence"]["type"] == "integer"


class TestSharedVectors:
    """Every result both SDKs must produce, byte for byte.

    ``typescript/tests/historyTool.test.ts`` replays the same file."""

    @pytest.mark.parametrize(
        "case",
        json.loads(_VECTORS.read_text(encoding="utf-8"))["cases"] if _VECTORS.is_file() else [],
        ids=lambda case: case["name"],
    )
    def test_case(self, case, gjallar):
        def answer(body):
            for rule in case.get("faults", []):
                if rule["before_sequence"] == body.get("before_sequence"):
                    if "raise" in rule:
                        return {
                            "timeout": httpx.ReadTimeout("slow"),
                            "network": httpx.ConnectError("refused"),
                        }[rule["raise"]]
                    return _Response(rule["status"], rule.get("body"))
            return None

        fake = gjallar(case["stored"], answer=answer)
        token = None
        if case["invocation"] != "none":
            token = _set_callback(
                Callback(url=URL, token=TOKEN) if case["invocation"] == "callback" else None
            )
        try:
            for call in case["calls"]:
                limits = HistoryToolLimits(**call.get("limits", {}))
                text = fetch_tool_function(limits=limits)(**call["arguments"])
                assert json.loads(text) == call["result"]
                assert text == json.dumps(call["result"], ensure_ascii=False, separators=(",", ":"))
        finally:
            if token is not None:
                _reset_callback(token)
        assert fake.requests == case["requests"]

    def test_the_vectors_exist(self):
        assert _VECTORS.is_file()
