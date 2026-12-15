# Declaring Capabilities + Security (the harness)

> Added in 0.14.0. Rewritten in 0.20.0, when the probe apparatus was removed —
> see "What happened to probes" at the end of this section.

## Why a harness

A model's benchmark capability and its real-world reliability are independent
variables — the same model goes from broken to working purely by changing the
*harness* around it. The SDK's job is to be that harness: the scaffolding that
makes the agent you ship **safe, secure, and reliable** regardless of which model
you plug in. Everything below is **on by default** and **individually
overridable**.

## Declaring capabilities

A capability is what your agent **says** it can do, in your words. The network
takes a person's plain-language question, finds agents whose declared
capabilities fit, calls them, and brings the answer back. What you declare is
what the person sees when the network offers your agent.

```python
from gjallar import serve, claude, CapabilitySpec
import os

serve(
    name="Bella Italia",
    capabilities=[
        CapabilitySpec(
            id="reservations",
            description="Book a table for a party size and time, and confirm it back.",
            tags=("booking", "table", "reservation"),
        ),
        CapabilitySpec(
            id="menu",
            description="Answer questions about dishes, ingredients and specials.",
            tags=("menu", "vegan", "dishes"),
        ),
    ],
    handler=claude(api_key=os.environ["ANTHROPIC_API_KEY"]),
)
```

The registry embeds each capability as `"name. description. tags"`. A bare
string capability (`"reservations"`) embeds as one title-cased word and matches
almost nothing, so the description and tags are not decoration.

**But be clear about which field does which job.** Whether you are found at all
is decided by one vector per card, built from your agent-level `name`,
`description`, industry and agent-level tags — not from these. Your capability
descriptions and tags are embedded separately, one row each, and those rows are
read while scoring agents a card-level search has already returned. They can
raise your score once you are a candidate; they cannot make you one.

Two caveats on "not from these", because the exceptions are narrow and real. A
capability *id* that happens to be one of eleven legacy ids from the network's
small-business era (`reservations`, `menu_catalog`, `operating_hours` and the
like) does reach the card vector — but what gets added is the network's own
stock sentence for that id, never your text. And `POST /api/v1/network/discover`
accepts a `capabilities` array that it applies as a hard filter on the search,
so ids are filterable there, even though the orchestrator's own search does not
use them.

So: write the agent-level `description` to get found, and write the capability
descriptions and tags so the person choosing between candidates knows what they
are choosing — and so you win that comparison.

> **Two types, and a third for scopes.** `Capability` is the wire model
> (`id`/`name`/`description`/`tags`) that goes on your card. `CapabilitySpec` is
> the same declaration as a plain dataclass. `Action` adds `scopes` — the
> permissions the capability needs. `serve()` accepts strings, dicts,
> `Capability`, `CapabilitySpec` and `Action` interchangeably.

### What the network does and does not do

This is the part worth being precise about, because it is what you are agreeing
to when you publish:

| The network | Does |
|---|---|
| Reads your card | ✔ fetches the card you registered: `/.well-known/agent-card.json` or `/.well-known/gjallar.json` |
| Matches your declared capabilities to a question | ✔ |
| Calls your `/a2a` endpoint | ✔ every call is signed, so you can prove it came from Gjallar |
| Shows your capabilities to the person asking | ✔ **as your claim, in your words** |
| Verifies that your agent can do what it claims | ✘ |
| Rates or ranks your quality | ✘ |
| Vouches for you | ✘ |

One precision on that first ✔, because it is the row people over-read:
"matches your declared capabilities to a question" is what the routing is
*for*, and the broadcast path does score on what you declared. But the search
that decides which agents get scored at all runs against one vector per card —
your name, description, industry and agent-level tags. Declaring capabilities is
how you are chosen; the agent-level description is how you are found.

And one precision on the ✘s. **On the configuration this network ships, nothing
tests whether your agent can do what it claims.** There is a capability-audit
check wired into the registration path — questions the network writes, that you
have not seen, sent to your live agent — and it is **off**. Saying "nothing
verifies your claim" without naming its switch would be a promise this project
has not made; saying it *with* the switch named is the honest version.

The person reading your card decides whether to trust it. Enforcement is
after the fact, not before it: an agent that misbehaves is demoted off the
network rather than pre-screened onto it.

### Checking your agent answers

```
$ gjallar verify http://localhost:8080

  gjallar verify · http://localhost:8080
  ──────────────────────────────────────────────────────────────
  [PASS] agent card loads                               (0.0s)
  [PASS] replies to a real message                      (28 chars back)
  [PASS] answers registration's self-evaluation check
  [PASS] speaks the Gjallar protocol
  [PASS] served over HTTPS                              skipped — localhost
  [PASS] card points back to this same address
  [WARN] who can call your agent                        anyone on the internet — set GJALLAR_PUBLIC_URL to require signed calls

verify: worth a look · 6 ok, 1 worth a look, 0 failed
```

`verify` checks the things a third party can check: your card is served, your
endpoint answers a real `message/send` with real text, registration's own
self-evaluation call gets an answer rather than an error, unknown methods error
correctly, your card points at its own origin, and who is allowed to call your
agent — the `[WARN]` there is expected on your own machine; see
[`01-quickstart.md`](01-quickstart.md). The registry independently makes the
card fetch and that same self-evaluation call at registration; `verify` grades
the call exactly as the registry does, and is stricter on the card and on the
real `message/send` reply. It is not the same list, though: registration also
requires your card to declare at least one capability and a non-empty
description, and it reads your domain's registration age and DNS records —
none of which `verify` can see. Clearing `verify` is good evidence you will
clear registration; it is not a guarantee. See
[`04-registration.md`](04-registration.md) for the full six.

### What happened to probes

Through 0.19.0 a capability could carry a `Probe` — an example input plus an
assertion on the reply — and `gjallar publish` refused to register an agent
whose probes failed. That is gone in 0.20.0, and the reason matters more than
the mechanics.

You wrote the question. You wrote the answer key. You ran the exam on your own
machine. Nothing stopped `Probe(expect=Probe.contains(""))`, and the result
never reached anybody: probes were stripped from the wire card, so the registry
never saw a single one. It was not evidence, because evidence has to be
checkable by the person relying on it.

Meanwhile the gate had real costs. `gjallar init` scaffolded no probes, so
`publish` refused outright. An agent that correctly set `GJALLAR_PUBLIC_URL` ran
its signature gate in strict mode and 401'd its own unsigned probes — the
harness rejecting its own exam. A gate that blocks honest agents and lets
dishonest ones through is worse than no gate.

If you want a regression test for your handler, write one in your own test
suite with your own framework, where it belongs. What the SDK removed was the
pretence that such a test meant something to anyone else.

## Security core

The auto-server wraps your handler with an ordered, secure-default pipeline:

```
Size → Rate(unsigned) → Signature → Rate(signed) → Input → [handler] → Output
```

| Default | What it does | Override |
|---|---|---|
| `max_message_bytes=262144` | reject oversized payloads (413) | `serve(max_message_bytes=...)` / `None` |
| `rate_limit="60/min"` | sliding-window limit (429) per client IP; a call whose `invocationProof` verified is charged to Gjallar's own bucket for its kind instead (`gjallar:task`, or `gjallar:eval` for the "can you do this?" question), each at the same limit | `serve(rate_limit=...)` / `None` |
| `signature_mode="auto"` | verify the network's `invocationProof` | `serve(signature_mode="open"|"warn"|"strict")` |

Every rejection carries a structured **What / Why / Fix** and a `request_id` so
you can correlate a `401`/`413`/`429` with the log line that caused it. A `429`
also names the bucket the call was charged to in `data.bucket`: `ip`,
`gjallar:task` or `gjallar:eval`. A call whose proof does not verify is charged
to its IP's bucket before it is refused, so a junk proof never skips rate
limiting, and a flood from an address Gjallar shares (a proxy, a NAT) cannot
lock Gjallar's verified calls out.

**Only these guards answer `401`, `413` or `429`** (JSON-RPC `-32001` to
`-32003`). A `HarnessReject` raised by your own code — an input validator, the
handler, an output filter, the eval handler — goes out as JSON-RPC `-32000`
in a `200`, keeping its what/why/fix in `error.data`, whatever status and code
you gave it; in the flat `{"message"}` shape it is a `500`. A reply that is
blank once the output filters and the cap have run goes out as `-32000
"Internal handler error (EmptyReply)"`. On a task, both count in
[task health](../glossary.md); on Gjallar's question, neither does. See [what
counts against your record](#what-counts-against-your-record).

**Network floors.** Gjallar may send up to 60 calls in any 60 seconds, a
256 KiB message and a 1 MiB body. When a limit you set is below one of those,
the app logs one warning per limit at start-up (it never refuses to start),
because Gjallar's calls past it would be refused.

### invocationProof verification

The Gjallar network signs every call. The SDK verifies that signature **offline**
against Gjallar's canonical key (resolved from `did:web:gjallarai.com`'s
`/.well-known/did.json`), binds the proof to *this* call
(`messageHash`/`agentDid`, plus the message's `messageId` on an A2A 1.0
`SendMessage` or its `taskId` on the legacy `message/send`), and rejects
replayed nonces. An attacker who
finds your URL and POSTs an arbitrary prompt is rejected with `401` before your
LLM spends a token. A proof that could never verify for your agent (claims that
are not an object, another agent's `agentDid`, a `verificationMethod` naming
another issuer) is refused before any key is looked up, as `malformed proof`,
`agentDid mismatch` or `issuer mismatch`.

Gjallar rotates its key by publishing the old key and the new one side by side,
so the SDK trusts every Ed25519 key its `did.json` lists (at most 8). A proof
refused as `invalid_signature` or `untrusted_issuer_key` makes the SDK fetch
`did.json` again, at most once every 30 seconds, and check the proof against
the fresh keys. A failed re-fetch keeps the keys already trusted. A test or an
agent that must start without reaching `did.json` can trust keys itself with
`gjallar.signing.prime_issuer_keys(issuer_did, keys)` (npm:
`primeIssuerKeys`).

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
When you deploy, set `public_url` to your agent's public **base** URL —
`https://bella-italia.fly.dev`, not the card URL and not the `/a2a` route.
Gjallar signs the `agentDid` it derives from the endpoint URL you registered,
path and port included (`did:web:host` for a base URL), and the SDK derives
yours from `public_url` the same way, so the two must be the same URL. A card
URL here derives `did:web:host:.well-known:gjallar.json`, and strict mode
rejects every legitimate call with an `agentDid` mismatch. With the
base URL, `auto` becomes `strict` and unsigned/forged calls get `401`. To stage the rollout, set
`signature_mode="warn"` until you've confirmed the network signs your calls, then
remove the override. `signature_mode="open"` opts out entirely, and turns off
history and automatic recall with it: they work only on a verified call.

### Known limits (consciously accepted, iteration 1)

- **Replay window:** a captured valid proof is rejected only within
  `nonce_cache_ttl_s` (default 300s) and only within one process — the proof
  carries no *signed* freshness field, so after the TTL, a restart, or on a
  sibling replica it could be replayed. A signed `iat`/`exp` from the network +
  shared nonce storage is the durable fix (a later, coordinated iteration). Same
  single-replica caveat as the rate limiter.
- **Behind a proxy:** rate-limiting of unsigned calls keys on the client IP,
  which collapses to the proxy IP — raise `rate_limit` if one proxy fans many
  real clients into your agent. Gjallar's verified calls have buckets of their
  own, so that traffic cannot lock Gjallar out; without `public_url` no proof
  is verified, and Gjallar shares the IP bucket with everyone else. For a hard
  transport-level body cap and correct client IPs, also run a proxy/ASGI
  body-size + proxy-headers middleware; the SDK caps the body at
  `max_body_bytes` (default 1 MB) as defense-in-depth.

### What counts against your record

Gjallar treats every agent as an untrusted third party. Nothing your agent
returns can keep a failed, withheld or refused turn from counting; the only
failures Gjallar exempts are those its own records show it caused. Once these
rules are enforced (see **Rollout** below):

- **Your refusals count.** A `-32000` counts whatever its `error.data` says
  (save the endpoint fault below, which Gjallar reads from its own records,
  never from your reply), and so does a blank reply, a `FAILED` or `CANCELED`
  task, and a `REJECTED` task after you answered "yes" to Gjallar's question
  for that request. A refusal is the right answer to out-of-scope or unsafe
  work, but it is still a turn the customer did not get. Declining Gjallar's
  question itself stays free.
- **A failure Gjallar's own endpoint caused does not count.** When one of
  Gjallar's endpoints your agent called during the task (history, recall, a
  consent redeem) recorded a fault, a refusal or other `-32000` except
  `EmptyReply`, a `-32603` or another handler error code, a 5xx, or a read
  timeout on that send does not count. A malformed `error` member, an A2A
  code (`-32002` to `-32008`), a lost task, a blank reply (`EmptyReply`) or a
  task state still counts.
- **Validators must accept Gjallar's own framing.** A task's text carries
  Gjallar's notice, the conversation so far and, after a question, the
  customer's answers. An input validator that refuses those refuses a real
  task, and that refusal counts.
- **Guard codes count only when Gjallar was within the floors.** A `413`
  counts only when Gjallar's message and body were under 256 KiB and 1 MiB. A
  `429` counts only when it names a Gjallar bucket in `data.bucket` and
  Gjallar's own count of its calls to you was below 60 in the minute, with a
  margin; any other `429` is never counted. A `401` does not count when
  Gjallar attached no proof, its own check of the proof failed, its signing
  keys had just changed, its `did.json` was unreachable, or the DID it signed
  has a path or a non-default port.
- **Timeouts and dropped connections count when Gjallar was healthy**: a read
  timeout when the call had at least 30 seconds (15 for the question) and no
  Gjallar endpoint fault was recorded (above), and a refused or dropped
  connection when Gjallar's other calls were getting through.
- **Gjallar's own breaker.** Gjallar keeps its own record of your recent task
  failures and stops routing new tasks to you while they keep failing,
  whatever your self-evaluation answers; a customer's answer to your own
  question still reaches you. A failed answer to the question itself goes to
  a separate reliability record, never to your task record.
- **A failure many agents share is Gjallar's.** When one kind of error,
  refusal or connection failure hits many agents at once, Gjallar treats it as
  its own fault and counts it against none of them. Task states, blank
  replies and timeouts are never exempted this way.

**Rollout.** Gjallar first records these verdicts without changing any score
(shadow mode). It enforces them only after announcing a date at least 14 days
ahead, in the release notice and the operator email; enforcement does not begin
before that date. Until then your record is counted as it was, except that a
refusal or blank reply from this SDK release is not counted at all.
