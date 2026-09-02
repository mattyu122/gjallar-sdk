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
                return httpx.Response(
                    unsigned_status, json={"error": "unsigned"} if unsigned_status != 200 else ok_reply,
                )
            if body.get("method") == "message/send":
                return httpx.Response(200, json=ok_reply)
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": "_", "error": {"code": -32601, "message": "nope"}},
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
def test_rejection_is_the_pass(status):
    assert signature_gate_verdict(status, card_fetched=True) == (
        "PASS", "strict — unsigned calls rejected",
    )


def test_acceptance_is_a_warn_naming_the_env_var():
    verdict, detail = signature_gate_verdict(200, card_fetched=True)
    assert verdict == "WARN"
    assert "unsigned calls accepted" in detail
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

    def _post(url, json, timeout):
        seen.append((url, timeout))
        return httpx.Response(403)

    assert probe_unsigned_send("https://a.example.com/", http_post=_post) == 403
    # Same transport budget as the message/send rung: on a warn-mode agent the
    # unsigned call reaches the same brain, so a tighter budget here would
    # fail handlers rung 2 just passed.
    assert seen == [("https://a.example.com/a2a", _verify_cmd._SEND_TIMEOUT_S)]
    assert _verify_cmd._SEND_TIMEOUT_S == 30

    def _boom(url, json, timeout):
        raise httpx.ConnectError("refused")

    assert probe_unsigned_send("https://a.example.com", http_post=_boom) is None


# --- the rung inside cmd_verify -------------------------------------------


def test_strict_agent_passes_the_signature_gate(capsys):
    base = "https://verify.example.com"
    rc, out = _run_verify(base, _agent(base, unsigned_status=401), capsys)
    assert "[PASS] signature gate strict — unsigned calls rejected" in out
    assert rc == 0


def test_open_agent_warns_on_the_signature_gate_but_still_passes_verify(capsys):
    base = "https://verify.example.com"
    rc, out = _run_verify(base, _agent(base, unsigned_status=200), capsys)
    assert "[WARN] signature gate" in out
    assert "GJALLAR_PUBLIC_URL" in out
    assert rc == 0, "an unenforced gate is a warning, not a verify failure"
    assert "1 warned" in out


def test_unexpected_gate_status_fails_verify(capsys):
    base = "https://verify.example.com"
    rc, out = _run_verify(base, _agent(base, unsigned_status=500), capsys)
    assert "[FAIL] signature gate status 500" in out
    assert rc == 1


def test_slow_warn_mode_brain_times_out_the_probe_but_verify_still_passes(capsys):
    """The smoke probe answered 200, so the agent is up; the unsigned probe
    timing out inside the brain must not turn a passing verify into exit 1."""
    base = "https://verify.example.com"
    rc, out = _run_verify(base, _agent(base, unsigned_hangs=True), capsys)
    assert "[PASS] message/send" in out
    assert f"[WARN] signature gate {UNSIGNED_TIMED_OUT_HINT}" in out
    assert "agent unreachable" not in out
    assert rc == 0, "a timed-out unsigned probe is a warning, not a verify failure"


def test_signature_gate_runs_after_the_existing_rungs(capsys):
    """Appended, not interleaved: the existing rungs keep their order and text."""
    base = "https://verify.example.com"
    _, out = _run_verify(base, _agent(base, unsigned_status=401), capsys)
    names = [ln.strip().split("] ", 1)[1] for ln in out.splitlines() if ln.strip().startswith("[")]
    assert names[-1].startswith("signature gate")
    assert names[0].startswith("card fetch")
    assert any(n.startswith("message/send") for n in names[:-1])
