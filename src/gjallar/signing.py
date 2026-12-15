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
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import islice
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
        raise ValueError(f"base58btc Ed25519 key decoded to {len(decoded)} bytes, expected 32")
    return decoded


def _check_ed25519_key_length(key: bytes) -> bytes:
    if len(key) != 32:
        raise ValueError(f"an Ed25519 public key is 32 bytes, not {len(key)}")
    return key


def _iter_ed25519_keys(did_document: dict[str, Any]) -> Iterator[tuple[str, bytes | ValueError]]:
    """Yield every Ed25519 verification method's label and raw key, in
    document order, or the ValueError that makes its key unusable. Each is
    decoded only when it is asked for. A value of the wrong JSON type counts
    as absent, so an entry of the wrong shape is never an Ed25519 method."""
    methods = did_document.get("verificationMethod") if isinstance(did_document, dict) else None
    for index, method in enumerate(methods if isinstance(methods, list) else []):
        if not isinstance(method, dict):
            continue
        type_str = method.get("type")
        jwk = method.get("publicKeyJwk")
        jwk = jwk if isinstance(jwk, dict) else {}
        is_ed25519_type = isinstance(type_str, str) and "Ed25519" in type_str
        is_ed25519_jwk = jwk.get("kty") == "OKP" and jwk.get("crv") == "Ed25519" and "x" in jwk
        if not (is_ed25519_type or is_ed25519_jwk):
            continue
        method_id = method.get("id")
        label = method_id if isinstance(method_id, str) else f"verificationMethod[{index}]"
        # publicKeyMultibase. Gjallar's own did.json (credential_service.
        # get_did_document) emits the spec-compliant "z" (base58btc) form the
        # Ed25519VerificationKey2020 type mandates: base58btc over the raw key
        # prefixed with the 0xed01 Ed25519 multicodec header. The 0xed01 header
        # MUST be stripped to recover the bare 32-byte key. The legacy "u"
        # (base64url) form is still accepted for did.json documents Gjallar
        # served before the Seam-B fix (see gjallar-api COORDINATION.md).
        multibase = method.get("publicKeyMultibase")
        try:
            if isinstance(multibase, str) and multibase.startswith("u"):
                key = _b64_decode(multibase[1:])
            elif isinstance(multibase, str) and multibase.startswith("z"):
                key = _decode_base58btc_ed25519(multibase[1:])
            elif isinstance(method.get("publicKeyBase64"), str):
                key = _b64_decode(method["publicKeyBase64"])
            elif is_ed25519_jwk:
                if not isinstance(jwk["x"], str):
                    raise ValueError("the publicKeyJwk x is not a string")
                key = _b64_decode(jwk["x"])
            else:
                continue
            yield label, _check_ed25519_key_length(key)
        except ValueError as exc:
            yield label, exc


def extract_ed25519_keys_from_did(did_document: dict[str, Any]) -> tuple[bytes, ...]:
    """Every usable Ed25519 raw key in a DID doc, in document order.

    Gjallar rotates its signing key by publishing the old key and the new one
    side by side, so an agent trusts every key its did.json lists, looking at
    the first ``MAX_ISSUER_KEYS``. One whose key does not decode to 32 bytes
    is skipped with a warning: the keys beside it stay trusted, so one bad
    entry can neither take the issuer offline nor stop a later proof from
    failing for a reason that re-fetches did.json. Raises ValueError when the
    document has no Ed25519 key, or the first entry's error when none is
    usable.
    """
    keys: list[bytes] = []
    unusable: list[tuple[str, ValueError]] = []
    for label, key in islice(_iter_ed25519_keys(did_document), MAX_ISSUER_KEYS):
        if isinstance(key, ValueError):
            unusable.append((label, key))
        else:
            keys.append(key)
    if not keys:
        if unusable:
            raise unusable[0][1]
        raise ValueError("DID document has no Ed25519 verification method")
    for label, exc in unusable:
        logger.warning("Skipping the Ed25519 key %s in the DID document: %s", label, exc)
    return tuple(keys)


def extract_ed25519_key_from_did(did_document: dict[str, Any]) -> bytes:
    """Pull the first Ed25519VerificationKey2020-style raw key out of a DID doc.

    Gjallar publishes its DID at ``/.well-known/did.json`` with a
    ``verificationMethod`` array.  This helper reaches for the first entry
    whose ``type`` contains ``Ed25519`` and pulls the
    ``publicKeyMultibase`` / ``publicKeyBase64`` / ``publicKeyJwk`` form.
    The signature gate trusts every such key
    (:func:`extract_ed25519_keys_from_did`); this one returns the first of
    them.

    Returns the raw 32-byte Ed25519 public key. Raises ValueError when the
    document has no usable key so callers can fail fast with a clear message.
    """
    return extract_ed25519_keys_from_did(did_document)[0]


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
    ``sha256:`` prefix, which the binding check depends on. A lone surrogate has
    no UTF-8 bytes, so nothing signed can match a message holding one; it hashes
    to a value of its own instead of raising."""
    return "sha256:" + hashlib.sha256(message.encode("utf-8", "surrogatepass")).hexdigest()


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


# Gjallar's signing keys, during a rotation as at any other time: every
# Ed25519 key in its did.json is trusted (at most MAX_ISSUER_KEYS), and a proof
# refused for one of REFRESH_REASONS makes the gate re-fetch did.json, at most
# once per ISSUER_REFRESH_MIN_INTERVAL_S per issuer. Without the re-fetch an
# agent would refuse Gjallar's new key for up to _DID_TTL_S after a rotation.
MAX_ISSUER_KEYS = 8
ISSUER_REFRESH_MIN_INTERVAL_S = 30.0
REFRESH_REASONS = frozenset({"invalid_signature", "untrusted_issuer_key"})

_ISSUER_KEY_CACHE: dict[str, tuple[tuple[bytes, ...], float]] = {}
_DID_FAIL_CACHE: dict[str, float] = {}
# When each issuer's did.json was last fetched (or primed), whether the fetch
# worked or not: the refresh interval counts from here.
_DID_LAST_FETCH: dict[str, float] = {}
_DID_TTL_S = 3600.0
_DID_FAIL_TTL_S = 30.0
_DID_MAX_BYTES = 64 * 1024
# Per-issuer single-flight locks: SignatureGate.check runs concurrently in up
# to twice GJALLAR_HANDLER_CONCURRENCY worker threads (the task slots, plus the
# eval_llm's own), and without coalescing a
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


def _cached_issuer_keys(issuer_did: str, now: float) -> tuple[bytes, ...] | None:
    """Probe both DID caches: return the positively-cached keys, raise on a
    fresh negative-cache entry, or return None when a real fetch is needed.
    Shared by resolve_issuer_keys's lock-free fast path and its under-lock
    re-check, so the two can never drift apart."""
    cached = _ISSUER_KEY_CACHE.get(issuer_did)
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


def _fetch_issuer_keys(issuer_did: str, fetch) -> tuple[bytes, ...]:
    doc = fetch(_did_web_to_url(issuer_did))
    _warn_on_did_id_mismatch(issuer_did, doc)
    return extract_ed25519_keys_from_did(doc)


def resolve_issuer_keys(issuer_did: str, *, fetch=None, clock=_time.monotonic) -> tuple[bytes, ...]:
    """Resolve every Ed25519 key in Gjallar's DID document, in document order.

    Positively cached with a TTL. Failures are **negatively** cached for a short
    window so a slow/down issuer is fetched at most once per interval instead of
    blocking every inbound call (an availability DoS). ``fetch`` is injectable
    for tests.
    """
    keys = _cached_issuer_keys(issuer_did, clock())
    if keys is not None:
        return keys
    if fetch is None:
        fetch = _default_did_fetch
    with _did_lock(issuer_did):
        # Double-checked: another worker may have resolved (or negative-cached)
        # this issuer while we waited for the lock — re-read both caches so a
        # cold-cache stampede collapses to ONE network fetch instead of one
        # blocking 5s fetch per concurrent handler thread.
        now = clock()
        keys = _cached_issuer_keys(issuer_did, now)
        if keys is not None:
            return keys
        try:
            keys = _fetch_issuer_keys(issuer_did, fetch)
        except Exception:
            _DID_FAIL_CACHE[issuer_did] = now
            _DID_LAST_FETCH[issuer_did] = now
            raise
        _ISSUER_KEY_CACHE[issuer_did] = (keys, now)
        _DID_FAIL_CACHE.pop(issuer_did, None)
        _DID_LAST_FETCH[issuer_did] = now
        return keys


def resolve_issuer_key(issuer_did: str, *, fetch=None, clock=_time.monotonic) -> bytes:
    """Resolve Gjallar's first Ed25519 public key from its DID document.

    The single-key form of :func:`resolve_issuer_keys`, sharing its caches.
    """
    return resolve_issuer_keys(issuer_did, fetch=fetch, clock=clock)[0]


def refresh_issuer_keys(issuer_did: str, *, fetch=None, clock=_time.monotonic) -> tuple[bytes, ...]:
    """Re-fetch Gjallar's DID document after a proof failed for a key reason.

    Returns the keys trusted afterwards. The document is fetched at most once
    per ``ISSUER_REFRESH_MIN_INTERVAL_S`` per issuer, counted from its last
    fetch or prime, and that check runs before the lock is taken. While a
    fetch for the issuer is in flight, a refresh returns the keys already
    trusted instead of waiting for it, so a flood of forged proofs never
    queues on the lock and concurrent refreshes collapse into one fetch. A
    failed refresh keeps the keys already trusted and is not
    negative-cached; it still counts toward the interval. An issuer the cache
    does not hold (its keys came from somewhere else) is never fetched, and
    the result is empty.
    """
    cached = _ISSUER_KEY_CACHE.get(issuer_did)
    if cached is None:
        return ()
    last = _DID_LAST_FETCH.get(issuer_did)
    if last is not None and clock() - last < ISSUER_REFRESH_MIN_INTERVAL_S:
        return cached[0]
    if fetch is None:
        fetch = _default_did_fetch
    lock = _did_lock(issuer_did)
    # A fetch for this issuer is in flight: answer from the keys already
    # trusted rather than hold a worker thread until it lands.
    if not lock.acquire(blocking=False):
        return _ISSUER_KEY_CACHE[issuer_did][0]
    try:
        # Another worker may have refreshed just before we took the lock.
        now = clock()
        last = _DID_LAST_FETCH.get(issuer_did)
        if last is not None and now - last < ISSUER_REFRESH_MIN_INTERVAL_S:
            return _ISSUER_KEY_CACHE[issuer_did][0]
        try:
            keys = _fetch_issuer_keys(issuer_did, fetch)
        except Exception as exc:  # noqa: BLE001 - keep the keys already trusted
            logger.warning(
                "Could not refresh the keys of %s (%s); keeping the keys already trusted.",
                issuer_did,
                type(exc).__name__,
            )
            _DID_LAST_FETCH[issuer_did] = now
            return _ISSUER_KEY_CACHE[issuer_did][0]
        _ISSUER_KEY_CACHE[issuer_did] = (keys, now)
        _DID_LAST_FETCH[issuer_did] = now
        return keys
    finally:
        lock.release()


def prime_issuer_keys(issuer_did: str, keys: Sequence[bytes], *, clock=_time.monotonic) -> None:
    """Trust ``keys`` for ``issuer_did`` as if its did.json had just been fetched.

    A public seam for tests and operations: a hermetic test, or an agent that
    must start without reaching did.json, primes the keys instead. They stay
    trusted for the usual cache TTL and are refreshed as fetched keys are.
    Raises TypeError or ValueError for keys that could never verify a proof.
    """
    primed = tuple(keys)
    for key in primed:
        if not isinstance(key, bytes | bytearray):
            raise TypeError("issuer keys must be bytes")
        _check_ed25519_key_length(key)
    if not 1 <= len(primed) <= MAX_ISSUER_KEYS:
        raise ValueError(f"prime between 1 and {MAX_ISSUER_KEYS} issuer keys, not {len(primed)}")
    now = clock()
    with _did_lock(issuer_did):
        _ISSUER_KEY_CACHE[issuer_did] = (tuple(bytes(k) for k in primed), now)
        _DID_FAIL_CACHE.pop(issuer_did, None)
        _DID_LAST_FETCH[issuer_did] = now


# The claims that tie a proof to one call's id. A proof must carry at least
# one; each one it carries must equal the call's value. Legacy proofs bind
# taskId; an A2A 1.0 first send carries no taskId (the agent mints it), so the
# network binds messageId there, and both on a 1.0 continuation.
_BINDING_CLAIMS: tuple[str, ...] = ("taskId", "messageId")


def verify_invocation_proof(
    proof: dict,
    *,
    message: str,
    task_id: str,
    agent_did: str,
    seen_nonces: set,
    resolved_key: bytes | None = None,
    resolved_keys: Sequence[bytes] = (),
    message_id: str | None = None,
) -> SignatureVerificationResult:
    """Verify an inbound ``invocationProof`` OFFLINE against Gjallar's CANONICAL
    keys.

    SECURITY: this deliberately does NOT mirror gjallar-api's own
    ``verify_invocation_proof``, which trusts the embedded ``publicKeyBase64``
    (safe only for verifying one's own receipts). For an external agent that is
    a forgery hole — an attacker self-signs with their own key and embeds it.
    Here the signature is verified against the trusted keys (fetched from the
    issuer's did.json: ``resolved_key`` and every one of ``resolved_keys``),
    and any embedded key must EQUAL one of them, which alone then checks the
    signature. Then the proof is bound to this exact call via messageHash /
    agentDid and the call's ids — ``taskId`` and/or ``messageId``, whichever
    the proof carries, at least one — and replayed nonces are rejected.
    ``message_id`` is the call's ``message.messageId``.
    """
    trusted = (*(() if resolved_key is None else (resolved_key,)), *resolved_keys)
    if not trusted:
        raise TypeError("verify_invocation_proof needs resolved_key or resolved_keys")
    if not _HAS_CRYPTO or Ed25519PublicKey is None:
        return SignatureVerificationResult(
            False, "cryptography package not installed on this agent"
        )

    claims = proof.get("claims")
    sig_b64 = proof.get("proofValue")
    if not isinstance(claims, dict) or not sig_b64:
        return SignatureVerificationResult(False, "malformed proof")

    embedded = proof.get("publicKeyBase64")
    if embedded:
        try:
            embedded_key = _b64_decode(embedded)
        except Exception:  # noqa: BLE001
            return SignatureVerificationResult(False, "untrusted_issuer_key")
        if embedded_key not in trusted:
            return SignatureVerificationResult(False, "untrusted_issuer_key")
        trusted = (embedded_key,)

    try:
        signature = _b64_decode(sig_b64)
        signed = jcs_canonical(claims)
        for key in trusted:
            try:
                Ed25519PublicKey.from_public_bytes(key).verify(signature, signed)
                break
            except InvalidSignature:
                continue
        else:
            return SignatureVerificationResult(False, "invalid_signature")
    except Exception as exc:  # noqa: BLE001
        return SignatureVerificationResult(False, f"verify error: {exc}")

    # Structural completeness — every required field a non-empty STRING, at
    # least one binding id, and every binding id the proof names a non-empty
    # string; messageHash must be sha256-prefixed. Cheap defense-in-depth so a
    # None/empty field can never enter the replay cache or vacuously "match"
    # (e.g. a missing nonce becoming a single shared sentinel, or an empty
    # messageId matching a call that sent none). Gjallar signs only strings;
    # "non-empty" alone let a truthy dict through here, and the npm port's
    # JS truthiness let {} through there — the two must decide identically.
    bindings = [field for field in _BINDING_CLAIMS if field in claims]
    for field in ("nonce", *bindings, "agentDid", "messageHash"):
        value = claims.get(field)
        if not isinstance(value, str) or not value:
            return SignatureVerificationResult(False, f"incomplete_claims:{field}")
    if not bindings:
        return SignatureVerificationResult(False, "incomplete_claims:binding")
    if not str(claims["messageHash"]).startswith("sha256:"):
        return SignatureVerificationResult(False, "bad_messageHash_format")

    # Bind the proof to THIS call.
    if claims.get("messageHash") != _hash_content(message):
        return SignatureVerificationResult(False, "messageHash mismatch")
    call_ids = {"taskId": task_id, "messageId": message_id}
    for field in bindings:
        if claims[field] != call_ids[field]:
            return SignatureVerificationResult(False, f"{field} mismatch")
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
