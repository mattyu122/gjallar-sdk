"""A task reaches the handler under a notice saying it comes from Gjallar.

Owner, 2026-10-10: the developer's agent is a chatbot of their own, and
serve() is only where it is plugged into the network. Its model should know
that a message arrived through Gjallar, and follow whatever rules its
developer gave it for Gjallar messages, so the SDK says so above the message.

It is the first thing the model reads (above the recalled memory and
Gjallar's own text), never on the "can you do this?" probe, on by default
through the simple entry points and off for a hand-built GjallarAgent, like
``auto_needs``. A developer's own wording may not contain what deployed
agents find in the message by its text; tests/vectors/gjallar_notice.json
says which wordings, for both SDKs.
"""

from __future__ import annotations

import contextlib
import json
import logging
import pathlib
from collections.abc import Iterator
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import gjallar
from gjallar import (
    GJALLAR_NOTICE,
    AgentContext,
    GjallarAgent,
    HarnessConfig,
    build_agent,
    define_agent,
    history,
)
from gjallar.history import Callback, _reset_callback, _set_callback
from gjallar.needs import INSTRUCTION_BLOCK

VECTORS = json.loads(
    (pathlib.Path(__file__).parent / "vectors" / "gjallar_notice.json").read_text(encoding="utf-8")
)
PROBE = (
    "GJALLAR SELF-EVALUATION REQUEST\nRate YOUR fit.\n"
    "<<<USER_TASK_START>>>\nbook a table for two\n<<<USER_TASK_END>>>"
)


def _send(client: TestClient, text: str, *, gjallar_meta: dict | None = None):
    params: dict = {
        "message": {
            "messageId": "m1",
            "role": "ROLE_USER",
            "parts": [{"text": text, "mediaType": "text/plain"}],
        }
    }
    if gjallar_meta is not None:
        params["metadata"] = {"gjallar": gjallar_meta}
    return client.post(
        "/a2a", json={"jsonrpc": "2.0", "id": "t1", "method": "message/send", "params": params}
    )


class _Recalled:
    """The recall endpoint's answer: one remembered preference."""

    status_code = 200

    def json(self) -> dict:
        return {"summary": "Prefers a window seat.", "snippets": []}

    def raise_for_status(self) -> None:
        return None


@contextlib.contextmanager
def _gjallar_logger_restored() -> Iterator[None]:
    """serve() gives the ``gjallar`` logger a console handler and stops it
    propagating, which would blind every later test's caplog. Put it back."""
    logger = logging.getLogger("gjallar")
    handlers, level, propagate = list(logger.handlers), logger.level, logger.propagate
    try:
        yield
    finally:
        for added in [h for h in logger.handlers if h not in handlers]:
            logger.removeHandler(added)
        logger.setLevel(level)
        logger.propagate = propagate


def _recorder() -> tuple[dict, object]:
    seen: dict = {}

    def handler(message: str) -> str:
        seen["message"] = message
        return "ok"

    return seen, handler


def _seen(**kwargs) -> tuple[dict, GjallarAgent]:
    seen, handler = _recorder()
    return seen, build_agent(name="T", handler=handler, auto_needs=False, **kwargs)


def test_the_default_says_who_sent_it_and_to_follow_the_gjallar_rules():
    assert "comes from Gjallar" in GJALLAR_NOTICE
    assert "Follow the Gjallar rules you have been given" in GJALLAR_NOTICE
    assert gjallar.GJALLAR_NOTICE is GJALLAR_NOTICE
    assert VECTORS["notice"] == GJALLAR_NOTICE  # the npm SDK reads the same file


def test_a_task_reaches_the_handler_under_the_notice():
    seen, agent = _seen()

    _send(TestClient(agent.create_app()), "hotel please")

    assert seen["message"] == f"{GJALLAR_NOTICE}\n\nhotel please"


def test_it_comes_first_above_the_recalled_memory_and_the_ask_instruction(monkeypatch):
    seen, handler = _recorder()
    agent = build_agent(name="T", handler=handler, signature_mode="open")
    monkeypatch.setattr(history, "_post", lambda *a, **k: _Recalled())
    token = _set_callback(Callback(url="http://h/history", token="t", recall_url="http://h/recall"))
    try:
        agent._pipeline().run(
            message="book a table",
            ctx=AgentContext(context_id="c", task_id="t"),
            client_ip="127.0.0.1",
            gjallar_meta={},
            request_id="r",
            is_eval=False,
            verified=True,
        )
    finally:
        _reset_callback(token)

    assert seen["message"].startswith(f"{GJALLAR_NOTICE}\n\n[REMEMBERED CONTEXT")
    assert "Prefers a window seat." in seen["message"]
    assert seen["message"].endswith(f"\n\nbook a table\n\n{INSTRUCTION_BLOCK}")


def test_a_developer_can_word_it_themselves_or_switch_it_off():
    own, worded = _seen(gjallar_notice="A Gjallar request: use the Gjallar playbook.")
    none, off = _seen(gjallar_notice=False)

    _send(TestClient(worded.create_app()), "hotel please")
    _send(TestClient(off.create_app()), "hotel please")

    assert own["message"] == "A Gjallar request: use the Gjallar playbook.\n\nhotel please"
    assert none["message"] == "hotel please"


def test_none_leaves_it_to_the_entry_point_like_an_unset_switch():
    seen, agent = _seen(gjallar_notice=None)

    _send(TestClient(agent.create_app()), "hotel please")

    assert seen["message"] == f"{GJALLAR_NOTICE}\n\nhotel please"


def test_a_harness_that_switches_it_off_is_obeyed():
    seen, agent = _seen(harness=HarnessConfig(gjallar_notice=False))

    _send(TestClient(agent.create_app()), "hotel please")

    assert seen["message"] == "hotel please"


def test_a_harness_passed_for_another_setting_keeps_the_default():
    seen, agent = _seen(harness=HarnessConfig(rate_limit=None))

    _send(TestClient(agent.create_app()), "hotel please")

    assert seen["message"].startswith(GJALLAR_NOTICE)


def test_the_probe_never_gets_it_whether_flagged_or_recognised_by_its_text():
    flagged, by_flag = _seen()
    recognised, by_text = _seen()

    _send(TestClient(by_flag.create_app()), PROBE, gjallar_meta={"intent": "self_evaluate"})
    _send(TestClient(by_text.create_app()), PROBE)

    assert flagged["message"] == PROBE
    assert recognised["message"] == PROBE


def test_the_direct_message_route_carries_it_like_any_accepted_call():
    seen, agent = _seen()

    TestClient(agent.create_app()).post("/a2a", json={"message": "hotel please"})

    assert seen["message"] == f"{GJALLAR_NOTICE}\n\nhotel please"


def test_a_hand_built_agent_is_left_as_it_was_unless_its_harness_asks():
    seen: dict = {}

    def handler(message: str, ctx) -> str:
        seen["message"] = message
        return "ok"

    plain = GjallarAgent(name="T", description="d", capabilities=[])
    plain.invoke(handler)
    _send(TestClient(plain.create_app()), "hotel please")
    assert seen["message"] == "hotel please"

    asked = GjallarAgent(name="T", description="d", capabilities=[])
    asked._harness_config = HarnessConfig(gjallar_notice=True)
    asked.invoke(handler)
    _send(TestClient(asked.create_app()), "hotel please")
    assert seen["message"] == f"{GJALLAR_NOTICE}\n\nhotel please"


def _through_define_agent(**switch) -> str:
    seen, brain = _recorder()
    defined = define_agent(name="T", brain=brain, auto_needs=False, **switch)
    _send(TestClient(defined.create_app()), "hotel please")
    return seen["message"]


def _through_serve(**switch) -> str:
    seen, handler = _recorder()
    served: dict = {}
    import uvicorn

    with (
        _gjallar_logger_restored(),
        patch.object(uvicorn, "run", lambda app, **kw: served.update(app=app)),
    ):
        gjallar.serve(name="T", handler=handler, auto_needs=False, **switch)
    _send(TestClient(served["app"]), "hotel please")
    return seen["message"]


@pytest.mark.parametrize("entry", [_through_define_agent, _through_serve])
def test_define_agent_and_serve_pass_the_switch_on(entry):
    assert entry() == f"{GJALLAR_NOTICE}\n\nhotel please"
    assert entry(gjallar_notice=False) == "hotel please"
    assert entry(gjallar_notice="From Gjallar.") == "From Gjallar.\n\nhotel please"


@pytest.mark.parametrize(
    "wording", [w for w, _ in VECTORS["refused"]], ids=[why for _, why in VECTORS["refused"]]
)
def test_wording_that_deployed_agents_would_misread_is_refused_at_start(wording):
    with pytest.raises(ValueError, match="gjallar_notice"):
        HarnessConfig(gjallar_notice=wording)
    with pytest.raises(ValueError, match="gjallar_notice"):
        build_agent(name="T", handler=lambda m: m, gjallar_notice=wording)


@pytest.mark.parametrize(
    "wording", [w for w, _ in VECTORS["accepted"]], ids=[why for _, why in VECTORS["accepted"]]
)
def test_other_wording_is_taken_as_it_is(wording):
    assert HarnessConfig(gjallar_notice=wording).gjallar_notice == wording


@pytest.mark.parametrize("setting", [1, ["a notice"]])
def test_a_setting_that_is_neither_a_switch_nor_wording_is_refused(setting):
    with pytest.raises(ValueError, match="gjallar_notice"):
        HarnessConfig(gjallar_notice=setting)
