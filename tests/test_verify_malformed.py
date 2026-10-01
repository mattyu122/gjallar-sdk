"""gjallar verify reports whatever the agent sends back; it never stops on it.

verify reads a stranger's infrastructure: a card, a reply or the URL itself
can be any JSON value or any text. Each used to be read as if it had the
right type. A card that was the JSON literal ``null`` silently dropped the
card check, so verify could end "no problems found" and exit 0; a list, an
``error`` that was not an object, a port that was not a number or an
unbalanced ``[`` stopped the command with a traceback. Each is now a FAIL of
the one check it breaks, the other checks still run, and the line reads as the
npm CLI prints it for the same input (``typescript/tests/cli.test.ts``).
"""

from __future__ import annotations

import json
import sys
from contextlib import ExitStack
from unittest.mock import patch

import httpx
import pytest

from gjallar import _verify_cmd
from gjallar._verify_cmd import (
    N_CARD,
    N_EVAL,
    N_GATE,
    N_HTTPS,
    N_ORIGIN,
    N_PROTO,
    N_REPLY,
    GateProbe,
    probe_gate,
)
from gjallar.a2a_card import A2A_CARD_PATH, build_a2a_card

BASE = "http://localhost:8000"

# A body nested past what json.loads can decode, a depth set by the Python:
# about 1,000 levels on 3.11 (the recursion limit), 10,000 on 3.12 and 3.13
# (CPython's C recursion limit), and on 3.14 whatever the C stack holds —
# about 47,000 on Linux, 116,000 on macOS. A million is past every default
# stack; 100,000 decoded on macOS 3.14.
DEEP = "[" * 1_000_000 + "]" * 1_000_000

# How json.loads words that refusal: a count until 3.13, the stack from 3.14.
TOO_DEEP = (
    "Stack overflow (used " if sys.version_info >= (3, 14) else "maximum recursion depth exceeded"
)


class _Args:
    def __init__(self, url: str):
        self.url = url


def _line(status: str, name: str, detail: str = "") -> str:
    """One report line as verify prints it, the detail at column 56."""
    line = f"  [{status}] {name}"
    return f"{line.ljust(55)} {detail}" if detail else line


def _card(invoke: object = f"{BASE}/a2a") -> dict:
    return {
        "gjallar": "1.0",
        "agent_id": "test-agent",
        "name": "Test",
        "description": "Test agent",
        "capabilities": [{"id": "x", "name": "X"}],
        "endpoints": {"invoke": invoke},
        "version": "1.0.0",
    }


def _raw(status: int, body: str) -> httpx.Response:
    """A response whose body is exactly ``body``: any JSON value, or none."""
    return httpx.Response(
        status, content=body.encode(), headers={"content-type": "application/json"}
    )


_REPLY = {
    "jsonrpc": "2.0",
    "id": "verify-msg",
    "result": {"artifacts": [{"parts": [{"text": "OK"}]}]},
}
_EVALUATION = {
    "jsonrpc": "2.0",
    "id": "probe",
    "result": {"artifacts": [{"parts": [{"text": "{}"}]}]},
}
_UNKNOWN = {
    "jsonrpc": "2.0",
    "id": "verify-unk",
    "error": {"code": -32601, "message": "Method not found"},
}
_REFUSAL = {
    "jsonrpc": "2.0",
    "id": "verify-unsigned",
    "error": {"code": -32001, "message": "unsigned", "data": {"reason": "missing_proof"}},
}


def _agent(
    *,
    card: str | None = None,
    reply: str | None = None,
    evaluation: str | None = None,
    unknown: str | None = None,
):
    """A conformant strict agent, except for whichever raw body a test hands it."""
    card_body = json.dumps(_card()) if card is None else card
    by_rpc_id = {
        "verify-msg": json.dumps(_REPLY) if reply is None else reply,
        "probe": json.dumps(_EVALUATION) if evaluation is None else evaluation,
        "verify-unk": json.dumps(_UNKNOWN) if unknown is None else unknown,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/gjallar.json":
            return _raw(200, card_body)
        if request.url.path == A2A_CARD_PATH:
            return httpx.Response(200, json=build_a2a_card(_card()))
        rpc_id = json.loads(request.content).get("id")
        if rpc_id == "verify-unsigned":
            return httpx.Response(401, json=_REFUSAL)
        return _raw(200, by_rpc_id[rpc_id])

    return handler


def _verify(handler, capsys, base: str = BASE) -> tuple[int, list[str]]:
    """Run ``cmd_verify`` with every request it makes answered by ``handler``."""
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
        rc = _verify_cmd.cmd_verify(_Args(base))
    return rc, capsys.readouterr().out.splitlines()


def _reported(lines: list[str], name: str) -> bool:
    return any(f"] {name}" in line for line in lines)


def test_the_mock_agent_passes_verify(capsys):
    # The control every other test here departs from by one body.
    rc, lines = _verify(_agent(), capsys)
    assert "verify: no problems found · 8 ok, 0 failed" in lines
    assert rc == 0


# --- the card ----------------------------------------------------------------


def test_a_card_that_is_json_null_fails_the_card_check(capsys):
    rc, lines = _verify(_agent(card="null"), capsys)
    assert _line("FAIL", N_CARD, "(missing endpoints.invoke)") in lines
    assert "  ready to publish" not in lines
    assert rc == 1


@pytest.mark.parametrize(
    "card",
    [
        "[1, 2]",
        '"a card"',
        "5",
        "true",
        '{"name": "no endpoints"}',
        '{"endpoints": null}',
        '{"endpoints": 5}',
        # Membership, not a lookup: "invoke" is IN this string and this list,
        # and neither is an object with an invoke URL.
        '{"endpoints": "invoke"}',
        '{"endpoints": ["invoke"]}',
    ],
)
def test_a_card_of_any_other_shape_fails_the_card_check_and_the_rest_still_run(card, capsys):
    rc, lines = _verify(_agent(card=card), capsys)
    assert _line("FAIL", N_CARD, "(missing endpoints.invoke)") in lines
    for name in (N_REPLY, N_EVAL, N_PROTO, N_HTTPS, N_GATE):
        assert _reported(lines, name), name
    assert rc == 1


# --- the reply to a real message --------------------------------------------


@pytest.mark.parametrize("reply", ["null", "[1]", '"text"', "7"])
def test_a_reply_that_is_not_an_object_fails_the_reply_check(reply, capsys):
    rc, lines = _verify(_agent(reply=reply), capsys)
    assert _line("FAIL", N_REPLY, "response not JSON-RPC 2.0") in lines
    assert _reported(lines, N_EVAL)
    assert rc == 1


@pytest.mark.parametrize("error", ['"boom"', "null", "5", "[]"])
def test_an_error_member_that_is_not_an_object_fails_the_reply_check(error, capsys):
    reply = f'{{"jsonrpc": "2.0", "id": "verify-msg", "error": {error}}}'
    rc, lines = _verify(_agent(reply=reply), capsys)
    assert _line("FAIL", N_REPLY, "JSON-RPC error None: None") in lines
    assert rc == 1


# --- the unknown method -----------------------------------------------------


@pytest.mark.parametrize(
    ("unknown", "got"),
    [
        ("null", "None"),
        ("[1, 2]", "[1, 2]"),
        ('"text"', "'text'"),
        ('{"error": "boom"}', "{'error': 'boom'}"),
        ('{"jsonrpc": "2.0", "error": null}', "{'jsonrpc': '2.0', 'error': None}"),
    ],
)
def test_an_unknown_method_reply_of_the_wrong_shape_fails_the_protocol_check(unknown, got, capsys):
    rc, lines = _verify(_agent(unknown=unknown), capsys)
    assert _line("FAIL", N_PROTO, f"got {got}") in lines
    assert rc == 1


# --- a body json.loads cannot decode ------------------------------------------


def test_a_body_nested_past_the_parsers_limit_is_a_fail_of_each_check(capsys):
    # json.loads raises RecursionError, not ValueError, past its nesting limit.
    rc, lines = _verify(_agent(card=DEEP, reply=DEEP, evaluation=DEEP, unknown=DEEP), capsys)
    for name, reason in (
        (N_CARD, f"invalid JSON: {TOO_DEEP}"),
        (N_REPLY, f"non-JSON response: {TOO_DEEP}"),
        (N_EVAL, f"non-JSON response: {TOO_DEEP}"),
        (N_PROTO, f"non-JSON response: {TOO_DEEP}"),
    ):
        assert any(f"[FAIL] {name}" in line and reason in line for line in lines), name
    assert rc == 1


# --- a reply too deep to quote back -------------------------------------------


class _Decoded(httpx.Response):
    """A 200 whose JSON is ``value``, however deep, handed over already decoded.

    Only on 3.14, on macOS, does json.loads read a body deeper than repr() can
    quote (about 116,000 levels against 70,000), so a body sent as text reaches
    the quoting there alone; handed over decoded, it does on every Python.
    """

    def __init__(self, value: object):
        super().__init__(200, content=b"{}", headers={"content-type": "application/json"})
        self._value = value

    def json(self, **kwargs):
        return self._value


def _nested(depth: int) -> list:
    """A list ``depth`` levels deep, built without recursion."""
    value: list = []
    for _ in range(depth):
        value = [value]
    return value


def test_a_reply_too_deep_to_quote_back_is_a_fail_of_its_check(capsys):
    # repr() and str() give up on it on every Python, as npm's pyStr and
    # pyReprJson do (typescript/tests/verify-malformed.test.ts).
    deep = _nested(200_000)
    decoded = {
        "verify-msg": {"jsonrpc": "2.0", "id": "verify-msg", "error": {"code": deep}},
        "verify-unk": deep,
    }
    conformant = _agent()

    def handler(request: httpx.Request) -> httpx.Response:
        # Only the JSON-RPC probes are POSTs; the card fetches are GETs.
        if request.method == "POST":
            rpc_id = json.loads(request.content).get("id")
            if rpc_id in decoded:
                return _Decoded(decoded[rpc_id])
        return conformant(request)

    rc, lines = _verify(handler, capsys)
    for name in (N_REPLY, N_PROTO):
        head = _line("FAIL", name, "RecursionError: ")
        assert any(line.startswith(head) for line in lines), name
    # The checks after them still ran.
    assert _line("PASS", N_HTTPS, "skipped — localhost") in lines
    assert rc == 1


# --- the invoke URL on the card ---------------------------------------------


@pytest.mark.parametrize(
    ("invoke", "shown"),
    [
        # urllib.parse raises on these; verify reads them as written.
        ("http://[::1/a2a", "http://[::1"),
        ("http://[not-an-ip]/a2a", "http://[not-an-ip]"),
        # Not a string at all: read as Python prints it, which names no origin.
        (123, "://"),
        (None, "://"),
        ([f"{BASE}/a2a"], "://"),
    ],
)
def test_an_invoke_url_that_cannot_be_read_fails_the_origin_check(invoke, shown, capsys):
    rc, lines = _verify(_agent(card=json.dumps(_card(invoke))), capsys)
    assert _line("FAIL", N_ORIGIN, f"card_url={BASE} invoke={shown}") in lines
    assert rc == 1


# --- the URL verify was handed ------------------------------------------------


def test_a_url_whose_port_is_not_a_number_fails_each_call_and_still_reports(capsys):
    base = "http://localhost:abc"
    rc, lines = _verify(_agent(), capsys, base=base)
    for name in (N_CARD, N_REPLY, N_EVAL, N_PROTO):
        assert _line("FAIL", name, "InvalidURL: Invalid port: 'abc'") in lines, name
    assert _line("PASS", N_HTTPS, "skipped — localhost") in lines
    assert _line("FAIL", N_GATE, "agent unreachable") in lines
    assert f"  hint: nothing Gjallar-shaped is responding at {base}." in lines
    assert rc == 1


def test_a_url_with_an_unbalanced_bracket_fails_each_call_and_still_reports(capsys):
    base = "http://[::1:8000"
    rc, lines = _verify(_agent(), capsys, base=base)
    for name in (N_CARD, N_REPLY, N_EVAL, N_PROTO):
        assert any(line.startswith(_line("FAIL", name, "InvalidURL: ")) for line in lines), name
    # Its host, read as written, is "::1:8000": not localhost, and not https.
    assert _line("FAIL", N_HTTPS, "a remote agent must use https") in lines
    assert _line("FAIL", N_GATE, "agent unreachable") in lines
    assert f"  hint: nothing Gjallar-shaped is responding at {base}." in lines
    assert rc == 1


def test_a_port_out_of_range_still_gets_the_hint(capsys):
    def nothing_listening(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("nodename nor servname provided", request=request)

    base = "http://localhost:99999"
    rc, lines = _verify(nothing_listening, capsys, base=base)
    assert f"  hint: nothing Gjallar-shaped is responding at {base}." in lines
    assert rc == 1


def test_the_gate_probe_reads_a_url_httpx_refuses_as_no_response():
    # gjallar publish shares this probe, so it must not raise there either.
    def _post(url, json, timeout, headers=None):
        raise httpx.InvalidURL("Invalid port: 'abc'")

    assert probe_gate("http://localhost:abc", http_post=_post) == GateProbe(None)
