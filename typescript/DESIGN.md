# gjallar-sdk (npm) — Porting Contract

TypeScript/Node.js port of the Python `gjallar` package (v0.24.0, the published
PyPI release). **The Python source in `../src/gjallar/` is the ground truth** —
when this document and the Python source disagree, the Python source wins, and
this document has a bug (fix it).

## Non-negotiables

1. **Wire-identical.** An agent built with this package must be
   indistinguishable on the wire from a Python-built one: same card JSON
   (snake_case keys exactly as Python emits), same `/a2a` JSON-RPC parsing
   rules, same error envelopes (what/why/fix + request_id), same signature
   verification (accepts the same golden vector in
   `../tests/vectors/invocation_proof.json`).
2. **Zero runtime dependencies.** Node ≥18 built-ins only: `node:crypto`
   (Ed25519 verify, sha256, sha1 for uuid5), `node:http` (server), global
   `fetch` (DID resolution, verify, publish), `node:async_hooks`
   (AsyncLocalStorage for the history-callback context). base58btc decode and
   UUIDv5 are hand-rolled (small, pinned below).
3. **Secure defaults + escape hatches** — the harness philosophy. Same
   defaults, same guard order, same fail-closed rules as Python.
4. TypeScript strict; public API camelCase; wire payloads keep Python's exact
   key spelling (`agent_id`, `pricing_model`, `invocationProof`, `taskId` — the
   wire is a MIX of snake and camel; copy it verbatim, never "fix" it).

## Missing-input validation (0.32.3)

Python and TypeScript reject malformed requests deterministically, without
coercion or truncation. `NeedInputValidationError` is exported (`ValueError`
in Python, `Error` in TypeScript). Native conversion accepts only `field`,
`question`, optional `options` and optional `multiple`, with real strings/arrays, a fully matched
lowercase field slug of at most 32 characters, nonblank single-line questions up to 200
Unicode code points, and at most six distinct nonblank single-line labels up
to 60 code points. Empty native options means `value`; nonempty options means
`choice`. Direct `value` forbids options, `choice` needs at least one, and
`confirm` needs two distinct labels. Boolean flags are strict booleans. `multiple` (the customer
may pick several options) is valid only on a `choice`, so never with a proposal
(`multiple: choice_required`), and is on the wire only when true. An answer's
`values` (the picks) is parsed in both SDKs by the shared fixture
`../tests/fixtures/strict_needs.json`. Bounds count the original text; accepted
whitespace is preserved and option labels are distinct by exact string equality.
Control characters and invalid Unicode surrogate sequences are rejected.
Raw JSON `options: null` is invalid; only the callable wrapper treats Python
`None` / TypeScript `null` as an omitted optional argument.

Validation rejects an entire malformed marker or mixed batch. A callable
returns safe repair text and remembers its error; an accepted valid retry
clears it. If a handler ignores the error and returns ordinary text, its
invocation fails with JSON-RPC `-32000`, reason `invalid_need_input`, or direct
HTTP 500. Error details name only a static parameter path and issue, never
reflect rejected customer/model content. Native schemas do not set global
`strict: true`; runtime validation is authoritative. No automatic provider
retry is implied. Plain simple APIs still enable marker instructions without
a flag, while custom low-level `HarnessConfig` keeps its own policy.

Gemini receives the full strict Need-input JSON Schema through
`parametersJsonSchema` (Python `parameters_json_schema`), not the restricted
`parameters` Schema subset, which does not represent `additionalProperties`
and `uniqueItems`. These schema fields are mutually exclusive; other tool
schemas, including Recall, retain their existing format. See the official
[FunctionDeclaration reference](https://googleapis.github.io/js-genai/release_docs/interfaces/types.FunctionDeclaration.html).
This does not impose universal `strict: true` on other providers.

## Module map (src/)

| File | Ports | Exports (public API) |
|---|---|---|
| `models.ts` | `models.py` | `Session {id, taskId}`, `Capability {id, name, description?, tags?}` wire type |
| `capabilities.ts` | `capabilities.py` | `CapabilitySpec`, `Action` (adds `scopes`), `normalizeCapabilities()` → card array; in every branch a capability's `tags` keep only the string members of an array, blank ones included, and anything that is not an array is no tags, as in Python. The registry builds each capability's embedding text with `", ".join(tags)`, where one non-string raises and silently drops every per-capability embedding the agent has (until 0.31.0 each tag was stringified here, so `null` became the tag `"null"`). A `description` is kept when Python's truthiness keeps it (`pyTruthy`: an empty list or object is none), as Python's `if c.get("description")` does. `Probe`/`Assertion`/`CapabilityState` removed in 0.20.0; `Price` never shipped |
| `agent.ts` | `agent.py` | `GjallarAgent` (getCard, getA2ACard, handleInvoke, handleEvalInvoke, createApp), `stableAgentId(name)` = UUIDv5(DNS-namespace, `gjallar:${name}`) |
| `a2aCard.ts` | `a2a_card.py` | (0.31.0) Gjallar Card Profile v1: `buildA2ACard(card)` (pure; the standard A2A 1.0 AgentCard for a `getCard()` result), `a2aCardProblems(card)` (verify's validator, Python's wording word for word), `CARD_EXTENSION_URI`, `A2A_CARD_PATH`, and the `A2ACard` types. Pinned with Python by `../tests/fixtures/a2a_card_hotel.json` — see "A2A card" below |
| `signing.ts` | `signing.py` | `jcsCanonical`, `hashContent` (`sha256:<hex>` over utf-8), `didWebToUrl`, `didWebFromUrl`, `extractEd25519KeysFromDid` (every usable Ed25519 key in document order, at most `MAX_ISSUER_KEYS` = 8; an entry that does not decode to 32 bytes is skipped with a warning) and `extractEd25519KeyFromDid` (the first), `resolveIssuerKeys` / `resolveIssuerKey` (one cache; TTL 3600s, negative-cache 30s, single-flight, 64KB body cap, 5s timeout), `refreshIssuerKeys` (re-fetch on a `REFRESH_REASONS` failure, at most once per `ISSUER_REFRESH_MIN_INTERVAL_S` = 30 s per issuer, checked before any flight starts; answers from the trusted keys while a fetch is in flight; a failed refresh keeps them and is not negative-cached), `primeIssuerKeys` (the public test and ops seam: 1 to 8 keys of 32 bytes, else `TypeError` / `RangeError` where Python raises `TypeError` / `ValueError`), `verifyInvocationProof` (`resolvedKey` and/or `resolvedKeys`). Pinned with Python by `../tests/vectors/issuer_keys.json` |
| `harness/config.ts` | `harness/__init__.py` | `HarnessConfig` + defaults + **eager validation** (rate spec grammar incl. `day`; absolute http(s) publicUrl), `parseRate`. |
| `harness/errors.ts` | `harness/errors.py` | `HarnessReject {httpStatus, rpcCode, reason, what, why, fix, requestId}` (the SDK's guards only); `AgentRefusal {reason, what, why, fix, requestId}` (`AgentRefusal.of(reject, requestId)`: a `HarnessReject` the agent's own code threw, minus its status and code) and `EmptyReply`, neither extending `HarnessReject`; `AGENT_REFUSAL_RPC_CODE` (-32000), `EMPTY_REPLY_CLASS` (`"EmptyReply"`) |
| `harness/guards.ts` | `harness/guards.py` | `SizeLimitGuard`, `RateLimitGuard` (sliding window per bucket: `check(ctx, bucket = IP_BUCKET)`, keys `ip:<addr>`, `gjallar:task`, `gjallar:eval`, each at `rateLimit`, LRU-bounded 10_000 keys), `RateLimited` (the 429, a `HarnessReject` carrying `bucket`), `IP_BUCKET` / `GJALLAR_TASK_BUCKET` / `GJALLAR_EVAL_BUCKET`, `InputGuard`, `OutputGuard` (throws `EmptyReply` when the filtered, capped reply is made only of `BLANK_CHARACTERS`, Python's 29 `str.isspace` code points spelled out; pinned by `../tests/vectors/blank_replies.json`) |
| `harness/signature.ts` | `harness/signature.py` | `SignatureGate` (modes open/warn/strict/auto; auto = strict iff publicUrl set else warn + one-time log; `checkShape` (no I/O: proof and claims objects, a non-empty string `proofValue`, our own `agentDid`, the configured issuer in `verificationMethod`) then `check` (keys, signature, one refresh on a key failure); `issuerKeys()` for the consent receipt; an injected `resolveIssuerKey` is trusted as the only key and never refreshed), `NonceCache` (TTL, bounded, `addIfAbsent`) |
| `harness/pipeline.ts` | `compose()` in `harness/__init__.py` | `composePipeline(agent, cfg)` → `{admit(args), run({...args, verified}), checkCheap(...)}` (Python: `screen`, `verify`, `admit`, `run(verified=...)`); order Size→Rate(unsigned)→Signature→Rate(signed)→Input→handler→Output; `admit` charges a verified call to Gjallar's bucket for its kind (`isEval` picks `gjallar:eval`) and every other call, a refused proof first, to its IP's; `run` admits the call itself when `verified` is omitted; `checkCheap` and `skipCheapGuards` are deprecated (see Accepted deviations); auto-recall injection (skip for eval, best-effort); a `HarnessReject` from the agent's own code (input validators through output filters, the eval handler too) is rethrown as `AgentRefusal`; task health: a tripped agent's question is answered after the signature gate and before input validators, recall and the handler, and every task's outcome is recorded, every throw from the agent's own code a failure |
| `harness/taskHealth.ts` | `harness/task_health.py` | (0.31.0) `TaskHealth` (eager validation; the messages name Python's snake_case fields, byte for byte), the pure rules `statusAt` / `afterFailure` / `afterSuccess` over a frozen `HealthState`, `TaskHealthMonitor` (Python adds a lock: its handlers run on a thread pool), `answerWhileTripped`, `RecentTasksFailed`, `TRIPPED_VERDICT`. Pinned with Python by `../tests/vectors/task_health.json` |
| `harness/floors.ts` | `harness/floors.py` | `networkFloorProblems(cfg)` (pure: one line per limit below its network floor, body then message then rate; `null` never falls short), `NETWORK_FLOOR_RATE_PER_MIN` (60; a window of `w` seconds must admit `60 * max(60, w) / 60` calls), `NETWORK_FLOOR_MESSAGE_BYTES` (262_144), `NETWORK_FLOOR_BODY_BYTES` (1_048_576). The lines are byte-identical with Python's, pinned by `../tests/vectors/network_floors.json` |
| `server.ts` | `server.py` | `createGjallarApp(agent)` → `{ handler: http.RequestListener, listen(port, host) }`. Routes: GET `/.well-known/gjallar.json`, GET `/.well-known/agent-card.json` (0.31.0; `getA2ACard` with the same base URL and prefix; 405 for any other method, like the gjallar card; `/.well-known/agent.json` stays 404), POST `/a2a` (JSON-RPC `SendMessage` / `GetTask` / `CancelTask` and their legacy names, the name choosing the dialect of the answer; unknown method → `-32601`; also the flat direct `{message}` shape). Body cap BEFORE parse (`maxBodyBytes`). Handler concurrency bounded by a semaphore (`GJALLAR_HANDLER_CONCURRENCY`, default 64, warn on typo'd values, unset silent), and a question `evalLlm` answers by a second one of the same size (see "Concurrency model"); `pipeline.admit` (size, signature, rate) runs BEFORE acquiring a slot, and a pipeline without `admit` is admitted by `run` inside it. `AgentRefusal` → 200 / -32000 with `data`, `EmptyReply` → 200 / -32000 `Internal handler error (EmptyReply)` (500 in the direct shape); a `RateLimited` adds `data.bucket`. `createGjallarApp` logs each `networkFloorProblems` line once at warning; it never refuses. |
| `simple.ts` | `simple.py` | `serve(opts)`, `buildAgent(opts)`, `defineAgent(opts)` — same options incl. `publicUrl`, `evalLlm`, `harness`, `signatureMode`, `rateLimit`, `maxMessageBytes`; `$PORT` env resolution with the friendly non-integer error; startup banner |
| `evaluation.ts` | `evaluation.py` | (0.30.0) `evalLlmFrom(ask, capabilities, {systemPrompt})`, `verdictFromReply`, `declineVerdict`, `isSelfEvaluation`, `evaluationTask`, `InvalidVerdict`, `EVALUATION_UNAVAILABLE`, `DEFAULT_EVALUATION_PROMPT` at the root; `PROBE_HEADER`, `TASK_START`, `TASK_END`, `NO_TASK`, `MAX_REPLY_CHARS` in the module. `ask` may answer at once or with a promise (any thenable), which is awaited, and the evaluator always returns a promise. The verdict is Python's `json.dumps` output byte for byte (key order, `", "`/`": "`, `ensure_ascii`, `1.0`), and the prompt and protocol strings are pinned against `evaluation.py` by `tests/evaluation.test.ts` |
| `pyjson.ts` | CPython's `json` | `pyJsonDumps` (`json.dumps` defaults) and `pyRawDecode` (`JSONDecoder.raw_decode`: stops at the end of the value, reads `NaN`/`Infinity`, strict strings; throws `JsonTooDeep` past 1000 levels, where CPython's `RecursionError` comes at a version-dependent depth — see Accepted deviations), and `parseJsonWithinDepth` (`JSON.parse` with the same 1000-level cap, counted before parsing; reads the `/a2a` body and a model's `ask_for_detail` arguments) |
| `consent.ts` | `consent.py` | Action consent (gjallar-api `docs/design/specs/2026-10-06-action-consent-receipts.md`): `validateProposal` (returns a frozen copy; Python's check order and `ProposalError.reason` strings word for word; a string holding a Cc, Cf, Cs, Zl or Zp character is refused with "a string with a control or invisible character", the rule the api and web apply too), `proposalCanonical` / `proposalAct` (`sha256:` over `jcsCanonical`), `consentField`, `verifyReceipt(consent, {issuerKey?, issuerKeys?, issuerDid, agentDid, taskId, now?})` (any trusted key may have signed; none at all is `bad_issuer_key`) (signature over the claim bytes as received; Python's `ReceiptRejected` reason codes and check order), `redeemReceipt(rdm, compact)` (https, or http on a loopback host; 5 s; no redirects; at most 4 KB of answer read, a cap Python's httpx call does not have; Python's log lines; `REDEEM_STATUSES` is Python's seven). Pinned with Python and the api by `../tests/vectors/consent_receipt.json` |
| `guard.ts` | `guard.py` | `guardedTool(spec, fn)` (Python `@guarded`), `idempotencyKey()`, the nine tool-result strings (byte-identical, pinned by `tests/guard.test.ts` and `tests/test_guard.py`). The per-request record (`runWithInvocation`, opened by server.ts for both request shapes) and the gate's verdict (`runWithSignatureVerdict`, Python `_admit`) live in AsyncLocalStorage; needs a guarded tool raises go into needs.ts' recording, the same one `ask_for_detail` writes. After a redeem the tool runs on a frozen arguments object rebuilt from the approved proposal, never the caller's live one; a redeem status outside `REDEEM_STATUSES` is logged as `other` |
| `history.ts` | `history.py` | `fetch()` (this agent's stored exchanges with Gjallar in the current conversation: `"user"` is what Gjallar asked, `"assistant"` what this agent answered, never the customer's own chat), `recall()`, `recallContext()` riding the `metadata.gjallar.callback {url, token, expires_at, recall_url}` via AsyncLocalStorage; recall locked unless `recall_url` granted. `runWithCallback` opens one scope per invocation holding the callback and a read ledger (Python: two ContextVars), so `currentReads()` is null outside an invocation and set inside one even when the callback is null. `pull()` is the request alone (Python `_pull`), returning the body as Gjallar sent it: `fetch()` reads it leniently, the history tool strictly |
| `historyTool.ts` | `history_tool.py` | (unreleased) The current-conversation history tool, `read_current_conversation_history`: `runFetchTool(args, {limits})` (the executor; never throws), `fetchToolFunction({limits})`, `HistoryToolLimits` (eager validation; the messages name Python's snake_case fields), `FETCH_TOOL_NAME`, and the `FetchToolResult` type at the root; the description, parameter schema and `HOW_TO_READ` in the module. `fetchTool(target)` in `toolFormats.ts` is the schema half, in the same five envelopes as `recallTool`. A result is the wire's snake_case object, key for key in Python's order, so `JSON.stringify` of it is Python's `json.dumps(..., ensure_ascii=False, separators=(",", ":"))` byte for byte. The output allowance and a cut message count code points, as Python's `len` does. The name, description and schema are pinned against `history_tool.py` by `tests/historyTool.test.ts` and against this file by `../tests/test_history_tool.py`; every result is pinned by `../tests/vectors/history_tool.json` |
| `cli.ts` | `cli.py` + the `_*_cmd.py` modules | dispatcher for all 6 commands, each in `commands/`: `verify.ts` runs `_verify_cmd.py`'s checks, `verify-a2a-card.ts` is `_verify_a2a_card.py`'s A2A discovery card check (0.31.0), and `verify-report.ts` prints what follows them; `publish.ts` ports `_publish_cmd.py`, and `card-choice.ts` is `_card_choice.py`'s rule for which card publish submits and verify's footer names (0.32.0); shared helpers in `cli-shared.ts` |
| `commands/spec.ts` | `_spec_cmd.py` | `gjallar spec` — prints the bundled `GJALLAR-spec.md` (shipped at the package root via `files`) |
| `commands/skill.ts` | `_skill_cmd.py` | `gjallar skill install` / `show` — the coding-agent skill (`skills/gjallar-agent/SKILL.md`, shipped via `files`; a byte-identical copy of the repo's `skills/`), written where Claude Code (`.claude/skills`) and Codex (`.agents/skills`) look; `init` writes it too. `installSkill` takes an `onWrite` callback (pip: `on_write`), so each file's line prints as soon as it lands. Line endings are not compared when it decides whether a file is its own and unchanged — pip reads it as text, Node turns `\r\n` and a lone `\r` into `\n` first — because git checks the skill out with CRLF on Windows (`core.autocrlf`, Git for Windows' default), whichever SDK wrote it |
| `commands/init.ts`, `templates.ts` | `_init_cmd.py`, `_init_templates.py` | `gjallar init` — the adapter plus the missing project files (`package.json`, Dockerfile, `.env.example`, `.gitignore`); additive, never overwrites. Only a fresh `package.json` gets `"type": "module"`. An existing one is merged with its `type` left alone — adding one would turn the project's own `.js` files into ESM — so a CommonJS package gets the ESM entry as `.mjs` / `.mts` rather than `.js` / `.ts`. An existing file `init` adds to says `updated <file>` (npm: `package.json`, `.gitignore`; pip: `requirements.txt`). One that is not UTF-8 is read strictly (npm: `readUtf8`, a fatal `TextDecoder` that keeps a BOM; pip: `read_text(encoding="utf-8")`), then kept byte for byte, with one warning naming what to add: a lenient read turns each byte it cannot decode into U+FFFD, and writing that back rewrites the operator's text. The lines it adds to a `.gitignore` (npm) or `requirements.txt` (pip) end as the file's own lines do, CRLF or LF, so they are the only lines that change |
| `atomic-write.ts` | `_atomic_write.py` | `atomicWrite(path, content)` — the write behind every file `init` and `skill` write: the entry file, the project files around it (the `package.json` merge and `.gitignore` append among them; pip's `requirements.txt` append) and the skill. A sibling `.tmp` is renamed over the target, so a kill or a full disk leaves the old file or the new one, never part of one. Otherwise it does what a plain write does: it writes through a symlink, even one to a file not created yet (the link stays a link), and fails with `ELOOP` on a link loop; keeps an existing file's permission bits; and opens an existing file for writing first, so it is refused with a plain write's own error (`EACCES` read-only, `EPERM` immutable) where the rename alone, which needs only the directory's permission, would replace it. It removes the `.tmp` when the write or the rename fails. Both SDKs resolve links the same way (`_real_path` / `realPath`: lstat, stat, one hop at a time), not with `Path.resolve()` or `realpath`, which disagree with each other and across Python versions on dangling links and loops. Python's takes an `encoding` (the skill passes UTF-8); Node's always writes UTF-8. Both write the text as given: Python's passes `newline="\n"`, without which text mode writes each `\n` as `\r\n` on Windows, so either SDK writes the same bytes on every platform |
| `write-failure.ts` | `_write_failure.py` | `writing(shown, write)` ties a system error to the file being written — a write that fails after the open (`ENOSPC`, `EFBIG`) names none — and throws `WriteFailed`; `init` and `skill install` catch it and print `error: could not write <file>: <reason>` under the lines of the files already written, then exit 1 |
| `commands/scaffold.ts`, `project-detection.ts`, `adapters.ts` | `cli.py` (`_validate_framework_flag`, `_auto_detect_framework`), `project_detection.py`, `adapters.py`, `_adapter_blocks.py` | detects the framework from `package.json` and emits `gjallar_deploy.<ext>` on `defineAgent()`. (0.31.0) Where the handler runs tools, the file also carries `ask(system, prompt)` — one plain call on the framework's own model client — wired as `evalLlm: evalLlmFrom(ask, actions)`; Python's templates do the same for theirs, and neither SDK gives one to a standalone brain or to `custom`. Every npm `ask` is async with an abort deadline on the whole call. Python's are too, except where the client is synchronous (Gemini for ADK, boto3 for Bedrock): those stay plain functions, which Python runs on the request's own thread, clear of the worker loop and thread pool its async task handlers share. Node has one event loop, so there is no such thread to keep them on |
| `retired-frameworks.ts` | `_retired_frameworks.py` | the `--framework` keys `init` no longer accepts, and why: `openai-assistants` (OpenAI shut the Assistants API down on 2026-08-26), plus the refusal and warning for projects that still call it (`findAssistantsApiCalls` in `project-detection.ts`) |
| `auth.ts`, `commands/login.ts` | `auth.py` | `gjallar login` / `logout` — device-code flow; credentials at `$XDG_CONFIG_HOME/gjallar/credentials.json`, dir `0700` / file `0600` |
| `term.ts` | `_term.py` | `ok` / `warn` / `err` lines (green ✓, yellow ⚠, red ✗), in colour only when stdout is a terminal, `NO_COLOR` is unset and `TERM` is not `dumb`; `login` and `init` print through them |
| `cli-shared.ts` (`pathlibForm`) | `pathlib` | a path the operator typed, printed as pathlib prints it (`--dir ./x//y/` is `x/y`; `..` is kept, as pathlib never resolves it), so `init` names its target and every file in it as pip does |
| `index.ts` | `__init__.py` | re-export the public surface; `VERSION`, the same number as Python's `__version__` (checked by `../tests/test_version_parity.py`) |

**CLI parity: all 6 Python commands are implemented** (login, logout, init,
verify, spec, publish).

The one deliberate divergence is the adapter TARGETS. Python detects Python
frameworks (adk, crewai, langgraph-py, …); adapting those from Node is
meaningless, so the TS port keeps the concept and structure but targets the JS
ecosystem: **mastra, langgraph, langchain, vercel-ai, openai-agents,
claude-agent-sdk, custom**, detected from the project's `package.json`.

Still out of scope (no Node equivalent needed): the LLM helper (`llm.py`), the
analyzer, and `_loops.py` — the two background event loops Python runs async
handlers on and its crossed-loop notice, where Node runs every handler on its
one loop (see "Concurrency model"). Two further Python modules have no port and
are NOT oversights —
`telemetry.py` and `test_client.py`; both are recorded under "Accepted
deviations" with what that costs.

## Alignment-critical details (pinned)

### Card (agent.getCard(baseUrl))
Exactly (key order irrelevant, keys exact):
`{gjallar:"1.0", agent_id, name, description, industry, capabilities, tags,
location, languages, pricing_model, version, provider: (provider || {organization: name}),
endpoints:{invoke: base+"/a2a"}, sla:{evaluate_timeout_ms:10000, invoke_timeout_ms:120000}}`
— `description` defaults to `` `${name} agent on Gjallar` ``. Null (not
undefined/omitted) for absent industry/location/languages so JSON carries
`null` exactly like Python's `None`. Capabilities entries: normalized
`{id, name}` (+`description`/`tags` when given; +`price`/`scopes` from Action).

### A2A card (agent.getA2ACard(baseUrl); a2a_card.py `build_a2a_card`)
Gjallar Card Profile v1 (gjallar-api
`docs/design/specs/2026-09-30-gjallar-card-profile.md`). Built FROM
`getCard(baseUrl, rootPath)`, so the invoke URL is the gjallar card's. Key
order IS the contract here (unlike the gjallar card), because both SDKs must
emit the same bytes; `tests/a2aCard.test.ts` compares `JSON.stringify` output
with the shared fixture `../tests/fixtures/a2a_card_hotel.json`:
`{name, description, supportedInterfaces:[{url: endpoints.invoke,
protocolBinding:"JSONRPC", protocolVersion:"1.0"}], provider?, version:
(version || "1.0.0"), capabilities:{streaming:false, pushNotifications:false,
extensions:[{uri:"https://gjallarai.com/a2a-ext/card/v1", description:"Gjallar
registry metadata", required:false, params}]}, defaultInputModes:["text/plain"],
defaultOutputModes:["text/plain"], skills}`.
- `provider` only when the card's provider is an object whose `url` holds text:
  `{organization: (organization || name), url}`. getCard's default
  `{organization: name}` has no url, so it is not carried.
- `params`, in this order, each only when non-empty: `agentId`, `industry`
  (holds text after Python's `str.strip()`; emitted stripped — `pyStrip`, not
  `trim()`), `location` (an object minus members that are null, undefined,
  `""`, `[]` or `{}`), `tags` (the non-empty strings). The official SDK strips
  empty values before canonicalising, so a signed card holding one would not
  verify.
- `skills`: first every entry with no usable id is skipped — keep a string
  holding text, or an object whose `id` holds text — as the registry skips it
  (the normalizer threw on one, a 500 from the route, and an id that is not
  text made a card the official parser refuses); then `normalizeCapabilities`
  again (a hand-built GjallarAgent stores what it is given), then per
  capability `{id, name: (name || id), description:
  (description || name), tags: (non-empty string tags || [id])}`. No
  capabilities → `skills: []`, never an invented skill: the registry reads
  either card into ONE record, and a gjallar.json with no capabilities fails
  its capabilities check, so a skill describing the agent would let it in
  through the A2A card with a capability nobody declared. That `[]` is the
  one empty value such a card carries; `a2aCardProblems` names it (`skills is
  missing or empty`) and verify WARNs.
- `a || b` above is Python's `or` (an empty list or object is falsy), ported as
  `pyOr`.
- Not carried: `languages`, `pricing_model`, `sla`, capability `scopes`, the
  `gjallar` key — nothing reads them.
- `a2aCardProblems` (verify's check): not an object → `the card is not a JSON
  object` alone; else, in order, `<name|description|version> is missing or
  empty` (text after strip), `supportedInterfaces is missing or empty` alone
  or per entry `supportedInterfaces[i] is not an object` / `... has no
  <url|protocolBinding|protocolVersion>` then, when no entry is `JSONRPC` with
  a version starting `1.`, `supportedInterfaces has no JSONRPC 1.x entry, the
  only way Gjallar calls an agent`; `capabilities is not an object`;
  `<defaultInputModes|defaultOutputModes> is missing or empty`; `skills is
  missing or empty` or per entry `skills[i] is not an object` / `... has no
  <id|name|description|tags>`; `provider needs both an organization and a
  url` (a null provider reads as absent).

### /a2a methods and dialects (server.py `handle_a2a`, `a2a_wire.resolve_method`)
Every name is mapped in ONE place, `a2aWire.resolveMethod` → `[method, legacy]`
(Python `resolve_method` → `(method, legacy)` or `None`). The name the caller
used decides the dialect of the answer, never the `A2A-Version` header (every
build since the 1.0 migration sends `1.0` with the legacy name):
- `SendMessage` → `result: {task: Task}`; the Task holds only proto members,
  in proto order: `id`, `contextId` (the caller's `message.contextId`, else the
  one minted — returned because the spec says a minting server MUST),
  `status`, `artifacts`, `metadata`. No `taskId` echo, no `kind`.
- `message/send` → frozen legacy answer: the bare Task with `taskId` echoed
  right after `id`, and no `contextId` (`legacyTaskResult`).
- Both dialects, additive: every Artifact carries a fresh-UUID `artifactId`,
  every `status.message` a fresh-UUID `messageId`.
- `GetTask` / `CancelTask` → error `-32001` `"Task not found: <id>"` (no task
  store); a missing or non-string `params.id` → `-32602`
  `"Invalid params: params.id must be the task id, a string"`.
  `tasks/get` / `tasks/cancel` keep their fixed answers
  (`{status:{state:"TASK_STATE_COMPLETED"}}` / `{cancelled:true}`).
- Failures are JSON-RPC errors in both dialects, unchanged (`-32602` no text
  part, guard rejections, `-32000` handler crash). Log lines name the method
  the caller used.

### /a2a send parsing (server.py `_handle_message_send`)
- text = first A2A 1.0 text part via `a2aWire.partText` (exactly a `text`
  member, no `raw`/`url`/`data` beside it, and no `kind`/`type` that
  contradicts it), or a bare-string part. `null` when there is none — there is
  no fallback; the request is refused with `-32602`.
- session id = `message.contextId ?? params.sessionId ?? randomUUID()`;
  taskId = `message.taskId ?? params.taskId ?? randomUUID()` (all coerced to String);
  a 1.0 first send names no task, so its id is minted here and returned.
  `ctx.messageId` = `String(message.messageId || "")`, set only when non-empty
  (Python's `ctx.message_id`, `""` when none) — it is what a 1.0 proof binds.
- eval = the flag, `params.metadata?.gjallar?.intent === "self_evaluate"`,
  or — only when the message carries no Gjallar metadata (`metadata.gjallar`
  absent, not an object, or `{}`) — `isSelfEvaluation(text)`: the question's
  header (`GJALLAR SELF-EVALUATION REQUEST`) AND both task markers (0.30.0),
  logged at INFO when it fires. With Gjallar metadata the flag alone routes:
  Gjallar flags every question and never a customer's task, so a signed task
  shaped like the question stays a task. A customer who quotes the header
  alone still reaches the main handler. An eval goes to `evalLlm` when one is
  registered, else to the main handler.
- Proof-of-life INFO logging: metadata only, NO message content (msg preview
  only at debug). Same log wording spirit; keep `[gjallar]`-style logger.
- Success envelope: `{jsonrpc:"2.0", id, result: sendMessageResult(task, legacy)}`
  where `task = buildTaskResult({taskId, text: reply, contextId})` →
  1.0: `{task: {id, contextId, status:{state:"TASK_STATE_COMPLETED"},
  artifacts:[{artifactId, parts:[{text: reply, mediaType:"text/plain"}]}]}}`;
  legacy: `{id, taskId, status, artifacts}`. A2A 1.0 parts carry no `kind`
  discriminator — read `a2aWire.ts` / `a2a_wire.py` for the exact shape rather
  than re-deriving it.
- Handler exception → sanitized: log full error server-side, wire gets the
  error **class name only** (read server.py for the exact envelope per route).
- HarnessReject (the SDK's guards only) → RPC error `{code: rpcCode, message:
  what, data:{reason, what, why, fix, request_id}}` with HTTP status =
  httpStatus; direct shape → `{error: what, reason, why, fix, request_id}`
  with the HTTP status. A `RateLimited` (429 / -32003) adds `bucket` to `data`
  (and to the flat body): `ip`, `gjallar:task` or `gjallar:eval`.
- AgentRefusal (a `HarnessReject` the agent's own code threw) → HTTP 200,
  `{code: -32000, message: what, data:{reason, what, why, fix, request_id}}`,
  never the author's status or code; direct shape → the same flat body with
  HTTP 500. Logged as `agent refused <method> | req=... reason=...
  intent=...`.
- EmptyReply → HTTP 200, `{code: -32000, message: "Internal handler error
  (EmptyReply)"}` with no `data`; direct shape → HTTP 500 `{error: "Internal
  handler error (EmptyReply)"}`. A `NeedInput` is never checked for blankness.
- So only the guards emit 401/413/429 and -32001..-32003, save -32001 "Task
  not found" on `GetTask`/`CancelTask`. `../tests/vectors/agent_outcomes.json`
  pins every stage and dialect.

### HarnessConfig defaults (harness/__init__.py)
`maxBodyBytes 1_048_576, maxMessageBytes 262_144, rateLimit "60/min",
signatureMode "auto", issuerDid "did:web:gjallarai.com", inputValidators [],
outputFilters [], maxOutputBytes 65_536, nonceCacheTtlS 300, publicUrl null,
autoRecall true, autoNeeds null, taskHealth {tripAfter 3, minConversations 2, minSpanS 60,
retryAfterS 120, maxRetryAfterS 1800}` (`taskHealth: null` switches it off).
Eager validation: rate units {sec, second, min, minute, hour,
day} → error naming grammar on anything else / non-positive / malformed count;
publicUrl must be absolute http(s) with a hostname; each taskHealth field as
`../tests/vectors/task_health.json` pins it.

The network floors (`harness/floors.ts`) are not defaults but the least a
limit may be without refusing Gjallar: 60 calls in any 60 seconds, a 262_144
byte message, a 1_048_576 byte body. Every default meets them. A config below
one is served as configured, with one warning line per limit from
`createGjallarApp`, worded exactly as Python's.

Guard order: Size → Rate(unsigned) → Signature → Rate(signed) → Input →
handler → Output. Size runs first; then the proof's shape (`checkShape`, no
I/O); a call with nothing left to verify is charged to its IP's bucket, one
with a proof is verified and charged to Gjallar's bucket for its kind if it
verified, else to its IP's. A proof the gate refuses is charged to the IP's
bucket before the 401 is thrown, so once that bucket is drained the answer is
429.

`gjallarNotice` (`notice.ts`) is read the same way: `null` is unset, which the
simple entrypoints read as `true` (the SDK's `GJALLAR_NOTICE`) and `GjallarAgent`
used directly as `false`; a string is the developer's wording, checked at
construction; the pipeline adds it after recall, so it sits above the recalled
block, on tasks only.

`autoNeeds: null` means unset: the simple entrypoints `buildAgent`, `defineAgent`
and `serve` read it as `true`, whether the harness is their default or a supplied
one; `GjallarAgent` used directly reads it as `false` (Python mirrors this). A
supplied harness keeps every field it sets, and applying an option rebuilds it
with all of them (`taskHealth` included); an explicit convenience flag overrides
that field. The builder is
the sole source of this simple-API default. This appends and parses the explicit
`GJALLAR_NEED` text protocol, not arbitrary questions or native tool injection.
Self-evaluation skips both automatic recall and missing-input instructions.

### Signature verification (signing.py + harness/signature.py)
- JCS canonical = JSON with lexicographically sorted keys, no whitespace,
  UTF-8 (claims are flat string maps — full RFC 8785 number rules not needed,
  but sort at every nesting level anyway).
- claims = `{nonce, agentDid, messageHash}` — required and non-empty — plus
  the binding claims `taskId` / `messageId`: at least one present by KEY
  (`incomplete_claims:binding` otherwise), each present one non-empty
  (`incomplete_claims:<field>`), completeness checked in the order `nonce`,
  bindings, `agentDid`, `messageHash`, so a legacy proof fails for the reason
  it always did. Binds `messageHash === hashContent(message)`, each binding
  claim to the call (`taskId` = `ctx.taskId`, `messageId` = `ctx.messageId`;
  `<field> mismatch`), `agentDid` (agent's own, from publicUrl). Legacy
  proofs bind `taskId`; Gjallar's 1.0 proofs bind `messageId`, plus `taskId`
  on a continuation.
- proofValue: base64url, no padding. Ed25519 verify via `node:crypto`:
  raw 32-byte key → SPKI DER = hex `302a300506032b6570032100` + raw key →
  `crypto.verify(null, jcsBytes, keyObject, sig)`.
- Multibase: `z` = base58btc (alphabet
  `123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz`), strip leading
  `0xed 0x01` multicodec when payload is 34 bytes; accept bare 32; `u` =
  base64url raw 32 (legacy). Reject anything else with the same error texts.
- did:web ↔ URL: port ≠ 80/443 → `%3A<port>`; path segments → `:`-joined;
  reverse mapping identical to Python.
- Replay: NonceCache.addIfAbsent is the ONE check-and-record step; plain
  `Set` fallback accepted for injected `seenNonces` (mirror Python's duck
  typing: use `addIfAbsent` when present, else has/add).
- `SignatureGate.check` returns the verdict (Python returns a bool): true
  only when a proof was actually verified; false in open mode and for a call
  warn mode let through; accept/reject behaviour is unchanged. Guarded tools
  act only on true, and only then is `metadata.gjallar.consent` verified,
  with the gate's own issuer keys (`SignatureGate.issuerKeys()`).
- Issuer keys: every Ed25519 `verificationMethod` key in did.json is trusted,
  in document order, at most 8; an embedded `publicKeyBase64` must equal one
  of them (`untrusted_issuer_key` otherwise). A proof failing with
  `invalid_signature` or `untrusted_issuer_key` makes the gate call
  `refreshIssuerKeys` and, when the keys changed, verify the same proof once
  more (a key failure is refused before the nonce is recorded). Pinned by
  `../tests/vectors/issuer_keys.json`.
- Shape check (`checkShape`, before any key lookup, cheap enough to run
  before a call waits for anything): a proof that is not an object, claims
  that are not an object or a `proofValue` that is not a non-empty string →
  `malformed proof`; claims whose `agentDid` is not ours → `agentDid
  mismatch`; a `verificationMethod` that is not a string or names another
  issuer before `#` → `issuer mismatch` (a proof naming none is left to the
  signature). A proof Python reads as false (`{}`, `[]`, `""`) is
  `missing_proof` (`pyTruthy`). Some 401 reasons changed with it; see
  Accepted deviations.
- Gate mode rules, strict preflights (publicUrl required; crypto always
  available in Node so the `crypto_missing` branch is not applicable — note it
  in a comment), warn-mode one-time "signatures NOT enforced" log: copy from
  `harness/signature.py` including the exact `reason` strings
  (`missing_proof`, `issuer_unresolved`, `public_url_required`, replay, etc.).

### Outbound sends (`gjallar verify`; a2a_wire.py `post_send_message`)
- Every send — verify's smoke probe, registration's self-evaluation call and
  the unsigned gate probe `publish` shares — goes through
  `a2aWire.postSendMessage`: the 1.0 body (`buildSendMessageBody`: method
  `SendMessage`, no `message.taskId` on a first send, configuration
  `{acceptedOutputModes, historyLength: 0}` with no `blocking`) first; the
  legacy body (`buildLegacyMessageSendBody`, byte for byte the pre-1.0-names
  body) once more if and only if the answer's body is the JSON-RPC error
  `-32601`, whatever its HTTP status. Nothing else is retried. Both attempts
  carry `A2A-Version: 1.0`, each gets the rung's whole budget, and the legacy
  body is built only when sent.
- Ids are the pip CLI's, in both dialects: `verify-msg` / `verify-1` (legacy
  task `verify-task`), `probe` / `probe` (legacy task a fresh uuid),
  `verify-unsigned` / `verify-unsigned-1` (legacy task `verify-unsigned-task`).
- A strict agent of this SDK refuses the unsigned `SendMessage` at its gate;
  an agent built before the 1.0 names answers `-32601` before any guard runs,
  so the legacy retry is what reaches its gate.
- Readers unwrap first (`unwrapSendResult`: a `task` / `message` object with
  no Task/Message member at the root), then read artifacts,
  `status.message.parts`, a Message's own `parts`, then `response`.

### Accepted deviations (reviewed 2026-09-09; needs added 2026-09-25; self-evaluation and verify 2026-09-28; retired frameworks, init's `.gitignore`, file reporting and A2A 1.0 dialects 2026-09-29; a `.gitignore` that is not UTF-8, `/a2a` body depth and the credentials file's bytes 2026-09-30; an answer's `values` 2026-10-08; the history tool 2026-11-17; no agent self-exemption 2026-11-21)

These are intentional and do not affect conformant Gjallar traffic:

- **`Answer.values` is optional in TypeScript.** Python's `Answer` is a
  dataclass whose `values` defaults to `(value,)`, so `Answer("Tokyo",
  "user_confirmed")` is still valid. A TypeScript interface has no default,
  so a required member would break every `Answer` literal written by hand,
  in an operator's tests, at compile time. `parseAnswers` always sets it;
  `answerValuesFor` (Python `ctx.answer_values`) supplies the same default
  for a hand-written one, so both read the same picks.

- **`--framework http` is explained only by Python.** Python removed it in
  0.9.0, before this port existed, and still answers it with a migration
  message; it was never a Node key, so Node gives the generic
  unknown-framework line. `openai-assistants` is retired in both, with the
  same facts and each ecosystem's own recipe (`prompt={"id": ...}` in
  Python, `prompt: { promptId }` in Node).

- **Self-evaluation verdicts: Python's rules, not CPython's limits.**
  `evaluation.ts` reads a model's reply by Python's rules wherever
  JavaScript's differ — `pyRawDecode` for the json scanner (`JSON.parse`
  cannot stop at the end of a value and refuses `NaN`), `str.isspace()`
  whitespace (JavaScript's `\s` adds U+FEFF and lacks U+001C–U+001F and
  U+0085), code points for the 8,000-character reply cut and the
  300-character reasoning cap, `float()` for a string confidence (`Number`
  reads `""` as 0 and `"0x1"` as 1), and `round()`'s ties-to-even (`toFixed`
  breaks ties upward). Checked against the Python SDK (CPython 3.11) on
  7,109 replies, hand-written and mutated: identical bytes or the same
  refusal on every one; re-checked for 0.30.0's two-verdict rule on 12,000
  generated replies, with no outcome differing. What remains:
  - A value nested deeper than 1000 levels is not read here: the decoder
    throws `JsonTooDeep` and the evaluator moves on to the next `{`, as
    Python does on its `RecursionError`. The limit is Node's: the decoder
    recurses, and V8's default stack overflows at a few thousand levels.
    CPython's depends on its version — near 1000 on 3.11, as here, but past
    the 8,000 characters a reply is read to on 3.12+. So on 3.12+ a verdict
    beside a field nested more than 1000 levels deep is sent, and here it
    is refused. No verdict a model writes nests past a few levels.
  - An integer confidence beyond float range (a 400-digit literal) is
    `EVALUATION_UNAVAILABLE` in both, logged here as not finite and in
    Python as not a number (its `float()` overflows). An integer literal
    over 4300 digits, which CPython's `int()` refuses to convert, is not
    JSON here either, so both move on to the next `{` — reading it as a
    float instead once kept an object Python passed over.
  - A confidence string in non-ASCII digits (`"٠.٥"`) is refused here, as
    not a number; Python's `float()` reads it. No model writes one, and
    mapping every script's digits is code with no caller.
  - Every failure of `ask` — a throw or a rejection, an `AbortError`
    included — is answered `EVALUATION_UNAVAILABLE`. Python catches only
    `Exception`, so `KeyboardInterrupt`, `SystemExit` and
    `asyncio.CancelledError` propagate. JavaScript has no counterpart to let
    through: a promise cannot be cancelled from outside, a signal to the
    process does not arrive as an exception, and the SDK hands `ask` no
    abort signal, so an `AbortError` comes from the operator's own
    `AbortController` — their model call ending without an answer, which is
    what `EVALUATION_UNAVAILABLE` says. Re-throwing it would fail
    registration instead.
  - A promise returned by a plain `ask` function is awaited. Python awaits
    an `async def ask` but answers `EVALUATION_UNAVAILABLE` when a plain
    function returns an awaitable, which its plain evaluator, run on a
    worker thread, cannot await. To a JavaScript caller an async function
    and a plain one returning a promise are the same, so refusing the
    second would refuse ordinary code.

- **`gjallar verify` prints the pip CLI's report, check for check and line for
  line** — the same verdicts, names, detail column, summary, "Not tested" note,
  hints and "ready to publish" footer; `tests/cli.test.ts` holds it to
  transcripts the pip CLI printed. URLs are read as `urllib.parse` reads them,
  as written, not as the WHATWG `URL` class normalises them. What remains:
  - The A2A discovery card line (0.31.0) prints the parser's own message
    after `invalid JSON: ` — V8's words here, CPython's in pip — and names a
    failed fetch as every other check does, by fetch here and httpx there.
    The status and problem lines are the same words.
  - The commands it tells you to run are Node's — `node gjallar_deploy.js`
    where pip's say `python gjallar_deploy.py`. A failed connection is named by
    fetch (`TypeError: fetch failed: connect ECONNREFUSED …`) where httpx names
    its own exception, and a body that is not JSON quotes V8's parser, not
    CPython's. Each budget is one deadline for the whole call
    (`AbortSignal.timeout`); httpx applies it to the connect and to each read
    separately, so a reply that trickles in can outlast it there.
  - Bodies are read with `JSON.parse`, not a port of `json.loads`. A body
    carrying `NaN` or `Infinity`, which `json.loads` accepts, fails as non-JSON
    here; no envelope either SDK builds contains one. `JSON.parse` also keeps
    no difference between `1` and `1.0`, rounds integers past 2^53 and moves
    integer-like keys first, so where a detail line quotes the agent's own body
    — a JSON-RPC error's members, the reply to an unknown method — such numbers
    and keys print as JavaScript holds them, and the self-evaluation check
    counts an error code of `-32000.0` as an integer. The quoting is otherwise
    Python's `repr()`, escapes included; which characters are printable follows
    the JS engine's Unicode tables rather than CPython's.
  - A body nested deeper than CPython's `json` can decode — about 1,000
    levels on 3.11, 10,000 on 3.12 and 3.13, and on 3.14 whatever the C
    stack holds (about 47,000 on Linux, 116,000 on macOS, both measured on
    arm64) — is not JSON to pip, which fails
    each check it answers as "invalid JSON" or "non-JSON response".
    `JSON.parse` reads it, so here the card and the reply fail on their shape
    instead, and the protocol check fails quoting the body back, since
    `pyReprJson` recurses. The self-evaluation check passes here, the body
    being JSON with no `error` member; pip fails it, and so does
    registration, whose CPython (3.12) cannot decode it either. Below the
    highest limit pip's report depends on its Python: a body 5,000 levels
    deep is not JSON to 3.11 and is JSON to 3.12 and up, as to npm and
    registration; one 30,000 deep is JSON to 3.14 alone. No agent sends one.
  - A reply too deep to quote back fails the check that quotes it, in both,
    and the line names the runtime's own error: `RecursionError: …` in pip,
    `RangeError: Maximum call stack size exceeded` here. A body sent as text
    reaches it in pip only on 3.14 on macOS, whose `json` reads bodies
    (about 116,000 levels) deeper than `repr()` and `str()` follow (about
    70,000); on every other Python both give up at the same depth.
  - A URL no request can be sent to fails every check that calls the agent,
    in both, each named by its client: httpx raises `InvalidURL` for a port
    that is not a number or an unbalanced `[` and accepts `:99999` only to
    fail the connection, where fetch refuses all three while parsing them.
    The HTTPS line, the gate and the closing hint are the same. (Until
    0.30.0 pip stopped with a traceback on these, on a reply or card of the
    wrong JSON type, and silently dropped the card check for a `null` card;
    it now reports each as npm always did.)

- **An `/a2a` body nested past 1,000 levels is refused here; pip refuses at
  its Python's depth.** Both answer a body nested deeper than they read with
  `400 {"error": "invalid JSON body", "reason": "bad_json"}`, the answer to
  undecodable text. pip's limit is CPython's `json` decoder, which raises
  `RecursionError` at a depth that depends on the version: through the
  handler, the deepest body decoded is 970 levels on 3.11 (its limit counts
  the frames already on the stack), 9,993 on 3.12 and about 116,000 on 3.14,
  whose limit is the C stack. `JSON.parse` has no limit, so this port counts
  the nesting first (`parseJsonWithinDepth`, with `pyRawDecode`'s cap) and
  refuses before parsing, which also keeps a deep body from holding Node's
  one thread: parsing the deepest body under the 1 MiB cap took from 0.06 s
  to over a second. The count costs about a microsecond on a typical
  envelope and a few milliseconds on a 1 MiB one, less than its parse. A
  model's `ask_for_detail` arguments are read the same way, so a call nested
  past 1,000 levels is "not JSON" and skipped in both. What remains: between
  1,000 levels and a 3.12+ pip's limit, pip reads the body and npm refuses
  it; from 971 to 1,000 levels, pip on 3.11 refuses it and npm reads it. No
  envelope the network builds nests past a few levels. (pip used to answer
  every such body 500, and npm read it at any depth, running the handler on
  an object.)

- **The two SDKs' cards are the same bytes for the same config, with known
  exceptions that apply to gjallar.json and the A2A card alike.** A capability
  id holding a ligature is title-cased differently: `pyTitle` upper-cases each
  character with JavaScript's `toUpperCase`, which expands U+FB01 to "FI",
  where Python's `str.title()` uses the titlecase mapping, so `"\ufb01sh"` is
  "Fish" in pip and "FIsh" here. It predates the A2A card. A `location` member
  holding a float like `1.0` prints `1`, and integer-like `location` keys move
  first, because JavaScript keeps no difference between `1` and `1.0` and
  orders such keys itself. Shapes the types forbid now read the same in both:
  a `capabilities` that is not an array is none (Python's `_as_list`), tags
  that are not an array are none, a `description` of `[]` or `{}` is none, and
  an entry with no usable id is skipped.

- **`init` adds missing lines to an existing `.gitignore`, and warns when it
  cannot read one; pip's never reads one.** npm's `init` appends whichever
  of `node_modules/` and `.env` an operator's `.gitignore` lacks
  (`mergeGitignore`) and says `updated .gitignore`. A Node project that does
  not ignore `node_modules/` commits its whole dependency tree on the first
  `git add .`. A `.gitignore` it cannot read, or one that is not UTF-8 (left
  byte for byte, as pip leaves such a `requirements.txt`), gets neither entry,
  and that is a warning, as it is for `package.json`: `.env`, which holds the
  API key, is then not ignored. pip's `init` writes its `.gitignore` only
  where there is none, so it has no such line and nothing to warn about.
  The append rewrites the operator's file without `--force`, so it goes in
  through `atomicWrite`, as the `package.json` merge and pip's
  `requirements.txt` append do.

- **`AgentContext.messageId` is optional here, `message_id: str = ""` in
  Python**, for the same reason as `answers` below: absent where Python holds
  `""`, which the signature gate reads as `""` too.
- **`resolveMethod` returns `[null, false]` for an unknown name** where Python's
  `resolve_method` returns `None`; the dispatch is the same.

- **`AgentContext.answers` is optional here, a defaulted field in Python.**
  Both read as "no answers" on a first send and carry the same
  `field -> {value, source}` map on a continuation; TypeScript keeps the
  member optional so an object literal `{contextId, taskId}` still types.
  `answerFor(ctx, field)` is the port of Python's `ctx.answer(field)`.
- **The need recorder is an `AsyncLocalStorage`** (`runWithNeedRecording`),
  the port of Python's ContextVar opened before dispatch, for the same reason
  the history callback is: the handler runs in its own async scope.
- **Guarded tools take one arguments object and are always async.** Python
  wraps a function and binds its signature: `self`/`cls` and `*args` are
  handled at decoration, defaults are applied, and a requires/amount/
  counterparty name that is not a parameter fails there. JavaScript has no
  parameter names to read, so `guardedTool({ name, ... }, fn)` takes the name
  explicitly, `fn(args)` takes the call's arguments object as the framework
  passes it (Vercel AI SDK, LangChain, Anthropic's tool runner), those name
  checks cannot happen at definition, and the proposal's `params` are the
  object's own members (an `undefined` one is left out, as JSON would) minus
  the amount and counterparty arguments. The wrapper is async because the
  redeem call is `fetch`; Python's is sync or async as the function is.
  A declared amount or counterparty argument that is absent or null is
  refused (`BAD_ARGUMENTS`), as Python refuses `None`; in Python an absent
  one never gets that far, because binding fails as calling the function
  would.
- **An integral JavaScript number is an integer in a proposal.** Python
  refuses `2.0` (a float) where this port cannot tell it from `2`, so it is
  accepted here and hashed as `2`. No receipt can approve the difference:
  the api refuses floats, so it never signs an `act` over one.
- **The idempotency key is a nested AsyncLocalStorage scope, and the gate's
  verdict narrows the request record in a nested scope** rather than
  mutating it, which is what Python's ContextVar-plus-mutable-record does;
  two guarded calls running at once never see each other's key in either.
- **No always-on `ask_for_detail` tool here**, because there is no
  `claude()`/`openai()` brain here (the LLM helper is out of scope, above).
  `needInputToolSpec()`, `needInputTool()` and `autoNeeds` are the Node
  routes; the tool's name, description and schema are pinned to Python's by
  `tests/test_tool_formats.py` there.
- **`fetchToolFunction()` takes the tool call's input object and carries only
  the tool's name.** Python's callable takes `before_sequence` as a parameter
  and carries the description as its docstring, because Python frameworks
  derive a schema from the signature and docstring. JavaScript has neither to
  read, and its frameworks (LangChain's `tool()`, the Vercel AI SDK, Anthropic's
  tool runner) pass one input object and take the description and schema
  beside the function, so here those come from `fetchTool()`. Input that is
  not an object is `invalid_arguments`, as it is from `runFetchTool`.
- **No `runFetchToolAsync` or `fetchToolAsyncFunction`.** Python has a
  blocking executor and an async twin that moves the read to a worker thread,
  off the loop its invocations share. `fetch` never blocks Node's loop, so the
  one executor is async. Reads within an invocation run one at a time on a
  promise chain kept in the ledger, where Python holds the ledger's lock; five
  calls made at once still make one request.
- **The history tool is exported at the package root**, as `recallTool` is:
  `fetchTool`, `runFetchTool`, `fetchToolFunction`, `HistoryToolLimits`,
  `FETCH_TOOL_NAME`. Python also reaches them as `history.fetch_tool` and so
  on; here `history.ts` cannot import `historyTool.ts`, which imports it.
- **A failed history read is classified by what `fetch` throws.** Python maps
  httpx's exception classes. Here an error named `TimeoutError` or
  `AbortError` is `timeout`, a `TypeError` (what `fetch` throws when it cannot
  connect) is `network`, and a `SyntaxError` from a transport's `json()` is
  `malformed_response`, as is the `null` the default transport returns for a
  body that is not JSON. The codes, and what each tells the model, are the
  same.
- **`HistoryToolLimits` throws `RangeError`** where Python raises
  `ValueError`, as `recall()` does for `k`, and prints the refused value as
  JavaScript does, not as Python's `repr`. A whole-valued float (`20.0`) is
  refused by Python and is the integer here.

- **No docs routes, in either SDK.** This port's `node:http` server generates
  no OpenAPI document and mounts no `/docs`, `/redoc` or `/openapi.json` — they
  404 like any other unknown path. Python is built on FastAPI, which serves all
  three by default, so `createGjallarApp`'s Python twin passes `docsUrl=None`
  to remove them. Neither SDK publishes a request schema: an agent is a public
  endpoint with nothing authenticating those routes, and the protocol never
  reads them. Briefly there was an `exposeDocs` flag for config parity; it was
  removed in 0.24.0 along with the routes, because the choice a public endpoint
  actually offers is everyone or no one, not a switch. The startup banner names
  no docs URL in either SDK.
- **No telemetry.** Python's `telemetry.py` posts anonymous CLI usage events;
  this port has no telemetry module and sends no such events, so the npm CLI
  is silent where the pip CLI is opt-out. Consequence for parity: Python's
  `GJALLAR_TELEMETRY` / `GJALLAR_TELEMETRY_ENDPOINT` knobs have no meaning
  here. If telemetry is ever added, it MUST resolve its endpoint by calling
  `apiBase()` in `auth.ts` — Python's own copy of that resolution order had
  dropped `GJALLAR_API_BASE`, quietly shipping events from private and
  self-hosted backends to public production.
- **No `test_client` port.** Python ships `check_agent` (aliased `test_agent`,
  with `__test__ = False` so pytest does not collect a helper that takes a
  required argument) as an in-process probe against a running agent. There is
  no npm counterpart to rename, and the collection hazard is pytest-specific:
  vitest collects only what a file registers via `it`/`test`, never a module
  export that happens to be named `test*`, so there is no vitest equivalent
  bug to fix. `gjallar verify` is the probe this port offers. If a programmatic
  probe is added, name it `checkAgent`, never `testAgent`.

- **Malformed-envelope tolerance.** For structurally invalid `/a2a` bodies
  (non-object `params`/`message`, non-array `parts`, non-string `part.text`),
  Python raises and returns HTTP 500; the TS port coerces (`{}`/`[]`/`String()`)
  and returns 200 with the `"Hello"`/coerced-text fallback. The Gjallar network
  and both SDKs only ever emit conforming envelopes, so this path is
  attacker-only; the tolerant behavior is fail-soft, not fail-open (guards
  still run on the coerced message). Not worth importing Python's crash.
- **params-fallback bytes.** When a message carries no text part the fallback
  text is `pyJsonDumps(params)` (matches CPython `json.dumps` separators + `\u`
  escaping). Two residual gaps remain, both requiring non-conformant input in a
  textless message: V8 reorders integer-like object keys before parse, and JS
  cannot re-emit a float `1.0` as `1.0`. See `src/pyjson.ts`.
- **Claude Agent SDK scaffold: an explicit `verbatimPrompts: false` is kept
  here, not in Python.** Both scaffolds run every task on a copy of the
  operator's options with verbatim prompts on and `settingSources`
  `["project"]` where the operator set none (why: guide 07, "Claude Agent
  SDK"). An omitted option is `undefined` here, so `forCustomers()` keeps a
  `false` the operator wrote. Python's `ClaudeAgentOptions.verbatim_prompts`
  defaults to `False`, the same value as one written by hand, so
  `for_customers()` always turns it on and its opt-out is that line of the
  generated file. `setting_sources` defaults to `None`, so both keep an
  explicit value, `[]` included. The version floor differs in form: pip's
  `requirements.txt` line is `claude-agent-sdk>=0.2.158` (older has no such
  option and raises `TypeError`), while npm's `init` records package names
  only, so 0.3.280 is stated in the file's header; with an older SDK the
  TypeScript file fails to compile and the JavaScript one ignores the option.
  The two vendor SDKs also find their CLI differently, and neither scaffold
  can change it: npm runs its bundled binary or throws, while pip, with none
  bundled, runs the `claude` on `PATH` and only warns when it predates 2.1.248
  and so ignores the option. A CLI the operator names (`cli_path` /
  `pathToClaudeCodeExecutable`) is theirs to keep current in both; guide 07
  says so.
- **Claude Agent SDK scaffold: only npm takes a function for its options, and
  only npm refuses an in-process MCP server or an abort controller shared by
  every task.** Both SDKs run up to 64 tasks at once by default, on the
  options the operator imports. `@anthropic-ai/claude-agent-sdk` connects an
  in-process server (`createSdkMcpServer()`) to one query at a time and drops
  it, with a debug-level log, from any query that overlaps: on 0.3.285 against
  a mock, one of five overlapping tasks used its tool and four were offered
  none of the server's tools.
  Aborting a shared `abortController` failed every task in flight and every
  later one. So `myAgent` may be a function that builds the options for each
  task, and the file refuses to start when two builds share either.
  `claude-agent-sdk` (0.2.162) runs each query's in-process server on a
  session of its own (five of five overlapping tasks used the tool, in four
  runs) and `ClaudeAgentOptions` has no abort controller, so pip neither
  refuses a shared server nor takes a function. Both refuse, at startup,
  `continue_conversation` / `continue` (each task would start from the
  previous customer's conversation), `resume` without `fork_session` /
  `forkSession` (every customer in one conversation) and a `session_id` /
  `sessionId` every task would share (each after the first fails, "already in
  use"); npm accepts a `sessionId` its function makes anew for each task.

- **`init` leaves the framework's packages out of `package.json`.** pip's
  `init` appends them to an existing `requirements.txt` (`_ensure_requirement`
  in `cli.py`), or names them when the file is not UTF-8 and leaves it as it
  is; npm's adds only `gjallar-sdk`, whose range it knows, and
  prints the install command for the rest (`installCommand` in
  `commands/scaffold.ts`). A `package.json` entry needs a semver range, and
  `init` would have to invent one for someone else's package; a
  `requirements.txt` line needs none. The cost: an npm operator who skips the
  printed command gets a file that fails to import.

- **A failed write's reason is in each runtime's words.** Both print
  `error: could not write <file>: <reason>` and the same line after it,
  naming the file as their other lines do: with the target directory
  (`x/Dockerfile`), and the skill within the target. The reason is Python's `strerror`;
  npm takes libuv's words from Node's message and capitalises them, which
  gives the same text for most failures `init` meets (`No space left on
  device`, `Permission denied`, `Operation not permitted`, `Not a directory`,
  `File too large`) but not for all — `EISDIR` reads `Is a directory` in pip,
  `Illegal operation on a directory` in npm, and `ELOOP` (a symlink loop)
  `Too many levels of symbolic links` in pip, `Too many symbolic links
  encountered` in npm. Only an `OSError`, or a Node error carrying `errno` and
  `syscall`, becomes this line; anything else is a bug and surfaces as one
  (a traceback, or `gjallar: <error>`). A file `init` adds to is read first,
  and the two differ there: a `requirements.txt` pip cannot read stops `init`
  with this line (`could not write requirements.txt: Permission denied`,
  exit 1), where npm warns about a `package.json` it cannot read and carries
  on without merging it.

- **`init` writes `package.json` first; pip writes the entry file first.**
  The entry file's extension follows the manifest's `"type"`, so npm's
  `package.json` line comes before the entry file's, where pip's
  `requirements.txt` line comes after it. The rest follow in the same order
  in both: Dockerfile, `.env.example`, `.gitignore`, the skill.
  `tests/initMessages.test.ts` pins the lines the two print alike.

- **`init` takes a slightly different set of flags.** pip's `--system` (the
  system prompt for its provider templates) has no npm counterpart: npm's
  provider templates carry that prompt as a `SYSTEM` TODO in the entry file,
  and npm refuses the flag as unrecognised (exit 2). pip accepts and ignores a
  hidden `--no-llm`, kept for the scripts told to pass it while it turned off
  the hosted analyzer (removed in 0.19.0); npm never had it and refuses it.
  A usage error is laid out by argparse in pip (the usage, then
  `gjallar init: error: ...`) and by `cli.ts` in npm (`gjallar: error: ...`,
  then the usage), exit 2 in both; argparse names every unrecognized
  argument, `cli.ts` the first.

- **npm explains a Python framework key; pip calls a JavaScript one
  unknown.** `gjallar init --framework crewai` on npm says it is a Python
  framework and gives both ways forward (`pip install gjallar`, or a
  JavaScript framework); pip answers `--framework mastra` with
  `unknown framework 'mastra'` and its own keys.

- **On Windows, a UNC `--dir` with nothing under its share is named as Node
  parses it.** `pathlibForm` prints drive paths, `\\?\` paths and
  `\\server\share\folder` as pathlib does, but not `\\server\share` (pathlib
  adds a trailing `\`) or `\\server` with no share (pathlib prints `\server`
  before Python 3.12 and `\\server` from 3.12). Only the name `init` prints
  differs, not the directory it writes; Python disagrees with itself on the
  second, and no CI runs on Windows.

- **Task health counts every thrown value.** Everything the agent's own code
  throws on a task counts, from the first input validator to the last output
  filter, a `HarnessReject` (thrown on as `AgentRefusal`) and an `EmptyReply`
  included; only the SDK's guards, which run before the task path, and
  Gjallar's question are left out, in both SDKs. Python also
  leaves out a `BaseException` that is not an `Exception` —
  `KeyboardInterrupt`, `SystemExit`, `asyncio.CancelledError` — which is how
  Python cancels work from outside. The SDK never cancels a JavaScript
  handler, so an `AbortError` a handler throws is its own abort, usually its
  own timeout, and counts as a failure, as a vendor timeout does in Python.
  `TaskHealth` takes an init object (`{ tripAfter }`) and refuses an unknown
  key with a `TypeError`, where Python takes keyword arguments; `HarnessConfig`
  refuses a `taskHealth` that is neither a `TaskHealth`, an init object nor
  `null` with a `TypeError` naming `null` where Python's names `None`. A
  JavaScript number cannot tell `3.0` from `3`, so Python accepts an integral
  float for the integer fields too.

- **npm keeps `checkCheap` and `skipCheapGuards`, deprecated; pip dropped
  `check_cheap` and `skip_cheap_guards` with no alias.** Admission is now
  `admit` (Size, Rate(unsigned), Signature, Rate(signed)), and `run` takes its
  verdict as `verified`. In npm `HarnessPipeline` is an exported interface and
  `GjallarAgent.harnessPipeline` a public field, so an operator can supply a
  pipeline or call `composePipeline(...).checkCheap` / `run({skipCheapGuards})`
  themselves; removing them would break that code at compile time. So
  `checkCheap` stays (the size guard and an IP charge for every call, signed
  or not), `skipCheapGuards: true` still skips size and rate in `run` and
  still verifies the proof, warning once per pipeline that a verified call is
  then not charged to Gjallar's bucket, and `admit` is optional on
  `HarnessPipeline`: without it the server leaves admission to
  `run({verified: undefined})`, inside the handler slot. Python's pipeline is
  the private `_Pipeline` behind `agent._pipeline()`, which nothing outside
  the SDK can supply or reach, so it keeps no alias. Both are recorded in the
  changelog.

- **Python verifies a proof in slots of its own; Node verifies it before the
  semaphore.** Python runs `screen` (size, the proof's shape, the IP charge)
  inline on the event loop, then `verify` (the did.json fetch may block) in a
  worker thread under a third limiter sized like the task slots, never a
  task's slot; Python splits `admit` into `screen` and `verify` for that.
  Node's `admit` is one async call: the fetch is an `await`, which holds
  nothing, so it runs before the semaphore with no slots. Either way a flood,
  a junk proof or a verified call over Gjallar's budget is answered without
  waiting behind running tasks. The test for it is mirrored
  (`test_server_concurrency.py`, `server.test.ts`).

- **A blank reply is spelled out here, `str.isspace` in Python.** `OutputGuard`
  throws `EmptyReply` when the reply is made only of `BLANK_CHARACTERS`, an
  explicit string of Python's 29 `str.isspace` code points, because
  JavaScript's `\s` misses U+001C..U+001F and U+0085 and counts U+FEFF.
  Python calls `str.isspace` and has no named constant, so `BLANK_CHARACTERS`
  is a module export of `harness/guards.ts` and not a root export.
  `../tests/vectors/blank_replies.json` pins both to the same 29.

- **The proof's shape check changed some 401 reasons, in both SDKs.** It runs
  before any key lookup (see "Signature verification"), so a proof that used
  to fail on its signature or a later check now fails on its shape: claims
  naming another agent are `agentDid mismatch` where the signature, an
  `incomplete_claims:*` or `messageHash mismatch` was the reason before; a
  `verificationMethod` naming another issuer is the new `issuer mismatch`
  where it was `invalid_signature` (and now makes no did.json re-fetch). The
  member is not signed, so a Gjallar-signed proof whose `verificationMethod`
  was changed used to verify and is now refused; Gjallar sends
  `did:web:<issuer_domain>#key-1`, so only an agent whose `issuer_did` is not
  Gjallar's DID is affected. A
  `proofValue` that is not a string is `malformed proof` where Python said
  `verify error: ...`. Two old drifts closed with it: Python answered a proof
  that is not an object (a non-empty string or list) with `-32000 "Internal
  handler error (AttributeError)"` (500 in the direct shape), now a 401
  `malformed proof` as Node already did; Node
  answered an empty `{}` proof `malformed proof`, now `missing_proof` as
  Python already did. The status (401) and code (-32001) are unchanged, and
  Gjallar's classifier counts a 401 by its own checks whatever `data.reason`
  says. `../tests/vectors/agent_outcomes.json` pins the reasons.

- **`primeIssuerKeys` throws `RangeError` for a count outside 1 to 8.**
  Python raises `ValueError`, and `TypeError` for a key that is not bytes in
  both; a key of the wrong length is an `Error` here, a `ValueError` there.

- **The credentials file is the same JSON, not the same bytes.** Both SDKs
  write `credentials.json` with the same five keys in the same order,
  indented by two, and each reads the other's, so `gjallar login` from either
  signs in the other. The bytes differ in four ways:
  - npm ends the file with a newline; pip does not.
  - pip writes in text mode, so on Windows its lines end in CRLF; npm's end
    in LF everywhere.
  - `expires_at` is pip's `datetime.isoformat()`: six fraction digits, or
    none on a whole second. A JavaScript `Date` holds milliseconds, so npm
    always writes three. The server sends microseconds, and npm drops the
    last three when it reads the reply, not only when it writes the file.
    pip would also keep an offset other than UTC; npm writes UTC. The server
    sends UTC.
  - pip escapes a non-ASCII email (`json.dumps`'s `ensure_ascii`); npm writes
    it as UTF-8.

  Only the two SDKs read this file, and each reads all four: JSON ignores the
  whitespace, and both parse either timestamp and either spelling of the
  email. Matching the bytes would change the file every pip user has
  (milliseconds, UTC, `ensure_ascii=False`, a newline, `newline="\n"`) for a
  file nothing compares byte for byte. `../tests/vectors/credentials.json`
  pins the difference: `tests/auth.test.ts` and `../tests/test_auth.py`
  replay it, each SDK writing its own bytes (pip's in LF and in CRLF) and
  reading the other's (npm reads pip's in both).

### Concurrency model (server.py port note)
Python bounds a threadpool; Node is a single-threaded event loop, so the
semaphore bounds **concurrent in-flight handler invocations** (async
handlers). Admission (`pipeline.admit`: size, signature, rate) runs BEFORE
semaphore acquisition so floods, junk proofs and a verified call over
Gjallar's budget are answered while all slots are busy — the same observable
behaviour as Python's `screen` inline plus `verify` in its own slots (see
Accepted deviations). A pipeline without `admit` is admitted by `run`, inside
the slot. Sync (blocking) JS handlers block the loop — document it, don't
fight it.

**Self-evaluation never waits for a task.** Gjallar allows about 20 s for its
"can you do this?" question; a task can run for a minute. Whatever answers the
question must therefore share nothing a task can hold. Where each call runs:

| | Customer task | Question, `eval_llm` registered | Question, no `eval_llm` |
|---|---|---|---|
| Slots (`GJALLAR_HANDLER_CONCURRENCY`, default 64) | task slots | **its own**, same count | task slots |
| Python, plain `def` | the request's worker thread | the request's worker thread | the request's worker thread |
| Python, `async def` | loop `gjallar-worker` + its thread pool | **loop `gjallar-eval` + its own pool** | loop `gjallar-worker` |
| Node, sync or async | the one event loop | the one event loop | the one event loop |

- **Slots — both SDKs.** A question answered by `eval_llm`/`evalLlm` takes a
  slot from its own limiter/semaphore, sized from the same env var. `=1` still
  means no callable runs twice at once: one task at a time, one question at a
  time. A question the handler itself answers takes a task slot, so a handler
  that is not thread-safe never runs twice at once. The rule is the
  pipeline's routing rule (question AND eval handler registered), applied in
  the one dispatch helper both routes go through.
- **Event loop and thread pool — Python only.** Async handlers run on a
  background loop fed by `run_coroutine_threadsafe`, and the evaluator used to
  share it with every async task handler. A task that blocked the
  loop (ADK runs a synchronous tool on it by default) held an async evaluator
  25 s; sixteen tasks waiting in `asyncio.to_thread` took every thread of its
  default pool (`min(32, CPUs + 4)`, 5 on one vCPU — asyncio's DNS lookups use
  it too), and the evaluator answered "unavailable". An async `eval_llm` now
  runs on its own loop, which has its own pool. Node has one loop by design,
  so it has no counterpart: a JS handler that blocks the loop stalls every
  request, the HTTP server included.
- **The cost — Python only: never share an async client between a handler and
  an async `eval_llm`.** An async HTTP client keeps its connections, and the
  asyncio objects that guard them, on the loop that opened them, and its pool
  hands an idle connection to whichever loop asks next. Measured on a mock
  (2026-09-29), one `AsyncOpenAI` used from both loops: openai 3.20 raised
  `RuntimeError: ... is bound to a different event loop` unretried; openai
  2.54 retried it — each failed attempt had already reached the model, so it
  was billed twice — and in every concurrent run left the handler's calls
  hanging for good. Libraries share pools behind the scenes too:
  `with_options()` keeps the client's pool, langchain-openai reuses one async
  pool for every `ChatOpenAI` with the same base URL and timeout, and
  openai-agents runs every agent without an explicit client on one
  module-global pool. So each Python scaffold's async `ask` opens its own
  client, and `tests/test_scaffold.py` checks that no async `ask` reaches an
  object the handler reaches (per-framework pools are pinned there too). An
  evaluator's client may be built once and reused: every evaluation runs on
  the one evaluator loop (`tests/test_evaluation_concurrency.py`). If that
  loop's thread ever ends (an `ask` let `SystemExit` through, say), the next
  call starts a new loop and logs that clients kept from the old one no
  longer work until the agent restarts. The npm
  scaffolds may share one client between handler and `ask`: with one loop
  there is nothing to cross. That is an ecosystem difference with no effect
  on the wire, not an accepted deviation.
- **When a client crosses anyway — Python only.** A hand-written `ask` can
  still share its handler's client. Where asyncio itself refused the other
  loop's object (`... is bound to a different event loop`, `Task ... attached
  to a different loop`), anywhere in the failure's chain, `_loops.py` logs one
  fixed sentence — once per process at WARNING, then at DEBUG — naming the
  cause and the fix. It is called where `eval_llm_from` swallows a failure
  and where a background loop re-raises one, so a failing customer task is
  named too; the wire reply is unchanged. It never logs the error's own text,
  which quotes the object's repr. It is a smoke detector, not a guarantee:
  under concurrent load most crossed calls hang or fail without asyncio's
  words, and a client's retry can hide the rest. Node has no second loop, so
  it has no counterpart.
- **Not isolated, in either SDK.** CPU: a Python handler computing in pure
  Python holds the GIL, and every thread — the evaluator's included — waits
  for it; a JS handler computing holds the one loop. Only a separate process
  would isolate that. In Node, the libuv pool (4 threads unless
  `UV_THREADPOOL_SIZE` says otherwise) serves `fs`, `crypto`, `zlib` and the
  `dns.lookup` behind every new connection, so a handler that fills it delays
  the evaluator's connection to its model.

### uuid5 (agent.ts)
`uuid5(name)` = sha1(namespaceBytes + utf8(name)), version/variant bits set
(version 5), hex-formatted 8-4-4-4-12. Namespace = DNS
`6ba7b810-9dad-11d1-80b4-00c04fd430c8`. Must produce byte-identical IDs to
Python (`stableAgentId("X")` === Python `_stable_agent_id("X")`).

## Testing

- vitest, hermetic (no network — inject `fetchImpl`/`post`).
- Port the assertions of the Python suites for each module
  (`../tests/test_*.py`) — not necessarily 1:1 test-for-test, but every
  behavior the Python tests lock must be locked here too.
- `tests/vectors.test.ts` MUST verify `../tests/vectors/invocation_proof.json`
  (same golden vector as Python) end-to-end.
- `tests/taskHealth.test.ts` MUST replay `../tests/vectors/task_health.json`
  (the same scenarios, validation messages and decline bytes as Python).
- `tests/historyTool.test.ts` MUST replay `../tests/vectors/history_tool.json`
  (every case: the result text byte for byte, and the requests that reached
  the callback).
- `tests/server.test.ts` MUST replay `../tests/vectors/agent_outcomes.json`
  (every stage and dialect: status, error envelope, `data.bucket`, whether
  task health counts it), `tests/harness.test.ts` `blank_replies.json` and
  the bucket names, `tests/signing.test.ts` `issuer_keys.json`, and
  `tests/networkFloors.test.ts` `network_floors.json`, as the Python suites
  named in `../tests/vectors/README.md` do.
- Cross-language checks live in `scripts/` (run against the Python side).
