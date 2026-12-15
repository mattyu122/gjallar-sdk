"""invocationProof verification — pinned to a golden vector from gjallar-api."""

from __future__ import annotations

import base64
import contextlib as _contextlib
import json
import pathlib

import pytest

from gjallar.signing import (
    extract_ed25519_key_from_did,
    jcs_canonical,
    verify_invocation_proof,
)

VEC = json.loads((pathlib.Path(__file__).parent / "vectors" / "invocation_proof.json").read_text())


def _resolved_key() -> bytes:
    return extract_ed25519_key_from_did(VEC["did_document"])


# --- Task 13: JCS ------------------------------------------------------------


def test_jcs_matches_server_canonicalization():
    claims = {"nonce": "n", "taskId": "t", "agentDid": "did:web:x", "messageHash": "sha256:abc"}
    assert jcs_canonical(claims) == (
        b'{"agentDid":"did:web:x","messageHash":"sha256:abc","nonce":"n","taskId":"t"}'
    )


# --- Task 14: u-multibase ----------------------------------------------------


def test_extract_handles_u_multibase():
    raw = bytes(range(32))
    u = "u" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    did = {"verificationMethod": [{"type": "Ed25519VerificationKey2020", "publicKeyMultibase": u}]}
    assert extract_ed25519_key_from_did(did) == raw


def test_extract_handles_z_multibase_with_multicodec():
    """Spec-compliant Ed25519VerificationKey2020: 'z' base58btc over the raw key
    prefixed with the 0xed01 multicodec header. The decoder MUST strip that
    2-byte header and return the bare 32-byte key — this is what gjallar-api now
    serves at /.well-known/did.json (Seam B)."""
    import base58

    raw = bytes(range(32))
    z = "z" + base58.b58encode(b"\xed\x01" + raw).decode("ascii")
    assert z.startswith("z6Mk")  # Ed25519 multicodec invariant
    did = {"verificationMethod": [{"type": "Ed25519VerificationKey2020", "publicKeyMultibase": z}]}
    assert extract_ed25519_key_from_did(did) == raw


def _z_did(payload: bytes) -> dict:
    import base58

    z = "z" + base58.b58encode(payload).decode("ascii")
    return {"verificationMethod": [{"type": "Ed25519VerificationKey2020", "publicKeyMultibase": z}]}


def test_extract_tolerates_bare_32_byte_z_key():
    """Bare (non-multicodec) 32-byte 'z' bodies are accepted as-is."""
    raw = bytes(range(1, 33))
    assert extract_ed25519_key_from_did(_z_did(raw)) == raw


def test_extract_does_not_strip_bare_key_starting_with_multicodec_bytes():
    """Regression: the 0xed01 strip is length-gated. A bare 32-byte key that
    legitimately STARTS with 0xed 0x01 (~1/65536 of keys) must be returned
    intact, not mis-stripped to 30 bytes and rejected."""
    raw = b"\xed\x01" + bytes(range(30))
    assert extract_ed25519_key_from_did(_z_did(raw)) == raw


def test_extract_rejects_wrong_length_z_key():
    import pytest

    for bad in (b"\xed\x01" + bytes(31), bytes(16), bytes(33), b""):
        with pytest.raises(ValueError, match="expected 32"):
            extract_ed25519_key_from_did(_z_did(bad))


def test_extract_rejects_malformed_base58_z_key():
    """Non-base58 characters ('0', 'O', 'I', 'l' are outside the alphabet) must
    raise ValueError, never silently resolve a key."""
    import pytest

    did = {
        "verificationMethod": [
            {"type": "Ed25519VerificationKey2020", "publicKeyMultibase": "z0OIl+/="}
        ]
    }
    with pytest.raises(ValueError):
        extract_ed25519_key_from_did(did)


def test_golden_did_resolves_to_issuer_key():
    key = _resolved_key()
    assert base64.urlsafe_b64encode(key).rstrip(b"=").decode() == VEC["issuer_public_key_b64"]


# --- Task 15: verify_invocation_proof ---------------------------------------


def test_valid_proof_passes():
    res = verify_invocation_proof(
        VEC["invocationProof"],
        message=VEC["message"],
        task_id=VEC["task_id"],
        agent_did=VEC["agent_did"],
        resolved_key=_resolved_key(),
        seen_nonces=set(),
    )
    assert res.ok is True


def test_wrong_message_fails_on_binding():
    res = verify_invocation_proof(
        VEC["invocationProof"],
        message="different message",
        task_id=VEC["task_id"],
        agent_did=VEC["agent_did"],
        resolved_key=_resolved_key(),
        seen_nonces=set(),
    )
    assert res.ok is False and "messageHash" in (res.reason or "")


def test_wrong_agent_did_fails():
    res = verify_invocation_proof(
        VEC["invocationProof"],
        message=VEC["message"],
        task_id=VEC["task_id"],
        agent_did="did:web:attacker.example.com",
        resolved_key=_resolved_key(),
        seen_nonces=set(),
    )
    assert res.ok is False and "agentDid" in (res.reason or "")


def test_self_signed_foreign_key_is_rejected():
    """THE security property: an attacker self-signs valid-looking claims with
    their OWN key and embeds it. The server's helper would accept this; the SDK
    MUST reject it because it verifies against the canonical key, not embedded."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    attacker = Ed25519PrivateKey.generate()
    claims = dict(VEC["invocationProof"]["claims"])
    sig = attacker.sign(jcs_canonical(claims))
    raw_pub = attacker.public_key().public_bytes_raw()
    forged = dict(VEC["invocationProof"])
    forged["claims"] = claims
    forged["proofValue"] = base64.urlsafe_b64encode(sig).rstrip(b"=").decode()
    forged["publicKeyBase64"] = base64.urlsafe_b64encode(raw_pub).rstrip(b"=").decode()

    res = verify_invocation_proof(
        forged,
        message=VEC["message"],
        task_id=VEC["task_id"],
        agent_did=VEC["agent_did"],
        resolved_key=_resolved_key(),
        seen_nonces=set(),
    )
    assert res.ok is False


def test_self_signed_without_embedded_key_also_rejected():
    """Same forgery but omitting publicKeyBase64 — must fail on the signature
    check against the canonical key."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    attacker = Ed25519PrivateKey.generate()
    claims = dict(VEC["invocationProof"]["claims"])
    sig = attacker.sign(jcs_canonical(claims))
    forged = {"claims": claims, "proofValue": base64.urlsafe_b64encode(sig).rstrip(b"=").decode()}

    res = verify_invocation_proof(
        forged,
        message=VEC["message"],
        task_id=VEC["task_id"],
        agent_did=VEC["agent_did"],
        resolved_key=_resolved_key(),
        seen_nonces=set(),
    )
    assert res.ok is False and res.reason == "invalid_signature"


def test_replayed_nonce_rejected():
    seen: set = set()
    ok1 = verify_invocation_proof(
        VEC["invocationProof"],
        message=VEC["message"],
        task_id=VEC["task_id"],
        agent_did=VEC["agent_did"],
        resolved_key=_resolved_key(),
        seen_nonces=seen,
    )
    ok2 = verify_invocation_proof(
        VEC["invocationProof"],
        message=VEC["message"],
        task_id=VEC["task_id"],
        agent_did=VEC["agent_did"],
        resolved_key=_resolved_key(),
        seen_nonces=seen,
    )
    assert ok1.ok is True
    assert ok2.ok is False and "replay" in (ok2.reason or "")


# --- Task 16: SignatureGate wired into the server ---------------------------


def _golden_strict_config():
    """A strict agent that trusts the golden vector's issuer, which its proof
    names in verificationMethod (``did:web:gjallar.io``)."""
    from gjallar.harness import HarnessConfig

    return HarnessConfig(
        signature_mode="strict",
        public_url="https://bella.example.com",
        issuer_did=VEC["did_document"]["id"],
    )


def _resolve_patch(monkeypatch):
    import gjallar.signing as s

    monkeypatch.setattr(
        s,
        "resolve_issuer_keys",
        lambda did, **k: (extract_ed25519_key_from_did(VEC["did_document"]),),
    )


def test_strict_mode_rejects_unsigned_call():
    from starlette.testclient import TestClient

    from gjallar import build_agent
    from gjallar.harness import HarnessConfig

    agent = build_agent(
        name="B",
        handler=lambda m: "ok",
        harness=HarnessConfig(signature_mode="strict", public_url="https://bella.example.com"),
    )
    client = TestClient(agent.create_app())
    body = {
        "jsonrpc": "2.0",
        "id": "1",
        "method": "message/send",
        "params": {"message": {"parts": [{"text": "hi", "mediaType": "text/plain"}]}},
    }
    resp = client.post("/a2a", json=body)
    assert resp.status_code == 401
    assert resp.json()["error"]["data"]["reason"] == "missing_proof"


def test_open_mode_allows_unsigned():
    from starlette.testclient import TestClient

    from gjallar import build_agent

    agent = build_agent(name="B", handler=lambda m: "ok", signature_mode="open")
    client = TestClient(agent.create_app())
    body = {
        "jsonrpc": "2.0",
        "id": "1",
        "method": "message/send",
        "params": {"message": {"parts": [{"text": "hi", "mediaType": "text/plain"}]}},
    }
    assert "result" in client.post("/a2a", json=body).json()


def test_strict_mode_accepts_valid_signed_call(monkeypatch):
    from starlette.testclient import TestClient

    from gjallar import build_agent

    _resolve_patch(monkeypatch)
    agent = build_agent(
        name="Bella",
        handler=lambda m: "booked",
        harness=_golden_strict_config(),
    )
    client = TestClient(agent.create_app())
    body = {
        "jsonrpc": "2.0",
        "id": "1",
        "method": "message/send",
        "params": {
            "message": {
                "parts": [{"text": VEC["message"], "mediaType": "text/plain"}],
                "taskId": VEC["task_id"],
            },
            "metadata": {"gjallar": {"invocationProof": VEC["invocationProof"]}},
        },
    }
    resp = client.post("/a2a", json=body)
    assert resp.status_code == 200
    assert "result" in resp.json()


def test_strict_mode_rejects_tampered_message(monkeypatch):
    from starlette.testclient import TestClient

    from gjallar import build_agent

    _resolve_patch(monkeypatch)
    agent = build_agent(
        name="Bella",
        handler=lambda m: "booked",
        harness=_golden_strict_config(),
    )
    client = TestClient(agent.create_app())
    body = {
        "jsonrpc": "2.0",
        "id": "1",
        "method": "message/send",
        "params": {
            "message": {
                "parts": [{"text": "TAMPERED — not the signed message", "mediaType": "text/plain"}],
                "taskId": VEC["task_id"],
            },
            "metadata": {"gjallar": {"invocationProof": VEC["invocationProof"]}},
        },
    }
    resp = client.post("/a2a", json=body)
    assert resp.status_code == 401
    assert "messageHash" in resp.json()["error"]["data"]["reason"]


# --- Red-team fixes: trust-model is per-agent-config, not socket IP ----------


def test_auto_with_public_url_rejects_unsigned_regardless_of_caller_ip():
    # The proxy-safe fix: auto + public_url set → strict. (Behind a same-host
    # proxy the caller IP is 127.0.0.1, which previously fooled auto into warn.)
    from starlette.testclient import TestClient

    from gjallar import build_agent
    from gjallar.harness import HarnessConfig

    agent = build_agent(
        name="B",
        handler=lambda m: "ok",
        harness=HarnessConfig(signature_mode="auto", public_url="https://bella.example.com"),
    )
    client = TestClient(agent.create_app())
    body = {
        "jsonrpc": "2.0",
        "id": "1",
        "method": "message/send",
        "params": {"message": {"parts": [{"text": "hi", "mediaType": "text/plain"}]}},
    }
    resp = client.post("/a2a", json=body)
    assert resp.status_code == 401
    assert resp.json()["error"]["data"]["reason"] == "missing_proof"


def test_auto_without_public_url_warns_and_allows():
    # Local dev: no public_url → warn → unsigned allowed (frictionless).
    from starlette.testclient import TestClient

    from gjallar import build_agent

    agent = build_agent(name="B", handler=lambda m: "ok")  # auto default, no public_url
    client = TestClient(agent.create_app())
    body = {
        "jsonrpc": "2.0",
        "id": "1",
        "method": "message/send",
        "params": {"message": {"parts": [{"text": "hi", "mediaType": "text/plain"}]}},
    }
    assert "result" in client.post("/a2a", json=body).json()


def test_strict_without_public_url_is_a_loud_config_error():
    from starlette.testclient import TestClient

    from gjallar import build_agent
    from gjallar.harness import HarnessConfig

    agent = build_agent(
        name="B", handler=lambda m: "ok", harness=HarnessConfig(signature_mode="strict")
    )  # no public_url
    client = TestClient(agent.create_app())
    body = {
        "jsonrpc": "2.0",
        "id": "1",
        "method": "message/send",
        "params": {"message": {"parts": [{"text": "hi", "mediaType": "text/plain"}]}},
    }
    resp = client.post("/a2a", json=body)
    assert resp.status_code == 500
    assert resp.json()["error"]["data"]["reason"] == "public_url_required"


def test_incomplete_claims_rejected_even_with_valid_signature():
    # Defense-in-depth: a validly-signed proof missing a binding field is rejected
    # (a None nonce can never enter the replay cache).
    import base64

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from gjallar.signing import jcs_canonical, verify_invocation_proof

    k = Ed25519PrivateKey.generate()
    pub = k.public_key().public_bytes_raw()
    claims = {"nonce": "n1", "taskId": "t", "agentDid": "did:web:x"}  # missing messageHash
    sig = k.sign(jcs_canonical(claims))
    proof = {"claims": claims, "proofValue": base64.urlsafe_b64encode(sig).rstrip(b"=").decode()}
    res = verify_invocation_proof(
        proof,
        message="m",
        task_id="t",
        agent_did="did:web:x",
        resolved_key=pub,
        seen_nonces=set(),
    )
    assert res.ok is False and "incomplete_claims" in (res.reason or "")


def test_resolve_issuer_key_single_flight_under_concurrency():
    """A cold cache must coalesce concurrent resolutions into ONE fetch.

    SignatureGate.check runs in up to GJALLAR_HANDLER_CONCURRENCY worker
    threads; without single-flight, every concurrent request on a cold/expired
    cache issued its own blocking 5s DID fetch while holding a handler-limiter
    token — stalling the whole pool for the duration of a slow issuer."""
    import threading
    import time

    from gjallar import signing

    raw = bytes(range(32))
    u = "u" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    doc = {"verificationMethod": [{"type": "Ed25519VerificationKey2020", "publicKeyMultibase": u}]}

    calls: list[str] = []
    calls_lock = threading.Lock()

    def fetch(url: str) -> dict:
        with calls_lock:
            calls.append(url)
        time.sleep(0.05)  # widen the stampede window
        return doc

    issuer = "did:web:single-flight.example.com"  # unique → cold cache
    n = 8
    barrier = threading.Barrier(n)
    results: list[bytes] = []
    errors: list[Exception] = []

    def worker() -> None:
        barrier.wait()
        try:
            results.append(signing.resolve_issuer_key(issuer, fetch=fetch))
        except Exception as exc:  # pragma: no cover — failure detail for assert
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"resolution raised: {errors[:3]}"
    assert len(calls) == 1, f"expected ONE coalesced fetch, got {len(calls)}"
    assert results == [raw] * n


@_contextlib.contextmanager
def caplog_at(level):
    """Collect gjallar.signing warnings without depending on caplog's
    propagation setup, which differs between pytest configurations."""
    import logging

    records: list[logging.LogRecord] = []

    class _Collect(logging.Handler):
        def emit(self, record):
            records.append(record)

    lg = logging.getLogger("gjallar.signing")
    h = _Collect(level=level)
    lg.addHandler(h)
    prev = lg.level
    lg.setLevel(level)
    try:
        yield records
    finally:
        lg.removeHandler(h)
        lg.setLevel(prev)


def _did_doc_with_key(raw: bytes, *, doc_id: str | None = None) -> dict:
    u = "u" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    doc: dict = {
        "verificationMethod": [{"type": "Ed25519VerificationKey2020", "publicKeyMultibase": u}]
    }
    if doc_id is not None:
        doc["id"] = doc_id
    return doc


def test_did_document_naming_a_different_did_warns_but_still_resolves():
    """A mismatched document `id` is a misconfigured issuer, not an attack.

    did:web says the document's own `id` must equal the DID that resolved it.
    Gjallar's production served `did:web:gjallar.io` from gjallarai.com for
    weeks and nothing surfaced it. The key still comes from whatever host the
    DID names, so honouring it is no less safe than not looking at all —
    rejecting instead would turn a cosmetic drift into an outage for every
    strict-mode agent. So: loud, not fatal.
    """
    import logging

    from gjallar import signing

    raw = bytes(range(32))
    issuer = "did:web:mismatch-warns.example.com"  # unique → cold cache
    doc = _did_doc_with_key(raw, doc_id="did:web:something-else.example.com")

    with caplog_at(logging.WARNING) as records:
        key = signing.resolve_issuer_key(issuer, fetch=lambda _url: doc)

    assert key == raw, "resolution must still succeed"
    messages = [r.getMessage() for r in records]
    assert any("something-else.example.com" in m for m in messages), (
        f"expected a mismatch warning naming the declared DID, got: {messages}"
    )
    assert any(issuer in m for m in messages), (
        f"the warning must also name the DID we asked for, got: {messages}"
    )


def test_matching_did_document_id_is_silent():
    """The common case must not spam a warning on every cold resolution."""
    import logging

    from gjallar import signing

    raw = bytes(range(32))
    issuer = "did:web:matching-id.example.com"  # unique → cold cache

    with caplog_at(logging.WARNING) as records:
        key = signing.resolve_issuer_key(
            issuer, fetch=lambda _url: _did_doc_with_key(raw, doc_id=issuer)
        )

    assert key == raw
    assert not records, f"unexpected warnings: {[r.getMessage() for r in records]}"


def test_did_document_without_an_id_is_silent():
    """Documents predating the id field must not be flagged — absence is not
    a mismatch, and warning on it would fire for every legitimate old issuer."""
    import logging

    from gjallar import signing

    raw = bytes(range(32))
    issuer = "did:web:no-id-field.example.com"  # unique → cold cache

    with caplog_at(logging.WARNING) as records:
        key = signing.resolve_issuer_key(issuer, fetch=lambda _url: _did_doc_with_key(raw))

    assert key == raw
    assert not records, f"unexpected warnings: {[r.getMessage() for r in records]}"


# --- A2A 1.0: the proof binds messageId (design rule R5) --------------------
#
# A 1.0 first send carries no taskId — the agent mints it — so the network
# binds the proof to the other per-call id every message carries. The
# legacy claims ({nonce, taskId, agentDid, messageHash}) verify exactly as
# before; the golden vector above pins that.

_AGENT_DID = "did:web:bella.example.com"


def _signed(claims: dict):
    """A proof over ``claims`` signed by a fresh key, and that key."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    sig = key.sign(jcs_canonical(claims))
    proof = {"claims": claims, "proofValue": base64.urlsafe_b64encode(sig).rstrip(b"=").decode()}
    return proof, key.public_key().public_bytes_raw()


def _claims(message: str = "Book a table", **binding) -> dict:
    from gjallar.signing import _hash_content

    return {
        "nonce": binding.pop("nonce", "n-1"),
        "agentDid": _AGENT_DID,
        "messageHash": _hash_content(message),
        **binding,
    }


def _verify(claims: dict, *, message: str = "Book a table", **call):
    proof, pub = _signed(claims)
    return verify_invocation_proof(
        proof,
        message=message,
        task_id=call.get("task_id", "minted-task"),
        agent_did=_AGENT_DID,
        resolved_key=pub,
        seen_nonces=set(),
        **({"message_id": call["message_id"]} if "message_id" in call else {}),
    )


def test_1_0_claims_bind_the_message_id():
    res = _verify(_claims(messageId="m-1"), message_id="m-1")
    assert res.ok is True, res.reason


def test_a_different_message_id_is_refused():
    res = _verify(_claims(messageId="m-1"), message_id="m-2")
    assert res.ok is False and res.reason == "messageId mismatch"


def test_a_message_id_claim_with_no_message_id_on_the_call_is_refused():
    res = _verify(_claims(messageId="m-1"))
    assert res.ok is False and res.reason == "messageId mismatch"


def test_a_proof_binding_neither_id_is_incomplete():
    res = _verify(_claims(), message_id="m-1", task_id="t-1")
    assert res.ok is False and res.reason == "incomplete_claims:binding"


def test_a_continuation_binds_both_ids():
    """A 1.0 continuation carries the agent's task id, and the network signs it."""
    assert _verify(_claims(messageId="m-1", taskId="t-1"), message_id="m-1", task_id="t-1").ok


@pytest.mark.parametrize(
    "call, reason",
    [
        ({"message_id": "m-1", "task_id": "other"}, "taskId mismatch"),
        ({"message_id": "other", "task_id": "t-1"}, "messageId mismatch"),
    ],
)
def test_every_binding_claim_present_must_match(call, reason):
    res = _verify(_claims(messageId="m-1", taskId="t-1"), **call)
    assert res.ok is False and res.reason == reason


def test_legacy_claims_ignore_the_calls_message_id():
    """A legacy proof never bound a messageId, so the call's is not compared."""
    assert _verify(_claims(taskId="t-1"), task_id="t-1", message_id="anything").ok


def test_legacy_claims_still_bind_the_task_id():
    res = _verify(_claims(taskId="t-1"), task_id="t-2", message_id="m-1")
    assert res.ok is False and res.reason == "taskId mismatch"


@pytest.mark.parametrize("field", ["messageId", "taskId"])
def test_an_empty_binding_claim_is_incomplete_not_a_vacuous_match(field):
    """An empty claim must never "match" an empty value on the call."""
    res = _verify(_claims(**{field: ""}), message_id="", task_id="")
    assert res.ok is False and res.reason == f"incomplete_claims:{field}"


@pytest.mark.parametrize("field", ["nonce", "agentDid", "messageHash"])
def test_the_other_claims_are_still_required(field):
    claims = _claims(messageId="m-1")
    claims[field] = ""
    res = _verify(claims, message_id="m-1")
    assert res.ok is False and res.reason == f"incomplete_claims:{field}"


_NON_STRINGS = [{}, {"a": 1}, [], ["x"], 5, 0, True, None]


@pytest.mark.parametrize("value", _NON_STRINGS, ids=repr)
@pytest.mark.parametrize("field", ["nonce", "taskId", "messageId", "agentDid", "messageHash"])
def test_every_claim_must_be_a_non_empty_string(field, value):
    """Gjallar only ever signs strings, so anything else is malformed.

    "Non-empty" alone was not enough: Python reads ``{"a": 1}`` as truthy and
    let it through (then choked hashing it into the replay cache), and the
    npm port read ``{}`` as truthy where Python did not — the one module the
    two SDKs must decide identically.
    """
    claims = _claims(messageId="m-1", taskId="t-1")
    claims[field] = value
    res = _verify(claims, message_id="m-1", task_id="t-1")
    assert res.ok is False and res.reason == f"incomplete_claims:{field}"


def test_a_1_0_replay_is_refused():
    proof, pub = _signed(_claims(messageId="m-1"))
    seen: set = set()
    kwargs = dict(
        message="Book a table",
        task_id="minted",
        agent_did=_AGENT_DID,
        resolved_key=pub,
        seen_nonces=seen,
        message_id="m-1",
    )
    assert verify_invocation_proof(proof, **kwargs).ok is True
    second = verify_invocation_proof(proof, **kwargs)
    assert second.ok is False and "replay" in (second.reason or "")


# --- ...through a strict agent's own /a2a ------------------------------------


def _strict_agent_with_key(monkeypatch, pub: bytes):
    from starlette.testclient import TestClient

    import gjallar.signing as s
    from gjallar import build_agent
    from gjallar.harness import HarnessConfig

    monkeypatch.setattr(s, "resolve_issuer_keys", lambda did, **k: (pub,))
    agent = build_agent(
        name="Bella",
        handler=lambda m: "booked",
        harness=HarnessConfig(signature_mode="strict", public_url="https://bella.example.com"),
    )
    return TestClient(agent.create_app())


def _send_message(proof: dict, *, message_id: str = "m-1", text: str = "Book a table") -> dict:
    return {
        "jsonrpc": "2.0",
        "id": "1",
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": message_id,
                "role": "ROLE_USER",
                "parts": [{"text": text, "mediaType": "text/plain"}],
            },
            "metadata": {"gjallar": {"invocationProof": proof}},
        },
    }


def test_strict_agent_accepts_a_1_0_first_send(monkeypatch):
    proof, pub = _signed(_claims(messageId="m-1"))
    resp = _strict_agent_with_key(monkeypatch, pub).post("/a2a", json=_send_message(proof))
    assert resp.status_code == 200, resp.text
    assert resp.json()["result"]["task"]["artifacts"][0]["parts"][0]["text"] == "booked"


def test_strict_agent_refuses_a_proof_for_another_message(monkeypatch):
    proof, pub = _signed(_claims(messageId="m-1"))
    resp = _strict_agent_with_key(monkeypatch, pub).post(
        "/a2a", json=_send_message(proof, message_id="m-2")
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["data"]["reason"] == "messageId mismatch"


def test_strict_agent_refuses_a_1_0_replay(monkeypatch):
    proof, pub = _signed(_claims(messageId="m-1"))
    client = _strict_agent_with_key(monkeypatch, pub)
    assert client.post("/a2a", json=_send_message(proof)).status_code == 200
    replay = client.post("/a2a", json=_send_message(proof))
    assert replay.status_code == 401
    assert "replay" in replay.json()["error"]["data"]["reason"]


def test_strict_agent_refuses_an_unsigned_send_message(monkeypatch):
    """The signature gate guards the 1.0 name exactly as it guards the legacy
    one — ``gjallar verify``'s unsigned probe relies on that."""
    _, pub = _signed(_claims(messageId="m-1"))
    body = _send_message({})
    del body["params"]["metadata"]
    resp = _strict_agent_with_key(monkeypatch, pub).post("/a2a", json=body)
    assert resp.status_code == 401
    assert resp.json()["error"]["data"]["reason"] == "missing_proof"


# --- Gjallar's key rotation (tests/vectors/issuer_keys.json) -----------------
#
# Every Ed25519 key in Gjallar's did.json is trusted, so it can publish the
# old key and the new one side by side; a proof that fails for a key reason
# makes the SDK re-fetch did.json, at most once per 30 s per issuer.

KEYS = json.loads((pathlib.Path(__file__).parent / "vectors" / "issuer_keys.json").read_text())
_ROTATION_DOC = KEYS["extraction"][0]["did_document"]


def _b64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _seed_key(start: int):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    return Ed25519PrivateKey.from_private_bytes(bytes(range(start, start + 32)))


_OLD = _seed_key(0)  # the issuer key in invocation_proof.json
_NEW = _seed_key(32)
_OLD_PUB = _OLD.public_key().public_bytes_raw()
_NEW_PUB = _NEW.public_key().public_bytes_raw()


def _key_proof(private_key, nonce: str, *, embed: bytes | None = None) -> dict:
    import hashlib

    claims = {
        "nonce": nonce,
        "taskId": KEYS["task_id"],
        "agentDid": KEYS["agent_did"],
        "messageHash": "sha256:" + hashlib.sha256(KEYS["message"].encode()).hexdigest(),
    }
    proof = {
        "claims": claims,
        "proofValue": base64.urlsafe_b64encode(private_key.sign(jcs_canonical(claims)))
        .rstrip(b"=")
        .decode(),
    }
    if embed is not None:
        proof["publicKeyBase64"] = base64.urlsafe_b64encode(embed).rstrip(b"=").decode()
    return proof


def _doc(*keys: bytes) -> dict:
    return {
        "verificationMethod": [
            {
                "type": "Ed25519VerificationKey2020",
                "publicKeyMultibase": "u" + base64.urlsafe_b64encode(k).rstrip(b"=").decode(),
            }
            for k in keys
        ]
    }


class _Clock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class _Fetch:
    """A did.json fetch that counts its calls and serves ``doc``, or raises."""

    def __init__(self, doc: dict | None = None) -> None:
        self.doc = doc
        self.calls = 0

    def __call__(self, _url: str) -> dict:
        self.calls += 1
        if self.doc is None:
            raise RuntimeError("issuer down")
        return self.doc


def test_the_rotation_constants_match_the_vector():
    from gjallar import signing

    pinned = (signing.MAX_ISSUER_KEYS, signing.ISSUER_REFRESH_MIN_INTERVAL_S)
    assert pinned == (KEYS["max_issuer_keys"], KEYS["refresh_min_interval_s"])
    assert set(signing.REFRESH_REASONS) == set(KEYS["refresh_reasons"])


@pytest.mark.parametrize("case", KEYS["extraction"], ids=lambda c: c["name"])
def test_every_ed25519_key_is_extracted_in_document_order(case):
    from gjallar.signing import extract_ed25519_keys_from_did

    expected = [_b64(k) for k in case["keys_b64"]]
    assert list(extract_ed25519_keys_from_did(case["did_document"])) == expected
    # The single-key helper keeps returning the first.
    assert extract_ed25519_key_from_did(case["did_document"]) == expected[0]


def test_a_document_with_no_ed25519_key_is_refused_by_both_helpers():
    from gjallar.signing import extract_ed25519_keys_from_did

    case = KEYS["no_key"]
    with pytest.raises(ValueError, match=case["error"]):
        extract_ed25519_keys_from_did(case["did_document"])
    with pytest.raises(ValueError, match=case["error"]):
        extract_ed25519_key_from_did(case["did_document"])


@pytest.mark.parametrize("case", KEYS["verification"], ids=lambda c: c["name"])
def test_a_proof_verifies_against_the_trusted_keys(case):
    res = verify_invocation_proof(
        case["invocationProof"],
        message=KEYS["message"],
        task_id=KEYS["task_id"],
        agent_did=KEYS["agent_did"],
        resolved_keys=[_b64(k) for k in case["trusted_keys_b64"]],
        seen_nonces=set(),
    )
    assert res.reason == case["reason"]
    assert res.ok is (case["reason"] is None)


def test_the_golden_proof_still_verifies_against_the_rotation_keys():
    from gjallar.signing import extract_ed25519_keys_from_did

    res = verify_invocation_proof(
        VEC["invocationProof"],
        message=VEC["message"],
        task_id=VEC["task_id"],
        agent_did=VEC["agent_did"],
        resolved_keys=extract_ed25519_keys_from_did(_ROTATION_DOC),
        seen_nonces=set(),
    )
    assert res.ok is True, res.reason


def test_verifying_without_any_key_is_a_programming_error():
    with pytest.raises(TypeError):
        verify_invocation_proof(
            VEC["invocationProof"],
            message=VEC["message"],
            task_id=VEC["task_id"],
            agent_did=VEC["agent_did"],
            seen_nonces=set(),
        )


def test_resolving_returns_every_key_and_the_single_key_seam_the_first():
    from gjallar import signing

    fetch = _Fetch(_ROTATION_DOC)
    issuer = "did:web:rotation-resolve.example.com"
    assert signing.resolve_issuer_keys(issuer, fetch=fetch) == (_OLD_PUB, _NEW_PUB)
    assert signing.resolve_issuer_key(issuer, fetch=fetch) == _OLD_PUB
    assert fetch.calls == 1


def test_primed_keys_resolve_without_a_fetch():
    from gjallar import signing

    issuer = "did:web:rotation-primed.example.com"
    signing.prime_issuer_keys(issuer, [_OLD_PUB, _NEW_PUB])
    fetch = _Fetch()
    assert signing.resolve_issuer_keys(issuer, fetch=fetch) == (_OLD_PUB, _NEW_PUB)
    assert signing.resolve_issuer_key(issuer, fetch=fetch) == _OLD_PUB
    assert fetch.calls == 0


@pytest.mark.parametrize(
    ("keys", "error"),
    [
        ([], ValueError),
        ([bytes(31)], ValueError),
        ([bytes(32)] * 9, ValueError),
        (["x"], TypeError),
    ],
    ids=["none", "short", "too many", "not bytes"],
)
def test_priming_refuses_keys_that_could_never_verify(keys, error):
    from gjallar import signing

    with pytest.raises(error):
        signing.prime_issuer_keys("did:web:rotation-bad-prime.example.com", keys)


def test_a_refresh_fetches_the_new_keys_once_the_interval_has_passed():
    from gjallar import signing

    clock = _Clock(0.0)
    issuer = "did:web:rotation-refresh.example.com"
    signing.prime_issuer_keys(issuer, [_OLD_PUB], clock=clock)
    fetch = _Fetch(_ROTATION_DOC)
    clock.now = 29.0
    assert signing.refresh_issuer_keys(issuer, fetch=fetch, clock=clock) == (_OLD_PUB,)
    assert fetch.calls == 0
    clock.now = 30.0
    assert signing.refresh_issuer_keys(issuer, fetch=fetch, clock=clock) == (_OLD_PUB, _NEW_PUB)
    assert fetch.calls == 1
    assert signing.resolve_issuer_keys(issuer, fetch=fetch, clock=clock) == (_OLD_PUB, _NEW_PUB)
    assert fetch.calls == 1


def test_a_second_refresh_within_the_interval_neither_fetches_nor_takes_the_lock(monkeypatch):
    from gjallar import signing

    clock = _Clock(0.0)
    issuer = "did:web:rotation-no-pileup.example.com"
    fetch = _Fetch(_doc(_OLD_PUB))
    signing.resolve_issuer_keys(issuer, fetch=fetch, clock=clock)
    clock.now = 100.0
    signing.refresh_issuer_keys(issuer, fetch=fetch, clock=clock)
    assert fetch.calls == 2

    locks_taken: list[str] = []
    real_lock = signing._did_lock

    def spy(did: str):
        locks_taken.append(did)
        return real_lock(did)

    monkeypatch.setattr(signing, "_did_lock", spy)
    clock.now = 129.0
    assert signing.refresh_issuer_keys(issuer, fetch=fetch, clock=clock) == (_OLD_PUB,)
    assert fetch.calls == 2
    assert locks_taken == []


def test_a_failed_refresh_keeps_the_old_keys_and_leaves_the_negative_cache_alone():
    from gjallar import signing

    clock = _Clock(0.0)
    issuer = "did:web:rotation-failed-refresh.example.com"
    signing.prime_issuer_keys(issuer, [_OLD_PUB], clock=clock)
    down = _Fetch()
    # Just before the primed keys expire, so a negative-cache entry written
    # here would still be fresh when the next resolve has to fetch.
    clock.now = signing._DID_TTL_S - 10
    assert signing.refresh_issuer_keys(issuer, fetch=down, clock=clock) == (_OLD_PUB,)
    assert down.calls == 1
    # Still trusted: resolving needs no fetch and does not raise.
    clock.now = signing._DID_TTL_S - 9
    assert signing.resolve_issuer_keys(issuer, fetch=down, clock=clock) == (_OLD_PUB,)
    # The failed attempt counts toward the interval too.
    clock.now = signing._DID_TTL_S - 5
    signing.refresh_issuer_keys(issuer, fetch=down, clock=clock)
    assert down.calls == 1
    # Not negative-cached: once the keys expire, resolving fetches again.
    up = _Fetch(_ROTATION_DOC)
    clock.now = signing._DID_TTL_S + 1
    assert signing.resolve_issuer_keys(issuer, fetch=up, clock=clock) == (_OLD_PUB, _NEW_PUB)
    assert up.calls == 1


class _NoWaitLock:
    """A lock that fails the test instead of making a caller wait on it."""

    def __init__(self) -> None:
        import threading

        self._lock = threading.Lock()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if self._lock.acquire(blocking=False):
            return True
        if blocking:
            raise AssertionError("a caller waited on the issuer's lock")
        return False

    def release(self) -> None:
        self._lock.release()

    def locked(self) -> bool:
        return self._lock.locked()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()


def test_concurrent_refreshes_collapse_into_one_fetch_and_never_wait(monkeypatch):
    import threading

    from gjallar import signing

    clock = _Clock(0.0)
    issuer = "did:web:rotation-concurrent.example.com"
    signing.prime_issuer_keys(issuer, [_OLD_PUB], clock=clock)
    monkeypatch.setitem(signing._DID_LOCKS, issuer, _NoWaitLock())
    clock.now = 100.0
    entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def slow_fetch(url: str) -> dict:
        calls.append(url)
        entered.set()
        release.wait()
        return _ROTATION_DOC

    first: list[tuple] = []
    worker = threading.Thread(
        target=lambda: first.append(
            signing.refresh_issuer_keys(issuer, fetch=slow_fetch, clock=clock)
        )
    )
    worker.start()
    try:
        entered.wait()
        # While that refresh is in flight, others answer at once from the
        # keys already trusted: no second fetch, no waiting on the lock.
        during = [
            signing.refresh_issuer_keys(issuer, fetch=slow_fetch, clock=clock) for _ in range(5)
        ]
    finally:
        release.set()
        worker.join()
    assert during == [(_OLD_PUB,)] * 5
    assert first == [(_OLD_PUB, _NEW_PUB)]
    assert len(calls) == 1
    assert signing.resolve_issuer_keys(issuer, fetch=slow_fetch, clock=clock) == (
        _OLD_PUB,
        _NEW_PUB,
    )


def test_an_issuer_the_cache_does_not_hold_is_never_refreshed():
    from gjallar import signing

    fetch = _Fetch(_ROTATION_DOC)
    assert signing.refresh_issuer_keys("did:web:rotation-unknown.example.com", fetch=fetch) == ()
    assert fetch.calls == 0


def _method(raw: bytes, key_id: str) -> dict:
    return {
        "id": key_id,
        "type": "Ed25519VerificationKey2020",
        "publicKeyMultibase": "u" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode(),
    }


# Key entries an issuer could publish by mistake. Each is skipped, so the
# keys beside it stay trusted; the same entries are in signing.test.ts.
_UNUSABLE = {
    "a 31-byte key": {
        "id": "did:web:gjallarai.com#key-bad",
        "type": "Ed25519VerificationKey2020",
        "publicKeyBase64": base64.urlsafe_b64encode(bytes(31)).rstrip(b"=").decode(),
    },
    "a key that is not base58": {
        "id": "did:web:gjallarai.com#key-bad",
        "type": "Ed25519VerificationKey2020",
        "publicKeyMultibase": "z!!!notbase58",
    },
    "a JWK whose x is not a string": {
        "id": "did:web:gjallarai.com#key-bad",
        "publicKeyJwk": {"kty": "OKP", "crv": "Ed25519", "x": 123},
    },
}
_UNUSABLE_CASES = pytest.mark.parametrize("bad", list(_UNUSABLE.values()), ids=list(_UNUSABLE))

_THIRD_PUB_B64 = base64.urlsafe_b64encode(bytes(range(1, 33))).rstrip(b"=").decode()

# Entries of the wrong JSON shape. None is an Ed25519 verification method, so
# each is passed over without a warning and never trusted, in both SDKs; the
# same entries are in signing.test.ts.
_MALFORMED = {
    "null": None,
    "a string": "junk",
    "a number": 7,
    "a list": ["Ed25519VerificationKey2020"],
    "a JWK that is a string": {"type": "Ed25519VerificationKey2020", "publicKeyJwk": "oops"},
    "a type that is an object": {"type": {"Ed25519": True}, "publicKeyBase64": _THIRD_PUB_B64},
    "a type that is a list": {
        "type": ["Ed25519VerificationKey2020"],
        "publicKeyBase64": _THIRD_PUB_B64,
    },
}
_MALFORMED_CASES = pytest.mark.parametrize("bad", list(_MALFORMED.values()), ids=list(_MALFORMED))


@_UNUSABLE_CASES
def test_an_unusable_key_entry_is_skipped_and_the_others_stay_trusted(bad):
    from gjallar.signing import extract_ed25519_keys_from_did

    old = _method(_OLD_PUB, "did:web:gjallarai.com#key-1")
    new = _method(_NEW_PUB, "did:web:gjallarai.com#key-2")
    assert extract_ed25519_keys_from_did({"verificationMethod": [old, bad]}) == (_OLD_PUB,)
    after = {"verificationMethod": [bad, new]}
    assert extract_ed25519_keys_from_did(after) == (_NEW_PUB,)
    assert extract_ed25519_key_from_did(after) == _NEW_PUB


def test_skipping_an_unusable_key_entry_warns_with_its_id():
    import logging

    from gjallar.signing import extract_ed25519_keys_from_did

    doc = {"verificationMethod": [_method(_OLD_PUB, "k1"), _UNUSABLE["a 31-byte key"]]}
    with caplog_at(logging.WARNING) as records:
        extract_ed25519_keys_from_did(doc)
    messages = [r.getMessage() for r in records]
    assert len(messages) == 1
    assert messages[0].startswith(
        "Skipping the Ed25519 key did:web:gjallarai.com#key-bad in the DID document: "
    )


def test_a_document_whose_every_key_is_unusable_is_refused_with_the_first_reason():
    from gjallar.signing import extract_ed25519_keys_from_did

    doc = {
        "verificationMethod": [_UNUSABLE["a 31-byte key"], _UNUSABLE["a key that is not base58"]]
    }
    for extract in (extract_ed25519_keys_from_did, extract_ed25519_key_from_did):
        with pytest.raises(ValueError, match="an Ed25519 public key is 32 bytes, not 31"):
            extract(doc)


def test_a_jwk_whose_x_is_not_a_string_is_refused_with_that_reason():
    from gjallar.signing import extract_ed25519_keys_from_did

    doc = {"verificationMethod": [_UNUSABLE["a JWK whose x is not a string"]]}
    with pytest.raises(ValueError, match="^the publicKeyJwk x is not a string$"):
        extract_ed25519_keys_from_did(doc)


@_UNUSABLE_CASES
def test_resolving_a_document_with_an_unusable_key_trusts_the_rest(monkeypatch, bad):
    from gjallar import signing

    monkeypatch.setattr(signing, "_ISSUER_KEY_CACHE", {})
    monkeypatch.setattr(signing, "_DID_FAIL_CACHE", {})
    monkeypatch.setattr(signing, "_DID_LAST_FETCH", {})
    issuer = "did:web:rotation-unusable-resolve.example.com"
    doc = {"verificationMethod": [_method(_OLD_PUB, "k1"), bad]}
    assert signing.resolve_issuer_keys(issuer, fetch=_Fetch(doc)) == (_OLD_PUB,)
    assert issuer not in signing._DID_FAIL_CACHE


@_MALFORMED_CASES
def test_an_entry_of_the_wrong_shape_is_passed_over_silently(bad):
    import logging

    from gjallar.signing import extract_ed25519_keys_from_did

    old = _method(_OLD_PUB, "did:web:gjallarai.com#key-1")
    new = _method(_NEW_PUB, "did:web:gjallarai.com#key-2")
    with caplog_at(logging.WARNING) as records:
        assert extract_ed25519_keys_from_did({"verificationMethod": [old, bad]}) == (_OLD_PUB,)
        assert extract_ed25519_keys_from_did({"verificationMethod": [bad, new]}) == (_NEW_PUB,)
    assert [r.getMessage() for r in records] == []
    with pytest.raises(ValueError, match="DID document has no Ed25519 verification method"):
        extract_ed25519_keys_from_did({"verificationMethod": [bad]})


@_MALFORMED_CASES
def test_resolving_a_document_with_an_entry_of_the_wrong_shape_trusts_the_rest(monkeypatch, bad):
    from gjallar import signing

    monkeypatch.setattr(signing, "_ISSUER_KEY_CACHE", {})
    monkeypatch.setattr(signing, "_DID_FAIL_CACHE", {})
    monkeypatch.setattr(signing, "_DID_LAST_FETCH", {})
    issuer = "did:web:rotation-malformed-resolve.example.com"
    doc = {"verificationMethod": [_method(_OLD_PUB, "k1"), bad]}
    assert signing.resolve_issuer_keys(issuer, fetch=_Fetch(doc)) == (_OLD_PUB,)
    assert issuer not in signing._DID_FAIL_CACHE


@pytest.mark.parametrize(
    "doc",
    [None, [], "junk", {"verificationMethod": "junk"}, {"verificationMethod": {"id": "k1"}}],
    ids=["null", "a list", "a string", "methods as a string", "methods as an object"],
)
def test_a_document_of_the_wrong_shape_has_no_ed25519_key(doc):
    from gjallar.signing import extract_ed25519_keys_from_did

    with pytest.raises(ValueError, match="DID document has no Ed25519 verification method"):
        extract_ed25519_keys_from_did(doc)


def _rotation_gate(issuer: str, clock, mode: str = "strict"):
    from gjallar.harness import HarnessConfig
    from gjallar.harness.signature import SignatureGate

    cfg = HarnessConfig(
        signature_mode=mode, public_url="https://bella.example.com", issuer_did=issuer
    )
    return SignatureGate(cfg, None, clock=clock)


def _gate_ctx(proof: dict):
    from types import SimpleNamespace

    from gjallar.harness import GuardContext

    return GuardContext(
        message=KEYS["message"],
        agent_context=SimpleNamespace(task_id=KEYS["task_id"], message_id=""),
        client_ip="1.2.3.4",
        gjallar_meta={"invocationProof": proof},
        request_id="r1",
    )


def test_a_proof_by_the_new_key_is_accepted_after_exactly_one_refresh(monkeypatch):
    from gjallar import signing

    clock = _Clock(0.0)
    issuer = "did:web:rotation-gate.example.com"
    signing.prime_issuer_keys(issuer, [_OLD_PUB], clock=clock)
    fetch = _Fetch(_ROTATION_DOC)
    monkeypatch.setattr(signing, "_default_did_fetch", fetch)
    gate = _rotation_gate(issuer, clock)

    clock.now = 100.0
    assert gate.check(_gate_ctx(_key_proof(_NEW, "n-1"))) is True
    assert fetch.calls == 1
    assert gate.check(_gate_ctx(_key_proof(_NEW, "n-2"))) is True
    assert gate.check(_gate_ctx(_key_proof(_OLD, "n-3"))) is True
    assert fetch.calls == 1


@_UNUSABLE_CASES
def test_an_unusable_key_in_did_json_does_not_stop_the_new_key_being_fetched(monkeypatch, bad):
    from gjallar import signing

    clock = _Clock(0.0)
    issuer = "did:web:rotation-gate-unusable.example.com"
    fetch = _Fetch({"verificationMethod": [_method(_OLD_PUB, "k1"), bad]})
    monkeypatch.setattr(signing, "_default_did_fetch", fetch)
    monkeypatch.setattr(signing, "_ISSUER_KEY_CACHE", {})
    monkeypatch.setattr(signing, "_DID_FAIL_CACHE", {})
    monkeypatch.setattr(signing, "_DID_LAST_FETCH", {})
    gate = _rotation_gate(issuer, clock)

    assert gate.check(_gate_ctx(_key_proof(_OLD, "u-1"))) is True
    assert fetch.calls == 1
    fetch.doc = _ROTATION_DOC
    clock.now = 100.0
    assert gate.check(_gate_ctx(_key_proof(_NEW, "u-2"))) is True
    assert fetch.calls == 2


def test_a_forged_proof_refreshes_once_and_is_still_refused(monkeypatch):
    from gjallar import signing
    from gjallar.harness.errors import HarnessReject

    clock = _Clock(0.0)
    issuer = "did:web:rotation-gate-forged.example.com"
    signing.prime_issuer_keys(issuer, [_OLD_PUB], clock=clock)
    fetch = _Fetch(_doc(_OLD_PUB))
    monkeypatch.setattr(signing, "_default_did_fetch", fetch)
    gate = _rotation_gate(issuer, clock)
    forger = _seed_key(64)

    clock.now = 100.0
    with pytest.raises(HarnessReject) as first:
        gate.check(_gate_ctx(_key_proof(forger, "f-1")))
    assert (first.value.http_status, first.value.reason) == (401, "invalid_signature")
    embedded = _key_proof(forger, "f-2", embed=forger.public_key().public_bytes_raw())
    with pytest.raises(HarnessReject) as second:
        gate.check(_gate_ctx(embedded))
    assert second.value.reason == "untrusted_issuer_key"
    assert fetch.calls == 1


def test_a_proof_refused_for_another_reason_never_refreshes(monkeypatch):
    from gjallar import signing
    from gjallar.harness.errors import HarnessReject

    clock = _Clock(0.0)
    issuer = "did:web:rotation-gate-replay.example.com"
    signing.prime_issuer_keys(issuer, [_OLD_PUB], clock=clock)
    fetch = _Fetch(_ROTATION_DOC)
    monkeypatch.setattr(signing, "_default_did_fetch", fetch)
    gate = _rotation_gate(issuer, clock)

    clock.now = 100.0
    proof = _key_proof(_OLD, "r-1")
    assert gate.check(_gate_ctx(proof)) is True
    with pytest.raises(HarnessReject) as replay:
        gate.check(_gate_ctx(proof))
    assert "replay" in replay.value.reason
    assert fetch.calls == 0


# --- The proof's shape, checked before any I/O --------------------------------
#
# check_shape is what the server runs on the event loop before a call waits for
# anything: a proof that could never verify for this agent is refused there,
# through the same mode rule and the same 401 text as check().

_SHAPE_ISSUER = "did:web:shape.example.com"


def _no_keys(monkeypatch):
    from gjallar import signing

    def refuse(*_a, **_k):
        raise AssertionError("the shape check must do no I/O")

    monkeypatch.setattr(signing, "resolve_issuer_keys", refuse)
    monkeypatch.setattr(signing, "refresh_issuer_keys", refuse)
    monkeypatch.setattr(signing, "_default_did_fetch", refuse)


def _shaped(**changes) -> dict:
    proof = {**_key_proof(_OLD, "s-1"), "verificationMethod": f"{_SHAPE_ISSUER}#key-1"}
    claims = changes.pop("claims", None)
    if claims is not None:
        proof["claims"] = {**proof["claims"], **claims}
    return {**proof, **changes}


_BAD_SHAPES = {
    "a proof that is not an object": ("junk", "malformed proof"),
    "claims that are not an object": (_shaped() | {"claims": "junk"}, "malformed proof"),
    "no proofValue": ({k: v for k, v in _shaped().items() if k != "proofValue"}, "malformed proof"),
    "a proofValue that is not a string": (_shaped(proofValue={"v": "x"}), "malformed proof"),
    "another agent's DID": (
        _shaped(claims={"agentDid": "did:web:other-agent.example.com"}),
        "agentDid mismatch",
    ),
    "no agent DID": (
        {**_shaped(), "claims": {k: v for k, v in _shaped()["claims"].items() if k != "agentDid"}},
        "agentDid mismatch",
    ),
    "another issuer": (
        _shaped(verificationMethod="did:web:other-issuer.example.com#key-1"),
        "issuer mismatch",
    ),
    "an issuer that only starts like ours": (
        _shaped(verificationMethod=f"{_SHAPE_ISSUER}.evil.example.com#key-1"),
        "issuer mismatch",
    ),
    "a verificationMethod that is not a string": (
        _shaped(verificationMethod={"id": f"{_SHAPE_ISSUER}#key-1"}),
        "issuer mismatch",
    ),
}


def test_check_shape_passes_a_well_formed_proof_without_any_io(monkeypatch):
    _no_keys(monkeypatch)
    gate = _rotation_gate(_SHAPE_ISSUER, _Clock())
    assert gate.check_shape(_gate_ctx(_shaped())) is True
    # Gjallar has always named its issuer; a proof that names none is left to check().
    unnamed = {k: v for k, v in _shaped().items() if k != "verificationMethod"}
    assert gate.check_shape(_gate_ctx(unnamed)) is True
    assert gate.check_shape(_gate_ctx(_shaped(verificationMethod=_SHAPE_ISSUER))) is True


@pytest.mark.parametrize(("proof", "reason"), _BAD_SHAPES.values(), ids=_BAD_SHAPES.keys())
def test_check_shape_refuses_a_strict_proof_that_could_never_verify(monkeypatch, proof, reason):
    from gjallar.harness.errors import HarnessReject

    _no_keys(monkeypatch)
    gate = _rotation_gate(_SHAPE_ISSUER, _Clock())
    with pytest.raises(HarnessReject) as ei:
        gate.check_shape(_gate_ctx(proof))
    refusal = ei.value
    assert (refusal.http_status, refusal.rpc_code, refusal.reason) == (401, -32001, reason)
    assert refusal.what == f"invocationProof rejected: {reason}"
    assert refusal.request_id == "r1"


@pytest.mark.parametrize(("proof", "reason"), _BAD_SHAPES.values(), ids=_BAD_SHAPES.keys())
def test_check_shape_lets_warn_mode_through_unverified(monkeypatch, caplog, proof, reason):
    import logging

    _no_keys(monkeypatch)
    gate = _rotation_gate(_SHAPE_ISSUER, _Clock(), mode="warn")
    with caplog.at_level(logging.WARNING, logger="gjallar"):
        assert gate.check_shape(_gate_ctx(proof)) is False
    assert f"signature {reason} (allowed in warn mode) req=r1" in caplog.text


# `not proof`: an empty dict or list is no proof (npm mirrors this).
@pytest.mark.parametrize("proof", [None, "", {}, []], ids=repr)
def test_check_shape_refuses_a_missing_proof_by_the_mode(monkeypatch, caplog, proof):
    import logging

    from gjallar.harness.errors import HarnessReject

    _no_keys(monkeypatch)
    with pytest.raises(HarnessReject) as ei:
        _rotation_gate(_SHAPE_ISSUER, _Clock()).check_shape(_gate_ctx(proof))
    assert (ei.value.http_status, ei.value.reason, ei.value.what) == (
        401,
        "missing_proof",
        "request carried no invocationProof",
    )
    gate = _rotation_gate(_SHAPE_ISSUER, _Clock(), mode="warn")
    with caplog.at_level(logging.WARNING, logger="gjallar"):
        assert gate.check_shape(_gate_ctx(proof)) is False
    assert "signature missing_proof (allowed in warn mode) req=r1" in caplog.text


def test_check_shape_in_open_mode_has_nothing_to_verify(monkeypatch):
    _no_keys(monkeypatch)
    gate = _rotation_gate(_SHAPE_ISSUER, _Clock(), mode="open")
    assert gate.check_shape(_gate_ctx("junk")) is False
    assert gate.check_shape(_gate_ctx(_shaped())) is False


def test_check_shape_names_a_strict_agent_with_no_public_url(monkeypatch):
    from gjallar.harness import HarnessConfig
    from gjallar.harness.errors import HarnessReject
    from gjallar.harness.signature import SignatureGate

    _no_keys(monkeypatch)
    gate = SignatureGate(HarnessConfig(signature_mode="strict", issuer_did=_SHAPE_ISSUER), None)
    with pytest.raises(HarnessReject) as ei:
        gate.check_shape(_gate_ctx(_shaped()))
    assert (ei.value.http_status, ei.value.reason) == (500, "public_url_required")


def test_check_refuses_a_proof_naming_another_issuer(monkeypatch):
    """check() holds every proof to the shape check, so the gate used on its
    own decides as the server's admission does."""
    from gjallar import signing
    from gjallar.harness.errors import HarnessReject

    clock = _Clock()
    signing.prime_issuer_keys(_SHAPE_ISSUER, [_OLD_PUB], clock=clock)
    gate = _rotation_gate(_SHAPE_ISSUER, clock)
    assert gate.check(_gate_ctx(_shaped())) is True
    with pytest.raises(HarnessReject) as ei:
        gate.check(_gate_ctx(_shaped(verificationMethod="did:web:other.example.com#key-1")))
    assert ei.value.reason == "issuer mismatch"


def test_a_shape_refusal_reads_as_any_other_proof_refusal(monkeypatch):
    """One definition of the 401 text: the shape check and the full check say
    the same what, why and fix around their reason."""
    from gjallar import signing
    from gjallar.harness.errors import HarnessReject

    issuer = "did:web:shape-text.example.com"
    clock = _Clock()
    signing.prime_issuer_keys(issuer, [_OLD_PUB], clock=clock)
    gate = _rotation_gate(issuer, clock)
    with pytest.raises(HarnessReject) as shape:
        gate.check_shape(_gate_ctx(_shaped(verificationMethod="did:web:other.example.com")))
    with pytest.raises(HarnessReject) as full:
        gate.check(_gate_ctx(_key_proof(_NEW, "s-1")))
    assert full.value.reason == "invalid_signature"
    for refusal in (shape.value, full.value):
        assert refusal.what == f"invocationProof rejected: {refusal.reason}"
    assert shape.value.why == full.value.why
    assert shape.value.fix == full.value.fix


def test_a_lone_surrogate_is_a_message_that_does_not_match_not_a_crash():
    """UTF-8 has no bytes for one, so no proof can have been signed over it."""
    from gjallar.signing import _hash_content

    assert _hash_content("hi " + chr(0xD800)) != _hash_content("hi ?")
    assert _hash_content("hi " + chr(0xD800)) != _hash_content("hi " + chr(0xFFFD))
