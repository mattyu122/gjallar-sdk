"""Who may use the history and recall callback (SDK-1, 2026-12-15).

The callback Gjallar attaches to a call is a capability the network grants, so
only a call whose invocationProof was verified may use it. Before this, a call
nobody had vouched for chose the URL the agent POSTed its bearer token to and
what its model read as "remembered context".

``tests/vectors/history_callback.json`` holds the rule for both SDKs. The
second half of this file drives it through the real server with real signed
proofs.
"""

from __future__ import annotations

import json
import logging
import pathlib

import httpx
import pytest
from fastapi.testclient import TestClient

from gjallar import HarnessConfig, build_agent, history
from gjallar.agent import AgentContext
from gjallar.history import Callback, _reset_callback, _set_callback
from tests.test_server_wire import (
    _OUTCOMES,
    _outcome_request,
    _trust_gjallars_outcome_key,
)

VEC = json.loads(
    (pathlib.Path(__file__).parent / "vectors" / "history_callback.json").read_text("utf-8")
)
CALLBACK = VEC["callback"]


class _Response:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class _Hub:
    """What the callback's URLs answer, and every request made to them."""

    def __init__(self, monkeypatch):
        self.requests: list[str] = []
        monkeypatch.setattr(history, "_post", self.post)

    def post(self, url, headers=None, json=None, timeout=None):  # noqa: A002
        if url == CALLBACK["recall_url"]:
            self.requests.append("recall")
            return _Response(VEC["recall_body"])
        assert url == CALLBACK["url"], f"a request went to {url}"
        self.requests.append("history")
        return _Response(VEC["history_body"])


def _recording_agent(seen: dict, **config):
    def handler(message, ctx):
        seen["message"] = message
        seen["callback_available"] = history.callback_available()
        seen["recall_available"] = history.recall_available()
        seen["tool"] = history.run_fetch_tool({})
        return "done"

    harness = HarnessConfig(auto_needs=False, gjallar_notice=False, **config)
    return build_agent(name="B", handler=handler, harness=harness)


@pytest.mark.parametrize("case", VEC["cases"], ids=[c["name"] for c in VEC["cases"]])
def test_the_callback_is_used_only_on_a_verified_call(case, monkeypatch):
    hub = _Hub(monkeypatch)
    seen: dict = {}
    agent = _recording_agent(seen, signature_mode="open")
    token = _set_callback(
        Callback(url=CALLBACK["url"], token=CALLBACK["token"], recall_url=CALLBACK["recall_url"])
    )
    try:
        agent._pipeline().run(
            message="book a table",
            ctx=AgentContext(context_id="c", task_id="t"),
            client_ip="127.0.0.1",
            gjallar_meta={},
            request_id="r",
            is_eval=False,
            verified=case["verified"],
        )
        outside = history.callback_available()
    finally:
        _reset_callback(token)
    expect = case["expect"]
    assert seen["callback_available"] is expect["callback_available"]
    assert seen["recall_available"] is expect["recall_available"]
    assert hub.requests == expect["requests"]
    assert ("REMEMBERED CONTEXT" in seen["message"]) is expect["remembered_in_message"]
    assert seen["tool"]["status"] == expect["history_tool_status"]
    assert seen["tool"].get("code") == expect.get("history_tool_code")
    # An unverified call did not take the callback away from the context the
    # server bound it in: only the handler's view of it.
    assert outside is True


# ---------------------------------------------------------------------------
# Through the server, with real signed proofs
# ---------------------------------------------------------------------------


def _call(client: TestClient, *, proof: str, seq: int = 0) -> dict:
    """One task, carrying the callback and (per ``proof``) a proof, over /a2a."""
    request = _outcome_request("1.0", {"intent": "task", "message": "hi", "proof": proof}, seq)
    meta = request["params"].setdefault("metadata", {}).setdefault("gjallar", {})
    meta["callback"] = dict(CALLBACK)
    r = client.post("/a2a", json=request)
    assert r.status_code == 200, r.text
    assert "result" in r.json(), r.text
    return r.json()


@pytest.mark.parametrize(
    ("config", "proof", "usable"),
    [
        # What an agent that names its public URL gets from Gjallar's proof.
        ({"public_url": _OUTCOMES["public_url"], "signature_mode": "warn"}, "valid", True),
        ({"public_url": _OUTCOMES["public_url"], "signature_mode": "strict"}, "valid", True),
        # Warn mode with a missing or failing proof lets the call in, unverified.
        ({"public_url": _OUTCOMES["public_url"], "signature_mode": "warn"}, "none", False),
        ({"public_url": _OUTCOMES["public_url"], "signature_mode": "warn"}, "forged", False),
        # Without a public URL no proof can verify: the agent does not know its DID.
        ({"signature_mode": "auto"}, "none", False),
        ({"signature_mode": "auto"}, "valid", False),
        ({"signature_mode": "warn"}, "valid", False),
        ({"signature_mode": "open"}, "valid", False),
    ],
    ids=[
        "public url, warn, valid proof",
        "public url, strict, valid proof",
        "public url, warn, no proof",
        "public url, warn, forged proof",
        "no public url, auto, no proof",
        "no public url, auto, valid proof",
        "no public url, warn, valid proof",
        "open, valid proof",
    ],
)
def test_through_the_server_only_a_verified_call_reaches_the_callback(
    config, proof, usable, monkeypatch
):
    _trust_gjallars_outcome_key(monkeypatch)
    hub = _Hub(monkeypatch)
    seen: dict = {}
    client = TestClient(_recording_agent(seen, **config).create_app())
    _call(client, proof=proof)
    assert seen["callback_available"] is usable
    assert seen["recall_available"] is usable
    assert hub.requests == (["recall", "history"] if usable else [])
    assert ("REMEMBERED CONTEXT" in seen["message"]) is usable
    assert seen["tool"]["status"] == ("success" if usable else "unavailable")
    # The callback never outlives the request, whichever way it went.
    assert history.callback_available() is False


def test_a_callback_the_agent_ignored_is_explained_once_per_process(monkeypatch, caplog):
    _trust_gjallars_outcome_key(monkeypatch)
    _Hub(monkeypatch)
    monkeypatch.setattr(history, "_warned_unverified_callback", False)
    client = TestClient(_recording_agent({}, signature_mode="auto").create_app())
    with caplog.at_level(logging.WARNING, logger="gjallar.history"):
        _call(client, proof="valid", seq=0)
        _call(client, proof="valid", seq=1)
    notes = [r.getMessage() for r in caplog.records if "callback" in r.getMessage()]
    assert len(notes) == 1
    # Each thing that leaves a call unverified, not only the missing URL: an
    # agent in open mode, or whose proof failed, has that one already.
    assert "GJALLAR_PUBLIC_URL" in notes[0]
    assert "signature mode open" in notes[0]
    # The card URL is what an operator registers with, and it derives another DID.
    assert "base URL, not its card URL" in notes[0]


def test_the_largest_page_the_network_can_send_fits_the_cap():
    """500 messages of 8,000 characters, the network's own limits, at 4 bytes each."""
    message = {"role": "user", "content": chr(0x1F363) * 8000, "sequence_num": 500}
    page = json.dumps({"messages": [message] * 500}, ensure_ascii=False).encode("utf-8")
    assert len(page) < history.MAX_CALLBACK_BODY_BYTES


def test_an_unverified_call_cannot_choose_where_the_agent_posts(monkeypatch):
    """The reported attack: an unsigned call names its own recall URL."""
    hub = _Hub(monkeypatch)

    def refuse(url, **kwargs):
        raise AssertionError(f"the agent made a request to {url}")

    monkeypatch.setattr(history, "_post", refuse)
    client = TestClient(_recording_agent({}, signature_mode="auto").create_app())
    request = _outcome_request("1.0", {"intent": "task", "message": "hi"}, 0)
    request["params"]["metadata"] = {
        "gjallar": {
            "callback": {
                "url": "http://127.0.0.1:1/internal",
                "token": "attacker",
                "recall_url": "http://127.0.0.1:1/internal-admin",
            }
        }
    }
    r = client.post("/a2a", json=request)
    assert r.status_code == 200 and "result" in r.json(), r.text
    assert hub.requests == []


# ---------------------------------------------------------------------------
# What the callback may answer: no redirect followed, no unbounded body
# ---------------------------------------------------------------------------


def _answering(monkeypatch, handler) -> list[str]:
    """Send the agent's callback requests through ``handler``; the URLs it saw."""
    seen: list[str] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return handler(request)

    client = httpx.Client(transport=httpx.MockTransport(record))
    monkeypatch.setattr(history.httpx, "stream", client.stream)
    return seen


def _in_a_call(fn):
    token = _set_callback(
        Callback(url=CALLBACK["url"], token=CALLBACK["token"], recall_url=CALLBACK["recall_url"])
    )
    try:
        return fn()
    finally:
        _reset_callback(token)


def test_a_redirect_from_the_callback_is_not_followed(monkeypatch):
    seen = _answering(
        monkeypatch,
        lambda request: httpx.Response(302, headers={"location": "http://127.0.0.1:1/internal"}),
    )
    with pytest.raises(httpx.HTTPStatusError):
        _in_a_call(history.fetch)
    assert _in_a_call(lambda: history.recall_context("q")) == ""
    assert seen == [CALLBACK["url"], CALLBACK["recall_url"]]


def test_a_callback_body_over_the_cap_is_refused_not_held(monkeypatch):
    monkeypatch.setattr(history, "MAX_CALLBACK_BODY_BYTES", 1024)
    _answering(
        monkeypatch, lambda request: httpx.Response(200, content=b"[" + b"1," * 1024 + b"1]")
    )
    with pytest.raises(history.CallbackBodyTooLarge):
        _in_a_call(history.fetch)
    assert _in_a_call(lambda: history.recall_context("q")) == ""
    result = _in_a_call(history.run_fetch_tool)
    assert (result["status"], result["code"]) == ("error", "malformed_response")


def test_a_body_at_the_cap_is_read(monkeypatch):
    body = json.dumps(VEC["history_body"]).encode()
    monkeypatch.setattr(history, "MAX_CALLBACK_BODY_BYTES", len(body))
    _answering(monkeypatch, lambda request: httpx.Response(200, content=body))
    assert _in_a_call(history.fetch).total_in_conversation == 2
