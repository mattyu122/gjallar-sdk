"""Consent receipts: the proposal rules, its hash, the receipt check, redeem.

Pinned to the shared vector in ``tests/vectors/consent_receipt.json``, which
the TypeScript SDK reads too and whose ``act`` and canonical string the api
pins literally. A byte that moves here moves in three places.
"""

from __future__ import annotations

import base64
import contextlib
import copy
import json
import pathlib

import httpx
import pytest

from gjallar import consent
from gjallar.signing import jcs_canonical

VEC = json.loads((pathlib.Path(__file__).parent / "vectors" / "consent_receipt.json").read_text())
ISSUER_DID = VEC["claims"]["iss"]
AGENT_DID = VEC["claims"]["aud"]
TASK_ID = VEC["claims"]["taskId"]
NOW = VEC["verify_at"]


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _issuer():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(VEC["issuer_seed_hex"]))


def _public_key() -> bytes:
    return base64.urlsafe_b64decode(VEC["issuer_public_key_b64url"] + "=")


def _sign(claims: dict, key=None) -> str:
    body = jcs_canonical(claims)
    return _b64url(body) + "." + _b64url((key or _issuer()).sign(body))


def _verify(consent_meta, **overrides):
    kwargs = {
        "issuer_key": _public_key(),
        "issuer_did": ISSUER_DID,
        "agent_did": AGENT_DID,
        "task_id": TASK_ID,
        "now": NOW,
        **overrides,
    }
    return consent.verify_receipt(consent_meta, **kwargs)


def _meta(receipt: str | None = None, proposal: dict | None = None) -> dict:
    return {
        "receipt": VEC["receipt"] if receipt is None else receipt,
        "proposal": copy.deepcopy(VEC["proposal"] if proposal is None else proposal),
    }


def _rejected(consent_meta, reason: str, **overrides) -> None:
    with pytest.raises(consent.ReceiptRejected) as caught:
        _verify(consent_meta, **overrides)
    assert caught.value.reason == reason


# --- the shared vector -------------------------------------------------------


def test_the_canonical_form_is_the_vectors_string():
    assert consent.canonical(VEC["proposal"]) == VEC["proposal_canonical"].encode("ascii")


def test_act_is_the_sha256_of_the_canonical_form():
    assert consent.proposal_act(VEC["proposal"]) == VEC["act"]


def test_the_consent_field_is_the_first_24_hex_characters_of_act():
    assert consent.consent_field(VEC["act"]) == VEC["field"]


def test_the_vector_proposal_is_valid():
    consent.validate_proposal(VEC["proposal"])


def test_the_vector_receipt_verifies_with_the_vector_key():
    receipt = _verify(_meta())
    assert receipt.compact == VEC["receipt"]
    assert receipt.act == VEC["act"]
    assert receipt.tool == "book_hotel"
    assert receipt.jti == VEC["claims"]["jti"]
    assert receipt.rdm == VEC["claims"]["rdm"]


def test_the_vector_receipt_carries_exactly_the_vector_claims():
    claims_part = VEC["receipt"].split(".")[0]
    decoded = base64.urlsafe_b64decode(claims_part + "=" * (-len(claims_part) % 4))
    assert decoded == jcs_canonical(VEC["claims"])


# --- receipts that must not verify ---------------------------------------------


def test_tampered_claims_are_rejected():
    claims_part, signature = VEC["receipt"].split(".")
    tampered = dict(VEC["claims"], exp=VEC["claims"]["exp"] + 3600)
    receipt = _b64url(jcs_canonical(tampered)) + "." + signature
    _rejected(_meta(receipt), "bad_signature")


def test_a_receipt_signed_by_another_key_is_rejected():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    _rejected(_meta(_sign(VEC["claims"], Ed25519PrivateKey.generate())), "bad_signature")


def test_a_receipt_signed_by_any_trusted_key_verifies():
    """During a rotation Gjallar's did.json lists the old key and the new."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    rotated = Ed25519PrivateKey.generate()
    receipt = _sign(VEC["claims"], rotated)
    rotated_public = rotated.public_key().public_bytes_raw()
    assert _verify(_meta(receipt), issuer_keys=[rotated_public]).jti == VEC["claims"]["jti"]
    assert _verify(_meta(), issuer_key=None, issuer_keys=[rotated_public, _public_key()])
    _rejected(_meta(receipt), "bad_signature")


def test_a_receipt_with_no_trusted_key_is_rejected():
    _rejected(_meta(), "bad_issuer_key", issuer_key=None)


def test_the_wrong_audience_is_rejected():
    _rejected(_meta(), "wrong_aud", agent_did="did:web:other.example.com")


def test_an_agent_without_a_did_accepts_no_receipt():
    _rejected(_meta(), "wrong_aud", agent_did="")


def test_the_wrong_task_is_rejected():
    _rejected(_meta(), "wrong_task", task_id="task-other")


def test_an_expired_receipt_is_rejected():
    _rejected(_meta(), "expired", now=VEC["claims"]["exp"])


def test_a_receipt_from_the_future_is_rejected():
    _rejected(_meta(), "not_yet_valid", now=VEC["claims"]["iat"] - 61)


def test_a_minute_of_clock_skew_is_tolerated():
    assert _verify(_meta(), now=VEC["claims"]["iat"] - 60).jti == VEC["claims"]["jti"]


def test_the_wrong_issuer_is_rejected():
    _rejected(_meta(), "wrong_iss", issuer_did="did:web:evil.example.com")


def test_a_proposal_other_than_the_approved_one_is_rejected():
    changed = dict(copy.deepcopy(VEC["proposal"]), reversible=True)
    _rejected(_meta(proposal=changed), "act_mismatch")


def test_a_receipt_for_another_tool_is_rejected():
    claims = dict(VEC["claims"], tool="cancel_hotel")
    _rejected(_meta(_sign(claims)), "tool_mismatch")


def test_an_invalid_proposal_is_rejected():
    invalid = dict(copy.deepcopy(VEC["proposal"]), v=2)
    _rejected(_meta(proposal=invalid), "proposal_invalid")


def test_the_wrong_type_is_rejected():
    _rejected(_meta(_sign(dict(VEC["claims"], typ="gjallar-consent/v2"))), "wrong_typ")


@pytest.mark.parametrize("claim", ["iat", "exp"])
@pytest.mark.parametrize("value", ["1791000000", 1791000000.0, True, None])
def test_times_must_be_integers(claim, value):
    _rejected(_meta(_sign(dict(VEC["claims"], **{claim: value}))), "bad_times")


@pytest.mark.parametrize("claim", ["jti", "rdm"])
@pytest.mark.parametrize("value", ["", 5, None])
def test_the_string_claims_must_be_non_empty_strings(claim, value):
    _rejected(_meta(_sign(dict(VEC["claims"], **{claim: value}))), f"missing_{claim}")


@pytest.mark.parametrize(
    "receipt",
    [
        "no-dot-at-all",
        "a.b.c",
        ".sig",
        "claims.",
        "not base64!." + VEC["receipt"].split(".")[1],
        "QQ=.QQ",
        "A." + VEC["receipt"].split(".")[1],
    ],
    ids=["no-dot", "two-dots", "empty-claims", "empty-sig", "bad-alphabet", "padded", "bad-length"],
)
def test_a_malformed_receipt_is_rejected(receipt):
    _rejected(_meta(receipt), "malformed")


def test_claims_that_are_not_an_object_are_rejected():
    body = b"[1, 2]"
    receipt = _b64url(body) + "." + _b64url(_issuer().sign(body))
    _rejected(_meta(receipt), "claims_unreadable")


@pytest.mark.parametrize(
    "consent_meta, reason",
    [
        (None, "consent_not_an_object"),
        ("receipt", "consent_not_an_object"),
        ({"proposal": {}}, "receipt_missing"),
        ({"receipt": 5, "proposal": {}}, "receipt_missing"),
    ],
)
def test_a_consent_block_without_a_receipt_is_rejected(consent_meta, reason):
    _rejected(consent_meta, reason)


def test_a_missing_proposal_is_rejected():
    _rejected({"receipt": VEC["receipt"]}, "proposal_invalid")


# --- proposal rules ---------------------------------------------------------


def _proposal(**changes) -> dict:
    base = {
        "v": 1,
        "action": "pay",
        "tool": "book_hotel",
        "params": {"hotel_id": "h_123", "nights": 2},
        "amount": {"minor": 90000, "currency": "HKD"},
        "counterparty": "Hotel A",
        "reversible": False,
    }
    for key, value in changes.items():
        if value is _DROP:
            base.pop(key)
        else:
            base[key] = value
    return base


_DROP = object()


def _refused(proposal) -> str:
    with pytest.raises(consent.ProposalError) as caught:
        consent.validate_proposal(proposal)
    return caught.value.reason


def test_a_minimal_proposal_is_valid():
    consent.validate_proposal(_proposal(amount=_DROP, counterparty=_DROP))


@pytest.mark.parametrize("value", [1.5, 2.0, float("nan"), float("inf")])
def test_floats_are_refused_in_params(value):
    assert "float" in _refused(_proposal(params={"nights": value}))


def test_floats_are_refused_inside_lists():
    assert "float" in _refused(_proposal(params={"prices": [1, 2.5]}))


def test_a_float_amount_is_refused():
    assert _refused(_proposal(amount={"minor": 900.0, "currency": "HKD"})).startswith(
        "amount.minor"
    )


@pytest.mark.parametrize(
    "value",
    [[{"a": 1}], [[1, 2]], {"nested": "object"}, ("a", "b"), b"bytes", {1, 2}],
    ids=["object-in-list", "list-in-list", "object", "tuple", "bytes", "set"],
)
def test_nested_and_unsupported_values_are_refused(value):
    assert _refused(_proposal(params={"x": value})).startswith("params.x")


@pytest.mark.parametrize(
    "key", ["1st", "_hidden", "check-in", "caf" + chr(0xE9), "a" * 33, "", "a b"]
)
def test_bad_param_keys_are_refused(key):
    assert _refused(_proposal(params={key: 1})).startswith("params:")


def test_a_32_character_key_is_allowed():
    consent.validate_proposal(_proposal(params={"a" * 32: 1}))


def test_non_string_param_keys_are_refused():
    assert _refused(_proposal(params={1: "x"})).startswith("params:")


def test_more_than_twelve_params_are_refused():
    consent.validate_proposal(_proposal(params={f"p{i}": i for i in range(12)}))
    assert "12" in _refused(_proposal(params={f"p{i}": i for i in range(13)}))


def test_strings_are_at_most_200_characters():
    consent.validate_proposal(_proposal(params={"note": "x" * 200}))
    assert "200" in _refused(_proposal(params={"note": "x" * 201}))


def test_lengths_count_code_points_not_bytes():
    consent.validate_proposal(_proposal(params={"note": chr(0x9673) * 200}))


def test_lists_hold_at_most_ten_items():
    consent.validate_proposal(_proposal(params={"tags": ["t"] * 10}))
    assert "10" in _refused(_proposal(params={"tags": ["t"] * 11}))


def test_list_items_follow_the_string_bound():
    assert "200" in _refused(_proposal(params={"tags": ["x" * 201]}))


INVISIBLE = "a string with a control or invisible character"
_INVISIBLE_CHARACTERS = {
    "bidi-override-U+202E": chr(0x202E),
    "zero-width-space-U+200B": chr(0x200B),
    "tag-U+E0041": chr(0xE0041),
    "newline": chr(0x0A),
    "nul": chr(0x00),
    "lone-high-surrogate": chr(0xD800),
    "lone-low-surrogate": chr(0xDFFF),
    "line-separator-U+2028": chr(0x2028),
    "paragraph-separator-U+2029": chr(0x2029),
    "byte-order-mark-U+FEFF": chr(0xFEFF),
}


@pytest.mark.parametrize(
    "char", list(_INVISIBLE_CHARACTERS.values()), ids=list(_INVISIBLE_CHARACTERS)
)
def test_a_param_string_with_a_control_or_invisible_character_is_refused(char):
    reason = _refused(_proposal(params={"note": "sea" + char + "view"}))
    assert reason == f"params.note: {INVISIBLE}"


@pytest.mark.parametrize(
    "char", list(_INVISIBLE_CHARACTERS.values()), ids=list(_INVISIBLE_CHARACTERS)
)
def test_a_list_item_with_a_control_or_invisible_character_is_refused(char):
    reason = _refused(_proposal(params={"tags": ["ok", "late" + char]}))
    assert reason == f"params.tags: {INVISIBLE}"


@pytest.mark.parametrize(
    "char", list(_INVISIBLE_CHARACTERS.values()), ids=list(_INVISIBLE_CHARACTERS)
)
def test_a_counterparty_with_a_control_or_invisible_character_is_refused(char):
    assert _refused(_proposal(counterparty="Hotel" + char + "A")) == f"counterparty: {INVISIBLE}"


def test_the_length_rule_is_checked_before_the_character_rule():
    hidden = chr(0x202E)
    assert _refused(_proposal(params={"note": hidden * 201})) == (
        "params.note: strings are at most 200 characters"
    )
    assert _refused(_proposal(params={"tags": [hidden * 201]})) == (
        "params.tags: strings are at most 200 characters"
    )
    assert _refused(_proposal(counterparty=hidden * 81)) == (
        "counterparty must be a string of 1 to 80 characters"
    )


def test_visible_text_in_any_script_is_allowed():
    emoji, cjk, nbsp = chr(0x1F600), chr(0x6D77) + chr(0x666F), chr(0xA0)
    consent.validate_proposal(
        _proposal(params={"note": emoji + " sea" + nbsp + "view " + cjk}, counterparty=cjk)
    )


def test_integers_are_bounded_to_the_safe_range():
    limit = 2**53 - 1
    consent.validate_proposal(_proposal(params={"big": limit, "small": -limit}))
    assert _refused(_proposal(params={"big": limit + 1})).startswith("params.big")
    assert _refused(_proposal(params={"small": -limit - 1})).startswith("params.small")


def test_scalar_values_of_every_allowed_type_pass():
    consent.validate_proposal(
        _proposal(params={"s": "", "i": 0, "t": True, "f": False, "n": None, "l": [1, "a", None]})
    )


def test_a_boolean_is_not_the_version_integer():
    assert _refused(_proposal(v=True)) == "v must be 1"


def test_the_version_must_be_one():
    assert _refused(_proposal(v=2)) == "v must be 1"


def test_a_boolean_is_not_an_amount():
    assert _refused(_proposal(amount={"minor": True, "currency": "HKD"})).startswith("amount.minor")


def test_an_integer_is_not_reversible():
    assert _refused(_proposal(reversible=1)).startswith("reversible")


@pytest.mark.parametrize("action", ["read", "PAY", "", None, "refund"])
def test_the_action_must_be_a_side_effect(action):
    assert _refused(_proposal(action=action)).startswith("action")


@pytest.mark.parametrize(
    "tool", ["", "1tool", "book hotel", "x" * 65, "b" + chr(0xF6) + "ok", None, "tool\n"]
)
def test_the_tool_name_is_bounded(tool):
    assert _refused(_proposal(tool=tool)).startswith("tool")


def test_a_64_character_tool_name_with_dots_and_dashes_is_allowed():
    consent.validate_proposal(_proposal(tool="a" + "b.c-d_" * 10 + "xyz"))


@pytest.mark.parametrize(
    "amount",
    [
        None,
        {"minor": -1, "currency": "HKD"},
        {"minor": 2**53, "currency": "HKD"},
        {"minor": 1, "currency": "hkd"},
        {"minor": 1, "currency": "HKDX"},
        {"minor": 1},
        {"minor": 1, "currency": "HKD", "decimals": 2},
        [1, "HKD"],
    ],
)
def test_the_amount_shape_is_exact(amount):
    assert _refused(_proposal(amount=amount)).startswith("amount")


@pytest.mark.parametrize("counterparty", [None, "", "x" * 81, 5])
def test_the_counterparty_is_a_bounded_string(counterparty):
    assert _refused(_proposal(counterparty=counterparty)).startswith("counterparty")


def test_unknown_keys_are_refused():
    assert _refused(_proposal(note="hi")) == "unknown keys are not allowed"


@pytest.mark.parametrize("key", ["v", "action", "tool", "params", "reversible"])
def test_required_keys_must_be_present(key):
    assert _refused(_proposal(**{key: _DROP})) == f"missing {key}"


def test_params_must_be_an_object():
    assert _refused(_proposal(params=["a"])).startswith("params")


def test_a_proposal_must_be_an_object():
    assert _refused(["v", 1]) == "the proposal must be an object"


def test_the_canonical_form_is_at_most_4096_bytes():
    # Each CJK character escapes to six ASCII bytes in the canonical form.
    wide = {f"p{i}": chr(0x4E00) * 100 for i in range(7)}
    assert len(consent.canonical(_proposal(params=wide))) > 4096
    assert "4096" in _refused(_proposal(params=wide))


def test_reasons_never_echo_a_value():
    reason = _refused(_proposal(params={"card": "4242 4242 4242 4242" + "x" * 200}))
    assert "4242" not in reason


# --- redeem ------------------------------------------------------------------


class _Recorder:
    """Stands in for ``httpx.stream``: records the call, answers ``response``."""

    def __init__(self, response=None, error: Exception | None = None):
        self.calls: list[dict] = []
        self._response = response
        self._error = error

    @contextlib.contextmanager
    def __call__(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        if self._error is not None:
            raise self._error
        yield self._response


class _Body:
    """A response whose body is read chunk by chunk, counting what was read."""

    def __init__(self, status_code: int, chunks):
        self.status_code = status_code
        self._chunks = chunks
        self.chunks_read = 0

    def iter_bytes(self):
        for chunk in self._chunks:
            self.chunks_read += 1
            yield chunk


def _response(status_code: int = 200, body=None, *, text: str | None = None) -> httpx.Response:
    request = httpx.Request("POST", VEC["claims"]["rdm"])
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=body, request=request)


def _receipt(rdm: str = VEC["claims"]["rdm"]) -> consent.ConsentReceipt:
    return consent.ConsentReceipt(
        compact=VEC["receipt"], act=VEC["act"], tool="book_hotel", jti="j-1", rdm=rdm
    )


@pytest.mark.parametrize(
    "status", ["redeemed", "already_redeemed", "revoked", "expired", "unknown"]
)
def test_redeem_returns_the_status_gjallar_answered(monkeypatch, status):
    post = _Recorder(_response(200, {"status": status}))
    monkeypatch.setattr(consent.httpx, "stream", post)
    assert consent.redeem(_receipt()) == status
    assert post.calls == [
        {
            "method": "POST",
            "url": VEC["claims"]["rdm"],
            "json": {"receipt": VEC["receipt"]},
            "timeout": 5.0,
            "follow_redirects": False,
        }
    ]


def test_redeem_waits_five_seconds_at_most():
    assert consent.REDEEM_TIMEOUT_S == 5.0


@pytest.mark.parametrize(
    "response",
    [
        _response(400, {"status": "invalid"}),
        _response(500, {"status": "redeemed"}),
        _response(200, text="<html>captive portal</html>"),
        _response(200, ["redeemed"]),
        _response(200, {"status": 1}),
    ],
    ids=["invalid", "server-error", "not-json", "not-an-object", "non-string-status"],
)
def test_redeem_without_a_readable_answer_is_unavailable(monkeypatch, response):
    monkeypatch.setattr(consent.httpx, "stream", _Recorder(response))
    assert consent.redeem(_receipt()) == consent.REDEEM_UNAVAILABLE


def test_a_redeem_body_nested_past_the_decoders_limit_is_unavailable(monkeypatch):
    """json.loads raises RecursionError, not ValueError, on deep nesting (on
    Python 3.11 at this depth; 3.12 parses it, and it has no status)."""
    deep = "[" * 2000 + "]" * 2000
    monkeypatch.setattr(consent.httpx, "stream", _Recorder(_response(200, text=deep)))
    assert consent.redeem(_receipt()) == consent.REDEEM_UNAVAILABLE


def _body_of(size: int) -> bytes:
    head = b'{"status":"redeemed","pad":"'
    return head + b"x" * (size - len(head) - 2) + b'"}'


def test_a_redeem_body_of_exactly_4096_bytes_is_read(monkeypatch):
    body = _body_of(4096)
    assert len(body) == 4096
    monkeypatch.setattr(consent.httpx, "stream", _Recorder(_Body(200, [body])))
    assert consent.redeem(_receipt()) == "redeemed"


def test_a_redeem_body_over_4096_bytes_is_unavailable(monkeypatch, caplog):
    monkeypatch.setattr(consent.httpx, "stream", _Recorder(_Body(200, [_body_of(4097)])))
    with caplog.at_level("WARNING", logger="gjallar.consent"):
        assert consent.redeem(_receipt()) == consent.REDEEM_UNAVAILABLE
    assert [r.getMessage() for r in caplog.records] == [
        "consent redeem answered a body over 4096 bytes"
    ]


def test_redeem_stops_reading_once_the_body_passes_4096_bytes(monkeypatch):
    def endless():
        while True:
            yield b"x" * 1024

    response = _Body(200, endless())
    monkeypatch.setattr(consent.httpx, "stream", _Recorder(response))
    assert consent.redeem(_receipt()) == consent.REDEEM_UNAVAILABLE
    assert response.chunks_read == 5


def test_a_non_200_body_is_never_read(monkeypatch):
    response = _Body(500, [b'{"status":"redeemed"}'])
    monkeypatch.setattr(consent.httpx, "stream", _Recorder(response))
    assert consent.redeem(_receipt()) == consent.REDEEM_UNAVAILABLE
    assert response.chunks_read == 0


@pytest.mark.parametrize(
    "error", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), RuntimeError("boom")]
)
def test_a_redeem_that_fails_on_the_network_is_unavailable(monkeypatch, error):
    monkeypatch.setattr(consent.httpx, "stream", _Recorder(error=error))
    assert consent.redeem(_receipt()) == consent.REDEEM_UNAVAILABLE


@pytest.mark.parametrize(
    "rdm",
    [
        "http://api.gjallarai.com/api/v1/consent/redeem",
        "ftp://api.gjallarai.com/redeem",
        "https:///no-host",
        "not a url",
        "http://10.0.0.1/redeem",
    ],
)
def test_redeem_refuses_anything_but_https_off_loopback(monkeypatch, rdm):
    post = _Recorder(_response(200, {"status": "redeemed"}))
    monkeypatch.setattr(consent.httpx, "stream", post)
    assert consent.redeem(_receipt(rdm)) == consent.REDEEM_UNAVAILABLE
    assert post.calls == []


@pytest.mark.parametrize(
    "rdm",
    [
        "http://localhost:8000/api/v1/consent/redeem",
        "http://127.0.0.1:8000/api/v1/consent/redeem",
        "http://[::1]:8000/api/v1/consent/redeem",
    ],
)
def test_redeem_allows_plain_http_on_a_loopback_host(monkeypatch, rdm):
    monkeypatch.setattr(consent.httpx, "stream", _Recorder(_response(200, {"status": "redeemed"})))
    assert consent.redeem(_receipt(rdm)) == "redeemed"
