"""Action + scopes packaging primitive (agent-as-app increment 1).

Pricing was intentionally removed: a settlement layer is a separate, later
increment. These tests guard that no ``price`` key leaks back onto the card.

``probe`` was removed in 0.20.0 for a different reason — it was verification
theatre, an exam the operator wrote and marked themselves — so these tests also
guard that no ``probe`` key comes back onto the card either.
"""

from __future__ import annotations

from gjallar.capabilities import Action, normalize_capabilities

# --- Task 1: Action ----------------------------------------------------------


def test_action_carries_card_copy_and_scopes():
    a = Action(
        id="book",
        description="Book a table and confirm it back.",
        tags=("booking", "table"),
        scopes=("calendar:write",),
    )
    assert a.id == "book"
    assert a.description == "Book a table and confirm it back."
    assert a.tags == ("booking", "table")
    assert a.scopes == ("calendar:write",)


def test_action_has_no_price_or_probe_attribute():
    # Pricing is removed; probes are removed. Neither may return as a field.
    a = Action(id="x")
    assert not hasattr(a, "price")
    assert not hasattr(a, "probe")
    assert not hasattr(a, "state")


# --- Task 2: normalize emits scopes onto the card ----------------------------


def test_action_emits_scopes_into_card():
    card = normalize_capabilities(
        [
            Action(id="book", scopes=("calendar:write",)),
            "menu",  # plain capability: no scopes
        ]
    )
    book = next(c for c in card if c["id"] == "book")
    assert book["scopes"] == ["calendar:write"]
    assert "probe" not in book
    assert "price" not in book  # pricing removed — never on the card

    menu = next(c for c in card if c["id"] == "menu")
    assert "scopes" not in menu


def test_action_without_scopes_emits_clean_card_entry():
    card = normalize_capabilities([Action(id="menu")])
    assert card == [{"id": "menu", "name": "Menu"}]  # no empty scopes/price keys
