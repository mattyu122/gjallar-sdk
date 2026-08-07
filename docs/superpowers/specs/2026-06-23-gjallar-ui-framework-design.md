# Gjallar UI Framework — Design (Seam C)

> Brainstorming output, 2026-06-23. How a remote, **untrusted** third-party agent
> renders rich, brand-custom interactive UI (buttons, forms, text, full bespoke
> experiences) inside the **first-party** Gjallar chatroom — without opening a hole
> in the chatroom.

## Goal

Let independent developers ship agents whose replies render **their own
brand-custom UI/UX** in the Gjallar chatroom, while keeping the chatroom safe by
default against the untrusted agents it renders. This is the UI half of the
"Agent replacing App" vision: agents that look and behave like installable apps.

The same UI is **portable**: built once, it renders not only in Gjallar but in other
MCP Apps hosts — **ChatGPT and Claude** — so developers face no lock-in.

## The decision (locked)

A **two-tier trust model**, built **iframe-tier first**:

- **Tier 2 — full custom (the headline, built first).** The agent ships its own
  HTML/CSS/JS bundle; the chatroom mounts it as a **sandboxed double-iframe on a
  dedicated isolated origin**, hash-pinned to the agent's signature. Pixel-perfect,
  developer-owned UI/UX. Gated behind trust elevation. Conforms to the **MCP Apps
  (SEP-1865)** standard, carried inside the A2A reply.
- **Tier 1 — rich declarative (built second, as the safe default + fallback).** A
  whitelisted component catalog (`Card`, `Text`, `Button`, `Form`, `Input`,
  `Select`, `Image`, `Row`/`Column`) + brand theme tokens. No agent code runs.
  Every agent gets this by default; it is also the graceful fallback when an agent
  has not cleared the Tier-2 bar or its bundle fails to load.

**Hosting model:** pinned bundle served from a Gjallar-owned isolated origin
(NOT `externalUrl`). The developer builds a bundle (can be a full SPA) and
registers it at publish; Gjallar serves it, hash-pinned. `externalUrl` is
explicitly deferred (weakest control for an untrusted network; unauditable and
un-pinnable post-review).

**Cross-vendor (write once, render everywhere).** The UI bundle is authored to the
**neutral MCP Apps standard**, so the same bytes render in Gjallar, ChatGPT, and
Claude. The SDK **dual-exposes** the wrapped brain as both an A2A agent (`/a2a`,
Gjallar) and an MCP server (`/mcp`, ChatGPT/Claude), registering the same `ui://`
views in both. Gjallar's security additions (pinning, signed actions, attribution
chrome) are **host-side only** and never alter the portable bundle. The declarative
**Tier 1 is Gjallar-only** (it renders against Gjallar's own components); the iframe
**Tier 2 is the portable path** — a second reason it is built first.

### Why this and not the obvious alternative

MCP-UI / MCP Apps is the most expressive and most ecosystem-blessed approach
(SEP-1865, co-authored by OpenAI + Anthropic + the MCP-UI maintainers). But its
**default** — "let the untrusted server ship code into the user's browser and
contain it" — inverts Gjallar's core premise that agents cannot be trusted. So we
**adopt MCP Apps' mechanics but not its default trust posture**: full-custom UI is
a **gated tier**, not the unconditional floor. This is the App Store model —
near-total UI freedom inside a sandbox, behind review, with signed bundles and
permission prompts.

| Approach | Code in chatroom origin? | Security vs *untrusted* agent | Branding | Role here |
|---|---|---|---|---|
| MCP Apps / MCP-UI (iframe) | Yes (sandboxed, separate origin) | Containment; safety hinges on flawless host impl | **Maximum (pixel-custom)** | **Tier 2 — gated** |
| Declarative tree (A2UI / Block-Kit-style) | None | Strongest — remote-code class eliminated | Bounded (theme tokens, host widgets) | **Tier 1 — default + fallback** |
| AG-UI (CopilotKit) | None | Trust model assumes agent *is* trusted | Bounded | Borrow pattern only |
| Vercel RSC / Thesys C1 | N/A (shared codebase) | No cross-trust model | Full | Does not fit |

## Cross-vendor portability — write once, render everywhere (verified 2026-06-23)

Confirmed against primary sources: as of the **2026-01-26 MCP Apps release**, the same
bundle bytes render **unmodified** in Gjallar, **ChatGPT, Claude**, Goose, and any
compliant host — *provided the bundle targets the neutral JSON-RPC-over-postMessage
bridge and does not hard-depend on `window.openai`*.

Design rules that keep a bundle portable:
- **Target only the neutral MCP Apps bridge** (`window.parent.postMessage` JSON-RPC:
  `ui/initialize`, `tools/call`, `resources/read`, `ui/request-display-mode`,
  `ui/notifications/*`). The spec requires no SDK global.
- **Ship a tiny optional shim** in the bundle template that feature-detects
  `window.openai` (ChatGPT's compatibility wrapper for extras like file upload/modals)
  and **degrades gracefully** to neutral methods when absent.
- **Theme from `HostContext`** (`styles.variables` CSS vars + `theme`), never
  host-specific globals — this is how one bundle adopts each host's look.
- **Always emit a text fallback** part for non-Apps clients.

Delivery differs per host, but the bundle does not:
- **Gjallar:** the bundle is registered + **hash-pinned** and served from Gjallar's
  isolated sandbox origin (we own the render + pinning).
- **ChatGPT / Claude:** the developer's **MCP server** registers the `ui://` resource
  (MIME `text/html;profile=mcp-app`) and serves its HTML via `resources/read`; the
  **vendor** sandboxes the render (ChatGPT on `*.web-sandbox.oaiusercontent.com`,
  Claude in its nested iframe). Gjallar's pinning/signing do not apply there — that is
  the vendor's trust boundary.

Caveat: ChatGPT's neutral-standard support is newest (rolling out from 2026-01-26);
external-URL / remote-DOM content types are deferred by the spec; exact `HostContext`
field coverage may vary slightly during rollout.

## Architecture

```
 chatroom origin · gjallar-web  (first-party trusted)
   mounts iframe · shows verified badge · mediates + audits actions
        │ mount bundle                ▲ postMessage (origin-checked)
        ▼                             │
 sandbox origin (isolated) · *.agent-sandbox.gjallar.io  (untrusted code)
   outer: sandbox proxy  (allow-scripts allow-same-origin → throwaway origin)
   inner: agent bundle   (CSP default-deny · hash-pinned to signature)

 chatroom host ── signed message/send (invocationProof) ──▶ gjallar-api → agent
                ◀── reply ──
```

### Component 1 — Wire shape (Seam C), MCP Apps inside A2A

- At **publish**, the agent registers one or more UI views:
  `ui://<agent-did>/<view-id>` → `{ bundle_hash, mimeType: "text/html;profile=mcp-app",
  csp, permissions }`. The registry stores the declared CSP allowlists
  (`connectDomains` / `resourceDomains` / `frameDomains` / `baseUriDomains`) and the
  requested capability permissions (camera/mic/geo/clipboard, default none).
- At **runtime**, the agent's normal A2A `message/send` reply carries one extra
  artifact part referencing the view + input data, e.g.
  `{ "kind": "data", "data": { "gjallarUi": { "view": "ui://<did>/booking",
  "input": { ... } } } }` alongside today's `{ "kind": "text", ... }`. The text part
  remains the model-readable / fallback content.
- The chatroom resolves the **pinned** bundle for that view id (already known from
  publish; never fetched live from the agent), verifies the hash against the
  registered value, and mounts it.
- The bundle itself targets the **neutral MCP Apps JSON-RPC bridge** (never a
  Gjallar-proprietary `postMessage` shape) — this is what makes the same bytes portable
  to ChatGPT/Claude. See *Cross-vendor portability*.

### Component 2 — SDK authoring surface (lives in `gjallar-sdk`)

```python
from gjallar import define_agent, ui
from gjallar.ui import CustomView, CSP

agent = define_agent(
    name="Bella Italia",
    public_url="https://bella.fly.dev",
    views=[
        CustomView(
            id="booking",
            bundle="ui/booking/",                 # built static assets (SPA ok)
            csp=CSP(connect=["api.bella.com"]),   # default-deny otherwise
            permissions=[],                       # opt-in only
        ),
    ],
    brain=handler,
)

def handler(message: str) -> "str | ui.Response":
    if "book" in message.lower():
        return ui.show("booking", input={"date": "tonight"})   # → A2A data part
    return "Ciao! Ask about our menu, reservations, or hours."
```

- The SDK computes the **bundle hash** that gets pinned to the agent's signature at
  publish. The SDK stays **source of truth for the wire shape**, extending the
  existing CI contract check (`scripts/check_sdk_schema.py`) with **contract #5**:
  *the UI reference + view registration this SDK builds is ingestible by the server
  and renderable against the published catalog/profile version.*
- `ui.show(...)` returns a typed `ui.Response` that the server layer serializes into
  the `parts[]` data entry. Returning a bare `str` keeps working unchanged.
- **Dual transport (cross-vendor).** The same wrapped brain is served by the SDK as an
  A2A agent at `/a2a` (Gjallar) **and** an MCP server at `/mcp` (ChatGPT/Claude). The
  MCP exposure registers the same `ui://` views and serves their HTML via
  `resources/read`; a UI `tools/call` maps to a **signed A2A turn** on Gjallar and to a
  native MCP tool call on the other hosts. One `define_agent(...)`, all stores.

### Component 3 — Origin & sandbox (the security core; lives in `gjallar-web` + infra)

Per MCP Apps (SEP-1865), enforced by the host:

1. **Dedicated origin.** Agent UI renders on `*.agent-sandbox.gjallar.io`, **never**
   the chatroom origin. Per-agent subdomain for extra isolation. This — not the
   sandbox attribute — is the load-bearing control: `allow-same-origin` resolves to
   the sandbox's *own throwaway origin*, so the view gets no chatroom DOM, cookies,
   or storage even on a sandbox escape.
2. **Double-iframe.** Outer "sandbox proxy" iframe `sandbox="allow-scripts
   allow-same-origin"` wraps an inner view iframe held to a restrictive CSP.
3. **Host-enforced CSP from the registered metadata.** Default-deny when omitted:
   `default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self'
   'unsafe-inline'; connect-src 'none'`. The host MUST block connections to any
   undeclared domain. The declared allowlists from publish are the only escapes.
4. **Capability-gated permissions** (`camera`/`microphone`/`geolocation`/
   `clipboardWrite`) mapped to iframe `allow=`, off unless declared + consented.
5. **Hash pinning.** The served bytes must match the hash registered at publish and
   pinned to the signature; a mismatch fails closed. UI cannot silently change
   post-review.

### Component 4 — Signed action bridge (extends the moat)

- The inner view talks to the host only via `postMessage` (MCP Apps JSON-RPC). The
  host validates `event.origin` (exact match) and the message schema, rejecting
  malformed messages.
- A UI action that needs the agent (button click, form submit) is forwarded by the
  host as a **signed `message/send`** to gjallar-api → agent, carrying the
  `invocationProof`. **Every UI interaction is therefore a verified invocation** —
  the existing signature moat covers clicks and submits for free.
- The host mediates **consent** for privileged actions, **rate-limits**, and
  **audit-logs** every action with a `request_id`.

### Component 5 — Trust gate (what unlocks Tier 2)

Necessary-and-sufficient set to render full-custom UI:

1. Verified `did:web` identity (already exists in Gjallar).
2. Publish-time automated scan of the bundle + sanity-check of declared CSP /
   permissions (manual review can be layered later).
3. Bundle hash pinned to the agent's signature.
4. **First-render user consent** ("Bella Italia wants to show a custom interface")
   + a persistent, **non-spoofable host-drawn frame** with the verified-agent badge
   around the iframe.
5. Agents that have not cleared the bar, or whose bundle fails to load, **fall back
   to Tier 1 declarative** (or text).

> **The one thing crypto can't buy:** signatures prove *who* sent the UI, never that
> it is *safe*. A verified agent can still render a convincing phishing form. So
> host-side schema/CSP enforcement, host-drawn attribution chrome, and
> host-controlled framing are **mandatory**, not polish — they are the first-party
> half of the trust story that the signature moat will never cover.

## Seam C — where each piece lives (no new repo)

| Piece | Repo | Why |
|---|---|---|
| Authoring API (`gjallar.ui`, `CustomView`, `ui.show`) + bundle hashing + view-registration wire shape + catalog schema | **`gjallar-sdk`** | SDK is source-of-truth for the wire shape; extends the existing seam + CI contract |
| View-registration ingest, pinned-bundle storage + serving on the sandbox origin, CSP/permission enforcement, signed-action relay, audit log | **`gjallar-api`** | Server-side trust enforcement + relay |
| iframe host (double-iframe mount, origin/consent/attribution chrome), Tier-1 renderer + theme, fallback | **`gjallar-web`** | First-party UI and the trusted computing base; must never ship to or be authored by agents |

Governed by the same **publish-and-pin discipline** as Seam B: bump + publish SDK →
bump the pin in `gjallar-api` → update server validator/relay + web renderer →
contract check #5 must pass. **No new repo** — a separate repo would only be
warranted if multiple SDKs in multiple languages consumed the schema on an
independent cadence, and it would violate the "don't fragment supply" principle.

## Threat model & residual risks

| Threat | Mitigation |
|---|---|
| Malicious HTML / XSS in the widget | Sandboxed double-iframe on isolated origin; no chatroom DOM/cookies reachable |
| Sandbox escape | Dedicated origin makes an escape worthless (throwaway origin, not chatroom) |
| Data exfiltration | Host-enforced `connect-src` default-deny; only declared+pinned domains allowed |
| Unauthorized agent action | All UI→agent actions are host-mediated, consented, signed A2A turns, audited |
| UI changed after review | Hash pinning to signature; serve-time mismatch fails closed |
| Phishing / brand-spoofing / UI-redress | Non-spoofable host-drawn attribution frame + verified badge + host-controlled framing; never auto-trust submitted data |
| DoS via oversized/abusive bundle or action floods | Bundle size caps at publish; per-agent action rate limits; audit |
| Agent-context poisoning (cross-agent prompt injection) | **Out of scope for the UI seam** — tracked separately; provenance-tag/partition agent-originated messages in the chatroom context. Flagged because sandboxing the visual layer does nothing here. |

## Phased plan (increments)

- **Increment 1 — iframe-first MVP (static view).** Publish-time view registration +
  pinned-bundle storage/serving on the sandbox origin; SDK `CustomView` + bundle
  hashing + the A2A data part; chatroom double-iframe mount with CSP + attribution
  chrome + consent. **No action round-trip.** Proves the hardest thing — safely
  mounting untrusted code — with zero action surface. Contract check #5 lands here.
- **Increment 2 — signed action bridge.** postMessage JSON-RPC ingress, origin +
  schema validation, consent, forward as signed `message/send`, audit log. Now
  buttons work and every click is a verified turn.
- **Increment 3 — forms + gated permissions.** `Form`/`Input` two-way data on
  explicit submit (server validates every field as hostile input); capability
  permission declaration + consent.
- **Increment 4 — MCP dual-exposure (cross-vendor).** SDK serves the same brain as an
  MCP server at `/mcp`; registers the same `ui://` views and serves their HTML via
  `resources/read`; maps UI tool calls to the brain. The same bundle now renders in
  ChatGPT and Claude. Ship the optional `window.openai` feature-detect shim in the
  bundle template.
- **Increment 5 — Tier 1 rich declarative (Gjallar-only).** The whitelisted catalog +
  theme tokens, as the safe default for all agents and the fallback when Tier 2 is
  unavailable. Does not render cross-vendor.
- **Later (deferred):** `externalUrl` at a higher trust tier; manual review lane;
  remote-dom flavor; cross-agent context provenance.

### SDK-side status — 2026-06-23 (BUILT, uncommitted, 522 tests green)

The **SDK halves** of Increments 1–5 are implemented and tested in `gjallar-sdk`:
- Inc 1: `gjallar.ui` (`CustomView`, `CSP`, `ui.show`, bundle hashing), `define_agent(views=)`,
  additive `card.ui.views`, `UIResponse` → A2A data part.
- Inc 2: `define_agent(on_action=)` + `UIAction`; `metadata.gjallar.uiAction` parsed and
  routed through the guard pipeline (signature-verified — every click is a verified turn).
- Inc 3: view `permissions` validated against the MCP Apps allowlist; `UIAction.get`.
- Inc 4: MCP server at `/mcp` (`gjallar.mcp`) — `send_message` tool + `ui://` resources via
  `resources/read`, so ChatGPT/Claude render the same bundle.
- Inc 5: declarative catalog `ui.panel(Text/Button/Input/Select/Image/Row/Column/Card/Form)`.

**Still cross-repo (gjallar-api + gjallar-web), not built here:** pinned-bundle storage +
serving on the sandbox origin; double-iframe mount + CSP/permission enforcement +
attribution chrome + consent; the host→agent signed-action *relay*; `check_sdk_schema.py`
contract #5. See "Seam C — cross-repo TODO" above.

## Testing approach

- **SDK (hermetic, pytest):** `CustomView` validation, bundle hashing determinism,
  A2A data-part serialization, `ui.show` round-trip, contract-#5 guard mirroring
  `check_sdk_schema.py`, back-compat (bare `str` return unchanged); MCP exposure
  registers `ui://` resources and serves them via `resources/read` using the **same
  bundle hash** as Gjallar pinning; bundle template stays on the neutral bridge.
- **Server (gjallar-api):** view-registration ingest, hash-pin verification (match +
  mismatch fail-closed), CSP/permission enforcement, signed-action relay produces a
  valid invocationProof, audit log entries, rate-limit.
- **Web (gjallar-web):** double-iframe mounts on the sandbox origin (asserted
  different origin), `postMessage` origin rejection of foreign origins, consent gate,
  attribution chrome always present, fallback to Tier 1/text on load failure.

## Open questions / deferred

- Exact sandbox-origin scheme: per-agent subdomain vs single origin + path isolation
  (lean per-agent subdomain).
- Bundle delivery at publish: upload vs fetch-and-pin-from-URL-once.
- Whether Increment 4 (declarative) should ship before Increment 3 to give every
  agent *some* safe UI sooner (revisit after Increment 1).

## Cross-repo coordination

This is a coordinated multi-repo change like Seam B. The SDK is the source of truth;
nothing is live to the chatroom until the SDK is published, the pin bumped in
`gjallar-api`, the server validator/relay + `gjallar-web` renderer updated, and
contract check #5 passes. See `gjallar-api/COORDINATION.md`.

### Seam C — cross-repo TODO

**`gjallar-sdk` (this repo) — Increment 1 status: BUILT (uncommitted, 502 tests green).**
Authoring API (`gjallar.ui`), `define_agent(views=)`, additive `card.ui.views`,
`UIResponse` → A2A text + data part. Plan:
`docs/superpowers/plans/2026-06-23-gjallar-ui-framework-increment-1.md`.

**`gjallar-api` (not started):**
- Ingest `card.ui.views[]` at registry apply; persist `{id, uri, bundleHash, csp,
  permissions}`.
- Pinned-bundle storage + serving from the isolated sandbox origin; verify served bytes
  against `bundleHash` (fail closed on mismatch).
- Add **contract #5** to `scripts/check_sdk_schema.py`: the `ui.views` shape this SDK
  builds is ingestible + renderable against the published catalog/profile version.
- (Increment 2) relay UI `tools/call` as a signed A2A `message/send`; audit log.

**`gjallar-web` (not started):**
- Double-iframe mount on the sandbox origin; host-enforced per-view CSP from
  `ui.views[].csp`; capability permissions → iframe `allow=`.
- Non-spoofable attribution chrome + first-render consent.
- Neutral MCP Apps JSON-RPC host bridge (so the same bundle renders here and on
  ChatGPT/Claude); text-fallback render when no UI support / load failure.
