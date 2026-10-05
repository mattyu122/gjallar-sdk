"""Invalid agent tool parameters fail visibly without leaking arguments."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress

import httpx
import pytest
from fastapi.testclient import TestClient

from gjallar import GjallarAgent, HarnessConfig, need_input, need_input_tool
from gjallar.a2a_wire import TASK_STATE_INPUT_REQUIRED
from gjallar.llm import claude, openai
from gjallar.needs import NEED_INPUT_TOOL_NAME, NEED_MARKER

SECRET = "private_customer_secret_" + "x" * 3000


def _client(handler):
    agent = GjallarAgent(
        name="Validation",
        capabilities=[{"id": "test", "name": "Test"}],
    )
    agent._harness_config = HarnessConfig(rate_limit=None, auto_needs=True)
    agent.invoke(handler)
    return TestClient(agent.create_app())


def _send(client, method="SendMessage"):
    return client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": "test-1",
            "method": method,
            "params": {
                "message": {
                    "messageId": "request-1",
                    "role": "ROLE_USER",
                    "parts": [{"text": "hotel"}],
                }
            },
        },
    )


@pytest.mark.parametrize("method", ["SendMessage", "message/send"])
def test_unrecovered_helper_error_has_fixed_failure_envelope(method, caplog):
    def handler(message, ctx):
        return need_input(SECRET, "Which city?")

    response = _send(_client(handler), method)
    assert response.status_code == 200
    body = response.json()
    assert "result" not in body and body["error"]["code"] == -32000
    data = body["error"]["data"]
    assert data["reason"] == "invalid_need_input"
    assert data["parameter"] == "field"
    assert data["issue"] and data["fix"] and data["request_id"]
    assert len(json.dumps(body)) < 1000
    assert SECRET not in response.text and SECRET not in caplog.text
    assert "Traceback" not in caplog.text


def test_direct_http_failure_is_classified_without_raw_arguments(caplog):
    def handler(message, ctx):
        return need_input(SECRET, "Which city?")

    response = _client(handler).post("/a2a", json={"message": "hotel"})
    assert response.status_code == 500
    assert response.json()["reason"] == "invalid_need_input"
    assert response.json()["parameter"] == "field"
    assert SECRET not in response.text and SECRET not in caplog.text
    assert "Traceback" not in caplog.text


def test_ignored_callable_error_cannot_complete(monkeypatch):
    from gjallar.harness.task_health import TaskHealthMonitor

    failures = []
    successes = []
    original_failed = TaskHealthMonitor.failed
    original_succeeded = TaskHealthMonitor.succeeded

    def failed(self, **kwargs):
        failures.append(kwargs)
        return original_failed(self, **kwargs)

    def succeeded(self, **kwargs):
        successes.append(kwargs)
        return original_succeeded(self, **kwargs)

    monkeypatch.setattr(TaskHealthMonitor, "failed", failed)
    monkeypatch.setattr(TaskHealthMonitor, "succeeded", succeeded)
    tool = need_input_tool()

    def handler(message, ctx):
        tool(SECRET, "Which city?")
        return "Everything is done."

    response = _send(_client(handler))
    assert response.json()["error"]["data"]["reason"] == "invalid_need_input"
    assert "result" not in response.json()
    assert len(failures) == 1 and successes == []
    assert failures[0]["error"] == "NeedInputValidationError"


def test_corrected_callable_retries_record_only_valid_need():
    tool = need_input_tool()

    def handler(message, ctx):
        result = tool(SECRET, "Which city?")
        assert "invalid_need_input" in result and SECRET not in result
        tool("city", "Which city?")
        return "Wait for the answer."

    response = _send(_client(handler))
    task = response.json()["result"]["task"]
    assert task["status"]["state"] == TASK_STATE_INPUT_REQUIRED
    assert [n["field"] for n in task["metadata"]["gjallar"]["needs"]] == ["city"]


def test_stale_need_from_before_invalid_call_cannot_clear_failure():
    tool = need_input_tool()

    def handler(message, ctx):
        earlier = need_input("old", "Old question?")
        tool(SECRET, "Which city?")
        return earlier

    assert _send(_client(handler)).json()["error"]["data"]["reason"] == "invalid_need_input"


def test_new_returned_need_repairs_error_without_old_recorded_batch():
    tool = need_input_tool()

    def handler(message, ctx):
        tool("old", "Old question?")
        tool(SECRET, "Which city?")
        return need_input("city", "Which city?")

    task = _send(_client(handler)).json()["result"]["task"]
    assert [n["field"] for n in task["metadata"]["gjallar"]["needs"]] == ["city"]


def test_valid_helper_that_is_not_returned_does_not_clear_error():
    tool = need_input_tool()

    def handler(message, ctx):
        tool(SECRET, "Which city?")
        need_input("city", "Which city?")
        return "Done."

    assert _send(_client(handler)).json()["error"]["data"]["reason"] == "invalid_need_input"


@pytest.mark.parametrize(
    "call",
    [
        lambda tool: tool("city"),
        lambda tool: tool("city", "Which city?", unknown_parameter="ignored"),
    ],
)
def test_caught_callable_arity_or_unknown_parameter_error_cannot_complete(call):
    tool = need_input_tool()

    def handler(message, ctx):
        with suppress(Exception):
            call(tool)
        return "Done."

    response = _send(_client(handler))
    assert response.json()["error"]["data"]["reason"] == "invalid_need_input"


def test_failed_invocation_record_does_not_contaminate_next_request():
    tool = need_input_tool()
    calls = 0

    def handler(message, ctx):
        nonlocal calls
        calls += 1
        if calls == 1:
            tool(SECRET, "Which city?")
            return "Done."
        return "Valid next response."

    client = _client(handler)
    assert _send(client).json()["error"]["data"]["reason"] == "invalid_need_input"
    task = _send(client).json()["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"


@pytest.mark.parametrize(
    "reply",
    [
        NEED_MARKER
        + '{"field":"city","question":"Which city?"}\n'
        + NEED_MARKER
        + '{"field":null,"question":"When?"}',
        NEED_MARKER + "{not-json}",
    ],
)
def test_invalid_marker_never_becomes_partial_question_or_completed_reply(reply):
    response = _send(_client(lambda message, ctx: reply))
    assert response.json()["error"]["data"]["reason"] == "invalid_need_input"


def test_invalid_marker_cannot_hide_behind_valid_recorded_callable():
    tool = need_input_tool()

    def handler(message, ctx):
        tool("city", "Which city?")
        return NEED_MARKER + "{not-json}"

    assert _send(_client(handler)).json()["error"]["data"]["reason"] == "invalid_need_input"


@pytest.mark.parametrize("factory", [claude, openai])
@pytest.mark.parametrize("mixed", [False, True])
def test_native_provider_invalid_calls_propagate_instead_of_success(monkeypatch, factory, mixed):
    from gjallar import llm as llm_module

    calls = [{"field": SECRET, "question": "Which city?"}]
    if mixed:
        calls.insert(0, {"field": "city", "question": "Which city?"})
    if factory is claude:
        payload = {
            "content": [
                {"type": "tool_use", "name": NEED_INPUT_TOOL_NAME, "input": args} for args in calls
            ]
        }
    else:
        payload = {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "function": {
                                    "name": NEED_INPUT_TOOL_NAME,
                                    "arguments": json.dumps(args),
                                }
                            }
                            for args in calls
                        ]
                    }
                }
            ]
        }
    original = httpx.AsyncClient

    def client(**kwargs):
        return original(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json=payload)), **kwargs
        )

    monkeypatch.setattr(llm_module.httpx, "AsyncClient", client)
    with pytest.raises(ValueError) as exc:
        asyncio.run(factory(api_key="test")("hotel"))
    assert type(exc.value).__name__ == "NeedInputValidationError"
    assert SECRET not in str(exc.value)
