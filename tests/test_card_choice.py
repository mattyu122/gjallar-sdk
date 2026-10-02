"""Which card ``gjallar publish`` submits, and verify's footer naming it (0.32.0).

The rule (``gjallar._card_choice``): the standard A2A card when the agent
serves a complete one, else gjallar.json, else the standard path for the
registry to report on. The fallback exists because the CLI and the deployed
agent are upgraded separately — a new CLI must still publish an agent that
runs an SDK older than 0.31.0, which serves gjallar.json alone.
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from gjallar import build_agent
from gjallar._card_choice import (
    GJALLAR_CARD_PATH,
    ChosenCard,
    card_url,
    card_urls,
    choose_card,
)
from gjallar.a2a_card import A2A_CARD_PATH, build_a2a_card

BASE = "https://bella.example.com"
A2A_URL = f"{BASE}{A2A_CARD_PATH}"
LEGACY_URL = f"{BASE}{GJALLAR_CARD_PATH}"

_LEGACY_CARD = {
    "name": "Bella",
    "description": "Books a table at Bella.",
    "version": "1.0.0",
    "capabilities": [{"id": "book", "name": "Book"}],
    "endpoints": {"invoke": f"{BASE}/a2a"},
}


def _resp(status: int, body: object = None) -> SimpleNamespace:
    def _json():
        if isinstance(body, Exception):
            raise body
        return body

    return SimpleNamespace(status_code=status, json=_json)


def _serving(routes: dict[str, object]):
    """An ``http_get`` answering each URL from ``routes``; anything else 404s.

    A route's value is a response, or an exception to raise for that URL.
    """
    seen: list[str] = []

    def _get(url: str, *, timeout: float):
        seen.append(url)
        answer = routes.get(url, _resp(404, {"detail": "Not Found"}))
        if isinstance(answer, Exception):
            raise answer
        return answer

    _get.seen = seen
    return _get


# --- the choice -----------------------------------------------------------


def test_a_complete_a2a_card_is_submitted_and_gjallar_json_is_never_fetched():
    a2a = build_a2a_card(_LEGACY_CARD)
    get = _serving({A2A_URL: _resp(200, a2a)})

    chosen = choose_card(BASE, http_get=get)

    assert chosen == ChosenCard(url=A2A_URL, card=a2a, capabilities=a2a["skills"], reason="")
    assert get.seen == [A2A_URL]


def test_an_agent_on_an_sdk_older_than_0_31_is_published_with_gjallar_json():
    """The case the fallback exists for: no agent-card.json at all."""
    get = _serving({LEGACY_URL: _resp(200, _LEGACY_CARD)})

    chosen = choose_card(BASE, http_get=get)

    assert chosen.url == LEGACY_URL
    assert chosen.capabilities == _LEGACY_CARD["capabilities"]
    assert chosen.reason == ""


def test_an_incomplete_a2a_card_falls_back_to_a_served_gjallar_json():
    a2a = build_a2a_card(_LEGACY_CARD)
    del a2a["skills"]
    get = _serving({A2A_URL: _resp(200, a2a), LEGACY_URL: _resp(200, _LEGACY_CARD)})

    assert choose_card(BASE, http_get=get).url == LEGACY_URL


def test_an_incomplete_a2a_card_alone_is_submitted_for_the_registry_to_judge():
    a2a = build_a2a_card(_LEGACY_CARD)
    del a2a["description"]
    get = _serving({A2A_URL: _resp(200, a2a)})

    chosen = choose_card(BASE, http_get=get)

    assert chosen.url == A2A_URL
    assert chosen.capabilities == a2a["skills"]


def test_an_a2a_card_without_skills_declares_nothing_rather_than_being_unreadable():
    a2a = build_a2a_card(_LEGACY_CARD)
    del a2a["skills"]
    get = _serving({A2A_URL: _resp(200, a2a)})

    chosen = choose_card(BASE, http_get=get)

    assert (chosen.url, chosen.capabilities, chosen.reason) == (A2A_URL, [], "")


def test_the_a2a_capabilities_object_is_never_read_as_the_capability_list():
    """In an A2A card ``capabilities`` holds protocol flags; ``skills`` is
    the list. Reading the wrong one would count streaming/pushNotifications."""
    a2a = build_a2a_card(_LEGACY_CARD)
    get = _serving({A2A_URL: _resp(200, a2a)})

    chosen = choose_card(BASE, http_get=get)

    assert [s["id"] for s in chosen.capabilities] == ["book"]


def test_when_neither_card_is_served_the_standard_path_is_submitted_and_both_reasons_named():
    get = _serving(
        {
            A2A_URL: _resp(500, None),
            LEGACY_URL: httpx.ConnectError("refused"),
        }
    )

    chosen = choose_card(BASE, http_get=get)

    assert chosen.url == A2A_URL
    assert chosen.card is None and chosen.capabilities is None
    assert f"{A2A_CARD_PATH}: HTTP 500" in chosen.reason
    assert f"{GJALLAR_CARD_PATH}: ConnectError: refused" in chosen.reason


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (_resp(200, ValueError("Expecting value")), "invalid JSON: Expecting value"),
        (_resp(200, ["not", "an", "object"]), "card is not a JSON object"),
        (httpx.InvalidURL("bad host"), "InvalidURL: bad host"),
    ],
)
def test_an_unreadable_a2a_card_says_why(answer, reason):
    get = _serving({A2A_URL: answer})

    chosen = choose_card(BASE, http_get=get)

    assert chosen.url == A2A_URL
    assert f"{A2A_CARD_PATH}: {reason}" in chosen.reason


def test_a_capability_list_that_is_not_a_list_is_unreadable_with_a_reason():
    get = _serving({LEGACY_URL: _resp(200, {**_LEGACY_CARD, "capabilities": "book"})})

    chosen = choose_card(BASE, http_get=get)

    assert chosen.url == LEGACY_URL
    assert chosen.capabilities is None
    assert chosen.reason == "card 'capabilities' is not a list"


def test_a_trailing_slash_on_the_base_does_not_double_up():
    get = _serving({A2A_URL: _resp(200, build_a2a_card(_LEGACY_CARD))})

    assert choose_card(f"{BASE}/", http_get=get).url == A2A_URL


def test_card_urls_names_both_cards_of_one_agent():
    assert card_urls(f"{BASE}/") == (A2A_URL, LEGACY_URL)
    assert card_url(BASE, a2a_card_complete=True) == A2A_URL
    assert card_url(BASE, a2a_card_complete=False) == LEGACY_URL


def test_an_sdk_agent_is_published_with_its_a2a_card_declaring_what_gjallar_json_does():
    """End to end against the SDK's own server, not a hand-built card."""
    agent = build_agent(
        name="Bella",
        description="Books a table at Bella.",
        capabilities=["reservations", "menu"],
        handler=lambda m: "ok",
    )
    client = TestClient(agent.create_app(), base_url=BASE)

    chosen = choose_card(BASE, http_get=lambda url, timeout: client.get(url))

    assert chosen.url == A2A_URL
    legacy = client.get(GJALLAR_CARD_PATH).json()
    assert [s["id"] for s in chosen.capabilities] == [c["id"] for c in legacy["capabilities"]]
    assert chosen.card["name"] == legacy["name"]


# --- publish wires it through --------------------------------------------


def test_cmd_publish_submits_the_card_it_chose(monkeypatch):
    from gjallar import _publish_cmd

    chosen = ChosenCard(url=LEGACY_URL, card=_LEGACY_CARD, capabilities=[1, 2], reason="")
    monkeypatch.setattr(_publish_cmd, "choose_card", lambda base: chosen)
    monkeypatch.setattr(_publish_cmd, "existing_registration", lambda base, email, **kw: None)
    monkeypatch.setattr(_publish_cmd, "probe_unsigned_send", lambda base: 401)
    captured: dict = {}
    monkeypatch.setattr(_publish_cmd, "publish", lambda **kw: captured.update(kw) or 0)

    args = SimpleNamespace(url=f"{BASE}/", email="a@b.com", business=None)
    assert _publish_cmd.cmd_publish(args) == 0

    assert captured["card_url"] == LEGACY_URL
    assert captured["declared_capabilities"] == [1, 2]
    assert captured["business_name"] == "Bella"


def test_an_unreadable_card_warning_names_the_url_being_submitted(monkeypatch, capsys):
    from gjallar import _publish_cmd

    chosen = ChosenCard(url=A2A_URL, card=None, capabilities=None, reason="both 404")
    monkeypatch.setattr(_publish_cmd, "choose_card", lambda base: chosen)
    monkeypatch.setattr(_publish_cmd, "existing_registration", lambda base, email, **kw: None)
    monkeypatch.setattr(_publish_cmd, "probe_unsigned_send", lambda base: 401)
    monkeypatch.setattr(_publish_cmd, "publish", lambda **kw: 0)

    _publish_cmd.cmd_publish(SimpleNamespace(url=BASE, email="a@b.com", business=None))

    out = capsys.readouterr().out
    assert "could not read your card to check what it declares (both 404)" in out
    assert f"Publishing continues with {A2A_URL}" in out


@pytest.mark.parametrize("registered", [A2A_URL, LEGACY_URL, f"{LEGACY_URL}/"])
def test_a_listing_made_with_either_card_is_this_agent(monkeypatch, registered):
    """An operator who published with gjallar.json before 0.32.0 must not be
    told the agent is new because publish now submits agent-card.json."""
    from gjallar import _publish_cmd

    class _Rows:
        status_code = 200

        def json(self):
            return [{"agent_card_url": registered, "status": "active", "id": "reg-1"}]

    monkeypatch.setattr(_publish_cmd, "_auth_headers", lambda: {"Authorization": "x"})
    hit = _publish_cmd.existing_registration(
        BASE, "a@b.com", agent_name="", http_get=lambda *a, **kw: _Rows()
    )
    assert hit is not None and hit["id"] == "reg-1"


# --- verify's footer names the same card ----------------------------------


@pytest.mark.parametrize(("complete", "url"), [(True, A2A_URL), (False, LEGACY_URL)])
def test_the_ready_to_publish_footer_names_the_card_publish_would_submit(capsys, complete, url):
    from gjallar._verify_report import print_ready_to_publish

    print_ready_to_publish(BASE, a2a_card_complete=complete)

    lines = capsys.readouterr().out.splitlines()
    assert f"      {url}" in lines
    assert f"      gjallar publish {BASE} --email you@example.com" in lines


# --- the duplicate pre-check says when it could not run --------------------


class _Status:
    def __init__(self, status_code: int, body: object = None):
        self.status_code = status_code
        self._body = body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def _raise(*_a, **_kw):
    raise httpx.ConnectTimeout("timed out")


@pytest.mark.parametrize(
    ("http_get", "reason"),
    [
        (_raise, "ConnectTimeout"),
        (lambda *a, **kw: _Status(503), "HTTP 503"),
        (lambda *a, **kw: _Status(200, ValueError("bad")), "unreadable answer"),
        (lambda *a, **kw: _Status(200, {"rows": []}), "unexpected answer"),
    ],
)
def test_a_precheck_the_registry_could_not_answer_is_said_and_never_blocks(
    monkeypatch, capsys, http_get, reason
):
    """Since 0.32.0 the registry's URL rule no longer catches an agent
    re-published with its other card, so a silent "cannot tell" would hide the
    one check that fires before filing."""
    from gjallar import _publish_cmd

    monkeypatch.setattr(_publish_cmd, "_auth_headers", lambda: {"Authorization": "x"})

    assert _publish_cmd.existing_registration(BASE, "a@b.com", http_get=http_get) is None
    out = capsys.readouterr().out
    assert f"could not check whether this agent is already listed ({reason})" in out
    assert "Publishing continues." in out


def test_a_signed_out_precheck_says_nothing_because_publish_refuses_anyway(monkeypatch, capsys):
    from gjallar import _publish_cmd

    monkeypatch.setattr(_publish_cmd, "_auth_headers", lambda: None)

    assert _publish_cmd.existing_registration(BASE, "a@b.com", http_get=_raise) is None
    assert capsys.readouterr().out == ""
