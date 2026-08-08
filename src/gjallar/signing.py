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
import logging
from dataclasses import dataclass
from typing import Any

try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.exceptions import InvalidSignature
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


# Multicodec prefix for an Ed25519 public key (multicodec code 0xed,
# unsigned-varint-encoded as the two bytes 0xed 0x01). Gjallar's
# ``_multibase_encode_ed25519`` (credential_service.py) prepends this to the
# raw key before base58btc encoding — the canonical Ed25519VerificationKey2020
# form always begins ``z6Mk`` as a consequence. Must match the server's
# constant exactly, or a genuine 32-byte key round-trips as 34 bytes.
_ED25519_MULTICODEC_PREFIX = b"\xed\x01"


def _multibase_decode_ed25519(multibase: str) -> bytes:
    """Decode a W3C multibase-encoded Ed25519 public key to raw 32 bytes.

    Mirrors ``credential_service.py::_multibase_decode_ed25519`` on the server
    exactly, including the compatibility surface:

    - ``'z'`` (base58btc) — the canonical form. The ``0xed01`` multicodec
      header is stripped only if present, so this also accepts a bare
      32-byte base58btc payload without the header.
    - ``'u'`` (base64url) — the legacy form Gjallar served before the
      canonical-multibase fix, so any previously-published did.json still
      round-trips.

    Raises ``ValueError`` on an unknown multibase code or a decoded length
    other than 32 bytes — never returns a key of the wrong size.
    """
    if not multibase:
        raise ValueError("empty multibase value")
    code, body = multibase[0], multibase[1:]
    if code == "z":
        import base58  # type: ignore[import-not-found]

        decoded = bytes(base58.b58decode(body))
        if decoded[:2] == _ED25519_MULTICODEC_PREFIX:
            decoded = decoded[2:]
    elif code == "u":
        decoded = _b64_decode(body)
    else:
        raise ValueError(f"unsupported multibase prefix {code!r} (expected 'z' or 'u')")
    if len(decoded) != 32:
        raise ValueError(f"decoded Ed25519 key is {len(decoded)} bytes, expected 32")
    return decoded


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
        multibase = method.get("publicKeyMultibase")
        if isinstance(multibase, str) and multibase:
            return _multibase_decode_ed25519(multibase)
        if isinstance(method.get("publicKeyBase64"), str):
            return _b64_decode(method["publicKeyBase64"])
        if is_ed25519_jwk:
            return _b64_decode(jwk["x"])
    raise ValueError("DID document has no Ed25519 verification method")
