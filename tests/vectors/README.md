# Test vectors

## `invocation_proof.json`

A real, signed Gjallar `invocationProof` used to pin the SDK's offline verifier
(`gjallar.signing.verify_invocation_proof`) to an artifact produced by the
**independent** `gjallar-api` implementation — so the SDK's JCS canonicalization,
`sha256:` messageHash format, and `u`-multibase DID key parsing can never
silently drift from the server.

**Provenance.** Generated from `gjallar-api`
`app/services/network/credential_service.py` `CredentialService.sign_invocation`
with a deterministic key seed `bytes(range(32))` (base64url of the raw 32 bytes
as the private key). Regenerate with the snippet in the iteration-1 plan
(`docs/superpowers/plans/2026-06-22-harness-verifiable-capabilities-security-core.md`,
Task 15 Step 1) if the server's signing contract changes — a change there is a
coordinated Seam-B event (see `gjallar-api/COORDINATION.md`).

The `created` timestamp is not part of the signed `claims`, so it does not affect
verification.
