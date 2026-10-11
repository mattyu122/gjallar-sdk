"""``test_client.py`` ships a public probe helper, not a pytest test.

The helper is named ``test_agent`` and takes a required ``base_url``. That
combination is a trap: pytest's default ``python_files``/``python_functions``
patterns match both the module filename and the function name, so pytest
collects the helper as a test and then fails it with
``fixture 'base_url' not found`` — an error in the operator's suite, about a
test the operator never wrote.

Two separate collection paths reach it, and they need different fixes:

  * by filename — someone points pytest at ``src/`` (our own ``testpaths``
    in pyproject.toml already keeps our suite away from it);
  * by import — someone writes ``from gjallar import test_agent`` at the top
    of their own ``test_*.py``, and pytest sees a module-global by that name.

Only ``__test__ = False`` on the FUNCTION covers both; a module-level
``__test__`` covers the first and not the second. The subprocess tests below
lock the second path, because it is the one that reaches real operators.
"""

from __future__ import annotations

import json
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

import gjallar
from gjallar import test_client

_MISSING_FIXTURE = "fixture 'base_url' not found"


def _run_pytest(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    """Run pytest in its own process so its collection is really exercised."""
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_probe_helper_is_not_collected_when_imported_into_a_test_module(tmp_path):
    """The path operators actually hit: importing the helper into their suite.

    Anti-regression for the missing ``__test__`` opt-out. Before the fix this
    run exited non-zero with ``fixture 'base_url' not found``.
    """
    (tmp_path / "test_downstream.py").write_text(
        "from gjallar import test_agent\n"
        "\n"
        "\n"
        "def test_my_own_thing():\n"
        "    assert callable(test_agent)\n",
        encoding="utf-8",
    )
    result = _run_pytest(tmp_path)
    output = result.stdout + result.stderr
    assert _MISSING_FIXTURE not in output, output
    assert result.returncode == 0, output


def test_probe_helper_is_not_collected_by_its_filename(tmp_path):
    """The other path: pytest pointed straight at the shipped module.

    ``src/gjallar/test_client.py`` matches the default ``test_*.py`` glob, so
    anything that walks the package (a stray ``pytest src/``, a downstream
    vendoring the source) collects it.
    """
    module_path = Path(test_client.__file__).resolve()
    # An empty ini pins the config so this asserts the module's own opt-out,
    # not the repo's ``testpaths`` setting.
    ini = tmp_path / "pytest.ini"
    ini.write_text("[pytest]\n", encoding="utf-8")
    result = _run_pytest(tmp_path, "-c", str(ini), str(module_path))
    output = result.stdout + result.stderr
    assert _MISSING_FIXTURE not in output, output
    assert "no tests ran" in output, output


def test_both_public_names_are_the_same_function():
    """``check_agent`` is the name to use; ``test_agent`` must keep working.

    They are deliberately the SAME object — that is what lets one
    ``__test__`` attribute cover both, and it means no operator script
    breaks on the rename.
    """
    assert test_client.test_agent is test_client.check_agent
    assert gjallar.test_agent is test_client.check_agent
    assert gjallar.check_agent is test_client.check_agent
    for name in ("check_agent", "test_agent"):
        assert name in gjallar.__all__


def test_opt_out_is_set_on_the_function_not_the_module():
    """Locks the fix in the one place that covers both collection paths.

    A module-level ``__test__`` would satisfy the filename case only, so
    assert the attribute lives on the function and that the module does not
    quietly rely on the weaker form.
    """
    assert test_client.check_agent.__test__ is False
    assert test_client.test_agent.__test__ is False
    assert not hasattr(test_client, "__test__"), (
        "module-level __test__ does not survive `from gjallar import test_agent`; "
        "keep the opt-out on the function"
    )


# --- the invoke phase speaks A2A 1.0 first (design rules R2 and R6) ----------

_BASE = "http://localhost:8080"
_CARD = {
    "gjallar": "1.0",
    "name": "Bella",
    "capabilities": [{"id": "x"}],
    "endpoints": {"invoke": f"{_BASE}/a2a"},
}


def _run(handler) -> dict:
    client = httpx.Client(transport=httpx.MockTransport(handler))

    def _get(url, **kw):
        kw.pop("timeout", None)
        return client.get(url, **kw)

    def _post(url, **kw):
        kw.pop("timeout", None)
        return client.post(url, **kw)

    with ExitStack() as stack:
        stack.enter_context(patch.object(httpx, "get", _get))
        stack.enter_context(patch.object(httpx, "post", _post))
        return test_client.check_agent(_BASE, "hello", verbose=False)


def _agent(sent: list, answer):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/gjallar.json":
            return httpx.Response(200, json=_CARD)
        body = json.loads(request.content)
        sent.append(body)
        return httpx.Response(200, json=answer(body))

    return handler


def _method_not_found(body: dict) -> dict:
    return {"jsonrpc": "2.0", "id": body["id"], "error": {"code": -32601, "message": "nope"}}


@pytest.mark.parametrize(
    "result",
    [
        {"task": {"id": "t", "artifacts": [{"artifactId": "a", "parts": [{"text": "hi"}]}]}},
        {"message": {"messageId": "m", "role": "ROLE_AGENT", "parts": [{"text": "hi"}]}},
    ],
)
def test_a_1_0_agent_is_invoked_with_send_message_and_its_answer_unwrapped(result):
    sent: list = []
    results = _run(
        _agent(sent, lambda body: {"jsonrpc": "2.0", "id": body["id"], "result": result})
    )
    assert results["passed"] is True, results
    assert results["phases"]["Invoke"]["detail"] == "Response: hi"
    assert [b["method"] for b in sent] == ["SendMessage"]
    assert "taskId" not in sent[0]["params"]["message"]


def test_an_old_agent_is_reached_through_one_legacy_retry_with_fresh_ids():
    sent: list = []

    def answer(body: dict) -> dict:
        if body["method"] != "message/send":
            return _method_not_found(body)
        return {
            "jsonrpc": "2.0",
            "id": body["id"],
            "result": {"id": "t", "taskId": "t", "artifacts": [{"parts": [{"text": "hi"}]}]},
        }

    results = _run(_agent(sent, answer))
    assert results["passed"] is True, results
    assert [b["method"] for b in sent] == ["SendMessage", "message/send"]
    first, retry = (b["params"]["message"] for b in sent)
    assert retry["taskId"], "the legacy body carries the client-chosen task id"
    assert retry["messageId"] != first["messageId"]
    assert retry["parts"] == first["parts"]


def test_any_other_error_is_reported_without_a_retry():
    sent: list = []
    results = _run(
        _agent(sent, lambda body: {"jsonrpc": "2.0", "id": body["id"], "error": {"code": -32600}})
    )
    assert results["passed"] is False
    assert [b["method"] for b in sent] == ["SendMessage"]


def test_a_real_sdk_agent_answers_in_the_1_0_dialect():
    from starlette.testclient import TestClient

    agent = gjallar.build_agent(
        auto_needs=False, gjallar_notice=False, name="Bella", handler=lambda m: f"echo: {m}"
    )
    client = TestClient(agent.create_app())
    methods: list = []
    real_post = client.post

    def _post(url, **kw):
        kw.pop("timeout", None)
        methods.append(kw["json"]["method"])
        return real_post(url, **kw)

    def _get(url, **kw):
        kw.pop("timeout", None)
        return client.get(url, **kw)

    with ExitStack() as stack:
        stack.enter_context(patch.object(httpx, "get", _get))
        stack.enter_context(patch.object(httpx, "post", _post))
        results = test_client.check_agent("http://testserver", "hello", verbose=False)
    assert results["passed"] is True, results
    assert results["phases"]["Invoke"]["detail"] == "Response: echo: hello"
    assert methods == ["SendMessage"]
