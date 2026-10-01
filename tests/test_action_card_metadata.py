"""Every declared capability must carry its card metadata onto the wire.

``description`` and ``tags`` are the entire semantic signal a capability
carries: the registry embeds each one as "name. description. tags" and matches
a customer's plain-language question against that. A field dropped here is not
cosmetic — it is an agent that goes unfound for requests it could have served.

Both fields have been silently dropped before. ``description`` vanished
whenever an Action was used instead of a dict; ``tags`` was declared by the
wire model AND the server schema but copied by no branch at all until 0.19.0.
Hence a test per input form.
"""

from __future__ import annotations

import pytest

from gjallar.capabilities import Action, CapabilitySpec, normalize_capabilities


def test_action_description_reaches_the_card():
    card = normalize_capabilities(
        [
            Action(
                id="payment_reminder",
                description="Generate professional payment reminder emails",
            )
        ]
    )

    assert card == [
        {
            "id": "payment_reminder",
            "name": "Payment Reminder",
            "description": "Generate professional payment reminder emails",
        }
    ]


def test_action_without_description_is_unchanged():
    card = normalize_capabilities([Action(id="menu")])

    assert card == [{"id": "menu", "name": "Menu"}]


def test_action_card_matches_the_equivalent_dict_form():
    """Switching a dict capability to an Action must not alter the wire card."""
    as_dict = normalize_capabilities(
        [{"id": "demand_letter", "name": "Demand Letter", "description": "Formal demands"}]
    )
    as_action = normalize_capabilities([Action(id="demand_letter", description="Formal demands")])

    assert as_action == as_dict


def test_capability_spec_description_also_reaches_the_card():
    card = normalize_capabilities(
        [CapabilitySpec(id="dispute_resolution", description="Handles disputes")]
    )

    assert card[0]["description"] == "Handles disputes"


def test_card_carries_only_wire_fields():
    """The card is a strict subset of the server's GjallarCapability (Seam B).

    Guarded the ``behavior`` field until 0.10 and the ``probe`` field until
    0.20.0; both were builder-local and both are now gone from the SDK
    entirely. The assertion survives them as a shape lock: whatever gets added
    to a declaration next must not arrive on the wire by accident.
    """
    card = normalize_capabilities([Action(id="x", description="d")])

    assert card[0] == {"id": "x", "name": "X", "description": "d"}
    assert "probe" not in card[0]
    assert "behavior" not in card[0]


def test_normalize_mixes_str_dict_and_spec():
    """All three shorthand forms compose in one list.

    Moved here from ``test_capability_probes.py`` when that file went with the
    probe runner; the mixed-input case it covered is not probe-specific.
    """
    card = normalize_capabilities(
        [
            "menu",
            {"id": "hours", "name": "Hours"},
            CapabilitySpec(id="reservations"),
        ]
    )
    assert card == [
        {"id": "menu", "name": "Menu"},
        {"id": "hours", "name": "Hours"},
        {"id": "reservations", "name": "Reservations"},
    ]


def test_normalize_rejects_a_capability_with_no_id():
    with pytest.raises(ValueError):
        normalize_capabilities([{"name": "no id"}])


def test_normalize_rejects_an_unsupported_type():
    with pytest.raises(TypeError):
        normalize_capabilities([42])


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
    card = normalize_capabilities(
        [
            Action(
                id="reservations",
                description="Book, change or cancel a table.",
                tags=("restaurant", "booking"),
            )
        ]
    )
    assert card == [
        {
            "id": "reservations",
            "name": "Reservations",
            "description": "Book, change or cancel a table.",
            "tags": ["restaurant", "booking"],
        }
    ]


def test_tags_reach_the_card_from_every_input_form():
    """All five accepted forms must agree. The dict and wire-Capability
    branches dropped tags until 0.10 while Action had no tags field at all."""
    from gjallar.models import Capability

    forms = [
        Action(id="x", description="d", tags=("a", "b")),
        CapabilitySpec(id="x", description="d", tags=("a", "b")),
        Capability(id="x", description="d", tags=["a", "b"]),
        {"id": "x", "description": "d", "tags": ["a", "b"]},
    ]
    for form in forms:
        card = normalize_capabilities([form])
        assert card[0].get("tags") == ["a", "b"], f"{type(form).__name__} lost tags"
        assert card[0].get("description") == "d", f"{type(form).__name__} lost description"


def test_tags_are_omitted_when_absent():
    """No empty ``tags: []`` noise on the card for the common case."""
    card = normalize_capabilities([Action(id="x", description="d")])
    assert card == [{"id": "x", "name": "X", "description": "d"}]


def test_tags_change_what_the_registry_embeds():
    """The point of the fix, stated as the behaviour the network sees."""
    bare = normalize_capabilities(["reservations"])
    rich = normalize_capabilities(
        [
            Action(
                id="reservations",
                description="Book, change or cancel a table.",
                tags=("restaurant", "omakase"),
            )
        ]
    )
    assert _embed_text(bare[0]) == "Reservations"
    assert _embed_text(rich[0]) == (
        "Reservations. Book, change or cancel a table.. restaurant, omakase"
    )


# --- tags are a list of strings (0.31.0) ------------------------------------
#
# ``list(c["tags"])`` turned ``"abc"`` into three one-letter tags and let
# ``[2024, True]`` through. The registry builds each capability's embedding
# text with ``", ".join(tags)``, and one non-string raises TypeError there,
# which silently dropped every per-capability embedding for the agent. The npm
# SDK applies the same rule.


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        (["a", "b"], ["a", "b"]),
        ([2024, True, "deals", None, 3.5, ["x"], {"y": 1}], ["deals"]),
        (["", "deals"], ["", "deals"]),  # blank strings kept, as before
        ([""], [""]),
        ([2024, True], None),  # nothing left: no tags key, as when absent
        ("abc", None),
        (5, None),
        ({"a": 1}, None),
        (None, None),
    ],
)
def test_a_dict_capabilitys_tags_keep_only_its_string_members(tags, expected):
    [cap] = normalize_capabilities([{"id": "x", "tags": tags}])

    assert cap.get("tags") == expected


@pytest.mark.parametrize("form", [Action, CapabilitySpec])
def test_a_declared_capabilitys_tags_keep_only_strings_too(form):
    mixed = normalize_capabilities([form(id="x", tags=("a", 5, "b"))])
    text = normalize_capabilities([form(id="x", tags="abc")])

    assert mixed[0]["tags"] == ["a", "b"]
    assert "tags" not in text[0]


def test_the_gjallar_card_carries_only_string_tags():
    """gjallar.json changes here too: it serves what the normalizer returns."""
    from gjallar import build_agent

    agent = build_agent(
        name="Bella",
        capabilities=[{"id": "menu", "tags": "abc"}, {"id": "book", "tags": [2024, "table"]}],
        handler=lambda m: "ok",
    )

    assert agent.get_card("https://b.example")["capabilities"] == [
        {"id": "menu", "name": "Menu"},
        {"id": "book", "name": "Book", "tags": ["table"]},
    ]
