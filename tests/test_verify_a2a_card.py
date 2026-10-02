"""gjallar verify's A2A discovery card check.

The agent should serve ``/.well-known/agent-card.json`` so standard A2A
clients can find it, and the card should carry every field A2A 1.0 requires.
``gjallar publish`` submits that card when it passes and falls back to
gjallar.json when it does not (0.32.0), so the check WARNs and never FAILs: a
missing A2A card is worth a look, not a reason to stop.
"""

from __future__ import annotations

import json
from contextlib import ExitStack
from unittest.mock import patch

import httpx
import pytest

from gjallar import _verify_cmd
from gjallar._verify_a2a_card import N_A2A_CARD, a2a_card_verdict
from gjallar.a2a_card import A2A_CARD_PATH, build_a2a_card

BASE = "https://verify.example.com"


class _Args:
    def __init__(self, url: str):
        self.url = url


def _gjallar_card() -> dict:
    return {
        "gjallar": "1.0",
        "agent_id": "test-agent",
        "name": "Test",
        "description": "Test agent",
        "capabilities": [{"id": "x", "name": "X"}],
        "endpoints": {"invoke": f"{BASE}/a2a"},
        "version": "1.0.0",
    }


def _get_returning(response=None, *, raises: Exception | None = None, seen: list | None = None):
    def _get(url, timeout):
        if seen is not None:
            seen.append((url, timeout))
        if raises is not None:
            raise raises
        return response

    return _get


def _verdict(response=None, **kw):
    return a2a_card_verdict(BASE, timeout=6, http_get=_get_returning(response, **kw))


# --- the verdict -------------------------------------------------------------


def test_the_name_cannot_be_mistaken_for_the_card_check():
    """verify finds a failed gjallar.json fetch by the substring "agent card
    loads"; this check's name must never match it."""
    assert N_A2A_CARD == "A2A discovery card"
    assert _verify_cmd.N_CARD not in N_A2A_CARD


def test_a_complete_card_passes():
    card = build_a2a_card(_gjallar_card())

    assert _verdict(httpx.Response(200, json=card)) == ("PASS", "")


def test_it_fetches_the_a2a_path_on_the_budget_it_is_given():
    seen: list = []
    a2a_card_verdict(BASE + "/", timeout=4, http_get=_get_returning(httpx.Response(404), seen=seen))

    assert seen == [(BASE + A2A_CARD_PATH, 4)]


def test_a_missing_card_is_a_warning_that_says_so():
    status, detail = _verdict(httpx.Response(404, json={"detail": "Not Found"}))

    assert status == "WARN"
    assert "404" in detail
    assert "A2A" in detail


@pytest.mark.parametrize("code", [301, 401, 500, 503])
def test_any_other_status_is_a_warning_naming_it(code):
    assert _verdict(httpx.Response(code)) == ("WARN", f"status {code}")


@pytest.mark.parametrize("body", [b"<html>", b"", b"{"])
def test_a_body_that_is_not_json_is_a_warning(body):
    status, detail = _verdict(httpx.Response(200, content=body))

    assert status == "WARN"
    assert detail.startswith("invalid JSON")


@pytest.mark.parametrize(
    "exc",
    [httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), httpx.InvalidURL("bad")],
)
def test_no_response_is_a_warning_too(exc):
    status, detail = _verdict(raises=exc)

    assert status == "WARN"
    assert type(exc).__name__ in detail


def test_an_incomplete_card_warns_with_its_first_problem():
    card = build_a2a_card(_gjallar_card())
    card["skills"] = []
    card["defaultInputModes"] = []

    status, detail = _verdict(httpx.Response(200, json=card))

    assert status == "WARN"
    assert detail.startswith("defaultInputModes")
    assert "1 more" in detail


def test_one_problem_is_reported_alone():
    card = build_a2a_card(_gjallar_card())
    card["skills"] = []

    status, detail = _verdict(httpx.Response(200, json=card))

    assert status == "WARN"
    assert detail.startswith("skills")
    assert "more" not in detail


@pytest.mark.parametrize("body", ["null", "[]", '"card"', "{}"])
def test_json_that_is_no_card_at_all_warns(body):
    status, detail = _verdict(httpx.Response(200, content=body.encode()))

    assert status == "WARN"
    assert detail


# --- inside cmd_verify ---------------------------------------------------------


def _agent(*, a2a_status: int = 200, a2a_body: object = "card"):
    """A conformant strict agent whose A2A card is a knob."""
    reply = {
        "jsonrpc": "2.0",
        "id": "_",
        "result": {"artifacts": [{"parts": [{"text": "OK"}]}]},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/gjallar.json":
            return httpx.Response(200, json=_gjallar_card())
        if request.url.path == A2A_CARD_PATH:
            body = build_a2a_card(_gjallar_card()) if a2a_body == "card" else a2a_body
            return httpx.Response(a2a_status, json=body)
        if request.url.path != "/a2a":
            return httpx.Response(404, json={"detail": "Not Found"})
        body = json.loads(request.content)
        if body.get("id") == "verify-unsigned":
            refusal = {"code": -32001, "message": "no proof", "data": {"reason": "missing_proof"}}
            return httpx.Response(401, json={"jsonrpc": "2.0", "error": refusal})
        if body.get("method") in ("SendMessage", "message/send"):
            return httpx.Response(200, json=reply)
        return httpx.Response(200, json={"jsonrpc": "2.0", "error": {"code": -32601}})

    return handler


def _verify(handler, capsys) -> tuple[int, str]:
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
        rc = _verify_cmd.cmd_verify(_Args(BASE))
    return rc, capsys.readouterr().out


def _names(out: str) -> list[str]:
    return [ln.strip().split("] ", 1)[1] for ln in out.splitlines() if ln.strip().startswith("[")]


def test_an_agent_serving_its_a2a_card_finds_no_problems(capsys):
    rc, out = _verify(_agent(), capsys)

    assert f"[PASS] {N_A2A_CARD}" in out
    assert "verify: no problems found · 8 ok, 0 failed" in out
    assert f"      {BASE}{A2A_CARD_PATH}" in out.splitlines(), "publish submits this card"
    assert rc == 0


def test_a_missing_a2a_card_is_worth_a_look_and_never_a_failure(capsys):
    rc, out = _verify(_agent(a2a_status=404, a2a_body={"detail": "Not Found"}), capsys)

    line = next(ln for ln in out.splitlines() if N_A2A_CARD in ln)
    assert line.strip().startswith("[WARN]")
    assert "404" in line
    assert "verify: worth a look · 7 ok, 1 worth a look, 0 failed" in out
    assert "  ready to publish" in out.splitlines()
    assert f"      {BASE}/.well-known/gjallar.json" in out.splitlines(), "publish falls back"
    assert rc == 0


def test_an_incomplete_a2a_card_is_worth_a_look_and_names_the_problem(capsys):
    card = build_a2a_card(_gjallar_card())
    del card["skills"]

    rc, out = _verify(_agent(a2a_body=card), capsys)

    line = next(ln for ln in out.splitlines() if N_A2A_CARD in ln)
    assert line.strip().startswith("[WARN]")
    assert "skills" in line
    assert f"      {BASE}/.well-known/gjallar.json" in out.splitlines(), "publish falls back"
    assert rc == 0


def test_verify_gives_both_cards_the_same_budget(capsys):
    budgets: dict = {}
    inner = _agent()
    client = httpx.Client(transport=httpx.MockTransport(inner))

    def _get(url, **kw):
        budgets[httpx.URL(url).path] = kw.pop("timeout", None)
        return client.get(url, **kw)

    with ExitStack() as stack:
        stack.enter_context(patch.object(httpx, "get", _get))
        stack.enter_context(
            patch.object(
                httpx,
                "post",
                lambda url, **kw: client.post(url, json=kw["json"], headers=kw.get("headers")),
            )
        )
        _verify_cmd.cmd_verify(_Args(BASE))
    capsys.readouterr()

    assert budgets[A2A_CARD_PATH] == budgets["/.well-known/gjallar.json"]
    assert budgets[A2A_CARD_PATH] == _verify_cmd._CARD_FAIL_S + 1


def test_the_check_sits_between_the_origin_line_and_the_signature_gate(capsys):
    _, out = _verify(_agent(), capsys)

    names = _names(out)
    at = names.index(N_A2A_CARD)
    assert names[at - 1].startswith(_verify_cmd.N_ORIGIN)
    assert names[at + 1].startswith(_verify_cmd.N_GATE)


def test_the_check_still_runs_when_the_gjallar_card_fails(capsys):
    """No origin line then; the check follows the HTTPS line instead."""
    inner = _agent()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/gjallar.json":
            return httpx.Response(500)
        return inner(request)

    rc, out = _verify(handler, capsys)

    names = _names(out)
    at = names.index(N_A2A_CARD)
    assert names[at - 1].startswith(_verify_cmd.N_HTTPS)
    assert f"[PASS] {N_A2A_CARD}" in out
    assert rc == 1, "the gjallar.json failure alone decides the exit code"


def _verify_sdk_agent(agent, capsys) -> tuple[int, str]:
    """Run ``cmd_verify`` against a real SDK agent's app."""
    from starlette.testclient import TestClient

    client = TestClient(agent.create_app())

    def _get(url, **kw):
        kw.pop("timeout", None)
        return client.get(url, **kw)

    def _post(url, **kw):
        kw.pop("timeout", None)
        return client.post(url, **kw)

    with ExitStack() as stack:
        stack.enter_context(patch.object(httpx, "get", _get))
        stack.enter_context(patch.object(httpx, "post", _post))
        rc = _verify_cmd.cmd_verify(_Args(BASE))
    return rc, capsys.readouterr().out


def test_a_real_sdk_agent_serves_a_card_verify_accepts(capsys):
    from gjallar import build_agent

    agent = build_agent(name="Bella", capabilities=["reservations"], handler=lambda m: "ok")

    _, out = _verify_sdk_agent(agent, capsys)

    assert f"[PASS] {N_A2A_CARD}" in out


def test_an_agent_with_no_capabilities_is_worth_a_look_and_never_a_failure(capsys):
    """Its A2A card carries ``skills: []``, which A2A and the registry both
    refuse, exactly as the registry refuses its gjallar.json with
    ``capabilities: []``: declare a capability. Everything else about the
    agent is healthy, so the run still exits 0."""
    from gjallar import build_agent

    agent = build_agent(name="Bare", handler=lambda m: "ok", public_url=BASE)

    rc, out = _verify_sdk_agent(agent, capsys)

    line = next(ln for ln in out.splitlines() if N_A2A_CARD in ln)
    assert line.strip().startswith("[WARN]")
    assert "skills is missing or empty" in line
    assert "[FAIL]" not in out
    assert rc == 0
