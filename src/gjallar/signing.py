"""Signature verification for inbound Gjallar calls.

External agents receive ``/a2a`` requests from the Gjallar network — both
``message/send`` task invocations and ``agenthub/self_evaluate`` confidence
probes share the one endpoint via JSON-RPC method dispatch. Without
signature verification, agents have no way to tell a real Gjallar broadcast
from an attacker forging a request to harvest their LLM budget.

This module provides a small helper built on top of the SDK's optional
``cryptography`` dependency.  It is deliberately simple:

- Resolve Gjallar's public key by fetching the DID document at
  ``{base_url}/.well-known/did.json`` (Gjallar publishes this unchanged).
- Verify an Ed25519 signature over the canonicalized request body.
- Wrap the verification in a Starlette/FastAPI dependency that rejects
  unsigned or invalid requests with 401.

Usage from an SDK agent::

    from fastapi import Depends, FastAPI
    from gjallar.signing import require_gjallar_signature

    app = FastAPI()

    @app.post("/a2a", dependencies=[Depends(require_gjallar_signature)])
    async def handle_a2a(...): ...

If signature headers are absent AND
``settings.gjallar_signing_required`` is False, the dependency logs a
warning and allows the call through — this makes rollout safe: agents
on old Gjallar deployments still work, but once Gjallar starts signing
every outbound call, agents flip the flag and close the gate.
"""

from __future__ import annotations

import base64
import hashlib
import json as _json
import logging
import threading
import time as _time
from dataclasses import dataclass
from typing import Any

try:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    _HAS_CRYPTO = True
except ImportError:  # pragma: no cover — SDK may be used without crypto extras
    _HAS_CRYPTO = False
    Ed25519PublicKey = None  # type: ignore[assignment,misc]
    InvalidSignature = Exception  # type: ignore[assignment,misc]

logger = logging.getLogger(__name__)

# Standard HTTP headers the Gjallar issuer includes on every signed request.
HEADER_SIGNATURE = "X-Gjallar-Signature"
HEADER_KEY_ID = "X-Gjallar-Key-Id"
HEADER_BODY_SHA256 = "X-Gjallar-Body-Sha256"


@dataclass(frozen=True)
class SignatureVerificationResult:
    """Outcome of one verification check."""

    ok: bool
    reason: str | None = None


def _b64_decode(text: str) -> bytes:
    """Decode base64url or standard base64, tolerating missing padding."""
    text = text.strip()
    padding = "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(text + padding)
    except Exception:
        return base64.b64decode(text + padding)


def _sha256_hex(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


# Multicodec header for an Ed25519 public key (code 0xed, unsigned-varint
# encoded as the two bytes 0xed 0x01). Standard DID docs that use the
# Ed25519VerificationKey2020 type prepend this before base58btc-encoding.
_ED25519_MULTICODEC_PREFIX = b"\xed\x01"


def _decode_base58btc_ed25519(body: str) -> bytes:
    """Decode the base58btc body of a 'z'-multibase Ed25519 key to raw bytes.

    Strips the 0xed01 Ed25519 multicodec header (the spec-compliant
    Ed25519VerificationKey2020 form), tolerating a bare 32-byte body too. The
    strip is length-gated: a prefixed key is exactly 34 bytes and a bare key
    exactly 32, so a bare key that happens to START with 0xed01 (~1/65536 of
    keys) is never mis-stripped to 30 bytes and falsely rejected. Raises
    ValueError if base58 is unavailable or the decoded key is not 32 bytes.
    """
    try:
        import base58  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - base58 is a declared dep
        raise ValueError(
            "base58 is required to decode base58btc ('z') multibase keys; "
            "install it with `pip install base58`"
        ) from exc
    decoded = bytes(base58.b58decode(body))
    if len(decoded) == 34 and decoded[:2] == _ED25519_MULTICODEC_PREFIX:
        decoded = decoded[2:]
    if len(decoded) != 32:
        raise ValueError(
            f"base58btc Ed25519 key decoded to {len(decoded)} bytes, expected 32"
        )
    return decoded


def verify_signature(
    *,
    body: bytes,
    signature_b64: str,
    public_key_pem: str | None = None,
    public_key_bytes: bytes | None = None,
) -> SignatureVerificationResult:
    """Verify a detached Ed25519 signature over ``body``.

    Exactly one of ``public_key_pem`` or ``public_key_bytes`` must be provided.
    ``public_key_bytes`` expects the raw 32-byte public key (Gjallar's DID
    resolution format).

    Returns :class:`SignatureVerificationResult` with ``ok=True`` iff the
    signature is valid.  Never raises on bad signatures — callers can decide
    whether to 401 or fall back to a warning.
    """
    if not _HAS_CRYPTO or Ed25519PublicKey is None:
        return SignatureVerificationResult(
            False, "cryptography package not installed on this agent",
        )
    try:
        signature = _b64_decode(signature_b64)
    except Exception as exc:  # noqa: BLE001
        return SignatureVerificationResult(False, f"malformed signature: {exc}")

    try:
        if public_key_bytes is not None:
            pubkey = Ed25519PublicKey.from_public_bytes(public_key_bytes)
        elif public_key_pem is not None:
            # PEM isn't native for Ed25519 raw keys; fall back to Ed25519 derived from X25519-style PEM
            # via serialization helpers.  Most operators will just hand us the raw bytes.
            from cryptography.hazmat.primitives.serialization import load_pem_public_key
            loaded = load_pem_public_key(public_key_pem.encode())
            if not isinstance(loaded, Ed25519PublicKey):
                return SignatureVerificationResult(
                    False, "public key PEM is not Ed25519",
                )
            pubkey = loaded
        else:
            return SignatureVerificationResult(
                False, "no public key provided to verify_signature",
            )
    except Exception as exc:  # noqa: BLE001
        return SignatureVerificationResult(False, f"bad public key: {exc}")

    try:
        pubkey.verify(signature, body)
    except InvalidSignature:
        return SignatureVerificationResult(False, "signature does not match body")
    except Exception as exc:  # noqa: BLE001
        return SignatureVerificationResult(False, f"verify raised: {exc}")

    return SignatureVerificationResult(True)


def extract_ed25519_key_from_did(did_document: dict[str, Any]) -> bytes:
    """Pull the first Ed25519VerificationKey2020-style raw key out of a DID doc.

    Gjallar publishes its DID at ``/.well-known/did.json`` with a
    ``verificationMethod`` array.  This helper reaches for the first entry
    whose ``type`` contains ``Ed25519`` and pulls the
    ``publicKeyMultibase`` / ``publicKeyBase64`` / ``publicKeyJwk`` form.

    Returns the raw 32-byte Ed25519 public key. Raises ValueError on any
    malformed document so callers can fail fast with a clear message.
    """
    methods = did_document.get("verificationMethod") or []
    for method in methods:
        type_str = str(method.get("type", ""))
        jwk = method.get("publicKeyJwk") or {}
        is_ed25519_type = "Ed25519" in type_str
        is_ed25519_jwk = (
            jwk.get("kty") == "OKP"
            and jwk.get("crv") == "Ed25519"
            and "x" in jwk
        )
        if not (is_ed25519_type or is_ed25519_jwk):
            continue
        # publicKeyMultibase. Gjallar's own did.json (credential_service.
        # get_did_document) emits the spec-compliant "z" (base58btc) form the
        # Ed25519VerificationKey2020 type mandates: base58btc over the raw key
        # prefixed with the 0xed01 Ed25519 multicodec header. The 0xed01 header
        # MUST be stripped to recover the bare 32-byte key. The legacy "u"
        # (base64url) form is still accepted for did.json documents Gjallar
        # served before the Seam-B fix (see gjallar-api COORDINATION.md).
        multibase = method.get("publicKeyMultibase")
        if isinstance(multibase, str) and multibase.startswith("u"):
            return _b64_decode(multibase[1:])
        if isinstance(multibase, str) and multibase.startswith("z"):
            return _decode_base58btc_ed25519(multibase[1:])
        if isinstance(method.get("publicKeyBase64"), str):
            return _b64_decode(method["publicKeyBase64"])
        if is_ed25519_jwk:
            return _b64_decode(jwk["x"])
    raise ValueError("DID document has no Ed25519 verification method")


# ===========================================================================
# invocationProof verification (the body-embedded W3C VC proof the network
# actually sends — distinct from the header-detached path above, which is kept
# importable for the deploy_agents regression test but is NOT what gjallar-api
# emits per invocation).
# ===========================================================================


def jcs_canonical(obj: dict) -> bytes:
    """RFC 8785 JSON Canonicalization Scheme — byte-identical to gjallar-api's
    ``credential_service._canonical_bytes``. BOTH sides of sign/verify MUST use
    this exact encoding or every signature check fails."""
    return _json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("utf-8")


def _hash_content(message: str) -> str:
    """Mirror gjallar-api ``CredentialService.hash_content`` — note the
    ``sha256:`` prefix, which the binding check depends on."""
    return "sha256:" + hashlib.sha256(message.encode("utf-8")).hexdigest()


def _did_web_to_url(issuer_did: str) -> str:
    """did:web:gjallarai.com → https://gjallarai.com/.well-known/did.json
    did:web:host%3A8080:a:b → https://host:8080/a/b/did.json (per did:web spec)."""
    body = issuer_did.removeprefix("did:web:")
    domain, *segments = body.split(":")
    domain = domain.replace("%3A", ":")
    base = "https://" + domain
    if segments:
        return base + "/" + "/".join(segments) + "/did.json"
    return base + "/.well-known/did.json"


def _did_web_from_url(url: str) -> str:
    """Inverse of ``_did_web_to_url`` for an agent deriving its OWN did:web from
    its public endpoint, so the proof's ``agentDid`` binding can be checked."""
    from urllib.parse import urlparse

    p = urlparse(url)
    if not p.hostname:
        return ""
    domain = p.hostname
    if p.port and p.port not in (80, 443):
        domain += f"%3A{p.port}"
    path = p.path.strip("/")
    if path:
        domain += ":" + path.replace("/", ":")
    return f"did:web:{domain}"


_DID_CACHE: dict[str, tuple[bytes, float]] = {}
_DID_FAIL_CACHE: dict[str, float] = {}
_DID_TTL_S = 3600.0
_DID_FAIL_TTL_S = 30.0
_DID_MAX_BYTES = 64 * 1024
# Per-issuer single-flight locks: SignatureGate.check runs concurrently in up
# to GJALLAR_HANDLER_CONCURRENCY worker threads, and without coalescing a
# cold/expired cache turns into a thundering herd — every concurrent request
# issues its own blocking 5s DID fetch while holding a handler-limiter token,
# stalling the whole pool for the duration. One lock per issuer_did (an agent
# configures exactly one), created under a guard lock; cache hits stay lock-free.
_DID_LOCKS: dict[str, threading.Lock] = {}
_DID_LOCKS_GUARD = threading.Lock()


def _did_lock(issuer_did: str) -> threading.Lock:
    with _DID_LOCKS_GUARD:
        lock = _DID_LOCKS.get(issuer_did)
        if lock is None:
            lock = threading.Lock()
            _DID_LOCKS[issuer_did] = lock
        return lock


def _cached_issuer_key(issuer_did: str, now: float) -> bytes | None:
    """Probe both DID caches: return the positively-cached key, raise on a
    fresh negative-cache entry, or return None when a real fetch is needed.
    Shared by resolve_issuer_key's lock-free fast path and its under-lock
    re-check, so the two can never drift apart."""
    cached = _DID_CACHE.get(issuer_did)
    if cached and now - cached[1] < _DID_TTL_S:
        return cached[0]
    failed_at = _DID_FAIL_CACHE.get(issuer_did)
    if failed_at is not None and now - failed_at < _DID_FAIL_TTL_S:
        raise RuntimeError(f"issuer {issuer_did} unresolved (negative-cached)")
    return None


def _default_did_fetch(url: str) -> dict:
    """Default DID fetch: short timeout, raise on non-2xx, cap the parsed body so
    a captive-portal / oversized response can't blow memory or pass silently."""
    import httpx

    resp = httpx.get(url, timeout=5)
    resp.raise_for_status()
    raw = resp.content[:_DID_MAX_BYTES]
    return _json.loads(raw)


def _warn_on_did_id_mismatch(issuer_did: str, doc: dict) -> None:
    """Log when a fetched DID document names a DID other than the one asked for.

    did:web says a document's own ``id`` must equal the DID that resolved it, so
    a mismatch means the issuer is misconfigured — most often a deploy running
    older config than the host it answers on. Gjallar's own production served
    ``did:web:gjallar.io`` from gjallarai.com for weeks and nothing anywhere
    said so, which is why this exists.

    Deliberately a WARNING, not a rejection. The key we are about to use came
    from whatever host the DID names, so honouring it is no less safe than
    before this check existed; refusing instead would take every strict-mode
    agent offline the moment the issuer's deploy lagged its config, turning a
    cosmetic misconfiguration into an outage. Loud, not fatal.
    """
    declared = doc.get("id") if isinstance(doc, dict) else None
    if declared and declared != issuer_did:
        logger.warning(
            "DID document mismatch: resolved %s but the document calls itself "
            "%s. Using its key anyway. The issuer is probably running older "
            "config than the host it answers on; a spec-compliant third-party "
            "resolver would reject this document outright.",
            issuer_did,
            declared,
        )

def resolve_issuer_key(issuer_did: str, *, fetch=None, clock=_time.monotonic) -> bytes:
    """Resolve Gjallar's canonical Ed25519 public key from its DID document.

    Positively cached with a TTL. Failures are **negatively** cached for a short
    window so a slow/down issuer is fetched at most once per interval instead of
    blocking every inbound call (an availability DoS). ``fetch`` is injectable
    for tests.
    """
    key = _cached_issuer_key(issuer_did, clock())
    if key is not None:
        return key
    if fetch is None:
        fetch = _default_did_fetch
    with _did_lock(issuer_did):
        # Double-checked: another worker may have resolved (or negative-cached)
        # this issuer while we waited for the lock — re-read both caches so a
        # cold-cache stampede collapses to ONE network fetch instead of one
        # blocking 5s fetch per concurrent handler thread.
        now = clock()
        key = _cached_issuer_key(issuer_did, now)
        if key is not None:
            return key
        try:
            doc = fetch(_did_web_to_url(issuer_did))
            _warn_on_did_id_mismatch(issuer_did, doc)
            key = extract_ed25519_key_from_did(doc)
        except Exception:
            _DID_FAIL_CACHE[issuer_did] = now
            raise
        _DID_CACHE[issuer_did] = (key, now)
        _DID_FAIL_CACHE.pop(issuer_did, None)
        return key


def verify_invocation_proof(
    proof: dict,
    *,
    message: str,
    task_id: str,
    agent_did: str,
    resolved_key: bytes,
    seen_nonces: set,
) -> SignatureVerificationResult:
    """Verify an inbound ``invocationProof`` OFFLINE against Gjallar's CANONICAL
    key.

    SECURITY: this deliberately does NOT mirror gjallar-api's own
    ``verify_invocation_proof``, which trusts the embedded ``publicKeyBase64``
    (safe only for verifying one's own receipts). For an external agent that is
    a forgery hole — an attacker self-signs with their own key and embeds it.
    Here the signature is verified against ``resolved_key`` (fetched from the
    issuer's did.json), and any embedded key must EQUAL it. Then the proof is
    bound to this exact call via messageHash / taskId / agentDid, and replayed
    nonces are rejected.
    """
    if not _HAS_CRYPTO or Ed25519PublicKey is None:
        return SignatureVerificationResult(False, "cryptography package not installed on this agent")

    claims = proof.get("claims")
    sig_b64 = proof.get("proofValue")
    if not isinstance(claims, dict) or not sig_b64:
        return SignatureVerificationResult(False, "malformed proof")

    embedded = proof.get("publicKeyBase64")
    if embedded:
        try:
            if _b64_decode(embedded) != resolved_key:
                return SignatureVerificationResult(False, "untrusted_issuer_key")
        except Exception:  # noqa: BLE001
            return SignatureVerificationResult(False, "untrusted_issuer_key")

    try:
        pubkey = Ed25519PublicKey.from_public_bytes(resolved_key)
        pubkey.verify(_b64_decode(sig_b64), jcs_canonical(claims))
    except InvalidSignature:
        return SignatureVerificationResult(False, "invalid_signature")
    except Exception as exc:  # noqa: BLE001
        return SignatureVerificationResult(False, f"verify error: {exc}")

    # Structural completeness — every binding field must be present and
    # non-empty, and messageHash must be sha256-prefixed. Cheap defense-in-depth
    # so a None/empty field can never enter the replay cache or vacuously
    # "match" (e.g. a missing nonce becoming a single shared sentinel).
    for field in ("nonce", "taskId", "agentDid", "messageHash"):
        if not claims.get(field):
            return SignatureVerificationResult(False, f"incomplete_claims:{field}")
    if not str(claims["messageHash"]).startswith("sha256:"):
        return SignatureVerificationResult(False, "bad_messageHash_format")

    # Bind the proof to THIS call.
    if claims.get("messageHash") != _hash_content(message):
        return SignatureVerificationResult(False, "messageHash mismatch")
    if claims.get("taskId") != task_id:
        return SignatureVerificationResult(False, "taskId mismatch")
    if claims.get("agentDid") != agent_did:
        return SignatureVerificationResult(False, "agentDid mismatch")

    nonce = claims.get("nonce")
    # Atomic check-and-record when the cache supports it (NonceCache does):
    # requests run concurrently in the server threadpool, and a separate
    # `in` + `add` lets N simultaneous replays of one captured proof all
    # pass the check before any records the nonce (TOCTOU). The plain-set
    # fallback keeps unit tests and legacy callers working.
    add_if_absent = getattr(seen_nonces, "add_if_absent", None)
    if add_if_absent is not None:
        if not add_if_absent(nonce):
            return SignatureVerificationResult(False, "replay: nonce already seen")
        return SignatureVerificationResult(True)
    if nonce in seen_nonces:
        return SignatureVerificationResult(False, "replay: nonce already seen")
    seen_nonces.add(nonce)
    return SignatureVerificationResult(True)
