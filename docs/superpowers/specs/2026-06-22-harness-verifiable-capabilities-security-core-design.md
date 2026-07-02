# Design Spec — Harness Iteration 1: Verifiable Capabilities + Security Core

- **Date:** 2026-06-22
- **Status:** Approved (design); audited against the full Learn Harness
  Engineering course (12 lectures, 2026-06-22) — conditional fixes folded in
  (request_id, What/Why/Fix rejects, durable probe report, `Rubric` shape,
  reference-agent probe). Pending user spec review → implementation plan.
- **Repo:** `gjallar-sdk` (SDK-local; **no** `gjallar-api` change this iteration)
- **Owner:** SDK
- **Supersedes / relates to:** none

---

## 1. Goal

Turn the `gjallar` SDK from a **thin protocol adapter** ("make my `str → str`
handler speak the Gjallar wire protocol") into the first slice of an
**agent-building harness**: scaffolding that makes the agent a user ships
**safe, secured, and reliable** by default.

This iteration delivers two pillars:

1. **Verifiable capabilities** — a `Capability` becomes a verifiable harness
   primitive (behavior contract + verification probe + gated state), and
   `gjallar verify --probes` proves the agent actually does what its card
   claims.
2. **Security core** — the auto-generated server verifies the network's
   `invocationProof` (closing a real budget-harvesting hole), and enforces
   input-size and rate limits, with secure defaults and escape hatches.

### Design philosophy (decided)

**Hybrid — safe defaults + escape hatches.** Every protective layer is ON by
default but individually overridable/disable-able. The 90% path is protected;
power users and existing-framework wraps are never blocked.

### Mapping to "feature lists are harness primitives" (lecture-08)

| Lecture primitive | This SDK |
|---|---|
| Behavior description | `Capability.behavior` (what "done" means) |
| Verification command | `Capability.probe` (example input + assertion) |
| State (gated, irreversible to passing) | `CapabilityState`: `not_started → active → passing` |
| Verifier / scheduler / progress tracker | `gjallar verify --probes` + `agent.verify_capabilities()` |

The verification artifact is the **builder's** harness — internal scaffolding,
not a wire artifact. It is therefore **SDK-local and never serialized into the
agent card**. (See §6, Seam B.)

### Where iteration 1 sits in the five-subsystem harness model

The course models a complete harness as five subsystems: **instructions,
tools, environment, state, feedback** (see
[harness-engineering-principles.md](./2026-06-22-harness-engineering-principles.md)).
This iteration builds the **Feedback** subsystem (verifiable capabilities +
harness-owned completion gating) and the security slice of **Environment**
(invocationProof verification + size/rate guards). **Instructions**, **Tools**
(function-calling), and **State** (cross-session continuity) are deliberately
later pillars — see §3. Stating this so the harness is not read as "complete":
it is the first two subsystems of five.

---

## 2. Motivation — the two concrete holes today

**Hole 1 — anyone can spend the operator's LLM budget.** The Gjallar network
cryptographically signs every call (`gjallar-api` `sign_invocation()`), but the
SDK server **logs the proof and discards it** (`src/gjallar/server.py:223`). An
unauthenticated `POST /a2a` with an arbitrary prompt reaches the operator's LLM
and bills their key. `src/gjallar/signing.py` has signature *primitives* but:
(a) verifies the *wrong* mechanism (detached sig over the raw body via
`X-Gjallar-*` headers, not the body-embedded W3C VC proof the network actually
sends); (b) the `require_gjallar_signature` dependency its own docstring
documents **does not exist**; (c) nothing wires it into the server.

**Hole 2 — declared capabilities are unprovable.** `Capability` carries only
`{id, name, description}` (`src/gjallar/models.py:57`). `gjallar verify`
(`src/gjallar/_verify_cmd.py`) checks only protocol shape ("server up, JSON-RPC
correct"), never behavior. An agent can advertise `reservations` and silently
fail at them.

---

## 3. Non-goals (explicitly deferred)

- **Pillar 3 (reliability):** timeouts, retries, circuit breakers, full
  tracing/metrics. (Only an `OutputGuard` graceful-fallback + per-request id
  ship here.)
- **Pillar 4 (agent-building toolkit):** tools/function-calling, memory,
  multi-step loops, model fallback.
- **Pillar 5 (commercial vertical templates):** restaurant/support/scheduling
  packs. (They will *consume* this iteration's `Capability`+`Probe` primitives.)
- **Any wire-shape / card change** → Seam B contract check stays green.
- **Any `gjallar-api` change.** The embedded-key forgery weakness in the
  server's `verify_invocation_proof()` is tracked as a separate coordinated
  task; this iteration only ensures the **SDK** verifies correctly.
- **Operator build-process discipline** (lectures 05/06/12): cross-session
  State (`PROGRESS.md`/`DECISIONS.md`), WIP=1 / task-DAG scope discipline,
  clean-state exit gates, and the Instructions routing file. These are
  **scaffolding-pillar** concerns owned by `gjallar init` — they govern the
  *operator's repo*, not the shipped stateless invoke-per-call runtime, so
  their absence here is a scoping decision, not an omission. (The SDK *repo's
  own* clean-state discipline still applies to this change — see §7.)

---

## 4. Design

### 4.1 Capability as a verifiable primitive (SDK-local)

New module `src/gjallar/capabilities.py`:

```python
from dataclasses import dataclass, field
from enum import Enum
from collections.abc import Callable

class CapabilityState(str, Enum):
    NOT_STARTED  = "not_started"
    ACTIVE       = "active"        # probe running
    PASSING      = "passing"       # probe passed (only entry path)
    FAILING      = "failing"       # probe ran, assertion failed
    UNVERIFIABLE = "unverifiable"  # declared, no probe attached

class Assertion:
    """How a probe decides pass/fail. Constructors are deterministic by default."""
    @staticmethod
    def contains(substr: str, *, case_insensitive: bool = True) -> "Assertion": ...
    @staticmethod
    def regex(pattern: str) -> "Assertion": ...
    @staticmethod
    def predicate(fn: Callable[[str], bool]) -> "Assertion": ...
    @staticmethod
    def json_schema(schema: dict) -> "Assertion": ...
    def check(self, reply: str) -> tuple[bool, str]: ...   # (ok, detail)

@dataclass(frozen=True)
class Probe:
    example_input: str
    expect: Assertion
    judge: "Rubric | None" = None          # optional LLM-judge for fuzzy caps
    # convenience re-exports so callers write Probe.contains(...) inline
    contains = staticmethod(Assertion.contains)
    regex    = staticmethod(Assertion.regex)
    predicate = staticmethod(Assertion.predicate)

@dataclass(frozen=True)
class CapabilitySpec:
    id: str
    behavior: str = ""
    probe: Probe | None = None
```

- **State machine.** Transitions are computed by the probe runner, never set by
  the user. `PASSING` is reachable **only** via a probe that ran and asserted
  true (the lecture's gating). A spec with no probe is `UNVERIFIABLE` and emits
  a build-time warning ("declared but not provable").
- **Declaration surfaces (all backward compatible):**
  - Inline rich object:
    `serve(capabilities=[Capability(id="reservations", behavior="…", probe=Probe(…))])`
  - Decorator on the class API:
    `@agent.capability("reservations", probe=Probe(…))`
  - Plain strings still accepted (`capabilities=["menu"]`) → `UNVERIFIABLE`.
- **Optional LLM-judge** (`Rubric`): for fuzzy capabilities, the probe reply is
  scored by a judge against a **defined, reproducible** rubric — not a free-form
  prompt (lecture-11: acceptance must be "evidence-backed and reproducible via
  rubrics, failing any dimension rejects the work"). Minimal shape:

  ```python
  @dataclass(frozen=True)
  class RubricDimension:
      name: str
      criterion: str          # what this dimension checks
      threshold: float = 1.0  # 0..1; score below this fails the dimension

  @dataclass(frozen=True)
  class Rubric:
      dimensions: list[RubricDimension]
      judge: "Callable[[str], dict] | None" = None  # None → agent's own handler
      # pass iff EVERY dimension scores >= its threshold
  ```

  Deterministic `Assertion`s are the default and preferred; the rubric judge is
  opt-in. The judge returns `{dimension_name: score}`; the runner applies the
  thresholds (the harness owns the pass/fail decision, not the judge — worker /
  checker separation, lecture-09). Keeping the schema fixed now avoids a
  breaking change once `Probe`/`Rubric` ship in the public API (§4.5).

> **Naming note (corrected post-build via Seam-B sanity-check).** `Capability`
> (public, pydantic, the WIRE model) stays `{id, name, description, tags}` and is
> NOT extended. `CapabilitySpec` (public, frozen dataclass) is the rich
> builder-local primitive carrying `behavior` + `probe`. Verifiable capabilities
> are declared with `CapabilitySpec`, not by overloading `Capability`.
>
> **Why this matters (the bug this note fixes):** Seam-B contract #1 in
> `gjallar-api` (`scripts/check_sdk_schema.py`) is a *structural* diff on
> `gjallar.Capability.model_fields`, not on the emitted card bytes. An earlier
> draft put `behavior`/`probe` as pydantic fields on `Capability`, which made
> `model_fields` a non-subset of the server's `GjallarCapability` and would have
> failed contract #1 on the next backend re-pin — even though the emitted card
> was byte-identical. Keeping `Capability` wire-clean and the rich metadata on
> `CapabilitySpec` is the fix. A new SDK test asserts
> `Capability.model_fields == {id, name, description, tags}` so it cannot regress
> (the local mirror of contract #1).

### 4.2 Harness middleware (`src/gjallar/harness/`)

A composed, ordered pipeline wrapping the existing `handle_invoke`. `serve()`
builds a secure-default stack; the class API can opt in via
`agent.create_app(harness=...)`.

```
POST /a2a (message/send or direct)
  → SizeLimitGuard     413 if message exceeds max_message_bytes
  → RateLimitGuard     429 if over budget (in-process token bucket, per contextId)
  → SignatureGate      401 if invocationProof invalid (mode-dependent)
  → InputGuard         normalize; optional injection heuristics; custom validators
  → [ user handler ]   unchanged
  → OutputGuard        length cap; PII-scrub hook; graceful fallback on exception
  → A2A reply envelope unchanged wire shape
```

`HarnessConfig` (frozen dataclass) with secure defaults:

| Field | Default | Override |
|---|---|---|
| `max_message_bytes` | `262_144` (256 KB) | int / `None` to disable |
| `rate_limit` | `"60/min"` per key (see below) | str / `None` |
| `signature_mode` | `auto`: `strict` if `public_url` set, else `warn` (NOT IP-based — see §4.3) | `"open"` / `"warn"` / `"strict"` |
| `issuer_did` | `did:web:gjallar.io` | str (dev/staging) |
| `input_validators` | `[]` (normalize only) | `list[Callable[[str], str]]` |
| `output_filters` | length cap + graceful fallback | `list[Callable[[str], str]]` |
| `nonce_cache_ttl_s` | `300` | int |

Convenience kwargs on `serve()` forward into `HarnessConfig`
(`serve(rate_limit=None, signature_mode="open", …)`), so common tweaks need no
import. Ordering rationale: cheap rejects first (size), then cheap-ish
(rate), then crypto (signature) before any handler/LLM cost is incurred.

**Rate-limit key.** Keyed on `contextId` when present, **falling back to the
client IP** (`request.client.host`, honoring a configurable
`trusted_proxy`/`X-Forwarded-For` when set) when absent. Keying on `contextId`
alone is bypassable — a forger omits or randomizes it to get a fresh bucket per
call — so the IP fallback is what actually bounds unauthenticated floods.
`SizeLimitGuard` and `RateLimitGuard` run **before** `SignatureGate` precisely
so unsigned/forged floods are shed without paying for crypto or the handler.

**Files (each small & cohesive, ≤ ~250 lines):**
```
src/gjallar/harness/__init__.py   HarnessConfig, compose(handler, cfg, agent)
src/gjallar/harness/guards.py     SizeLimitGuard · RateLimitGuard · InputGuard · OutputGuard
src/gjallar/harness/signature.py  SignatureGate (mode logic; delegates crypto to signing.py)
src/gjallar/harness/errors.py     HarnessReject (carries HTTP status + JSON-RPC code)
```

`SignatureGate` raises `HarnessReject(401, -32001, reason)`; the server maps it
to the correct envelope (JSON-RPC error for RPC callers, flat `{"error":…}` for
direct callers) — reusing the existing error-shaping in `server.py`.

**Request id (harness-owned observability seed, lecture-11).** Every inbound
`/a2a` call is stamped with an opaque `request_id` (`uuid4`) at the top of the
pipeline. It is attached to: the proof-of-life log lines (today `server.py` logs
only `contextId`/`taskId`), every `HarnessReject` body, and the probe report
(§4.4). This is the minimal runtime-observability primitive — it lets an
operator correlate a `401` with the exact log line that produced it. (Full
tracing/metrics remain Pillar 3; this is just the correlating id.)

**Actionable rejects (What/Why/Fix, lecture-09/lecture-10).** `HarnessReject`
carries a structured, operator-facing message, not a bare reason code:

```python
@dataclass(frozen=True)
class HarnessReject(Exception):
    http_status: int
    rpc_code: int
    reason: str          # machine code, e.g. "untrusted_issuer_key"
    what: str            # "invocationProof signed by a key not in did.json"
    why: str             # "an attacker could self-sign with their own key"
    fix: str             # "ensure the call is from Gjallar, or signature_mode='warn' while migrating"
    request_id: str
```

The `reason` stays the stable machine code (assertable in tests); `what/why/fix`
is the human surface. Every guard (`Size`/`Rate`/`Signature`) supplies all
three. This turns a guard that merely blocks into one that *teaches* — the
operator's primary debugging surface for the security core.

### 4.3 `invocationProof` verification (exact mechanism)

Extend `src/gjallar/signing.py` with the **body/VC path the network actually
uses** (keep the existing header path importable + marked legacy for the
`deploy_agents` regression test in `tests/test_simple.py:389`).

New `verify_invocation_proof(proof, *, message, task_id, agent_did,
resolved_key, nonce_seen) -> SignatureVerificationResult`:

1. **Signature.** `claims = proof["claims"]`; verify Ed25519 `proof["proofValue"]`
   (base64url) over `JCS(claims)` where JCS == `json.dumps(claims,
   sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)`
   UTF-8 — **identical** to `gjallar-api` `_canonical_bytes`.
2. **Trusted key (CRITICAL).** Verify against Gjallar's **canonical** key,
   resolved from `issuer_did` → `/.well-known/did.json`, **never** the embedded
   `publicKeyBase64`. If an embedded key is present it must equal the resolved
   key, else `untrusted_issuer_key`. (The server's `verify_invocation_proof`
   trusts the embedded key — safe for self-receipts, unsafe for an external
   verifier; the SDK must not mirror it. Tracked: gjallar-api hardening task.)
3. **Binding.** Reject unless:
   - `claims["messageHash"] == "sha256:" + sha256(message.encode("utf-8")).hexdigest()`
     (mirror `CredentialService.hash_content`);
   - `claims["taskId"]` equals the request's `taskId`;
   - `claims["agentDid"]` equals **this** agent's DID (derived from its own
     public endpoint via the `did:web` rule — see `agent_did()` in
     credential_service for the canonical derivation, including `%3A` port
     encoding).
4. **Replay.** Reject a `claims["nonce"]` already seen within
   `nonce_cache_ttl_s` (bounded TTL `OrderedDict`).

**DID resolution.** New helper resolves `did:web:{domain}` →
`https://{domain}/.well-known/did.json`, extracts the Ed25519 key, and caches
it (TTL + on-demand refresh on verification failure, to tolerate key rotation).
**Fix:** `extract_ed25519_key_from_did` must handle `publicKeyMultibase` with
the **`u` (base64url)** multibase prefix that `gjallar-api`'s
`get_did_document` emits — today it handles only `z` (base58), `publicKeyBase64`,
and JWK.

**`cryptography` dependency.** Already optional in `signing.py`. Add a
`[crypto]` extra (`gjallar[crypto]`). In `signature_mode="strict"` without
`cryptography` installed → **clear startup error**, never a silent allow.

**Enforcement modes:**
- `open` — skip verification entirely (explicit opt-out).
- `warn` — verify; on failure log a warning and allow (safe rollout / dev).
- `strict` — verify; on failure return `401`.

Default selection (`auto`): resolved from the **agent's own config, not the
caller's socket IP** — `public_url` set → `strict`; unset → `warn` (with a
one-time "signatures NOT enforced" log). **Revised during the post-build
adversarial review:** an IP-based "strict if remote / warn if localhost" rule
fails OPEN behind a same-host reverse proxy (the standard production topology),
where `request.client.host` is `127.0.0.1` for all traffic including remote
attacks. `public_url` is the trustworthy intent signal and is already required
for the `agentDid` binding, so it drives the decision. This keeps local
`gjallar dev` frictionless (no `public_url` → `warn`) while a deployed agent
(with `public_url`) is fail-closed regardless of proxy topology.

### 4.4 `gjallar verify --probes`

Extend `src/gjallar/_verify_cmd.py` (+ `src/gjallar/_probe_runner.py`):

- Load the agent's `CapabilitySpec`s. Source resolution order:
  (1) `--probes <module:attr>` pointing at the built agent/registry;
  (2) auto-import `main.py` / `gjallar_deploy.py` in cwd and read its registry.
- For each spec with a probe: `POST /a2a` with `example_input`, run the
  assertion on the reply, transition state, collect `(id, probe, state, detail)`.
- Print a per-capability table; **exit non-zero** if any capability is
  `FAILING` (or, with `--strict-probes`, if any is `UNVERIFIABLE`).
- Probes run against the **live** agent over the real wire (end-to-end), not
  in-process — this is "behavioral verification," per the lecture.
- Programmatic twin: `agent.verify_capabilities(base_url) -> ProbeReport` for CI.
- **Durable evidence artifact (lecture-03/08).** The runner writes a
  machine-readable report to `./.gjallar/probe_report.json` (id → state → probe
  input → assertion → pass/fail → detail → `request_id` → ISO timestamp passed
  in by the caller) in addition to the human table. Capability status becomes a
  diffable repo artifact a later session or CI step can read, instead of
  terminal scrollback that "does not exist" once the window closes.
- **Actionable probe outcomes (What/Why/Fix).** A `FAILING` line states what
  (`reservations` probe expected `contains("confirm")`), why (the live reply was
  `"<actual reply…>"`), and fix (the concrete next step). An `UNVERIFIABLE`
  capability is a **loud** warning ("declared but not provable — add a `probe=`
  or it cannot reach `passing`"); `--strict-probes` treats it as a CI failure.

Existing shape checks (card fetch, message/send, unknown-method, HTTPS/origin)
are unchanged and still run; `--probes` is additive.

### 4.5 Public API surface (additions to `__init__.py`)

```python
from gjallar import (
    serve, build_agent, GjallarAgent,        # existing
    Capability, Probe, Assertion,            # NEW (capability primitive)
    HarnessConfig,                           # NEW (escape hatches)
)
```
`signature_mode`, `rate_limit`, `max_message_bytes` are also accepted directly
by `serve()` / `build_agent()` as convenience kwargs.

---

## 5. Security model & threat table

| Threat | Mitigation (this iteration) |
|---|---|
| Forged call burns LLM budget | `SignatureGate` strict: verify `invocationProof` against canonical Gjallar key |
| Replay a captured valid proof onto a new message | `messageHash` binding + nonce cache |
| Replay a proof to a *different* agent | `agentDid` binding to this agent's own DID |
| Self-signed forgery (attacker's own key) | Resolve canonical key from `did.json`; reject embedded key |
| Oversized payload (memory/cost DoS) | `SizeLimitGuard` (413) |
| Request flood | `RateLimitGuard` (429, in-process token bucket; keyed on `contextId` with client-IP fallback so the key can't be reset per call) |
| Handler crash leaks internals | `OutputGuard` graceful fallback; exception class only on the wire (existing behavior preserved) |
| Prompt-injection via task text | `InputGuard` hook (heuristics off by default; documented escape hatch) — **defense-in-depth only**, not a guarantee |
| Missing `cryptography` silently disables auth | strict mode errors at startup |

**Out of scope (named so they're not assumed):** distributed/multi-replica rate
limiting (in-process only), output content-policy enforcement beyond hooks, and
guaranteeing injection resistance.

**Known limit consciously accepted (lecture-10).** Probe assertions run over the
agent's reply **string** only (`contains`/`regex`/`predicate`/`json_schema`).
They cannot see *side effects* — an agent that replies `"booked!"` without
writing the reservation still reaches `passing`. Real end-to-end verification
asks "did the side effect happen?"; reaching it needs a downstream-state probe
or a `verify` hook the agent exposes, which is a **Pillar 3** extension. This is
a deliberate boundary, documented here so it is a conscious choice, not an
oversight. The reply-string probe is still strictly stronger than today's
"server is up" check.

---

## 6. Wire contract safety (Seam B)

`gjallar-api` runs `scripts/check_sdk_schema.py` against the published wheel,
checking four contracts. This iteration preserves all four:

1. **`Capability` fields ⊆ server `GjallarCapability`** — the new `behavior` /
   `probe` attributes are **not** serialized by `get_card()`, so the card's
   capability objects are byte-for-byte unchanged. **Regression test:** assert
   `build_agent(...).get_card()` output is identical before/after for a fixed
   input (golden card snapshot).
2. **Card ingestible by server** — unchanged (no new card fields, no
   `endpoints` change).
3. **Server envelope parseable by SDK** — unchanged (SignatureGate reads
   `metadata.gjallar.invocationProof`, which the server already sends;
   verification is additive and does not alter parsing of `parts[].text`,
   `contextId`/`taskId`, or the `intent` dispatch).
4. **Self-eval JSON parseable** — unchanged.

No coordinated change is required. If the golden-vector contract test (below)
ever fails because the server changed canonicalization, *that* is the trigger
for a coordinated Seam B change (per `COORDINATION.md`).

---

## 7. Testing strategy (TDD, tests-first)

- **`tests/test_capability_probes.py`** — state machine transitions; `PASSING`
  only via probe pass; `UNVERIFIABLE` warning; each `Assertion` type; `Rubric`
  dimension thresholds (fail any dimension → fail); `verify --probes` exit
  codes; `.gjallar/probe_report.json` is written with the expected shape.
- **`tests/test_harness_guards.py`** — size 413, rate 429 (incl. IP-fallback
  key can't be reset per call), input normalization, output cap + graceful
  fallback, escape-hatch disabling, ordering. Assert every `HarnessReject`
  carries a stable `reason` code + non-empty `what`/`why`/`fix` + a `request_id`.
- **`tests/test_signature_verify.py`** — uses a **golden vector**
  `tests/vectors/invocation_proof.json` (a real signed proof + Gjallar public
  key + the exact source message), lifted from
  `gjallar-api/tests/network/test_invocation_receipts.py`. Cases: valid passes;
  tampered claims fail; wrong message (`messageHash` mismatch) fails;
  **self-signed-with-foreign-key fails** (the core security property); wrong
  `agentDid` fails; replayed nonce fails; `u`-multibase did.json parses.
- **`tests/test_card.py` (extend)** — golden card snapshot proving `get_card()`
  is unchanged (Seam B guard).
- **Coverage target:** ≥ 80% on new modules (per project testing rules);
  `pytest tests/ -q` stays green (current 389 tests must not regress).

**Golden vector provenance.** The vector is generated once from gjallar-api's
test key and committed as static JSON. The contract test documents the source
commit so drift is auditable.

---

## 8. File layout (new + touched)

```
NEW   src/gjallar/capabilities.py            CapabilitySpec · Probe · Assertion · Rubric · CapabilityState
NEW   src/gjallar/harness/__init__.py        HarnessConfig · compose()
NEW   src/gjallar/harness/guards.py          Size · Rate · Input · Output guards
NEW   src/gjallar/harness/signature.py       SignatureGate (modes) → signing.py
NEW   src/gjallar/harness/errors.py          HarnessReject
NEW   src/gjallar/_probe_runner.py           run probes against a live agent
NEW   tests/vectors/invocation_proof.json    golden signed proof + pubkey
NEW   tests/test_capability_probes.py
NEW   tests/test_harness_guards.py
NEW   tests/test_signature_verify.py
EDIT  src/gjallar/signing.py                 + verify_invocation_proof, u-multibase, DID resolve
EDIT  src/gjallar/server.py                  compose harness into /a2a; map HarnessReject
EDIT  src/gjallar/simple.py                  thread HarnessConfig + convenience kwargs
EDIT  src/gjallar/agent.py                   @agent.capability; verify_capabilities()
EDIT  src/gjallar/models.py                  Capability.behavior/probe (non-serialized)
EDIT  src/gjallar/__init__.py                export Capability, Probe, Assertion, HarnessConfig
EDIT  src/gjallar/_verify_cmd.py             --probes flag → _probe_runner
EDIT  src/gjallar/cli.py                      wire --probes arg
EDIT  pyproject.toml                          [crypto] extra
EDIT  tests/test_card.py                      golden card snapshot (Seam B guard)
EDIT  examples/reference-agent/main.py        ship >=1 capability WITH a real Probe (dogfood; verify --probes PASSes)
EDIT  CHANGELOG.md / docs/guides/             new guide (orthogonality thesis + builder-local probe note) + example
NEW   .gjallar/probe_report.json              (runtime output; gitignored) durable probe evidence artifact
```

---

## 9. Build sequence (phases)

1. **Capability primitive** — `capabilities.py` + state machine (unit tests first).
2. **Probe runner + `verify --probes`** — `_probe_runner.py`, CLI wiring, exit codes.
3. **Harness guards** — size/rate/input/output + `HarnessConfig`; compose into server.
4. **Signature core** — `signing.py` verifier (DID resolve, `u`-multibase,
   binding, replay) + golden vector + `SignatureGate` wiring + strict/warn/open.
5. **Surface + docs** — exports, convenience kwargs, `[crypto]` extra, guide,
   reference-agent example, CHANGELOG, card golden-snapshot guard.

Each phase is independently testable and leaves `pytest tests/ -q` green.

---

## 10. Open questions / coordinated follow-ups

> Full harness-engineering principle set, the 28-item reliability checklist, and
> the iteration→pillar map live in
> [harness-engineering-principles.md](./2026-06-22-harness-engineering-principles.md).
> This spec was audited against all 13 unified principles (2026-06-22 study of
> the full course); deferred principles (Instructions, State, full observability)
> map to Pillars 3–4 and `gjallar init` scaffolding, per §3.

- **[tracked]** `gjallar-api` `verify_invocation_proof()` embedded-key hardening
  (separate task; not blocking — the SDK verifies correctly regardless).
- **Probe source resolution** for `verify --probes` on wrapped (non-`serve()`)
  agents: confirm the import strategy for `gjallar_deploy.py` shapes during
  Phase 2 (the wrap adapters already export a built agent).
- **`agentDid` self-derivation:** the agent must know its own public base URL to
  derive its DID for the binding check. Resolve from the inbound request's
  `base_url` (what the card already uses) vs. a configured `public_url`. Default
  to request `base_url`; allow `HarnessConfig(public_url=…)` override for agents
  behind path-rewriting proxies. Finalize in Phase 4.

---

## 11. Backward compatibility

- String capabilities, existing `serve()`/`build_agent()`/`GjallarAgent` calls,
  and the class API all work unchanged.
- Card output unchanged (Seam B).
- Secure defaults change *runtime behavior* (unsigned calls rejected in strict
  mode); documented in CHANGELOG with the one-line opt-out
  (`signature_mode="open"`) for anyone mid-migration. `warn` on localhost keeps
  `gjallar dev` frictionless.
