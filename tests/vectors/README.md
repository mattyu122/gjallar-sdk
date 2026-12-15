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

## `agent_outcomes.json`

Who refused a call, as the wire shows it (no self-exemption, 2026-11-19).
The SDK's own guards (size, rate, signature) are the only source of HTTP
401/413/429 and JSON-RPC -32001..-32003; the one other -32001 is "Task not
found" for `GetTask`/`CancelTask`, which Gjallar never sends. Anything the
agent's own code refuses (a `HarnessReject` from a handler, input validator,
output filter or eval handler, whatever status and code it carries) or fails
to answer (an exception, a blank reply) leaves as -32000, or as a flat 500 in
the direct `{"message"}` shape, and on a task it counts in task health. Each
case is a stage, a dialect (`SendMessage`, `message/send`, direct), the
config and agent code, and a sequence of calls with the HTTP status, the
error envelope, `data.bucket` on every 429 (`ip`, `gjallar:task` or
`gjallar:eval`) and whether task health counts the call; the file's `about`
says how to read each field. In strict mode every kind of proof that does not
verify (another key, malformed claims, another agent's DID, another issuer's
`verificationMethod`, and two that Gjallar really signed: one lifted onto
another message and one replayed with its nonce already seen) is pinned as
charged to the IP bucket by its own 401, answered 429, not 401, once that
bucket is drained, and as leaving the `gjallar:task` bucket open for the next
verified call. So a bad proof never skips rate limiting, and a correctly
signed proof that fails a later check never drains Gjallar's bucket. The
issuer is the DID in the proof's `verificationMethod` before `#`; a proof
naming another issuer is refused as `issuer mismatch`. `tests/test_server_wire.py` and
`typescript/tests/server.test.ts` replay it, and `tests/test_harness_guards.py`
and `typescript/tests/harness.test.ts` hold the rate guard's bucket names to
its `rate_buckets`. Written from the plan
(gjallar-api `tasks/agent-self-exemption-2026-11-19/PLAN.md`, W1-W3 and W5),
not produced by either SDK; the cases the plan does not change were checked
against the pip SDK at d169d4f.

## `blank_replies.json`

What a blank reply is: one made only of the 29 characters Python's
`str.isspace` accepts, the empty string included, checked after the output
filters and the `max_output_bytes` cap. JavaScript's `\s` disagrees on six of
them (it misses U+001C..U+001F and U+0085 and counts U+FEFF), so the npm SDK
uses an explicit class and the cases name each disagreement.
`tests/test_harness_guards.py` and `typescript/tests/harness.test.ts` replay
it. Generated from `str.isspace` on Python 3.11 (3.12 to 3.14 give the same
29).

## `history_callback.json`

The callback Gjallar attaches to a call is used only when the call's invocation
proof verified. Each case runs the pipeline with one callback and a `verified`
flag: verified, automatic recall and the history tool reach it; unverified, no
request leaves the agent, recall adds nothing and the tool answers
`unavailable`. `tests/test_history_callback.py` and
`typescript/tests/historyCallback.test.ts` replay it; their server tests send
real signed proofs, with and without `GJALLAR_PUBLIC_URL`.

## `lone_surrogates.json`

A lone UTF-16 surrogate in a reply becomes U+FFFD, before the output cap counts
bytes, and counts as the three bytes of U+FFFD in the size guard, in both
SDKs. `tests/test_harness_guards.py` and `typescript/tests/harness.test.ts`
replay it.

## `need_marker.json`

How a `GJALLAR_NEED` marker is read out of a reply: lines cut where Python's
`str.splitlines()` cuts, each stripped of Python's whitespace. The `echoes`
cases cover a reply that repeats the instruction block the SDK appended to the
message, which is removed before the reply is read and never shown to the
customer. `tests/test_needs.py` and `typescript/tests/needs.test.ts` replay it.

## `a2a_malformed.json`

`/a2a` bodies the caller got wrong (`params`, `message` or `parts` of the wrong
type, a non-finite id, NaN in the body) and the answer both SDKs give: a
JSON-RPC -32602 or -32001, or the 400 `bad_json`, never a bare 500.
`tests/test_server_wire.py` and `typescript/tests/server.test.ts` replay it.

## `issuer_keys.json`

Gjallar's signing keys during a rotation: every Ed25519 `verificationMethod`
key in did.json is trusted, in document order, at most 8, while the
single-key helpers keep returning the first; which failures make the SDK
re-fetch did.json, and how often at most. The verification cases are real
Ed25519 signatures from deterministic seeds (the first key is the one in
`invocation_proof.json`). `tests/test_signature_verify.py` and
`typescript/tests/signing.test.ts` replay it.

## `network_floors.json`

The limits below what Gjallar may send (60 calls in any 60 seconds, a 256 KiB
message, a 1 MiB body), and the exact warning line the app factory logs once
for each, in order; it never refuses to start. The lines name no language's
parameter syntax, so they are byte-identical in both SDKs.
`tests/test_network_floors.py` and `typescript/tests/networkFloors.test.ts`
replay it.

The four files from `agent_outcomes.json` on are generated by a Python script that writes
`json.dump(..., ensure_ascii=True)`, so every non-ASCII character stays a JSON
escape; never edit them with a tool that decodes escapes.
