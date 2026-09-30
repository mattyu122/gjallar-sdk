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

    monkeypatch.setattr(s, "resolve_issuer_key", lambda did, **k: pub)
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
