# Migrating across breaking versions

Every entry here is a change that stops old code from running — not a
deprecation you can defer. If your agent starts and serves, you are past all of
them; if it raises on the first line, find the version you came from below.

For everything else, `CHANGELOG.md` carries the full per-version detail.

---

## 0.24.0 — four routes stopped answering, and one import raises

**Symptom:** nothing raises — unless you imported `verify_signature`, which is
the second half of this entry. Your agent starts, registers and serves
normally, and four URLs that answered before return 404:

| URL | Before | After |
| --- | --- | --- |
| `/docs` | Swagger UI | 404 |
| `/redoc` | ReDoc | 404 |
| `/openapi.json` | the schema | 404 |
| `/.well-known/agent.json` | an A2A card | 404 |

This is the hardest kind of break to trace, because a route that is not
registered does not announce itself — there is no error, no deprecation
warning, and no log line. It surfaces as a monitor that starts failing, or a
colleague following a runbook and finding a blank page.

**What to do:**

- **A health check pointing at `/openapi.json` or `/docs`** — repoint it at
  `GET /.well-known/gjallar.json`. A successful card fetch is the liveness
  signal, and always was; the other two only looked like one.
- **A runbook that says "open `/docs`"** — rewrite the step. There is no
  request schema to read any longer: every route is registered with
  `include_in_schema=False`, so the OpenAPI document is empty rather than just
  unserved. What your agent accepts is defined by the protocol, in
  `docs/protocols/`, and what a particular agent DOES is on its card at
  `/.well-known/gjallar.json`.

- **Anything reading `/.well-known/agent.json`** — read
  `/.well-known/gjallar.json` instead. It is a superset: the A2A projection
  carried three of its fields verbatim, renamed one, and dropped ten.

**Both SDKs, but not identically.** `/.well-known/agent.json` was served by the
npm `gjallar-sdk` as well, and is removed there too — that row of the table
applies to a Node agent unchanged. The three docs rows do not: this port's
`node:http` server never generated an OpenAPI document or mounted `/docs`,
`/redoc` or `/openapi.json`, so they were already 404 on every earlier npm
release and nothing changes for them here.

**Why, in one line each.** The three docs routes were never chosen — FastAPI
adds them to every app, and on a public agent that publishes the full request
schema plus a live Try-it-out console to anonymous callers, for no protocol
benefit. `/.well-known/agent.json` had no reader anywhere in the network, the
web app or this SDK, omitted the `description` A2A's own schema requires on
each skill, and returned HTTP 500 for the string form of `capabilities` that
the quickstart teaches.

**There is no flag to restore them, and no schema left to serve.** An agent has
no authentication in front of these routes, so the choice was never "who may
read this" — it was everyone or no one. Every route is also registered with
`include_in_schema=False`, so the OpenAPI document is empty at the source
rather than merely unreachable: there is nothing a restored route could show.

### `gjallar.signing.verify_signature` was removed

**Symptom:** `ImportError: cannot import name 'verify_signature' from
'gjallar.signing'`. The private `_sha256_hex` went with it.

**What to do:** call `verify_invocation_proof` instead — or nothing at all, if
you build on the harness, which already calls it for you in
`harness/signature.py`.

```python
# before — a detached signature over the raw request body, taken from a header
from gjallar.signing import verify_signature
result = verify_signature(body=raw_body, signature_b64=header, public_key_bytes=key)

# after — the proof the network actually sends, carried inside the body at
# params.metadata.gjallar.invocationProof
from gjallar.signing import resolve_issuer_key, verify_invocation_proof
result = verify_invocation_proof(
    proof,
    message=message_text,
    task_id=task_id,
    agent_did=my_agent_did,
    resolved_key=resolve_issuer_key(issuer_did),
    seen_nonces=seen_nonces,   # your replay guard; the harness keeps one for you
)
```

The two are not interchangeable inputs to the same check. `verify_signature`
verified a header-carried scheme (`X-Gjallar-Signature`, `X-Gjallar-Key-Id`,
`X-Gjallar-Body-Sha256`) that gjallar-api has never emitted, so code calling it
against real network traffic was not verifying anything that arrives.
`verify_invocation_proof` verifies the W3C VC `invocationProof` the network
attaches to every invocation, which is the check the strict signature gate has
been running all along.

---

## 0.23.0 — `gjallar wrap` was removed

**Symptom:** `gjallar wrap` prints one line naming `gjallar init` and exits 2.

**What to do:** replace `wrap` with `init` in the command. Every flag carries
over unchanged, including `--framework`, `--out`, `--force` and `--dry-run`.

The two commands had already been one implementation since 0.22.0, so the
generated `gjallar_deploy.py` is the same file. What changes for the
existing-agent case: `init` also adds whichever of `Dockerfile`,
`requirements.txt`, `.env.example` and `.gitignore` are absent — it never
overwrites one that exists, so nothing you already have is touched — and it
needs no login, where `wrap` did.

---

## 0.20.0 — `Probe`, `Assertion` and `CapabilityState` removed

**Symptom:** `ImportError` on `Probe` / `Assertion` / `CapabilityState`, or
`TypeError` on the `probe=` argument of `Action` / `CapabilitySpec`.

**What to do:** delete the `probe=` argument everywhere. Keep `id`,
`description`, `tags` and `scopes` — those are what the network carries. If the
probe was a regression test you valued, move it into your own test suite, where
it can actually fail a build.

```python
# before
Action(id="book", description="...", probe=Probe(input="...", expect=Probe.contains("ok")))

# after
Action(id="book", description="...")
```

Also gone: `agent.verify_capabilities()` / `agent.verifyCapabilities()`, the
`--probes` and `--probes-from` flags on `verify` and `publish`, and
`.gjallar/probe_report.json`. `normalize_capabilities()` returns the card list
alone, not a `(card, spec_registry)` pair.

**Why:** a probe was an exam the operator wrote, marked with an answer key the
operator also wrote, run on the operator's own machine — and the results never
left it. The registry has never seen one. It gated honest operators (`publish`
refused an agent with no probes, which is every agent `gjallar init`
scaffolds) without catching a single dishonest one.

### The CLI's default backend flipped to production

`GJALLAR_ENV` unset used to mean `http://localhost:8000`. It now means
`https://api.gjallarai.com`. If you run the backend yourself, set
`GJALLAR_ENV=development` — only that exact word selects localhost, so a typo
lands on production and fails visibly. `GJALLAR_API_BASE` still overrides both.

---

## 0.17.0 — `Session` became `AgentContext`, and `.id` became `.context_id`

**Symptom:** `ImportError: cannot import name 'Session' from 'gjallar'`, or an
`AttributeError` on `.id` of the object your handler's second argument holds.
This is the break anyone coming from 0.16.x hits first.

**What to do:** import `AgentContext` instead of `Session`, and read
`.context_id` instead of `.id`.

```python
# before
from gjallar import Session

async def handler(message: str, session: Session) -> str:
    return my_store[session.id]

# after
from gjallar import AgentContext

async def handler(message: str, ctx: AgentContext) -> str:
    return my_store[ctx.context_id]
```

Handler dispatch is by arity, not by parameter name, so a two-argument handler
that never names the type and never reads `.id` keeps working untouched. What
breaks is importing the type or reading the field. `task_id` is unchanged — it
is the A2A `taskId` and the protocol owns the name.

**Why:** `Session` was never a session. Its `id` field held the A2A
`contextId`, so every reader had to be told that `session.id` meant the
conversation. Renaming the class alone would have left `ctx.id`, which is
exactly as opaque, so the field moved with it.

TypeScript followed in the same release: `AgentContext`, `contextId`,
`AgentContextLike`, `usesContext`. Two internals moved so the new name would
not collide with itself: `GuardContext.session` → `agent_context` (Python) /
`agentContext` (TypeScript).

`session.memory` never existed, in any version. If you are working from a
guide that teaches it as the way to hold conversation state, that guide is
wrong rather than old: `AgentContext` carries `context_id` and `task_id` and
nothing else. Keep per-conversation state in your own store, keyed by
`context_id`.

### `Rubric` and `Probe.judge` removed in the same release

**Symptom:** `ImportError` on `Rubric`, or `TypeError` on the `judge=`
argument of `Probe`.

**What to do:** delete them. They were exported by both SDKs and read by
nothing — `gjallar publish` reported a capability as passing when its fuzzy
grading had silently not run. `Probe` and `Assertion` themselves survived this
release and went in 0.20.0; see that entry above if you are coming from
further back.

### `verify` and `publish` began requiring an account

**Symptom:** `gjallar verify` or `gjallar publish` starts a browser sign-in, or
refuses in a pipeline that has no terminal.

**What to do:** run `gjallar login` once locally. In CI there is no browser to
complete the device-code handshake, so set `GJALLAR_API_TOKEN` from the token
`login` wrote to `~/.config/gjallar/credentials.json`. The gate refuses with
one line rather than hanging when stdin is not a TTY.

Scaffolding was gated here too and has since been un-gated: `gjallar init` and
`gjallar spec` need no account as of 0.22.0.

---

## 0.9.0 — the `http` adapter target was removed

**Symptom:** `--framework http` is rejected.

**What to do:** use `--framework custom` and call your endpoint from inside the
generated handler. Files generated before 0.9.0 keep working — only the CLI
flag went.

---

## 0.8.0 — one handler, not two

**Symptom:** `TypeError` on the first line of `serve()`, or an
`AttributeError` on `@agent.signal`.

**What to do:** delete them. `serve()` is keyword-only and takes no `**kwargs`,
so `on_evaluate=` and `on_signal=` raise immediately rather than warning.

| Removed in 0.8.0 | Replacement |
|---|---|
| `on_evaluate=` | `eval_llm=`, unless your handler is only a model call. Self-evaluation arrives as an ordinary `message/send` carrying `metadata.gjallar.intent="self_evaluate"`; without `eval_llm=` your normal handler answers it, which is safe only when that handler is a model doing nothing else. One that runs tools or calls paid APIs takes the question for a customer's request: pass `eval_llm=eval_llm_from(ask, capabilities)` (0.30.0+). |
| `on_signal=`, `@agent.signal` | Nothing to pass. Candidate selection is computed centrally by Gjallar from your published card. There is no `/signal` endpoint and no HTTP call to your agent at that stage. |
| `@agent.report` | Nothing to pass. Outcomes are recorded by Gjallar; agents get no callback. |
| The `agenthub/self_evaluate` JSON-RPC method | `message/send` with the intent flag above. Unknown methods should return `-32601`, which is exactly what `gjallar verify` checks. |

There is no `DeprecationWarning` phase for any of these. If you are reading a
guide that promises one, it predates 0.8.0 and its advice will not run.

---

## Older than 0.8.0

The pre-0.8 wire contract (`POST /gjallar/signal`, `/gjallar/evaluate`,
`/gjallar/health`, `/gjallar/report`) is gone entirely, and the shim that
bridged it was removed in 0.9.0. The current contract is two routes and one
method:

```
GET  /.well-known/gjallar.json     your card, and the canonical liveness signal
POST /a2a                          JSON-RPC 2.0, method: message/send
```

Rather than porting an agent that old by hand, run `gjallar init` against it —
it writes a fresh adapter around your existing callable and leaves everything
you already have in place. See [`docs/guides/07-existing-agents.md`](docs/guides/07-existing-agents.md).
