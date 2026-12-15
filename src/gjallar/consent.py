"""Consent receipts: an action the customer approved, signed by Gjallar.

A guarded tool (:mod:`gjallar.guard`) that acts on the customer's behalf
describes the call it is about to make as a *proposal* and attaches it to a
``confirm`` need. Gjallar shows the customer a card built from the proposal,
never from the agent's own wording. When the customer approves that exact
proposal, Gjallar sends a single-use *receipt* on the next send: Ed25519-signed
claims binding this agent, this task, the proposal's hash and a short expiry.
The tool runs only after the receipt is redeemed with Gjallar, once.

This module holds the parts that must agree byte for byte with gjallar-api and
the TypeScript SDK: the proposal rules, the proposal's canonical form and
hash, the receipt check, and the redeem call. The shared test vector is
``tests/vectors/consent_receipt.json``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import json
import logging
import re
import time
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx

from gjallar.signing import _HAS_CRYPTO, Ed25519PublicKey, InvalidSignature, jcs_canonical

logger = logging.getLogger(__name__)

ACTIONS = ("write", "pay", "send", "delete")
MAX_PARAMS = 12
MAX_STRING_CHARS = 200
MAX_LIST_ITEMS = 10
MAX_COUNTERPARTY_CHARS = 80
MAX_PROPOSAL_BYTES = 4096
MAX_SAFE_INTEGER = 2**53 - 1
RECEIPT_TYPE = "gjallar-consent/v1"
CLOCK_SKEW_S = 60
REDEEM_TIMEOUT_S = 5.0
# Gjallar's answer is a few dozen bytes; anything past this is not one.
MAX_REDEEM_BODY_BYTES = 4096
# What redeem() returns when it got no status it can read from Gjallar.
REDEEM_UNAVAILABLE = "unavailable"
# Every status redeem() can name; anything else came from a body we do not
# control and is never logged as it came.
REDEEM_STATUSES = (
    "redeemed",
    "already_redeemed",
    "revoked",
    "expired",
    "unknown",
    "invalid",
    REDEEM_UNAVAILABLE,
)

TOOL_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")
PARAM_KEY_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")
_CURRENCY_RE = re.compile(r"[A-Z]{3}")
_B64URL_RE = re.compile(r"[A-Za-z0-9_-]+")
_REQUIRED_KEYS = ("v", "action", "tool", "params", "reversible")
_ALLOWED_KEYS = frozenset({*_REQUIRED_KEYS, "amount", "counterparty"})
_CLAIM_STRINGS = ("jti", "tool", "act", "rdm")
# Control, format (bidi overrides, zero-width, tags), surrogate and line or
# paragraph separator characters: nothing the customer could see on the card,
# so a proposal string carrying one could show one thing and mean another.
_INVISIBLE_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
INVISIBLE_CHARACTER = "a string with a control or invisible character"


class ProposalError(ValueError):
    """A proposal outside the rules. ``reason`` names the rule, never a value."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class ReceiptRejected(ValueError):
    """A receipt this agent will not act on. ``reason`` is a short code."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


# -- the proposal: canonical form, hash, field ---------------------------------


def canonical(obj: Any) -> bytes:
    """The bytes every implementation hashes and signs: sorted keys, no
    whitespace, ASCII escapes (``signing.jcs_canonical``)."""
    return jcs_canonical(obj)


def proposal_act(proposal: dict[str, Any]) -> str:
    """``sha256:`` and the hex digest of the proposal's canonical form."""
    return "sha256:" + hashlib.sha256(canonical(proposal)).hexdigest()


def consent_field(act: str) -> str:
    """The confirm need's field: ``consent_`` and the first 24 hex characters."""
    return "consent_" + act[7:31]


def validate_proposal(proposal: Any) -> None:
    """Raise :class:`ProposalError` unless ``proposal`` follows every rule.

    The rules are the contract's, nothing more, so that the two SDKs and the
    api refuse exactly the same proposals.
    """
    if not isinstance(proposal, dict):
        raise ProposalError("the proposal must be an object")
    for key in _REQUIRED_KEYS:
        if key not in proposal:
            raise ProposalError(f"missing {key}")
    if any(key not in _ALLOWED_KEYS for key in proposal):
        raise ProposalError("unknown keys are not allowed")
    version = proposal["v"]
    if isinstance(version, bool) or not isinstance(version, int) or version != 1:
        raise ProposalError("v must be 1")
    if not isinstance(proposal["action"], str) or proposal["action"] not in ACTIONS:
        raise ProposalError("action must be one of write, pay, send, delete")
    if not _matches(TOOL_NAME_RE, proposal["tool"]):
        raise ProposalError("tool must match ^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
    _check_params(proposal["params"])
    if "amount" in proposal:
        _check_amount(proposal["amount"])
    if "counterparty" in proposal:
        _check_counterparty(proposal["counterparty"])
    if not isinstance(proposal["reversible"], bool):
        raise ProposalError("reversible must be true or false")
    if len(canonical(proposal)) > MAX_PROPOSAL_BYTES:
        raise ProposalError(f"the proposal is over {MAX_PROPOSAL_BYTES} bytes in canonical form")


def _matches(pattern: re.Pattern[str], value: Any) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _check_params(params: Any) -> None:
    if not isinstance(params, dict):
        raise ProposalError("params must be an object")
    if len(params) > MAX_PARAMS:
        raise ProposalError(f"params: at most {MAX_PARAMS} keys")
    for key, value in params.items():
        if not _matches(PARAM_KEY_RE, key):
            raise ProposalError("params: keys must match ^[A-Za-z][A-Za-z0-9_]{0,31}$")
        where = f"params.{key}"
        if isinstance(value, list):
            if len(value) > MAX_LIST_ITEMS:
                raise ProposalError(f"{where}: lists hold at most {MAX_LIST_ITEMS} items")
            for item in value:
                _check_scalar(item, where)
        else:
            _check_scalar(value, where)


def _check_scalar(value: Any, where: str) -> None:
    """A string, a safe integer, a boolean or null. ``bool`` is tested before
    ``int`` because Python's ``True`` is also an ``int``."""
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_INTEGER:
            raise ProposalError(
                f"{where}: integers must be between -{MAX_SAFE_INTEGER} and {MAX_SAFE_INTEGER}"
            )
        return
    if isinstance(value, str):
        if len(value) > MAX_STRING_CHARS:
            raise ProposalError(f"{where}: strings are at most {MAX_STRING_CHARS} characters")
        _check_visible(value, where)
        return
    if isinstance(value, float):
        raise ProposalError(f"{where}: floats are not allowed")
    if isinstance(value, (list, dict)):
        raise ProposalError(f"{where}: nested objects and lists are not allowed")
    raise ProposalError(f"{where}: {type(value).__name__} values are not allowed")


def _check_amount(amount: Any) -> None:
    if not isinstance(amount, dict) or set(amount) != {"minor", "currency"}:
        raise ProposalError("amount must be an object with exactly minor and currency")
    minor = amount["minor"]
    if isinstance(minor, bool) or not isinstance(minor, int) or not 0 <= minor <= MAX_SAFE_INTEGER:
        raise ProposalError(f"amount.minor: an integer from 0 to {MAX_SAFE_INTEGER}")
    if not _matches(_CURRENCY_RE, amount["currency"]):
        raise ProposalError("amount.currency: three capital letters (ISO 4217)")


def _check_counterparty(counterparty: Any) -> None:
    if not isinstance(counterparty, str) or not 1 <= len(counterparty) <= MAX_COUNTERPARTY_CHARS:
        raise ProposalError(
            f"counterparty must be a string of 1 to {MAX_COUNTERPARTY_CHARS} characters"
        )
    _check_visible(counterparty, "counterparty")


def _check_visible(text: str, where: str) -> None:
    """Refuse a character the customer cannot see. In a Python str every
    surrogate code point is a lone one (category Cs), so this covers them too."""
    if any(unicodedata.category(char) in _INVISIBLE_CATEGORIES for char in text):
        raise ProposalError(f"{where}: {INVISIBLE_CHARACTER}")


# -- the receipt -----------------------------------------------------------------


@dataclass(frozen=True)
class ConsentReceipt:
    """A receipt verified on this request, for the guard to redeem.

    ``compact`` is the credential itself, so it is left out of the repr and
    never logged.
    """

    compact: str = field(repr=False)
    act: str
    tool: str
    jti: str
    rdm: str


def verify_receipt(
    consent_meta: Any,
    *,
    issuer_key: bytes | None = None,
    issuer_keys: Sequence[bytes] = (),
    issuer_did: str,
    agent_did: str,
    task_id: str,
    now: float | None = None,
) -> ConsentReceipt:
    """Check ``metadata.gjallar.consent`` and return the receipt it carries.

    The signature is checked over the claim bytes exactly as received (they
    are never re-canonicalised), with Gjallar's keys (``issuer_key`` and each
    of ``issuer_keys``; any one of them may have signed); then the claims must
    name this issuer, this agent, this task and a live window, and the proposal
    sent beside the receipt must be the one whose hash the receipt signs.
    Raises :class:`ReceiptRejected` with the first reason it fails.
    """
    if not isinstance(consent_meta, dict):
        raise ReceiptRejected("consent_not_an_object")
    compact = consent_meta.get("receipt")
    if not isinstance(compact, str):
        raise ReceiptRejected("receipt_missing")
    trusted = (*(() if issuer_key is None else (issuer_key,)), *issuer_keys)
    claims = _signed_claims(compact, trusted)
    _check_claims(
        claims,
        issuer_did=issuer_did,
        agent_did=agent_did,
        task_id=task_id,
        now=time.time() if now is None else now,
    )
    _check_binding(claims, consent_meta.get("proposal"))
    return ConsentReceipt(
        compact=compact,
        act=claims["act"],
        tool=claims["tool"],
        jti=claims["jti"],
        rdm=claims["rdm"],
    )


def _b64url(text: str) -> bytes:
    """Strict unpadded base64url: anything else is a malformed receipt."""
    if not _B64URL_RE.fullmatch(text) or len(text) % 4 == 1:
        raise ReceiptRejected("malformed")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        raise ReceiptRejected("malformed") from None


def _signed_claims(compact: str, issuer_keys: tuple[bytes, ...]) -> dict[str, Any]:
    parts = compact.split(".")
    if len(parts) != 2:
        raise ReceiptRejected("malformed")
    claim_bytes, signature = _b64url(parts[0]), _b64url(parts[1])
    if not _HAS_CRYPTO or Ed25519PublicKey is None:
        raise ReceiptRejected("crypto_unavailable")
    if not issuer_keys:
        raise ReceiptRejected("bad_issuer_key")
    for issuer_key in issuer_keys:
        try:
            Ed25519PublicKey.from_public_bytes(issuer_key).verify(signature, claim_bytes)
            break
        except InvalidSignature:
            continue
        except (TypeError, ValueError):
            raise ReceiptRejected("bad_issuer_key") from None
    else:
        raise ReceiptRejected("bad_signature")
    try:
        claims = json.loads(claim_bytes)
    except (ValueError, RecursionError):
        raise ReceiptRejected("claims_unreadable") from None
    if not isinstance(claims, dict):
        raise ReceiptRejected("claims_unreadable")
    return claims


def _check_claims(
    claims: dict[str, Any], *, issuer_did: str, agent_did: str, task_id: str, now: float
) -> None:
    if claims.get("typ") != RECEIPT_TYPE:
        raise ReceiptRejected("wrong_typ")
    if claims.get("iss") != issuer_did:
        raise ReceiptRejected("wrong_iss")
    if not agent_did or claims.get("aud") != agent_did:
        raise ReceiptRejected("wrong_aud")
    if not task_id or claims.get("taskId") != task_id:
        raise ReceiptRejected("wrong_task")
    issued, expires = claims.get("iat"), claims.get("exp")
    if type(issued) is not int or type(expires) is not int:
        raise ReceiptRejected("bad_times")
    if issued > now + CLOCK_SKEW_S:
        raise ReceiptRejected("not_yet_valid")
    if not now < expires:
        raise ReceiptRejected("expired")
    for name in _CLAIM_STRINGS:
        value = claims.get(name)
        if not isinstance(value, str) or not value:
            raise ReceiptRejected(f"missing_{name}")


def _check_binding(claims: dict[str, Any], proposal: Any) -> None:
    try:
        validate_proposal(proposal)
    except ProposalError:
        raise ReceiptRejected("proposal_invalid") from None
    if claims["act"] != proposal_act(proposal):
        raise ReceiptRejected("act_mismatch")
    if claims["tool"] != proposal["tool"]:
        raise ReceiptRejected("tool_mismatch")


# -- redeem ------------------------------------------------------------------------


def redeem(receipt: ConsentReceipt, *, timeout_s: float = REDEEM_TIMEOUT_S) -> str:
    """Spend the receipt with Gjallar and return the status it answered.

    ``redeemed`` means this call consumed it and the action may run now.
    Gjallar's other answers are ``already_redeemed``, ``revoked``,
    ``expired`` and ``unknown``. :data:`REDEEM_UNAVAILABLE` stands for every
    case with no readable answer: a redeem URL that is not https (plain http
    only on a loopback host), a network error or timeout, a status other than
    HTTP 200 (whose body is never read), a body over
    :data:`MAX_REDEEM_BODY_BYTES` (read no further), or a body without a
    status. Never raises.
    """
    if not _redeem_url_allowed(receipt.rdm):
        logger.warning("consent redeem refused: the receipt's redeem URL is not https")
        return REDEEM_UNAVAILABLE
    try:
        with httpx.stream(
            "POST",
            receipt.rdm,
            json={"receipt": receipt.compact},
            timeout=timeout_s,
            follow_redirects=False,
        ) as response:
            if response.status_code != 200:
                logger.warning("consent redeem answered HTTP %d", response.status_code)
                return REDEEM_UNAVAILABLE
            body = read_capped(response, MAX_REDEEM_BODY_BYTES)
    except Exception as exc:  # noqa: BLE001 - any failure means "not confirmed"
        logger.warning("consent redeem failed: %s", type(exc).__name__)
        return REDEEM_UNAVAILABLE
    if body is None:
        logger.warning("consent redeem answered a body over %d bytes", MAX_REDEEM_BODY_BYTES)
        return REDEEM_UNAVAILABLE
    return _status_of(body)


def read_capped(response: Any, cap: int) -> bytes | None:
    """The body, or None as soon as it passes ``cap`` bytes; never reads further."""
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > cap:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _status_of(body: bytes) -> str:
    try:
        parsed = json.loads(body)
    # RecursionError: nested past the decoder's limit, which ValueError misses.
    except (ValueError, RecursionError):
        logger.warning("consent redeem answered a body that is not readable JSON")
        return REDEEM_UNAVAILABLE
    status = parsed.get("status") if isinstance(parsed, dict) else None
    if not isinstance(status, str):
        logger.warning("consent redeem answered no status")
        return REDEEM_UNAVAILABLE
    return status


def _redeem_url_allowed(url: str) -> bool:
    try:
        parsed = urlparse(url)
        host = parsed.hostname
    except ValueError:
        return False
    if not host:
        return False
    if parsed.scheme == "https":
        return True
    return parsed.scheme == "http" and _is_loopback(host)


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
