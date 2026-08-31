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
        ("http://localhost:8080",       "http://localhost:8080/a2a"),
        ("http://localhost:8080/",      "http://localhost:8080/a2a"),
        ("http://[::1]:8080",           "http://[::1]:8080/a2a"),
        ("http://[::1]:8080/",          "http://[::1]:8080/a2a"),
        ("https://example.com:9443",    "https://example.com:9443/a2a"),
        ("https://example.com/agents",  "https://example.com/agents/a2a"),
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
def test_emitted_card_invoke_url_for_various_base_urls(
    base_url: str, expected_invoke: str
) -> None:
    agent = GjallarAgent(name="Test")
    card = agent.get_card(base_url)
    assert card["endpoints"]["invoke"] == expected_invoke


# --- agent-as-app packaging: card carries Action scopes ---------------------


def test_card_carries_action_scopes():
    from gjallar.capabilities import Action

    agent = build_agent(
        name="Bella", handler=lambda m: "ok",
        capabilities=[Action(id="book", scopes=("calendar:write",))],
    )
    cap = agent.get_card("https://x.com")["capabilities"][0]
    assert cap["scopes"] == ["calendar:write"]
    assert "price" not in cap  # pricing removed — never emitted on the card


def test_spec_only_agent_card_unchanged():
    from gjallar.capabilities import Action

    plain = build_agent(name="B", capabilities=["menu"], handler=lambda m: "ok").get_card("https://x.com")
    spec_only = build_agent(
        name="B", handler=lambda m: "ok",
        capabilities=[Action(id="menu")],
    ).get_card("https://x.com")
    assert json.dumps(spec_only, sort_keys=True) == json.dumps(plain, sort_keys=True)
