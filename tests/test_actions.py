"""Action + scopes packaging primitive (agent-as-app increment 1).

Pricing was intentionally removed: agents prove usage first; a settlement layer
is a separate, later increment. These tests also guard that no ``price`` key
leaks back onto the card.
"""

from __future__ import annotations

from gjallar.capabilities import (
    Action,
    CapabilityState,
    Probe,
    normalize_capabilities,
)

# --- Task 1: Action ----------------------------------------------------------


def test_action_is_capabilityspec_compatible():
    a = Action(
        id="book",
        behavior="book a table",
        probe=Probe(example_input="book for 2", expect=Probe.contains("confirm")),
        scopes=("calendar:write",),
    )
    assert a.probe.expect.check("confirmed")[0] is True
    assert a.state == CapabilityState.NOT_STARTED
    assert a.scopes == ("calendar:write",)


def test_action_without_probe_is_unverifiable():
    assert Action(id="x").state == CapabilityState.UNVERIFIABLE


def test_action_has_no_price_attribute():
    # Pricing is removed — Action must not carry a price field.
    assert not hasattr(Action(id="x"), "price")


# --- Task 2: normalize emits scopes onto the card ----------------------------


def test_action_emits_scopes_into_card_and_registry():
    card, registry = normalize_capabilities([
        Action(
            id="book", behavior="book a table",
            probe=Probe(example_input="book", expect=Probe.contains("ok")),
            scopes=("calendar:write",),
        ),
        "menu",  # plain capability: no scopes
    ])
    book = next(c for c in card if c["id"] == "book")
    assert book["scopes"] == ["calendar:write"]
    assert "behavior" not in book and "probe" not in book
    assert "price" not in book  # pricing removed — never on the card

    menu = next(c for c in card if c["id"] == "menu")
    assert "scopes" not in menu

    assert "book" in registry and registry["book"].probe is not None


def test_action_without_scopes_emits_clean_card_entry():
    card, _ = normalize_capabilities([
        Action(id="menu", behavior="b",
               probe=Probe(example_input="x", expect=Probe.contains("ok"))),
    ])
    assert card == [{"id": "menu", "name": "Menu"}]  # no empty scopes/price keys
