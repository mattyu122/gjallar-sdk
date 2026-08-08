"""Multibase Ed25519 key decoding — regression coverage for the round-trip
break between credential_service.py's encoder and this module's decoder.

Gjallar switched publicKeyMultibase from base64url ('u') to canonical
base58btc with an 0xed01 multicodec header ('z6Mk...') without a matching
SDK fix. The decoder here returned 34 bytes (header still attached) where
Ed25519PublicKey.from_public_bytes requires exactly 32. Neither side had a
test, so nothing caught it — this file exists so that never repeats.
"""

from __future__ import annotations

import base64

import pytest

base58 = pytest.importorskip("base58")

from gjallar.signing import (  # noqa: E402
    _ED25519_MULTICODEC_PREFIX,
    _multibase_decode_ed25519,
    extract_ed25519_key_from_did,
)

RAW_KEY = bytes(range(32))


def _encode_canonical(raw: bytes) -> str:
    """Mirrors credential_service.py::_multibase_encode_ed25519 exactly."""
    return "z" + base58.b58encode(_ED25519_MULTICODEC_PREFIX + raw).decode("ascii")


class TestMultibaseDecodeEd25519:
    def test_canonical_z_form_strips_multicodec_header(self):
        """The bug: decoding must drop 0xed01, not just base58-decode."""
        encoded = _encode_canonical(RAW_KEY)
        decoded = _multibase_decode_ed25519(encoded)
        assert decoded == RAW_KEY
        assert len(decoded) == 32

    def test_bare_z_form_without_header_still_works(self):
        """Some publishers may emit base58btc without the multicodec header —
        the strip is conditional, so a bare 32-byte payload also round-trips."""
        encoded = "z" + base58.b58encode(RAW_KEY).decode("ascii")
        decoded = _multibase_decode_ed25519(encoded)
        assert decoded == RAW_KEY

    def test_legacy_u_form_still_decodes(self):
        """Backward compatibility with any did.json published before the
        canonical-multibase fix."""
        encoded = "u" + base64.urlsafe_b64encode(RAW_KEY).rstrip(b"=").decode("ascii")
        decoded = _multibase_decode_ed25519(encoded)
        assert decoded == RAW_KEY

    def test_unsupported_prefix_raises(self):
        with pytest.raises(ValueError, match="unsupported multibase prefix"):
            _multibase_decode_ed25519("x" + "abc")

    def test_wrong_length_raises_rather_than_returning_bad_key(self):
        """The 34-vs-32 defect must be impossible to silently reproduce:
        any non-32-byte result is a hard error, never a return value."""
        short_key = base58.b58encode(_ED25519_MULTICODEC_PREFIX + b"\x00" * 16).decode("ascii")
        with pytest.raises(ValueError, match="expected 32"):
            _multibase_decode_ed25519("z" + short_key)

    def test_empty_multibase_raises(self):
        with pytest.raises(ValueError, match="empty multibase"):
            _multibase_decode_ed25519("")


class TestExtractEd25519KeyFromDid:
    def test_full_did_document_round_trip(self):
        """End-to-end: a real did.json shape, canonical form, as Gjallar
        actually publishes it."""
        did_doc = {
            "verificationMethod": [
                {
                    "id": "did:web:gjallar.io#key-1",
                    "type": "Ed25519VerificationKey2020",
                    "publicKeyMultibase": _encode_canonical(RAW_KEY),
                }
            ]
        }
        assert extract_ed25519_key_from_did(did_doc) == RAW_KEY

    def test_no_ed25519_method_raises(self):
        did_doc = {"verificationMethod": [{"type": "SomethingElse2020"}]}
        with pytest.raises(ValueError, match="no Ed25519 verification method"):
            extract_ed25519_key_from_did(did_doc)

    def test_missing_verification_method_array_raises(self):
        with pytest.raises(ValueError, match="no Ed25519 verification method"):
            extract_ed25519_key_from_did({})
