"""Shared by the guarded-tool tests: requests signed as Gjallar signs them.

Everything is signed with the key of the shared consent vector
(``tests/vectors/consent_receipt.json``): the invocation proofs, and the
receipts minted for a proposal. ``trust_vector_issuer`` points the issuer
resolver at that key, so the real signature gate and receipt check run.
"""

from __future__ import annotations

import base64
import json
import pathlib
import time
import uuid

from gjallar import consent
from gjallar.signing import _hash_content, jcs_canonical

VEC = json.loads((pathlib.Path(__file__).parent / "vectors" / "consent_receipt.json").read_text())
PUBLIC_URL = "https://hotel.example.com"
AGENT_DID = "did:web:hotel.example.com"
ISSUER_DID = "did:web:gjallarai.com"
RDM = "https://api.gjallarai.com/api/v1/consent/redeem"
TASK = "task-1"

BOOK_ARGS = {
    "hotel_id": "h_123",
    "check_in": "2026-10-07",
    "nights": 2,
    "amount_minor": 90000,
    "currency": "HKD",
    "hotel_name": "Hotel A",
}
BOOK_PROPOSAL = {
    "v": 1,
    "action": "pay",
    "tool": "book_hotel",
    "params": {"hotel_id": "h_123", "check_in": "2026-10-07", "nights": 2},
    "amount": {"minor": 90000, "currency": "HKD"},
    "counterparty": "Hotel A",
    "reversible": False,
}
BOOK_ACT = consent.proposal_act(BOOK_PROPOSAL)
BOOK_FIELD = consent.consent_field(BOOK_ACT)


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def issuer():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(VEC["issuer_seed_hex"]))


def mint(proposal: dict = BOOK_PROPOSAL, *, task_id: str = TASK, **claims) -> str:
    """A receipt as Gjallar mints it, valid for the next three minutes."""
    now = int(time.time())
    body = {
        "typ": "gjallar-consent/v1",
        "iss": ISSUER_DID,
        "aud": AGENT_DID,
        "sub": "11111111-2222-4333-8444-555555555555",
        "taskId": task_id,
        "act": consent.proposal_act(proposal),
        "tool": proposal["tool"],
        "jti": "jti-1",
        "iat": now,
        "exp": now + 180,
        "rdm": RDM,
        **claims,
    }
    canonical = jcs_canonical(body)
    return b64url(canonical) + "." + b64url(issuer().sign(canonical))


def proof(text: str, *, message_id: str, task_id: str | None) -> dict:
    claims = {
        "nonce": str(uuid.uuid4()),
        "agentDid": AGENT_DID,
        "messageHash": _hash_content(text),
        "messageId": message_id,
    }
    if task_id is not None:
        claims["taskId"] = task_id
    signature = issuer().sign(jcs_canonical(claims))
    return {"claims": claims, "proofValue": b64url(signature)}


def send(
    text: str = "Book the hotel",
    *,
    task_id: str | None = TASK,
    signed: bool = True,
    answers: dict | None = None,
    consent_block: dict | None = None,
    intent: str | None = None,
) -> dict:
    message_id = str(uuid.uuid4())
    message = {
        "messageId": message_id,
        "role": "ROLE_USER",
        "parts": [{"text": text, "mediaType": "text/plain"}],
    }
    if task_id is not None:
        message["taskId"] = task_id
    meta: dict = {}
    if signed:
        meta["invocationProof"] = proof(text, message_id=message_id, task_id=task_id)
    if answers is not None:
        meta["answers"] = answers
    if consent_block is not None:
        meta["consent"] = consent_block
    if intent is not None:
        meta["intent"] = intent
    params: dict = {"message": message}
    if meta:
        params["metadata"] = {"gjallar": meta}
    return {"jsonrpc": "2.0", "id": "1", "method": "SendMessage", "params": params}


def trust_vector_issuer(monkeypatch) -> None:
    """Resolve Gjallar's DID to the vector's key, as a real resolver would."""
    import gjallar.signing as signing

    public = base64.urlsafe_b64decode(VEC["issuer_public_key_b64url"] + "=")
    monkeypatch.setattr(signing, "resolve_issuer_keys", lambda did, **kwargs: (public,))


def reply_task(reply: dict) -> dict:
    return reply["result"]["task"]


def reply_needs(reply: dict) -> list[dict]:
    return reply_task(reply)["metadata"]["gjallar"]["needs"]


def reply_text(reply: dict) -> str:
    return reply_task(reply)["artifacts"][0]["parts"][0]["text"]
