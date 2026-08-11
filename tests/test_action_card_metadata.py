"""An Action must be able to carry card metadata, not just a probe.

Attaching a probe used to force a downgrade: the dict form emits
{id, name, description} onto the card, but Action emitted only {id, name}.
Capability descriptions feed the card embedding that drives semantic
discovery, so declaring a probe made an agent measurably harder to find —
a false choice between "verifiable" and "discoverable".
"""

from __future__ import annotations

from gjallar.capabilities import Action, Probe, normalize_capabilities


def test_action_description_reaches_the_card():
    card, registry = normalize_capabilities([
        Action(
            id="payment_reminder",
            description="Generate professional payment reminder emails",
            behavior="Drafts an overdue-invoice reminder",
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



def test_behavior_never_leaks_onto_the_card():
    """behavior is builder-local verification metadata, not wire data."""
    card, _ = normalize_capabilities([
        Action(id="x", description="d", behavior="INTERNAL ONLY")
    ])

    assert "behavior" not in card[0]
