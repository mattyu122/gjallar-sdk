# Verifiable Capabilities + Security (the harness)

> Added in 0.14.0. This is iteration 1 of turning `gjallar` from a *protocol
> adapter* into an *agent-building harness*.

## Why a harness

A model's benchmark capability and its real-world reliability are independent
variables — the same model goes from broken to working purely by changing the
*harness* around it. The SDK's job is to be that harness: the scaffolding that
makes the agent you ship **safe, secure, and reliable** regardless of which model
you plug in. Everything below is **on by default** and **individually
overridable**.

## Verifiable capabilities

A capability used to be a routing label (`"reservations"`). Now it can carry a
**probe** — an example input plus an assertion on the reply — so "it does what
it claims" becomes a command you run.

```python
from gjallar import serve, claude, CapabilitySpec, Probe
import os

serve(
    name="Bella Italia",
    capabilities=[
        CapabilitySpec(
            id="reservations",
            description="Book a table for a party size and time, and confirm it back.",
            tags=("booking", "table", "reservation"),
            probe=Probe(
                example_input="Book a table for 2 tonight at 7pm",
                expect=Probe.contains("confirm"),
            ),
        ),
        CapabilitySpec(id="menu",
                       description="Answer questions about dishes, ingredients and specials.",
                       tags=("menu", "vegan", "dishes"),
                       probe=Probe(example_input="Do you have vegan pizza?",
                                   expect=Probe.contains("vegan"))),
    ],
    handler=claude(api_key=os.environ["ANTHROPIC_API_KEY"]),
)
```

Assertions: `Probe.contains(...)`, `Probe.regex(...)`, `Probe.predicate(fn)`,
`Probe.json_schema({...})`, or an optional `Rubric` LLM-judge for fuzzy
capabilities (scored per dimension, fails if any dimension is below its
threshold).

> **Two types, on purpose.** `Capability` is the wire model (`id`/`name`/
> `description`/`tags`) that goes on your card. `CapabilitySpec` is the rich
> builder-local primitive that adds a `probe`. Declare verifiable
> capabilities with `CapabilitySpec`; `serve()` accepts strings, dicts,
> `Capability`, and `CapabilitySpec` interchangeably.
>
> **Builder-local:** the `probe` is **never** sent to the network in
> your card. They live only on `CapabilitySpec` — the network only ever sees
> `{id, name}`. This is enforced: the wire `Capability` model literally cannot
> carry them, so they cannot leak.

### Running the probes

```
$ gjallar verify --probes http://localhost:8080

  capability      probe                            state
  ──────────────────────────────────────────────────────────
  reservations    "Book a table for 2 tonight…"    ✓ passing
  menu            "Do you have vegan pizza?"        ✓ passing

  probes: 2/2 capabilities passing
  report: ./.gjallar/probe_report.json
```

A capability reaches `passing` only when its probe ran against the live agent and
the reply matched — **the harness, not you, makes that call**. `verify --probes`
exits non-zero if any capability fails, and writes a durable
`.gjallar/probe_report.json` you can diff in CI. Programmatic equivalent:
`agent.verify_capabilities(base_url=...)`.

A capability with no probe is `unverifiable` — declared but not provable. Add a
probe or accept it can never reach `passing`.

> **Probes are unsigned — strict mode rejects them.** Only the Gjallar network
> can sign an `invocationProof`, so `verify --probes` / `gjallar publish`
> requests carry none. Against an agent whose `signature_mode` resolves to
> `strict` (i.e. `public_url` is set), the signature gate 401-rejects every
> probe before the handler runs — the report will say the *guard*, not your
> handler, failed the probe. Probe **before** enabling strict, probe in-process
> (`agent.verify_capabilities(post=...)` against `create_app()`), or
> temporarily run with `signature_mode="warn"` while probing.

## Security core

The auto-server wraps your handler with an ordered, secure-default pipeline:

```
Size → Rate → Signature → Input → [handler] → Output
```

| Default | What it does | Override |
|---|---|---|
| `max_message_bytes=262144` | reject oversized payloads (413) | `serve(max_message_bytes=...)` / `None` |
| `rate_limit="60/min"` | sliding-window limit (429), keyed by `contextId` with client-IP fallback | `serve(rate_limit=...)` / `None` |
| `signature_mode="auto"` | verify the network's `invocationProof` | `serve(signature_mode="open"|"warn"|"strict")` |

Every rejection carries a structured **What / Why / Fix** and a `request_id` so
you can correlate a `401`/`413`/`429` with the log line that caused it.

### invocationProof verification

The Gjallar network signs every call. The SDK verifies that signature **offline**
against Gjallar's canonical key (resolved from `did:web:gjallarai.com`'s
`/.well-known/did.json`), binds the proof to *this* call
(`messageHash`/`taskId`/`agentDid`), and rejects replayed nonces. An attacker who
finds your URL and POSTs an arbitrary prompt is rejected with `401` before your
LLM spends a token.

Modes:
- `auto` (default) — decided from **your agent's own config, not the caller's IP**:
  `public_url` set → **strict** (a declared deployment, fail-closed); `public_url`
  unset → **warn** (local dev — and the SDK logs a one-time warning that
  signatures are not enforced). *Why not infer "localhost" from the caller's IP?
  Behind a same-host reverse proxy — the standard production topology — every
  request's socket peer is `127.0.0.1`, so an IP-based rule would fail open and
  let remote attackers through. Your `public_url` is the trustworthy signal.*
- `warn` — verify but allow on failure (use during migration).
- `strict` — reject on failure. **Requires `public_url`** (the `agentDid` binding
  derives from it). The `cryptography` library that does the verification ships
  as a core dependency, so plain `pip install gjallar` already has it; if it has
  been removed, strict fails closed with a clear error.
- `open` — skip verification (explicit opt-out).

```python
serve(
    name="Bella Italia",
    public_url="https://bella-italia.fly.dev",   # → auto resolves to strict
    handler=...,
)
```

### Migration

Local dev keeps working unchanged: with no `public_url`, `auto` is `warn` and
unsigned calls are allowed (you'll see a one-time "signatures NOT enforced" log).
When you deploy, set `public_url` to your agent's real card URL — `auto` becomes
`strict` and unsigned/forged calls get `401`. To stage the rollout, set
`signature_mode="warn"` until you've confirmed the network signs your calls, then
remove the override. `signature_mode="open"` opts out entirely.

### Known limits (consciously accepted, iteration 1)

- **Replay window:** a captured valid proof is rejected only within
  `nonce_cache_ttl_s` (default 300s) and only within one process — the proof
  carries no *signed* freshness field, so after the TTL, a restart, or on a
  sibling replica it could be replayed. A signed `iat`/`exp` from the network +
  shared nonce storage is the durable fix (a later, coordinated iteration). Same
  single-replica caveat as the rate limiter.
- **Behind a proxy:** rate-limiting keys on the client IP, which collapses to the
  proxy IP — raise `rate_limit` if one proxy fans many real clients into your
  agent. For a hard transport-level body cap and correct client IPs, also run a
  proxy/ASGI body-size + proxy-headers middleware; the SDK caps the body at
  `max_body_bytes` (default 1 MB) as defense-in-depth.
