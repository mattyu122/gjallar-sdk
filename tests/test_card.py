"""Tests for GjallarAgent card emission - endpoints field shape."""

from __future__ import annotations

import json

import pytest

from gjallar import Capability, CapabilitySpec, GjallarAgent, build_agent


def test_bare_string_and_spec_declarations_emit_the_same_card():
    """Seam-B guard: declaring a capability the rich way must not change the wire.

    Guarded ``behavior`` and then ``probe`` leaking onto the card; both fields
    are gone from the SDK now, so what this locks is the general rule — a
    richer declaration form may add card COPY, never builder-local fields.
    """
    plain = build_agent(
        name="Bella", capabilities=["reservations"], handler=lambda m: "ok"
    ).get_card("https://x.com")
    rich = build_agent(
        name="Bella",
        capabilities=[CapabilitySpec(id="reservations")],
        handler=lambda m: "ok",
    ).get_card("https://x.com")
    assert json.dumps(rich, sort_keys=True) == json.dumps(plain, sort_keys=True)
    assert "probe" not in json.dumps(rich)


def test_harness_config_defaults_present():
    agent = build_agent(name="B", handler=lambda m: "ok")
    assert agent._harness_config is not None
    assert agent._harness_config.signature_mode == "auto"


def test_capability_wire_model_field_set_is_seam_b_safe():
    """Seam-B contract #1 guard: the SDK's wire ``Capability`` must expose ONLY
    fields the server's GjallarCapability also has. behavior/probe/price were
    all builder-local and none of them survive on this model. This is the
    test that should have existed in 0.14.0 — it mirrors
    gjallar-api scripts/check_sdk_schema.py contract #1 locally so drift fails
    here, not in the backend's CI on the next re-pin."""
    assert set(Capability.model_fields) == {"id", "name", "description", "tags"}


def test_emitted_card_has_only_invoke_endpoint():
    agent = GjallarAgent(name="Test", capabilities=[{"id": "x", "name": "X"}])
    card = agent.get_card("https://example.com")
    assert card["endpoints"] == {"invoke": "https://example.com/a2a"}


def test_emitted_card_endpoints_invoke_points_at_a2a():
    agent = GjallarAgent(name="Test")
    card = agent.get_card("https://example.com/")
    assert card["endpoints"]["invoke"] == "https://example.com/a2a"


def test_emitted_card_does_not_include_legacy_keys():
    agent = GjallarAgent(name="Test")
    card = agent.get_card("https://example.com")
    for legacy in ("signal", "evaluate", "health", "report"):
        assert legacy not in card["endpoints"]


# Reviewer flagged that we only exercised the `https://example.com[/]`
# happy path; agents in the wild deploy under all kinds of base URLs.
# These cases lock the contract: ``rstrip("/")`` then concatenate ``/a2a``
# is correct for ports, IPv6 hosts, and path prefixes.
@pytest.mark.parametrize(
    ("base_url", "expected_invoke"),
    [
        ("http://localhost:8080", "http://localhost:8080/a2a"),
        ("http://localhost:8080/", "http://localhost:8080/a2a"),
        ("http://[::1]:8080", "http://[::1]:8080/a2a"),
        ("http://[::1]:8080/", "http://[::1]:8080/a2a"),
        ("https://example.com:9443", "https://example.com:9443/a2a"),
        ("https://example.com/agents", "https://example.com/agents/a2a"),
        ("https://example.com/agents/", "https://example.com/agents/a2a"),
    ],
    ids=[
        "ipv4_with_port",
        "ipv4_with_port_and_trailing_slash",
        "ipv6_with_port",
        "ipv6_with_port_and_trailing_slash",
        "https_with_nonstandard_port",
        "path_prefix_no_trailing_slash",
        "path_prefix_with_trailing_slash",
    ],
)
def test_emitted_card_invoke_url_for_various_base_urls(base_url: str, expected_invoke: str) -> None:
    agent = GjallarAgent(name="Test")
    card = agent.get_card(base_url)
    assert card["endpoints"]["invoke"] == expected_invoke


# --- agent-as-app packaging: card carries Action scopes ---------------------


def test_card_carries_action_scopes():
    from gjallar.capabilities import Action

    agent = build_agent(
        name="Bella",
        handler=lambda m: "ok",
        capabilities=[Action(id="book", scopes=("calendar:write",))],
    )
    cap = agent.get_card("https://x.com")["capabilities"][0]
    assert cap["scopes"] == ["calendar:write"]
    assert "price" not in cap  # pricing removed — never emitted on the card


def test_spec_only_agent_card_unchanged():
    from gjallar.capabilities import Action

    plain = build_agent(name="B", capabilities=["menu"], handler=lambda m: "ok").get_card(
        "https://x.com"
    )
    spec_only = build_agent(
        name="B",
        handler=lambda m: "ok",
        capabilities=[Action(id="menu")],
    ).get_card("https://x.com")
    assert json.dumps(spec_only, sort_keys=True) == json.dumps(plain, sort_keys=True)


# ---------------------------------------------------------------------------
# public_url wins over the request-derived base_url
#
# Behind a TLS-terminating proxy the container is reached over plain http, and
# uvicorn only honours X-Forwarded-Proto from 127.0.0.1 — so the request says
# http even though the world reached us over https. A card built from that
# advertises http:// and fails registration. These lock the fix: a declared
# public_url is authoritative for the card's advertised origin.
# ---------------------------------------------------------------------------


def test_public_url_overrides_request_derived_base_url():
    agent = build_agent(
        name="Bella",
        capabilities=["menu"],
        handler=lambda m: "ok",
        public_url="https://bella.example.com",
    )
    # What a TLS-terminating proxy actually hands the app.
    card = agent.get_card("http://10.0.0.7:8080")
    assert card["endpoints"]["invoke"] == "https://bella.example.com/a2a"


def test_public_url_trailing_slash_does_not_double_up():
    agent = build_agent(
        name="Bella",
        capabilities=["menu"],
        handler=lambda m: "ok",
        public_url="https://bella.example.com/",
    )
    assert agent.get_card("http://x")["endpoints"]["invoke"] == "https://bella.example.com/a2a"


def test_without_public_url_the_request_base_url_is_still_used():
    """Local dev keeps working — no public_url means no override."""
    agent = build_agent(name="Bella", capabilities=["menu"], handler=lambda m: "ok")
    card = agent.get_card("http://127.0.0.1:8080")
    assert card["endpoints"]["invoke"] == "http://127.0.0.1:8080/a2a"


def test_the_card_advertises_the_declared_public_url():
    """A declared ``public_url`` wins over the request's own origin."""
    from fastapi.testclient import TestClient

    agent = build_agent(
        name="Bella",
        capabilities=["menu"],
        handler=lambda m: "ok",
        public_url="https://bella.example.com",
    )
    client = TestClient(agent.create_app())
    card = client.get("/.well-known/gjallar.json").json()
    assert card["endpoints"]["invoke"] == "https://bella.example.com/a2a"


def test_an_agent_serves_exactly_three_routes():
    """The published surface is the whole published surface.

    Two things used to ride along and were removed on 2026-09-09. FastAPI's
    ``/docs``, ``/redoc`` and ``/openapi.json`` came free with the framework —
    nobody chose them — and published the full request schema plus a live
    Try-it-out console to any anonymous caller. ``/.well-known/agent.json``
    was an A2A projection of the same card that no first-party code ever
    fetched, was documented nowhere, dropped ten of the card's fourteen
    fields, and returned HTTP 500 for the documented string-capabilities form
    because it indexed each capability as ``c["id"]``.

    A route that nothing reads is not free: it is surface to defend and, in
    that second case, a 500 nobody was watching.

    ``/.well-known/agent-card.json`` (0.31.0) is the A2A 1.0 card at the path
    A2A 1.0 names, and it has readers: every standard A2A client resolves an
    agent through it, and the registry accepts it (Gjallar Card Profile v1).
    The old ``agent.json`` path stays gone.
    """
    from fastapi.testclient import TestClient

    agent = build_agent(name="Bella", capabilities=["menu"], handler=lambda m: "ok")
    app = agent.create_app()

    assert {r.path for r in app.routes} == {
        "/.well-known/gjallar.json",
        "/.well-known/agent-card.json",
        "/a2a",
    }

    client = TestClient(app)
    for gone in ("/docs", "/redoc", "/openapi.json", "/.well-known/agent.json"):
        assert client.get(gone).status_code == 404, gone


def test_there_is_no_request_schema_to_read_at_all():
    """Unregistering the docs routes was not enough on its own.

    FastAPI builds the OpenAPI document on demand from the route table, so
    with the routes merely unserved, anything holding the app could still
    produce a full description of the surface — and the first version of this
    change documented exactly how. Every route is registered with
    ``include_in_schema=False``, which empties the document at the source
    instead of hiding the door to it.

    The agent still describes itself: its card says what it DOES. The request
    schema says how to construct calls against it, and nothing on this network
    needs that.
    """
    agent = build_agent(name="Bella", capabilities=["menu"], handler=lambda m: "ok")

    spec = agent.create_app().openapi()

    assert spec["paths"] == {}
    assert not spec.get("components")


# ---------------------------------------------------------------------------
# root_path: a declared public_url replaces base_url entirely, so the ASGI
# mount prefix (uvicorn --root-path /svc, behind a path-stripping proxy) has
# to survive separately or the advertised invoke URL 404s. The prefix comes
# from server configuration, never a request header, so honouring it does not
# reintroduce a request-controlled origin.
# ---------------------------------------------------------------------------


def _invoke_of(agent, root_path=""):
    from fastapi.testclient import TestClient

    app = agent.create_app()
    if root_path:
        app.root_path = root_path
    client = TestClient(app, root_path=root_path)
    return client.get("/.well-known/gjallar.json").json()["endpoints"]["invoke"]


def _agent(public_url=None):
    kwargs = {"public_url": public_url} if public_url else {}
    return build_agent(name="B", capabilities=["x"], handler=lambda m: "ok", **kwargs)


def test_root_path_survives_an_origin_only_public_url():
    assert _invoke_of(_agent("https://host.example.com"), "/svc") == (
        "https://host.example.com/svc/a2a"
    )


def test_public_url_that_already_carries_the_path_is_not_doubled():
    assert _invoke_of(_agent("https://host.example.com/svc"), "/svc") == (
        "https://host.example.com/svc/a2a"
    )


def test_no_root_path_leaves_an_origin_only_public_url_alone():
    assert _invoke_of(_agent("https://host.example.com")) == "https://host.example.com/a2a"


def test_root_path_without_public_url_is_unchanged():
    """Pre-existing behaviour: base_url already carries the prefix."""
    assert _invoke_of(_agent(), "/svc") == "http://testserver/svc/a2a"
