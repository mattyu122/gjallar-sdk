"""``Need.proposal``: the action a confirm asks approval for.

Optional, confirm-only, validated by :mod:`gjallar.consent`, and absent from
the wire when unset, so every existing need serialises byte for byte as it
did before consent receipts existed.
"""

from __future__ import annotations

import json

import pytest

from gjallar import consent
from gjallar.needs import Need, NeedInputValidationError

BOOK_PROPOSAL = {
    "v": 1,
    "action": "pay",
    "tool": "book_hotel",
    "params": {"hotel_id": "h_123", "check_in": "2026-10-07", "nights": 2},
    "amount": {"minor": 90000, "currency": "HKD"},
    "counterparty": "Hotel A",
    "reversible": False,
}
BOOK_FIELD = consent.consent_field(consent.proposal_act(BOOK_PROPOSAL))


def test_a_need_without_a_proposal_serialises_exactly_as_before():
    need = Need("book", "Book it?", kind="confirm", options=("Yes", "No"))
    assert need.as_dict() == {
        "field": "book",
        "question": "Book it?",
        "kind": "confirm",
        "options": ["Yes", "No"],
        "required": True,
        "allow_free_text": True,
    }
    assert list(need.as_dict()) == [
        "field",
        "question",
        "kind",
        "options",
        "required",
        "allow_free_text",
    ]


def test_a_need_with_a_proposal_carries_it_last():
    need = Need(
        BOOK_FIELD,
        "Approve?",
        kind="confirm",
        options=("Approve", "Decline"),
        allow_free_text=False,
        proposal=BOOK_PROPOSAL,
    )
    data = need.as_dict()
    assert list(data)[-1] == "proposal"
    assert data["proposal"] == BOOK_PROPOSAL


def test_a_need_keeps_its_own_copy_of_the_proposal():
    proposal = json.loads(json.dumps(BOOK_PROPOSAL))
    need = Need(BOOK_FIELD, "Approve?", kind="confirm", options=("A", "D"), proposal=proposal)
    proposal["params"]["nights"] = 9
    need.as_dict()["proposal"]["params"]["nights"] = 7
    assert need.as_dict()["proposal"] == BOOK_PROPOSAL


def test_a_need_with_a_proposal_is_hashable():
    need = Need(BOOK_FIELD, "Approve?", kind="confirm", options=("A", "D"), proposal=BOOK_PROPOSAL)
    assert hash(need) == hash(need)


@pytest.mark.parametrize("kind, options", [("value", ()), ("choice", ("A", "D"))])
def test_only_a_confirm_carries_a_proposal(kind, options):
    with pytest.raises(NeedInputValidationError) as caught:
        Need(BOOK_FIELD, "Approve?", kind=kind, options=options, proposal=BOOK_PROPOSAL)
    assert (caught.value.parameter, caught.value.issue) == ("proposal", "confirm_required")


def test_a_proposal_must_be_valid():
    invalid = dict(BOOK_PROPOSAL, v=2)
    with pytest.raises(NeedInputValidationError) as caught:
        Need(BOOK_FIELD, "Approve?", kind="confirm", options=("A", "D"), proposal=invalid)
    assert (caught.value.parameter, caught.value.issue) == ("proposal", "invalid_value")


def test_the_field_must_be_the_one_derived_from_the_proposal():
    with pytest.raises(NeedInputValidationError) as caught:
        Need("consent_x", "Approve?", kind="confirm", options=("A", "D"), proposal=BOOK_PROPOSAL)
    assert (caught.value.parameter, caught.value.issue) == ("proposal", "field_mismatch")
