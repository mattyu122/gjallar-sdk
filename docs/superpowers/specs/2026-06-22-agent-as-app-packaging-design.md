# Design Spec — Agent-as-App Packaging (Increment 1, metadata-first)

- **Date:** 2026-06-22
- **Status:** Approved (direction, via /plan-eng-review); pending spec review -> phased plan -> Seam B coordination -> build
- **Repos:** `gjallar-sdk` (primary) + `gjallar-api` (Seam B card change — coordinated)
- **Strategic frame:** runtime-agnostic. gjallar = trust + packaging + routing; the agent brain is wrapped, never built.

---

## 1. Why this exists

The product vision is "agent as app": agents that are declared, verified, priced,
discoverable, and callable like App Store apps, on a neutral network. A 2025
landscape scan (saved alongside this spec) settled the strategy:

- The agent **runtime** (reasoning loop, tools, memory, orchestration) is commodity,
  shipped at GA by Google ADK, LangGraph, CrewAI, and the OpenAI/Anthropic SDKs.
  **Do not build it.** Wrap it.
- gjallar's **defensible wedge** is verified, trust-bound invocation: proven
  capability -> priced routing -> network-signed invocation -> self-evaluation, on
  did:web identity. The two hardest links (probe runner + invocationProof verify)
  shipped in 0.14.0.
- **Conform** to A2A v1.0 + MCP, **wrap** AP2/x402 payment rails, **interoperate**
  with the MCP Registry. Divergence strands the supply we want.

This increment delivers the **authoring + publish** layer that turns a verified
agent into a listed agent-app, metadata-first (price + permissions, not yet typed
I/O), runtime-agnostic.

## 2. Non-goals (deliberately deferred)

- **Typed action input/output** (`input_schema`/`output_schema`) -> Increment 2.
  It changes every invocation's wire shape; leading with it blows up the slice.
- **Payment settlement.** `price` is declared metadata only. Mapping to AP2 mandates
  / x402 is a later increment; settlement is someone else's rail.
- **Smart capability routing** (intent -> best verified agent) -> a `gjallar-api`
  increment; depends on the verified signal being trusted at scale.
- **Any agent runtime / memory / orchestration.** Wrapped, never built.
- **Cryptographically signed attestation.** Increment 1 records the verified state;
  a signed attestation that travels with the card is a fast-follow.

## 3. Design

### 3.1 `Action` = `CapabilitySpec`, evolved (SDK-local, backward compatible)

```python
@dataclass(frozen=True)
class Price:
    per_call: str | None = None      # e.g. "$0.05"; declared metadata, NOT settled here
    currency: str = "USD"
    model: str = "per_call"          # per_call | per_outcome | free  (free = default)

@dataclass(frozen=True)
class Action:                        # superset of CapabilitySpec
    id: str
    behavior: str = ""
    probe: Probe | None = None       # verification (built 0.14.0)
    price: Price | None = None       # NEW: declared price metadata
    scopes: tuple[str, ...] = ()     # NEW: declared permissions/secrets the action needs
```

`Action` extends the rich `CapabilitySpec` dataclass (NOT the pydantic
`Capability`). **`Capability` stays the wire-clean model** (`{id, name,
description, tags}`) and is never extended with builder-local fields — Seam-B
contract #1 is a structural `model_fields` diff, and overloading it broke that
in an earlier draft (see the iteration-1 spec's corrected naming note). A plain
capability is an `Action` with no probe/price/scopes -> backward compatible.

Card emission: `price` and `scopes` ARE written into the card's capability
entries (so the network can list + price them) — that is the coordinated
`GjallarCapability` change in §3.3. `behavior`/`probe` stay registry-only and
never touch the card. An SDK test mirrors contract #1 (`Capability.model_fields`
unchanged) so the wire model cannot drift.

### 3.2 `brain=` abstraction (runtime-agnostic — the load-bearing wrap)

```python
agent = define_agent(
    name="Bella Italia",
    public_url="https://bella.fly.dev",
    actions=[book, menu, hours],
    brain=claude(api_key=...),        # BYO handler, OR:
    # brain=wrap_langgraph(graph) | wrap_adk(app) | wrap_crewai(crew) | wrap_mcp(server)
)
```

`brain` normalizes to the existing handler contract (`(message, session) -> str`).
`define_agent` is a thin alias over `build_agent` that also carries the action
registry. Existing `serve()`/`build_agent`/`GjallarAgent` are unchanged. The `wrap_*`
adapters reuse the existing `gjallar wrap` framework detection where possible.

### 3.3 The card change (Seam B — the coordinated cost)

The card advertises actions so the network can list + price them. Additive only:

```jsonc
// /.well-known/gjallar.json  (additions)
"capabilities": [ { "id": "book_reservation", "name": "...",
                    "price": { "per_call": "$0.05", "currency": "USD", "model": "per_call" },
                    "scopes": ["calendar:write"] } ]
```

- `price` + `scopes` are added to each capability entry. **`probe` is NEVER on the
  card** (builder-local; same Seam-B-safe rule as 0.14.0).
- `gjallar-api` must: accept the richer capability shape (contract check #1 —
  `Capability` fields subset of server `GjallarCapability`), store price/scopes in the
  registry, surface them in listings. This is the coordinated change.

### 3.4 `gjallar publish` (the "app review" step — mostly reuses existing rails)

```
$ gjallar verify --probes https://bella.fly.dev    # built 0.14.0
$ gjallar publish          https://bella.fly.dev    # NEW
```

`publish` flow (reuses device-code auth + the existing registration path):

1. Authenticate (existing `gjallar login` device-code token).
2. Run the probes (existing `_probe_runner`); **refuse to publish if any action is
   not PASSING** (the harness, not the developer, gates the listing).
3. POST the card + the verified probe report to the registry endpoint with a
   `verified_at` attestation (probe results + timestamp).
4. The listing shows "verified" because the network has probe evidence, not the
   developer's word.

## 4. Seam B coordination sequence (per COORDINATION.md)

1. SDK: add `price`/`scopes` to `Capability` + `Action`; emit them in `get_card()`.
2. SDK: `gjallar publish` posts card + probe report.
3. **Bump + publish the SDK** (0.15.0).
4. `gjallar-api`: extend `GjallarCapability` to accept price/scopes; store + surface;
   accept the publish attestation.
5. Re-pin the SDK in `gjallar-api`; `scripts/check_sdk_schema.py` must pass.

An SDK edit here is **not live to the backend until published and re-pinned.**

## 5. Backward compatibility

- `Capability` / `serve()` / `build_agent` / `GjallarAgent` all unchanged in behavior;
  `price`/`scopes` are optional additive fields.
- Agents that declare no price/scopes emit a byte-identical card to 0.14.0 (regression
  test: golden card snapshot for the no-price case).
- `define_agent` + `brain=` are new surface; existing entry points keep working.

## 6. Testing / verification

- Unit: `Action`/`Price` types; `Action` extends `CapabilitySpec`; card emits price/scopes only
  when set; golden card snapshot unchanged when unset (Seam B guard).
- `brain=` adapters normalize each wrap target to the handler contract.
- `publish`: probes-gate (fails closed if any action not PASSING); auth reuse; the
  posted payload shape.
- Contract: a recorded sample of the richer card validates against the (updated)
  server `GjallarCapability` once the backend side lands.

## 7. Open questions (resolve in the plan)

- **Attestation signer:** increment 1 records verified state; who signs the durable
  attestation later — the agent (did:web self-attest) or the network (after its own
  probe)? Lean network-signed for trust, agent-recorded for v1.
- **Registry endpoint:** confirm whether to extend the existing registration endpoint
  or add a `publish` endpoint in `gjallar-api`.
- **Scopes semantics:** are `scopes` advisory (declared, shown to callers) or enforced
  (the harness checks them)? Increment 1 = advisory/declared; enforcement is later.
