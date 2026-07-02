"""invocationProof verification — pinned to a golden vector from gjallar-api."""

from __future__ import annotations

import base64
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


def test_golden_did_resolves_to_issuer_key():
    key = _resolved_key()
    assert base64.urlsafe_b64encode(key).rstrip(b"=").decode() == VEC["issuer_public_key_b64"]


# --- Task 15: verify_invocation_proof ---------------------------------------


def test_valid_proof_passes():
    res = verify_invocation_proof(
        VEC["invocationProof"], message=VEC["message"], task_id=VEC["task_id"],
        agent_did=VEC["agent_did"], resolved_key=_resolved_key(), seen_nonces=set(),
    )
    assert res.ok is True


def test_wrong_message_fails_on_binding():
    res = verify_invocation_proof(
        VEC["invocationProof"], message="different message", task_id=VEC["task_id"],
        agent_did=VEC["agent_did"], resolved_key=_resolved_key(), seen_nonces=set(),
    )
    assert res.ok is False and "messageHash" in (res.reason or "")


def test_wrong_agent_did_fails():
    res = verify_invocation_proof(
        VEC["invocationProof"], message=VEC["message"], task_id=VEC["task_id"],
        agent_did="did:web:attacker.example.com", resolved_key=_resolved_key(), seen_nonces=set(),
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
        forged, message=VEC["message"], task_id=VEC["task_id"], agent_did=VEC["agent_did"],
        resolved_key=_resolved_key(), seen_nonces=set(),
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
        forged, message=VEC["message"], task_id=VEC["task_id"], agent_did=VEC["agent_did"],
        resolved_key=_resolved_key(), seen_nonces=set(),
    )
    assert res.ok is False and res.reason == "invalid_signature"


def test_replayed_nonce_rejected():
    seen: set = set()
    ok1 = verify_invocation_proof(
        VEC["invocationProof"], message=VEC["message"], task_id=VEC["task_id"],
        agent_did=VEC["agent_did"], resolved_key=_resolved_key(), seen_nonces=seen,
    )
    ok2 = verify_invocation_proof(
        VEC["invocationProof"], message=VEC["message"], task_id=VEC["task_id"],
        agent_did=VEC["agent_did"], resolved_key=_resolved_key(), seen_nonces=seen,
    )
    assert ok1.ok is True
    assert ok2.ok is False and "replay" in (ok2.reason or "")


# --- Task 16: SignatureGate wired into the server ---------------------------


def _resolve_patch(monkeypatch):
    import gjallar.signing as s
    monkeypatch.setattr(
        s, "resolve_issuer_key",
        lambda did, **k: extract_ed25519_key_from_did(VEC["did_document"]),
    )


def test_strict_mode_rejects_unsigned_call():
    from starlette.testclient import TestClient

    from gjallar import build_agent
    from gjallar.harness import HarnessConfig

    agent = build_agent(
        name="B", handler=lambda m: "ok",
        harness=HarnessConfig(signature_mode="strict", public_url="https://bella.example.com"),
    )
    client = TestClient(agent.create_app())
    body = {"jsonrpc": "2.0", "id": "1", "method": "message/send",
            "params": {"message": {"parts": [{"kind": "text", "text": "hi"}]}}}
    resp = client.post("/a2a", json=body)
    assert resp.status_code == 401
    assert resp.json()["error"]["data"]["reason"] == "missing_proof"


def test_open_mode_allows_unsigned():
    from starlette.testclient import TestClient

    from gjallar import build_agent

    agent = build_agent(name="B", handler=lambda m: "ok", signature_mode="open")
    client = TestClient(agent.create_app())
    body = {"jsonrpc": "2.0", "id": "1", "method": "message/send",
            "params": {"message": {"parts": [{"kind": "text", "text": "hi"}]}}}
    assert "result" in client.post("/a2a", json=body).json()


def test_strict_mode_accepts_valid_signed_call(monkeypatch):
    from starlette.testclient import TestClient

    from gjallar import build_agent
    from gjallar.harness import HarnessConfig

    _resolve_patch(monkeypatch)
    agent = build_agent(
        name="Bella", handler=lambda m: "booked",
        harness=HarnessConfig(signature_mode="strict", public_url="https://bella.example.com"),
    )
    client = TestClient(agent.create_app())
    body = {
        "jsonrpc": "2.0", "id": "1", "method": "message/send",
        "params": {
            "message": {
                "parts": [{"kind": "text", "text": VEC["message"]}],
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
        name="Bella", handler=lambda m: "booked",
        harness=HarnessConfig(signature_mode="strict", public_url="https://bella.example.com"),
    )
    client = TestClient(agent.create_app())
    body = {
        "jsonrpc": "2.0", "id": "1", "method": "message/send",
        "params": {
            "message": {
                "parts": [{"kind": "text", "text": "TAMPERED — not the signed message"}],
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
        name="B", handler=lambda m: "ok",
        harness=HarnessConfig(signature_mode="auto", public_url="https://bella.example.com"),
    )
    client = TestClient(agent.create_app())
    body = {"jsonrpc": "2.0", "id": "1", "method": "message/send",
            "params": {"message": {"parts": [{"kind": "text", "text": "hi"}]}}}
    resp = client.post("/a2a", json=body)
    assert resp.status_code == 401
    assert resp.json()["error"]["data"]["reason"] == "missing_proof"


def test_auto_without_public_url_warns_and_allows():
    # Local dev: no public_url → warn → unsigned allowed (frictionless).
    from starlette.testclient import TestClient

    from gjallar import build_agent

    agent = build_agent(name="B", handler=lambda m: "ok")  # auto default, no public_url
    client = TestClient(agent.create_app())
    body = {"jsonrpc": "2.0", "id": "1", "method": "message/send",
            "params": {"message": {"parts": [{"kind": "text", "text": "hi"}]}}}
    assert "result" in client.post("/a2a", json=body).json()


def test_strict_without_public_url_is_a_loud_config_error():
    from starlette.testclient import TestClient

    from gjallar import build_agent
    from gjallar.harness import HarnessConfig

    agent = build_agent(name="B", handler=lambda m: "ok",
                        harness=HarnessConfig(signature_mode="strict"))  # no public_url
    client = TestClient(agent.create_app())
    body = {"jsonrpc": "2.0", "id": "1", "method": "message/send",
            "params": {"message": {"parts": [{"kind": "text", "text": "hi"}]}}}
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
        proof, message="m", task_id="t", agent_did="did:web:x",
        resolved_key=pub, seen_nonces=set(),
    )
    assert res.ok is False and "incomplete_claims" in (res.reason or "")
