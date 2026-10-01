"""gjallar verify — the signature-gate rung and the self-evaluation rung.

The other rungs are covered in ``tests/test_cli.py``; this file owns two:

* the rung added in 0.21: one deliberately UNSIGNED ``message/send``, where a
  rejection is the good outcome. The mock agent tells the unsigned probe apart
  from the smoke probe by its JSON-RPC ``id``, so the two can answer
  differently — which is exactly what a strict agent would do if the smoke
  probe were signed.
* registration's self-evaluation check, sent as registration sends it. Those
  tests run a REAL SDK agent, because the claim under test is where the SDK
  routes the flagged message — to ``eval_llm``, which the smoke probe never
  reaches.
"""

from __future__ import annotations

import json
import uuid
from contextlib import ExitStack
from unittest.mock import patch

import httpx
import pytest

from gjallar import _verify_cmd, a2a_wire
from gjallar._verify_cmd import (
    UNSIGNED_TIMED_OUT_HINT,
    GateProbe,
    probe_unsigned_send,
    signature_gate_verdict,
    unsigned_send_payload,
)
from gjallar.a2a_card import A2A_CARD_PATH, build_a2a_card


class _Args:
    def __init__(self, url: str):
        self.url = url


def _card(base: str) -> dict:
    return {
        "gjallar": "1.0",
        "agent_id": "test-agent",
        "name": "Test",
        "description": "Test agent",
        "capabilities": [{"id": "x", "name": "X"}],
        "endpoints": {"invoke": f"{base}/a2a"},
        "version": "1.0.0",
    }


def _agent(base: str, *, unsigned_status: int = 200, unsigned_hangs: bool = False):
    """A conformant mock agent whose answer to the unsigned probe is a knob.

    ``unsigned_hangs`` models a warn-mode agent whose brain takes longer than
    the transport budget: the smoke probe answers, the unsigned probe raises
    the ``ReadTimeout`` httpx would raise once the budget is spent.
    """
    ok_reply = {
        "jsonrpc": "2.0",
        "id": "_",
        "result": {"artifacts": [{"parts": [{"type": "text", "text": "OK"}]}]},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/gjallar.json":
            return httpx.Response(200, json=_card(base))
        if request.url.path == A2A_CARD_PATH:
            return httpx.Response(200, json=build_a2a_card(_card(base)))
        if request.url.path == "/a2a":
            body = json.loads(request.content)
            if body.get("id") == "verify-unsigned":
                if unsigned_hangs:
                    raise httpx.ReadTimeout("brain still thinking")
                if unsigned_status == 200:
                    return httpx.Response(200, json=ok_reply)
                # Model the real refusal, not a placeholder: a Gjallar agent
                # names the missing signature in error.data.reason, and that
                # naming is the only thing separating its gate from a proxy
                # that refuses everyone. A mock that omits it cannot tell the
                # two apart, which is exactly the bug this rung now catches.
                body = (
                    {
                        "jsonrpc": "2.0",
                        "id": "verify-unsigned",
                        "error": {
                            "code": -32001,
                            "message": "request carried no invocationProof",
                            "data": {"reason": "missing_proof"},
                        },
                    }
                    if unsigned_status in (401, 403)
                    else {"error": "unsigned"}
                )
                return httpx.Response(unsigned_status, json=body)
            if body.get("method") == "message/send":
                return httpx.Response(200, json=ok_reply)
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": "_", "error": {"code": -32601, "message": "nope"}},
            )
        return httpx.Response(404, json={"error": "not found"})

    return handler


def _run_verify_on(client: httpx.Client, base: str, capsys, *, budgets: dict | None = None):
    """Run ``cmd_verify`` with every request it makes answered by ``client``.

    ``budgets``, when given, records each ``/a2a`` call's timeout under its
    JSON-RPC id, so a test can hold a probe to the budget it was promised.
    """

    def _get(*a, **kw):
        kw.pop("timeout", None)
        return client.get(*a, **kw)

    def _post(*a, **kw):
        timeout = kw.pop("timeout", None)
        if budgets is not None:
            budgets[kw["json"].get("id")] = timeout
        return client.post(*a, **kw)

    with ExitStack() as stack:
        stack.enter_context(patch.object(httpx, "get", _get))
        stack.enter_context(patch.object(httpx, "post", _post))
        rc = _verify_cmd.cmd_verify(_Args(base))
    return rc, capsys.readouterr().out


def _run_verify(base: str, handler, capsys, **kw):
    return _run_verify_on(httpx.Client(transport=httpx.MockTransport(handler)), base, capsys, **kw)


# --- the verdict table -----------------------------------------------------


@pytest.mark.parametrize("status", [401, 403])
def test_rejection_naming_the_missing_signature_is_the_pass(status):
    """Only a refusal the AGENT explains counts as a working gate."""
    verdict, detail = signature_gate_verdict(
        GateProbe(status, "missing_proof"),
        card_fetched=True,
    )
    assert verdict == "PASS"
    assert "Gjallar network" in detail


@pytest.mark.parametrize("status", [401, 403])
def test_bare_rejection_is_not_proof_of_a_gate(status):
    """A proxy that refuses everyone looks identical on the status line.

    Cloudflare Access, an ALB listener rule or basic auth left on the route
    all answer 401 without a Gjallar error envelope. Grading that as a
    working signature gate reports a healthy agent the network cannot reach
    at all — the agent never even sees the request.
    """
    verdict, detail = signature_gate_verdict(GateProbe(status, None), card_fetched=True)
    assert verdict == "FAIL"
    assert "in front of the agent" in detail


def test_gate_refusing_for_any_other_reason_fails():
    """An unsigned call can only ever trip ``missing_proof``.

    Anything else means the gate is answering before it gets that far, so a
    properly signed call from the network would be refused too.
    """
    verdict, detail = signature_gate_verdict(
        GateProbe(401, "issuer_unresolved"),
        card_fetched=True,
    )
    assert verdict == "FAIL"
    assert "issuer_unresolved" in detail


def test_acceptance_is_a_warn_naming_the_env_var():
    verdict, detail = signature_gate_verdict(200, card_fetched=True)
    assert verdict == "WARN"
    assert "anyone on the internet" in detail
    assert "GJALLAR_PUBLIC_URL" in detail


@pytest.mark.parametrize("status", [404, 500, 502])
def test_anything_else_fails_with_the_status(status):
    assert signature_gate_verdict(status, card_fetched=True) == ("FAIL", f"status {status}")


def test_unreachable_agent_fails_without_a_status():
    """No response AND no card: nothing is listening, so this is the FAIL."""
    assert signature_gate_verdict(None, card_fetched=False) == ("FAIL", "agent unreachable")


def test_no_response_after_a_fetched_card_is_a_timeout_warn():
    """No response but the card came back: the agent is reachable, the probe
    ran out of budget inside the brain. Calling that "unreachable" would be
    false, and failing on it would fail every slow warn-mode handler."""
    assert signature_gate_verdict(None, card_fetched=True) == ("WARN", UNSIGNED_TIMED_OUT_HINT)


# --- the probe itself ------------------------------------------------------


def test_probe_carries_no_invocation_proof():
    payload = unsigned_send_payload()
    assert payload["method"] == "SendMessage"
    assert "taskId" not in payload["params"]["message"], "a 1.0 first send names no task"
    assert "metadata" not in payload["params"]["message"]
    assert "metadata" not in payload["params"]
    assert payload["id"] == "verify-unsigned", "distinct id lets a transcript tell the probes apart"


def test_the_legacy_probe_is_the_one_verify_always_sent():
    """Sent only after an agent answered ``SendMessage`` with -32601."""
    payload = _verify_cmd.legacy_unsigned_send_payload()
    assert payload == a2a_wire.build_legacy_message_send_body(
        message="verify signature gate probe",
        task_id="verify-unsigned-task",
        message_id="verify-unsigned-1",
        context_id=None,
        rpc_id="verify-unsigned",
    )
    assert "invocationProof" not in json.dumps(payload)


def test_probe_returns_the_status_and_none_on_transport_error():
    seen = []

    def _post(url, json, timeout, headers=None):
        seen.append((url, timeout))
        return httpx.Response(403)

    assert probe_unsigned_send("https://a.example.com/", http_post=_post) == 403
    # Same transport budget as the message/send rung: on a warn-mode agent the
    # unsigned call reaches the same brain, so a tighter budget here would
    # fail handlers rung 2 just passed.
    assert seen == [("https://a.example.com/a2a", _verify_cmd._SEND_TIMEOUT_S)]
    assert _verify_cmd._SEND_TIMEOUT_S == 30

    def _boom(url, json, timeout, headers=None):
        raise httpx.ConnectError("refused")

    assert probe_unsigned_send("https://a.example.com", http_post=_boom) is None


def test_the_gate_probe_introduces_itself_as_a_1_0_client():
    """Otherwise a version refusal reads as a signature refusal.

    An ABSENT ``A2A-Version`` header MEANS 0.3 under the spec's own rule, so an
    unversioned probe is a 0.3 client. A strict 1.0 agent could then reject it
    on VERSION grounds — and this probe exists to measure exactly one thing,
    whether the agent refuses a caller who proved nothing. Two different
    refusals arriving as the same status is the failure being prevented.
    """
    seen = {}

    def _post(url, json, timeout, headers=None):
        seen["headers"] = headers
        return httpx.Response(401)

    probe_unsigned_send("https://a.example.com", http_post=_post)
    assert seen["headers"] == {"A2A-Version": "1.0"}


# --- the rung inside cmd_verify -------------------------------------------


def test_strict_agent_passes_the_signature_gate(capsys):
    base = "https://verify.example.com"
    rc, out = _run_verify(base, _agent(base, unsigned_status=401), capsys)
    assert "[PASS] who can call your agent" in out
    assert rc == 0


def test_open_agent_warns_on_the_signature_gate_but_still_passes_verify(capsys):
    base = "https://verify.example.com"
    rc, out = _run_verify(base, _agent(base, unsigned_status=200), capsys)
    assert "[WARN] who can call your agent" in out
    assert "GJALLAR_PUBLIC_URL" in out
    assert rc == 0, "an unenforced gate is a warning, not a verify failure"
    assert "1 worth a look" in out


def test_unexpected_gate_status_fails_verify(capsys):
    base = "https://verify.example.com"
    rc, out = _run_verify(base, _agent(base, unsigned_status=500), capsys)
    assert "[FAIL] who can call your agent" in out
    assert rc == 1


def test_slow_warn_mode_brain_times_out_the_probe_but_verify_still_passes(capsys):
    """The smoke probe answered 200, so the agent is up; the unsigned probe
    timing out inside the brain must not turn a passing verify into exit 1."""
    base = "https://verify.example.com"
    rc, out = _run_verify(base, _agent(base, unsigned_hangs=True), capsys)
    assert "[PASS] replies to a real message" in out
    assert "[WARN] who can call your agent" in out
    assert "agent unreachable" not in out
    assert rc == 0, "a timed-out unsigned probe is a warning, not a verify failure"


def test_signature_gate_runs_after_the_existing_rungs(capsys):
    """Appended, not interleaved: the existing rungs keep their order and text."""
    base = "https://verify.example.com"
    _, out = _run_verify(base, _agent(base, unsigned_status=401), capsys)
    names = [ln.strip().split("] ", 1)[1] for ln in out.splitlines() if ln.strip().startswith("[")]
    assert names[-1].startswith("who can call your agent")
    assert names[0].startswith("agent card loads")
    assert any(n.startswith("replies to a real message") for n in names[:-1])


# --- the self-evaluation rung ------------------------------------------------
#
# Registration's reachability check sends ``message/send`` with the literal text
# ``probe`` flagged ``intent=self_evaluate``, and fails the agent on a non-200,
# a non-JSON body or a JSON-RPC error. The SDK routes that flagged message to
# ``eval_llm`` (the main handler when none is registered). The smoke probe
# carries no intent, so an evaluator that raised used to pass verify and then
# fail registration.

EVAL_NAME = "answers registration's self-evaluation check"


def _rpc_reply(**member) -> httpx.Response:
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": "probe", **member})


def _gate_refusal(status: int) -> httpx.Response:
    """The strict gate's own refusal: it names the missing signature."""
    return httpx.Response(
        status,
        json={
            "jsonrpc": "2.0",
            "id": "probe",
            "error": {
                "code": -32001,
                "message": "request carried no invocationProof",
                "data": {"reason": "missing_proof"},
            },
        },
    )


def test_self_evaluation_probe_is_registrations_body_without_the_proof():
    payload = _verify_cmd.self_evaluation_payload()
    # Registration's 1.0 attempt, minus the signature: no task id on a first send.
    assert payload == a2a_wire.build_send_message_body(
        message="probe",
        message_id="probe",
        context_id=None,
        gjallar_meta={"intent": "self_evaluate"},
        rpc_id="probe",
    )
    assert "invocationProof" not in json.dumps(payload)


def test_the_legacy_self_evaluation_probe_is_registrations_legacy_body():
    payload = _verify_cmd.legacy_self_evaluation_payload()
    task_id = payload["params"]["message"]["taskId"]
    # What registration's _build_signed_invoke_probe sent before 1.0 names,
    # minus the signature — and still sends after a -32601.
    assert payload == a2a_wire.build_legacy_message_send_body(
        message="probe",
        task_id=task_id,
        message_id="probe",
        context_id=None,
        gjallar_meta={"intent": "self_evaluate"},
        rpc_id="probe",
    )
    assert "invocationProof" not in json.dumps(payload)


def test_self_evaluation_probe_mints_a_fresh_task_id_like_registration():
    first = _verify_cmd.legacy_self_evaluation_payload()["params"]["message"]["taskId"]
    second = _verify_cmd.legacy_self_evaluation_payload()["params"]["message"]["taskId"]
    assert uuid.UUID(first) and uuid.UUID(second)
    assert first != second


@pytest.mark.parametrize("status", [401, 403])
def test_self_evaluation_refused_by_the_agents_own_gate_is_not_tested(status):
    assert _verify_cmd.self_evaluation_verdict(_gate_refusal(status)) == (
        "SKIP",
        _verify_cmd.REPLY_UNTESTED_HINT,
    )


@pytest.mark.parametrize("status", [401, 403, 404, 500])
def test_self_evaluation_fails_on_any_other_non_200(status):
    """A bare 401/403 does not name the missing signature, so it is not the
    agent's gate turning verify away — registration fails it like any other."""
    response = httpx.Response(status, json={"error": "nope"})
    assert _verify_cmd.self_evaluation_verdict(response) == ("FAIL", f"status {status}")


def test_self_evaluation_fails_on_a_body_that_is_not_json():
    response = httpx.Response(
        200, content=b"<html>hi</html>", headers={"content-type": "text/html"}
    )
    status, detail = _verify_cmd.self_evaluation_verdict(response)
    assert status == "FAIL"
    assert detail.startswith("non-JSON response: ")


@pytest.mark.parametrize(
    ("error", "label"),
    [
        (
            {"code": -32000, "message": "Internal handler error (RuntimeError)"},
            "JSON-RPC error -32000: Internal handler error (RuntimeError)",
        ),
        ({"message": "boom"}, "JSON-RPC error: boom"),
        ({"code": -32000}, "JSON-RPC error -32000"),
        ("boom", "JSON-RPC error: boom"),
    ],
)
def test_self_evaluation_fails_on_a_json_rpc_error_and_says_registration_would_too(error, label):
    assert _verify_cmd.self_evaluation_verdict(_rpc_reply(error=error)) == (
        "FAIL",
        f"{label} — registration fails an agent that errors on this check",
    )


def test_self_evaluation_passes_on_a_result():
    reply = _rpc_reply(result={"artifacts": [{"parts": [{"text": "{}"}]}]})
    assert _verify_cmd.self_evaluation_verdict(reply) == ("PASS", "")


@pytest.mark.parametrize("error", [None, {}, "", 0])
def test_self_evaluation_passes_whatever_registration_passes(error):
    """Registration reads ``if rpc_error:`` and nothing else, so an empty error
    member is no error to it. The shape of the reply is rung 2's question."""
    assert _verify_cmd.self_evaluation_verdict(_rpc_reply(error=error)) == ("PASS", "")


def test_the_self_evaluation_check_runs_right_after_the_smoke_probe(capsys):
    base = "https://verify.example.com"
    _, out = _run_verify(base, _agent(base, unsigned_status=401), capsys)
    names = [ln.strip().split("] ", 1)[1] for ln in out.splitlines() if ln.strip().startswith("[")]
    assert names[1].startswith("replies to a real message")
    assert names[2].startswith(EVAL_NAME)


def test_the_self_evaluation_check_gives_up_when_registration_does(capsys):
    """gjallar-api waits ``gjallar_evaluate_timeout`` (20 s) for this call; a
    longer budget here would pass an evaluator registration then times out."""
    base = "https://verify.example.com"
    budgets: dict = {}
    _run_verify(base, _agent(base, unsigned_status=401), capsys, budgets=budgets)
    assert budgets["probe"] == _verify_cmd._EVAL_TIMEOUT_S == 20


# ...against a real SDK agent -------------------------------------------------


def _verify_agent(agent, base: str, capsys):
    from starlette.testclient import TestClient

    return _run_verify_on(TestClient(agent.create_app()), base, capsys)


def _build(**kw):
    from gjallar import build_agent

    return build_agent(name="Bella", capabilities=["reservations"], **kw)


def test_an_eval_llm_that_raises_fails_verify_though_the_handler_answers(capsys):
    evaluated: list[str] = []

    def broken_evaluator(message: str) -> str:
        evaluated.append(message)
        raise RuntimeError("the evaluator is broken")

    agent = _build(handler=lambda m: "a table for four", eval_llm=broken_evaluator)
    rc, out = _verify_agent(agent, "https://verify.example.com", capsys)
    # The unflagged smoke probe never reaches eval_llm, so it still passes.
    assert "[PASS] replies to a real message" in out
    assert f"[FAIL] {EVAL_NAME}" in out
    assert "registration fails an agent that errors on this check" in out
    assert evaluated == ["probe"]
    assert "ready to publish" not in out
    assert rc == 1


def test_an_eval_llm_that_answers_passes(capsys):
    evaluated: list[str] = []

    def evaluator(message: str) -> str:
        evaluated.append(message)
        return '{"confidence": 0.9, "can_handle": true}'

    agent = _build(handler=lambda m: "a table for four", eval_llm=evaluator)
    rc, out = _verify_agent(agent, "https://verify.example.com", capsys)
    assert f"[PASS] {EVAL_NAME}" in out
    assert evaluated == ["probe"]
    assert rc == 0


def test_without_an_eval_llm_the_main_handler_answers_the_check(capsys):
    received: list[str] = []

    def handler(message: str) -> str:
        received.append(message)
        return "a table for four"

    rc, out = _verify_agent(_build(handler=handler), "https://verify.example.com", capsys)
    assert f"[PASS] {EVAL_NAME}" in out
    assert "probe" in received
    assert rc == 0


def test_a_signed_only_agent_leaves_the_check_untested(capsys):
    from gjallar.harness import HarnessConfig

    base = "https://bella.example.com"
    evaluated: list[str] = []

    def evaluator(message: str) -> str:
        evaluated.append(message)
        return "{}"

    agent = _build(
        handler=lambda m: "a table for four",
        eval_llm=evaluator,
        harness=HarnessConfig(signature_mode="strict", public_url=base),
    )
    rc, out = _verify_agent(agent, base, capsys)
    eval_line = next(ln for ln in out.splitlines() if EVAL_NAME in ln)
    assert eval_line.strip().startswith("[SKIP]")
    assert _verify_cmd.REPLY_UNTESTED_HINT in eval_line
    assert evaluated == [], "the gate turned the unsigned probe away before eval_llm"
    assert "2 not tested" in out
    assert rc == 0


# --- A2A 1.0 names first, the legacy name only after -32601 (R2) -------------
#
# The mock ``_agent`` above answers only ``message/send``, as every SDK agent
# before this change does: ``SendMessage`` gets -32601 and verify retries
# with the legacy body, so the tests above now also cover the retry. The mock
# below is the other population: an agent that speaks only the 1.0 names (a
# new SDK agent, or one built on the official a2a-sdk), which answers
# ``message/send`` with -32601 the way a default official server does.


def _task_reply(rpc_id, text: str = "OK") -> dict:
    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "result": {
            "task": {
                "id": "t-1",
                "contextId": "c-1",
                "status": {"state": "TASK_STATE_COMPLETED"},
                "artifacts": [{"artifactId": "a-1", "parts": [{"text": text}]}],
            }
        },
    }


def _new_agent(base: str, methods: list, *, unsigned_status: int = 401):
    """An agent that answers only 1.0 method names; records each method."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/gjallar.json":
            return httpx.Response(200, json=_card(base))
        if request.url.path == A2A_CARD_PATH:
            return httpx.Response(200, json=build_a2a_card(_card(base)))
        body = json.loads(request.content)
        methods.append((body.get("id"), body.get("method")))
        if body.get("method") != "SendMessage":
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": body.get("id"), "error": {"code": -32601}},
            )
        if body.get("id") == "verify-unsigned" and unsigned_status != 200:
            return _gate_refusal(unsigned_status)
        return httpx.Response(200, json=_task_reply(body.get("id")))

    return handler


def _old_agent(inner, methods: list):
    """An agent built before 1.0 names, exactly: it answers -32601 to any other
    method BEFORE a guard runs, then behaves as ``inner``. Records methods."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/a2a":
            body = json.loads(request.content)
            methods.append((body.get("id"), body.get("method")))
            if body.get("method") != "message/send":
                return httpx.Response(
                    200,
                    json={"jsonrpc": "2.0", "id": body.get("id"), "error": {"code": -32601}},
                )
        return inner(request)

    return handler


def test_a_1_0_only_agent_passes_every_rung_without_the_legacy_name(capsys):
    base = "https://verify.example.com"
    methods: list = []
    rc, out = _run_verify(base, _new_agent(base, methods), capsys)
    assert "[PASS] replies to a real message" in out
    assert f"[PASS] {EVAL_NAME}" in out
    assert "[PASS] speaks the Gjallar protocol" in out
    assert "[PASS] who can call your agent" in out
    assert rc == 0
    assert ("verify-msg", "SendMessage") in methods
    assert ("probe", "SendMessage") in methods
    assert ("verify-unsigned", "SendMessage") in methods
    assert not any(m == "message/send" for _, m in methods), "nothing answered -32601 but rung 4"


def test_an_old_agent_is_reached_through_the_legacy_retry(capsys):
    base = "https://verify.example.com"
    methods: list = []
    rc, out = _run_verify(base, _old_agent(_agent(base, unsigned_status=401), methods), capsys)
    assert "[PASS] replies to a real message" in out
    assert f"[PASS] {EVAL_NAME}" in out
    assert "[PASS] who can call your agent" in out
    assert rc == 0
    for rpc_id in ("verify-msg", "probe", "verify-unsigned"):
        sent = [m for i, m in methods if i == rpc_id]
        assert sent == ["SendMessage", "message/send"], (rpc_id, sent)


def test_the_gate_probe_reads_a_strict_new_agents_own_refusal():
    """A strict new agent 401s ``SendMessage`` itself: one call, no retry."""
    sent: list = []

    def _post(url, json, timeout, headers=None):
        sent.append(json["method"])
        return _gate_refusal(401)

    assert _verify_cmd.probe_gate("https://a.example.com", http_post=_post) == GateProbe(
        401, "missing_proof"
    )
    assert sent == ["SendMessage"]


def test_the_gate_probe_reaches_an_old_agents_gate_through_the_retry():
    """An old agent answers ``SendMessage`` -32601 before any guard runs, so the
    armed gate is only visible to the legacy retry."""
    sent: list = []

    def _post(url, json, timeout, headers=None):
        sent.append((json["method"], headers))
        if json["method"] == "SendMessage":
            return httpx.Response(200, json={"jsonrpc": "2.0", "error": {"code": -32601}})
        return _gate_refusal(401)

    assert _verify_cmd.probe_gate("https://a.example.com", http_post=_post) == GateProbe(
        401, "missing_proof"
    )
    assert [m for m, _ in sent] == ["SendMessage", "message/send"]
    assert all(h == {"A2A-Version": "1.0"} for _, h in sent)


@pytest.mark.parametrize(
    "result, expected",
    [
        ({"task": {"id": "t", "artifacts": [{"parts": [{"text": "hi"}]}]}}, "hi"),
        ({"message": {"messageId": "m", "role": "ROLE_AGENT", "parts": [{"text": "yo"}]}}, "yo"),
        (
            {"task": {"id": "t", "status": {"message": {"parts": [{"text": "Which city?"}]}}}},
            "Which city?",
        ),
        ({"id": "t", "taskId": "t", "artifacts": [{"parts": [{"text": "legacy"}]}]}, "legacy"),
        ({"parts": [{"text": "bare message"}]}, "bare message"),
    ],
)
def test_the_reply_reader_unwraps_before_reading(result, expected):
    assert _verify_cmd._extract_reply({"jsonrpc": "2.0", "result": result}) == expected


def test_a_real_sdk_agent_answers_verify_in_the_1_0_dialect(capsys):
    """End to end against this SDK's own server: no rung needs the retry."""
    from starlette.testclient import TestClient

    agent = _build(handler=lambda m: "a table for four")
    client = TestClient(agent.create_app())
    methods: list = []
    real_post = client.post

    def post(url, **kw):
        body = kw.get("json") or {}
        methods.append((body.get("id"), body.get("method")))
        return real_post(url, **kw)

    client.post = post  # type: ignore[method-assign]
    rc, out = _run_verify_on(client, "https://verify.example.com", capsys)
    assert "[PASS] replies to a real message" in out
    assert rc == 0
    assert ("verify-msg", "SendMessage") in methods
    assert not any(m == "message/send" for _, m in methods)
