"""invocationProof verification — pinned to a golden vector from gjallar-api."""

from __future__ import annotations

import base64
import contextlib as _contextlib
import json
import pathlib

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


def _resolve_patch(monkeypatch):
    import gjallar.signing as s

    monkeypatch.setattr(
        s,
        "resolve_issuer_key",
        lambda did, **k: extract_ed25519_key_from_did(VEC["did_document"]),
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
    from gjallar.harness import HarnessConfig

    _resolve_patch(monkeypatch)
    agent = build_agent(
        name="Bella",
        handler=lambda m: "booked",
        harness=HarnessConfig(signature_mode="strict", public_url="https://bella.example.com"),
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
    from gjallar.harness import HarnessConfig

    _resolve_patch(monkeypatch)
    agent = build_agent(
        name="Bella",
        handler=lambda m: "booked",
        harness=HarnessConfig(signature_mode="strict", public_url="https://bella.example.com"),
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
