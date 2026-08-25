"""An Action must be able to carry card metadata, not just a probe.

Attaching a probe used to force a downgrade: the dict form emits
{id, name, description} onto the card, but Action emitted only {id, name}.
Capability descriptions feed the card embedding that drives semantic
discovery, so declaring a probe made an agent measurably harder to find —
a false choice between "verifiable" and "discoverable".

``tags`` was the same bug one field over, found later: the wire model and
the server schema both declared it, but ``normalize_capabilities`` never
copied it in ANY branch, so ``Capability(tags=[...])`` and
``{"id": ..., "tags": [...]}`` both silently lost them. The registry embeds
each capability as "name. description. tags", so a third of the available
signal was unreachable from the SDK.
"""

from __future__ import annotations

from gjallar.capabilities import Action, Probe, normalize_capabilities


def test_action_description_reaches_the_card():
    card, registry = normalize_capabilities([
        Action(
            id="payment_reminder",
            description="Generate professional payment reminder emails",
            probe=Probe(example_input="remind about invoice 204",
                        expect=Probe.contains("invoice")),
        )
    ])

    assert card == [{
        "id": "payment_reminder",
        "name": "Payment Reminder",
        "description": "Generate professional payment reminder emails",
    }]
    assert "payment_reminder" in registry



def test_action_without_description_is_unchanged():
    card, _ = normalize_capabilities([Action(id="menu")])

    assert card == [{"id": "menu", "name": "Menu"}]



def test_action_card_matches_the_equivalent_dict_form():
    """Switching a dict capability to an Action must not alter the wire card."""
    as_dict, _ = normalize_capabilities([
        {"id": "demand_letter", "name": "Demand Letter", "description": "Formal demands"}
    ])
    as_action, _ = normalize_capabilities([
        Action(id="demand_letter", description="Formal demands",
               probe=Probe(example_input="x", expect=Probe.contains("y")))
    ])

    assert as_action == as_dict



def test_capability_spec_description_also_reaches_the_card():
    from gjallar.capabilities import CapabilitySpec

    card, _ = normalize_capabilities([
        CapabilitySpec(id="dispute_resolution", description="Handles disputes")
    ])

    assert card[0]["description"] == "Handles disputes"



def test_probe_never_leaks_onto_the_card():
    """The probe is builder-local verification metadata, not wire data.

    Was ``test_behavior_never_leaks_onto_the_card`` until 0.10, when the
    ``behavior`` field was removed: it restated in English what the probe
    already asserts, reached nothing, and nothing checked the two agreed.
    The probe is now the only builder-local field left to guard.
    """
    card, registry = normalize_capabilities([
        Action(id="x", description="d",
               probe=Probe(example_input="in", expect=Probe.contains("out")))
    ])

    assert "probe" not in card[0]
    assert card[0] == {"id": "x", "name": "X", "description": "d"}
    assert registry["x"].probe is not None


# ---------------------------------------------------------------------------
# tags — the second field that feeds the capability embedding
# ---------------------------------------------------------------------------


def _embed_text(cap: dict) -> str:
    """Mirror of gjallar-api ``card_service._per_capability_text``.

    Duplicated rather than imported because the API is a separate repo with
    no dependency edge to here. If that function changes, this must too —
    it is the whole reason ``tags`` has to reach the card.
    """
    parts = []
    name = cap.get("name") or cap.get("id", "")
    if name:
        parts.append(name)
    if cap.get("description"):
        parts.append(cap["description"])
    if cap.get("tags"):
        parts.append(", ".join(cap["tags"]))
    return ". ".join(parts) if parts else cap.get("id", "")


def test_action_tags_reach_the_card():
    card, _ = normalize_capabilities([
        Action(
            id="reservations",
            description="Book, change or cancel a table.",
            tags=("restaurant", "booking"),
            probe=Probe(example_input="book for 2", expect=Probe.contains("confirm")),
        )
    ])
    assert card == [{
        "id": "reservations",
        "name": "Reservations",
        "description": "Book, change or cancel a table.",
        "tags": ["restaurant", "booking"],
    }]


def test_tags_reach_the_card_from_every_input_form():
    """All five accepted forms must agree. The dict and wire-Capability
    branches dropped tags until 0.10 while Action had no tags field at all."""
    from gjallar.capabilities import CapabilitySpec
    from gjallar.models import Capability

    forms = [
        Action(id="x", description="d", tags=("a", "b")),
        CapabilitySpec(id="x", description="d", tags=("a", "b")),
        Capability(id="x", description="d", tags=["a", "b"]),
        {"id": "x", "description": "d", "tags": ["a", "b"]},
    ]
    for form in forms:
        card, _ = normalize_capabilities([form])
        assert card[0].get("tags") == ["a", "b"], f"{type(form).__name__} lost tags"
        assert card[0].get("description") == "d", f"{type(form).__name__} lost description"


def test_tags_are_omitted_when_absent():
    """No empty ``tags: []`` noise on the card for the common case."""
    card, _ = normalize_capabilities([Action(id="x", description="d")])
    assert card == [{"id": "x", "name": "X", "description": "d"}]


def test_tags_change_what_the_registry_embeds():
    """The point of the fix, stated as the behaviour the network sees."""
    bare, _ = normalize_capabilities(["reservations"])
    rich, _ = normalize_capabilities([
        Action(id="reservations", description="Book, change or cancel a table.",
               tags=("restaurant", "omakase"))
    ])
    assert _embed_text(bare[0]) == "Reservations"
    assert _embed_text(rich[0]) == (
        "Reservations. Book, change or cancel a table.. restaurant, omakase"
    )
