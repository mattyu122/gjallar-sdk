# Test vectors

## `invocation_proof.json`

A real, signed Gjallar `invocationProof` used to pin the SDK's offline verifier
(`gjallar.signing.verify_invocation_proof`) to an artifact produced by the
**independent** `gjallar-api` implementation — so the SDK's JCS canonicalization,
`sha256:` messageHash format, and DID key parsing can never silently drift from
the server.

The `did_document.verificationMethod[0].publicKeyMultibase` is the spec-compliant
base58btc (`'z'`) form Gjallar serves — `'z'` + base58btc(`0xed01` ‖ raw key),
matching the declared `Ed25519VerificationKey2020` type. It resolves to the same
raw key as `issuer_public_key_b64` (the base64url of those 32 bytes). The legacy
base64url (`'u'`) form is still accepted by the parser for older documents.

**Provenance.** Generated from `gjallar-api`
`app/services/network/credential_service.py` `CredentialService.sign_invocation`
with a deterministic key seed `bytes(range(32))` (base64url of the raw 32 bytes
as the private key). Regenerate with the snippet in the iteration-1 plan
(`docs/superpowers/plans/2026-06-22-harness-verifiable-capabilities-security-core.md`,
Task 15 Step 1) if the server's signing contract changes — a change there is a
coordinated Seam-B event (see `gjallar-api/COORDINATION.md`).

The `created` timestamp is not part of the signed `claims`, so it does not affect
verification.

## `task_health.json`

The rules of task health (0.31.0): when a run of failed tasks makes the SDK
answer Gjallar's "can you do this?" with a decline, when it offers the agent
again, and what heals it — as timed event sequences with the state after each
step, plus the policy validation messages and the exact decline bytes. Both
`tests/test_task_health.py` and `typescript/tests/taskHealth.test.ts` replay
it, so the two SDKs cannot drift on any of them. Written by hand from the
spec (`docs/superpowers/specs/2026-09-29-task-health-decline-design.md`), not
produced by either implementation.

## `credentials.json`

The file `gjallar login` writes, which each SDK must read from the other. The
two write the same JSON but not the same bytes — a trailing newline, CRLF from
pip on Windows, the digits of `expires_at`'s fraction, and how a non-ASCII
email is spelled (`typescript/DESIGN.md`, "Accepted deviations"). Each case is
what the server sends, the exact bytes each SDK writes from it, and what each
reads back from the other's. `tests/test_auth.py` and
`typescript/tests/auth.test.ts` replay it. Written by hand from the two
writers, and checked against the bytes each wrote on 2026-09-30.

## `gjallar_notice.json`

The notice above each task's message (0.35.0): which developer wordings each
SDK refuses at start-up, because they carry text deployed agents find by its
text (the request label, the answers block, the language line, a speaker
label), across the line breaks and leading whitespace either language knows.
`tests/test_gjallar_notice.py` and `typescript/tests/gjallarNotice.test.ts`
replay it, so the two SDKs refuse the same wordings. Written by hand from the
readers in gjallar-api and the deployed agents, not produced by either SDK.

## `history_tool.json`

Every result of the current-conversation history tool
(`gjallar.history_tool` / `typescript/src/historyTool.ts`): what a model is
handed for a read that worked, a read cut to its allowance, a position the
request never gave out, a spent budget, and each way a read can fail. A case
is a stored conversation, optional `faults` the callback answers with, and
`calls` made in order within one invocation, each with the `arguments` a
model sent, the `limits` in force and the exact `result`. `requests` is what
must have reached the callback, in order, so a read served from what was
already held is provably not a second request.

Both `tests/test_history_tool.py` and `typescript/tests/historyTool.test.ts`
replay it and compare the result text byte for byte, so the two SDKs cannot
drift on a field, a sentence or the order of keys. Produced by the Python
build after its own behaviour tests passed; a change to any sentence in
`history_tool.py` means regenerating it and updating the TypeScript twin in
the same change.
