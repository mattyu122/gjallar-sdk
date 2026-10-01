"""The standard A2A 1.0 card the SDK serves beside gjallar.json.

Gjallar Card Profile v1 (gjallar-api ``docs/design/specs/2026-09-30-gjallar-
card-profile.md``): the same config that builds ``/.well-known/gjallar.json``
also builds ``/.well-known/agent-card.json``, so a standard A2A client can
discover the agent and the registry can read either file. The npm SDK builds
the same card from the same config, byte for byte; both suites pin
``tests/fixtures/a2a_card_hotel.json``.
"""

from __future__ import annotations

import json
import pathlib

import pytest
from fastapi.testclient import TestClient

from gjallar import CapabilitySpec, GjallarAgent, build_agent
from gjallar.a2a_card import (
    A2A_CARD_PATH,
    CARD_EXTENSION_URI,
    a2a_card_problems,
    build_a2a_card,
)

_FIXTURE = pathlib.Path(__file__).resolve().parent / "fixtures" / "a2a_card_hotel.json"


def _hotel_agent(**overrides) -> GjallarAgent:
    config = {
        "name": "Hotel Agent",
        "description": "Finds hotels.",
        "industry": "travel",
        "capabilities": [
            {
                "id": "hotel_search",
                "name": "Hotel Search",
                "description": "Finds hotels in a city.",
                "tags": ["find a hotel"],
            },
            "budget_filtering",
        ],
        "tags": ["accommodation"],
        "location": {"city": "Tokyo", "region": None},
        "public_url": "https://hotel.example.com",
        "agent_id": "e3307914-34a4-5031-bfae-d31ac26724cc",
        "handler": lambda m: "ok",
    }
    return build_agent(**{**config, **overrides})


def _card(**overrides) -> dict:
    """A gjallar.json card as ``get_card`` returns it, with overrides."""
    return {**_hotel_agent().get_card(), **overrides}


def _params(a2a: dict) -> dict:
    return a2a["capabilities"]["extensions"][0]["params"]


# --- the shared fixture ------------------------------------------------------


def test_the_hotel_card_is_exactly_the_fixture_both_sdks_pin():
    """Keys, values AND order: the npm SDK must emit the same bytes."""
    expected = json.loads(_FIXTURE.read_text())

    card = _hotel_agent().get_a2a_card()

    assert json.dumps(card) == json.dumps(expected)


def test_the_constants_name_the_profile():
    assert CARD_EXTENSION_URI == "https://gjallarai.com/a2a-ext/card/v1"
    assert A2A_CARD_PATH == "/.well-known/agent-card.json"


def test_building_is_pure():
    card = _card()
    snapshot = json.dumps(card)

    first = build_a2a_card(card)
    second = build_a2a_card(card)

    assert json.dumps(card) == snapshot, "the gjallar card must not be mutated"
    assert first == second
    first["skills"].clear()
    assert build_a2a_card(card)["skills"], "each call returns fresh objects"


def test_the_fixture_card_has_no_problems():
    assert a2a_card_problems(_hotel_agent().get_a2a_card()) == []


# --- the invoke URL comes from get_card, so the two cards cannot disagree -----


@pytest.mark.parametrize(
    ("public_url", "base_url", "root_path", "invoke"),
    [
        (None, "http://127.0.0.1:8080", "", "http://127.0.0.1:8080/a2a"),
        ("https://hotel.example.com", "http://10.0.0.5:8080", "", "https://hotel.example.com/a2a"),
        ("https://hotel.example.com", "", "/svc", "https://hotel.example.com/svc/a2a"),
        ("https://hotel.example.com/team", "", "/svc", "https://hotel.example.com/team/a2a"),
    ],
)
def test_the_interface_url_is_the_gjallar_cards_invoke_url(public_url, base_url, root_path, invoke):
    agent = _hotel_agent(public_url=public_url)

    a2a = agent.get_a2a_card(base_url, root_path)

    assert agent.get_card(base_url, root_path)["endpoints"]["invoke"] == invoke
    assert a2a["supportedInterfaces"] == [
        {"url": invoke, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
    ]


# --- provider ----------------------------------------------------------------


def test_no_provider_url_means_no_provider():
    """The SDK's default provider is ``{"organization": name}``; A2A requires
    a url on a provider, and the SDK has no source for one."""
    assert "provider" not in build_a2a_card(_card())
    assert "provider" not in build_a2a_card(_card(provider={"organization": "Acme", "url": ""}))
    assert "provider" not in build_a2a_card(_card(provider={"url": 5}))
    assert "provider" not in build_a2a_card(_card(provider="https://acme.example"))
    assert "provider" not in build_a2a_card(_card(provider=None))


def test_a_provider_url_brings_the_provider_in_after_the_interfaces():
    a2a = build_a2a_card(_card(provider={"organization": "Acme", "url": "https://acme.example"}))

    assert a2a["provider"] == {"organization": "Acme", "url": "https://acme.example"}
    assert list(a2a)[:5] == ["name", "description", "supportedInterfaces", "provider", "version"]


def test_a_provider_without_an_organization_is_the_agents_own():
    a2a = build_a2a_card(_card(provider={"url": "https://acme.example"}))

    assert a2a["provider"] == {"organization": "Hotel Agent", "url": "https://acme.example"}


# --- version and the fixed members --------------------------------------------


def test_the_version_is_carried_and_defaults_when_empty():
    assert build_a2a_card(_card(version="2.3.4"))["version"] == "2.3.4"
    assert build_a2a_card(_card(version=""))["version"] == "1.0.0"
    assert build_a2a_card(_card(version=None))["version"] == "1.0.0"


def test_the_extension_is_optional_for_clients():
    """``required: true`` would oblige every A2A client to send an
    A2A-Extensions header or get -32008 on every call."""
    ext = build_a2a_card(_card())["capabilities"]["extensions"]

    assert len(ext) == 1
    assert list(ext[0]) == ["uri", "description", "required", "params"]
    assert ext[0]["uri"] == CARD_EXTENSION_URI
    assert ext[0]["required"] is False


def test_fields_nothing_reads_are_not_carried():
    """languages, pricing_model, sla, capability scopes and the gjallar version
    key have no reader anywhere, so they are not part of the profile."""
    from gjallar import Action

    agent = _hotel_agent(
        languages=["en", "ja"],
        pricing_model="paid",
        capabilities=[Action(id="book", scopes=("payments",))],
    )

    text = json.dumps(agent.get_a2a_card())

    for absent in ("languages", "pricing_model", "sla", "scopes", "payments", '"gjallar"', "paid"):
        assert absent not in text, absent


# --- params: never an empty value ---------------------------------------------


def test_params_carry_only_what_is_there():
    a2a = build_a2a_card(_card(industry=None, location=None, tags=[]))

    assert _params(a2a) == {"agentId": "e3307914-34a4-5031-bfae-d31ac26724cc"}


@pytest.mark.parametrize("industry", [None, "", "   ", 7, ["travel"]])
def test_a_blank_or_non_text_industry_is_left_out(industry):
    assert "industry" not in _params(build_a2a_card(_card(industry=industry)))


def test_the_industry_is_stripped():
    assert _params(build_a2a_card(_card(industry="  travel  ")))["industry"] == "travel"


def test_location_drops_every_empty_value_and_disappears_when_nothing_is_left():
    location = {"city": "Tokyo", "region": None, "country": "", "areas": [], "geo": {}, "zip": 0}

    assert _params(build_a2a_card(_card(location=location)))["location"] == {
        "city": "Tokyo",
        "zip": 0,
    }
    empty = {"region": None, "country": "", "areas": [], "geo": {}}
    assert "location" not in _params(build_a2a_card(_card(location=empty)))
    assert "location" not in _params(build_a2a_card(_card(location="Tokyo")))


def test_tags_keep_non_empty_strings_only():
    params = _params(build_a2a_card(_card(tags=["", "deals", None, 3, "spa"])))
    assert params["tags"] == ["deals", "spa"]
    assert "tags" not in _params(build_a2a_card(_card(tags=["", None])))
    assert "tags" not in _params(build_a2a_card(_card(tags="deals")))


def test_params_follow_the_profile_order():
    assert list(_params(build_a2a_card(_card()))) == ["agentId", "industry", "location", "tags"]


def _values(node):
    if isinstance(node, dict):
        for value in node.values():
            yield value
            yield from _values(value)
    elif isinstance(node, list):
        for value in node:
            yield value
            yield from _values(value)


@pytest.mark.parametrize(
    "overrides",
    [
        {},
        {"industry": "", "location": {"city": ""}, "tags": [""]},
        {"capabilities": [{"id": "x", "name": "", "description": "", "tags": ["", None]}]},
    ],
)
def test_the_card_holds_no_empty_value_a_signer_would_strip(overrides):
    """The official SDK strips None, "", [] and {} before canonicalising, so a
    signed card holding one would never verify."""
    a2a = build_a2a_card(_card(**overrides))

    empties = [v for v in _values(a2a) if v is None or v == "" or v == [] or v == {}]

    assert empties == []


def test_without_capabilities_the_only_empty_value_is_the_skills_list():
    """``skills: []`` is deliberate (see the skills tests below); nothing else
    empty comes with it."""
    a2a = build_a2a_card(_card(capabilities=[], industry=None, tags=[]))

    empties = [v for v in _values(a2a) if v is None or v == "" or v == [] or v == {}]

    assert empties == [[]]
    assert a2a["skills"] == []


# --- skills -------------------------------------------------------------------


def test_each_capability_is_a_skill_with_every_field_a2a_requires():
    a2a = build_a2a_card(
        _card(
            capabilities=[
                {"id": "a", "name": "Alpha", "description": "Does A.", "tags": ["x", "", 3]},
                {"id": "b", "name": "", "description": "", "tags": []},
                {"id": "c"},
            ]
        )
    )

    assert a2a["skills"] == [
        {"id": "a", "name": "Alpha", "description": "Does A.", "tags": ["x"]},
        {"id": "b", "name": "b", "description": "b", "tags": ["b"]},
        {"id": "c", "name": "C", "description": "C", "tags": ["c"]},
    ]
    assert list(a2a["skills"][0]) == ["id", "name", "description", "tags"]


def test_capabilities_are_normalized_again_because_the_low_level_class_does_not():
    """``GjallarAgent(capabilities=...)`` stores what it is given. A bare
    string made the SDK's earlier A2A projection answer HTTP 500."""
    agent = GjallarAgent(
        name="Low Level",
        capabilities=["menu", CapabilitySpec(id="book", description="Books a table.")],
    )

    skills = agent.get_a2a_card("https://low.example.com")["skills"]

    assert skills == [
        {"id": "menu", "name": "Menu", "description": "Menu", "tags": ["menu"]},
        {"id": "book", "name": "Book", "description": "Books a table.", "tags": ["book"]},
    ]


@pytest.mark.parametrize("capabilities", [{"id": "menu"}, "menu", 5])
def test_capabilities_that_are_not_a_list_count_as_none(capabilities):
    """As the npm SDK reads them: a dict's keys are not capabilities."""
    assert build_a2a_card(_card(capabilities=capabilities))["skills"] == []


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "x"},
        {"id": 5},
        {"id": None},
        {"id": "   "},
        None,
        5,
        "",
        "  ",
        CapabilitySpec(id=""),
    ],
    ids=repr,
)
def test_a_capability_without_a_usable_id_is_left_out_not_a_500(bad):
    """``GjallarAgent(capabilities=...)`` stores what it is given, and the
    normalizer raised on these (``{"id": 5}`` from an eager ``_title(5)``), so
    the A2A card answered 500 while gjallar.json answered 200. The registry
    drops such entries too."""
    agent = GjallarAgent(name="Menu", capabilities=["menu", bad, {"id": "book"}])
    client = TestClient(agent.create_app(), raise_server_exceptions=False)

    a2a = client.get(A2A_CARD_PATH)

    assert a2a.status_code == 200
    assert [s["id"] for s in a2a.json()["skills"]] == ["menu", "book"]
    assert client.get("/.well-known/gjallar.json").status_code == 200


@pytest.mark.parametrize("tags", ["abc", 5, {"a": 1}, [2024, True]], ids=repr)
def test_a_capability_whose_tags_are_not_strings_is_still_a_skill(tags):
    agent = GjallarAgent(name="Menu", capabilities=[{"id": "menu", "tags": tags}])
    client = TestClient(agent.create_app(), raise_server_exceptions=False)

    a2a = client.get(A2A_CARD_PATH)

    assert a2a.status_code == 200
    assert a2a.json()["skills"][0]["tags"] == ["menu"]


def test_a_tuple_of_capabilities_is_read_like_a_list():
    agent = GjallarAgent(name="T", capabilities=("menu",))

    assert [s["id"] for s in agent.get_a2a_card("https://t.example")["skills"]] == ["menu"]


@pytest.mark.parametrize("capabilities", [[], None])
def test_no_capabilities_means_no_skills(capabilities):
    """The registry reads either card, and the two must become one record.

    With no capabilities, gjallar.json carries ``capabilities: []`` and the
    registry sends it back for fixes. An A2A card that invented a skill for
    the agent itself passed the same check, so the same agent got in through
    the A2A card with a capability it never declared. ``skills: []`` fails it
    exactly as gjallar.json does.
    """
    a2a = build_a2a_card(_card(capabilities=capabilities))

    assert a2a["skills"] == []
    assert list(a2a)[-1] == "skills", "the key stays, in its place"


def test_an_agent_with_no_capabilities_serves_no_skills():
    agent = build_agent(name="Bare", handler=lambda m: "ok")
    client = TestClient(agent.create_app())

    a2a = client.get(A2A_CARD_PATH).json()

    assert a2a["skills"] == []
    assert client.get("/.well-known/gjallar.json").json()["capabilities"] == []
    assert a2a_card_problems(a2a) == ["skills is missing or empty"]


# --- the validator -------------------------------------------------------------


def _valid() -> dict:
    return build_a2a_card(_card())


@pytest.mark.parametrize("card", [None, [], "card", 5, True])
def test_a_card_that_is_not_an_object_is_one_problem(card):
    problems = a2a_card_problems(card)

    assert len(problems) == 1
    assert "object" in problems[0]


@pytest.mark.parametrize("field", ["name", "description", "version"])
@pytest.mark.parametrize("value", [None, "", "  ", 5])
def test_a_required_text_field_must_be_there(field, value):
    card = {**_valid(), field: value}

    assert any(field in p for p in a2a_card_problems(card))
    del card[field]
    assert any(field in p for p in a2a_card_problems(card))


@pytest.mark.parametrize("interfaces", [None, [], "https://x/a2a", {}])
def test_the_card_must_declare_an_interface(interfaces):
    card = {**_valid(), "supportedInterfaces": interfaces}

    problems = a2a_card_problems(card)

    assert problems == ["supportedInterfaces is missing or empty"]


@pytest.mark.parametrize("member", ["url", "protocolBinding", "protocolVersion"])
def test_each_interface_needs_its_three_members(member):
    iface = {"url": "https://x/a2a", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
    del iface[member]
    card = {**_valid(), "supportedInterfaces": [iface]}

    assert any("supportedInterfaces[0]" in p and member in p for p in a2a_card_problems(card))


@pytest.mark.parametrize(
    "iface",
    [
        {"url": "https://x/a2a", "protocolBinding": "GRPC", "protocolVersion": "1.0"},
        {"url": "https://x/a2a", "protocolBinding": "JSONRPC", "protocolVersion": "0.3"},
        {"url": "https://x/a2a", "protocolBinding": "JSONRPC", "protocolVersion": "10.0"},
    ],
)
def test_gjallar_needs_a_jsonrpc_1_x_interface(iface):
    card = {**_valid(), "supportedInterfaces": [iface]}

    assert any("JSONRPC" in p and "1." in p for p in a2a_card_problems(card))


def test_one_jsonrpc_1_x_interface_among_others_is_enough():
    card = {
        **_valid(),
        "supportedInterfaces": [
            {"url": "https://x/grpc", "protocolBinding": "GRPC", "protocolVersion": "1.0"},
            {"url": "https://x/a2a", "protocolBinding": "JSONRPC", "protocolVersion": "1.2"},
        ],
    }

    assert a2a_card_problems(card) == []


@pytest.mark.parametrize("capabilities", [None, [], "streaming"])
def test_capabilities_must_be_an_object(capabilities):
    card = {**_valid(), "capabilities": capabilities}

    assert any("capabilities" in p for p in a2a_card_problems(card))


@pytest.mark.parametrize("field", ["defaultInputModes", "defaultOutputModes"])
@pytest.mark.parametrize("value", [None, [], "text/plain"])
def test_the_default_modes_must_not_be_empty(field, value):
    card = {**_valid(), field: value}

    assert any(field in p for p in a2a_card_problems(card))


@pytest.mark.parametrize("skills", [None, [], {}])
def test_the_card_must_offer_a_skill(skills):
    card = {**_valid(), "skills": skills}

    assert any(p.startswith("skills") for p in a2a_card_problems(card))


@pytest.mark.parametrize("member", ["id", "name", "description", "tags"])
@pytest.mark.parametrize("value", [None, "", [], [""]])
def test_each_skill_needs_its_four_members(member, value):
    skill = {"id": "a", "name": "A", "description": "Does A.", "tags": ["a"], member: value}
    card = {**_valid(), "skills": [skill]}

    assert any("skills[0]" in p and member in p for p in a2a_card_problems(card))


def test_a_skill_that_is_not_an_object_is_a_problem():
    card = {**_valid(), "skills": ["hotel_search"]}

    assert any("skills[0]" in p for p in a2a_card_problems(card))


@pytest.mark.parametrize(
    "provider",
    [{"url": "https://acme.example"}, {"organization": "Acme"}, {}, "Acme"],
)
def test_a_provider_needs_an_organization_and_a_url(provider):
    card = {**_valid(), "provider": provider}

    assert any("provider" in p for p in a2a_card_problems(card))


def test_problems_come_in_a_stable_order():
    """verify prints the first one, so the order is part of the output."""
    card = {
        "provider": {},
        "skills": [],
        "defaultOutputModes": [],
        "defaultInputModes": [],
        "capabilities": None,
    }

    problems = a2a_card_problems(card)

    assert problems == a2a_card_problems(dict(reversed(card.items())))
    heads = [p.split(" ")[0] for p in problems]
    assert heads == [
        "name",
        "description",
        "version",
        "supportedInterfaces",
        "capabilities",
        "defaultInputModes",
        "defaultOutputModes",
        "skills",
        "provider",
    ]


# --- the route ------------------------------------------------------------------


def test_the_agent_serves_its_a2a_card_beside_gjallar_json():
    agent = _hotel_agent()
    client = TestClient(agent.create_app())

    gjallar = client.get("/.well-known/gjallar.json").json()
    a2a = client.get(A2A_CARD_PATH).json()

    assert a2a == json.loads(_FIXTURE.read_text())
    assert a2a["supportedInterfaces"][0]["url"] == gjallar["endpoints"]["invoke"]


def test_the_served_card_follows_the_request_origin_like_gjallar_json():
    agent = build_agent(name="Local", capabilities=["menu"], handler=lambda m: "ok")
    client = TestClient(agent.create_app(), base_url="http://127.0.0.1:8080")

    gjallar = client.get("/.well-known/gjallar.json").json()
    a2a = client.get(A2A_CARD_PATH).json()

    assert a2a["supportedInterfaces"][0]["url"] == "http://127.0.0.1:8080/a2a"
    assert a2a["supportedInterfaces"][0]["url"] == gjallar["endpoints"]["invoke"]


def test_the_served_card_honours_the_mount_prefix_like_gjallar_json():
    app = _hotel_agent().create_app()
    app.root_path = "/svc"
    client = TestClient(app, root_path="/svc")

    a2a = client.get(A2A_CARD_PATH).json()

    assert a2a["supportedInterfaces"][0]["url"] == "https://hotel.example.com/svc/a2a"
