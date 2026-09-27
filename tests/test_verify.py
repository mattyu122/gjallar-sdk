"""gjallar verify — the signature-gate rung.

The other rungs are covered in ``tests/test_cli.py``; this file owns the rung
added in 0.21: one deliberately UNSIGNED ``message/send``, where a rejection is
the good outcome. The mock agent tells the unsigned probe apart from the smoke
probe by its JSON-RPC ``id``, so the two can answer differently — which is
exactly what a strict agent would do if the smoke probe were signed.
"""

from __future__ import annotations

import json
from contextlib import ExitStack
from unittest.mock import patch

import httpx
import pytest

from gjallar import _verify_cmd
from gjallar._verify_cmd import (
    UNSIGNED_TIMED_OUT_HINT,
    GateProbe,
    probe_unsigned_send,
    signature_gate_verdict,
    unsigned_send_payload,
)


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


def _run_verify(base: str, handler, capsys):
    client = httpx.Client(transport=httpx.MockTransport(handler))

    def _get(*a, **kw):
        kw.pop("timeout", None)
        return client.get(*a, **kw)

    def _post(*a, **kw):
        kw.pop("timeout", None)
        return client.post(*a, **kw)

    with ExitStack() as stack:
        stack.enter_context(patch.object(httpx, "get", _get))
        stack.enter_context(patch.object(httpx, "post", _post))
        rc = _verify_cmd.cmd_verify(_Args(base))
    return rc, capsys.readouterr().out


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
    assert payload["method"] == "message/send"
    assert "metadata" not in payload["params"]["message"]
    assert "metadata" not in payload["params"]
    assert payload["id"] == "verify-unsigned", "distinct id lets a transcript tell the probes apart"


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
