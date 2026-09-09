# Agent Card Schema

> [!abstract] Summary
> An Agent Card is the self-describing document that lets Gjallar (and any A2A-compatible network) discover and interact with an agent. It is published at `/.well-known/gjallar.json`, embedded for semantic discovery, and cached in Supabase. The schema is A2A-compatible with Gjallar-specific extensions on top.

**Source of truth:** `gjallar-api/app/models/gjallar.py::GjallarAgentCard`

---

## Publication URL

```
GET https://<agent-host>/.well-known/gjallar.json
```

The card fetch doubles as the canonical liveness check — see [A2A Protocol](a2a-protocol.md). There is no separate `/health` route in the protocol.

---

## Card Structure

```json
{
  "gjallar": "1.0",
  "agent_id": "sakura-sushi",
  "name": "Sakura Sushi",
  "description": "Japanese restaurant. Reservations up to 12 guests, takeout, catering.",
  "industry": "restaurant",
  "capabilities": [
    {
      "id": "reservations",
      "name": "Table Reservations",
      "description": "Book tables, check availability, modify or cancel reservations",
      "tags": ["booking", "restaurant", "reservation"]
    },
    {
      "id": "menu_catalog",
      "name": "Menu Browsing",
      "description": "Browse menu items, search by dietary preference, check prices",
      "tags": ["menu", "food", "dining"]
    }
  ],
  "endpoints": {
    "invoke": "https://sakura.example.com/a2a"
  },
  "location": {
    "city": "Tokyo",
    "country": "Japan",
    "coordinates": {"lat": 35.6762, "lng": 139.6503}
  },
  "tags": ["restaurant", "japanese", "sushi"],
  "version": "1.0.0",
  "provider": {"organization": "Sakura Sushi", "url": "https://sakura.example.com"},
  "sla": {
    "signal_timeout_ms": 3000,
    "evaluate_timeout_ms": 10000,
    "invoke_timeout_ms": 120000
  },
  "networkCredential": { "...": "W3C Verifiable Credential if the agent is in the Gjallar network" }
}
```

---

## `endpoints`

Gjallar defines exactly one endpoint URL — `invoke`. The agent receives every call as JSON-RPC 2.0 on this URL and dispatches by method:

| Method | Required? | Purpose |
|--------|-----------|---------|
| `message/send` | yes | Execute the task (A2A standard) |
| anything else | — | Return `-32601`. `gjallar verify` asserts this. |

`message/send` is the only method. Self-evaluation is not a second method: it
arrives as a `message/send` carrying `metadata.gjallar.intent="self_evaluate"`.
(The Gjallar-defined `agenthub/self_evaluate` method was removed in 0.8.0 — an
agent that still implements it is answering a method nobody calls.)

| Field | Type | Required | Notes |
|-------|------|----------|-------|
| `invoke` | string (URL) | yes | The single JSON-RPC dispatcher. Canonically `/a2a`. |

> [!note] Legacy fields silently ignored
> Older cards may declare `signal`, `evaluate`, `health`, or `report` keys. The `GjallarEndpoints` Pydantic model uses `extra: ignore`, so they parse but have no effect. New cards should declare only `invoke`. There are **no separate HTTP endpoints** for signal, evaluate, or health.

---

## `capabilities`

Each capability is a structured object (not just an ID):

| Field | Type | Required | Purpose |
|-------|------|----------|---------|
| `id` | string | yes | Stable identifier (e.g. `reservations`) |
| `name` | string | yes | Human-readable name |
| `description` | string | no | What this capability does — feeds per-capability embeddings |
| `tags` | string[] | no | Search hints |

Capabilities power three downstream signals:

1. **Card-level discovery** — concatenated into the agent's composite embedding (see below).
2. **Per-capability discovery** — each capability gets its own embedding row in `agent_capability_embeddings` (migration 00049). See `docs/infrastructure/agent-cards-registry.md` in the `gjallar-api` repo.
3. **Central signal** — Gjallar matches required capability IDs against this list during the signal phase. No HTTP call to the agent.

---

## Trust and Liveness Signals (Computed by Gjallar)

The card surface itself is small. Gjallar computes the rest server-side and stores it in `agent_trust_state` (migration 00045, extended by 00046 for tiered trust):

| Signal | What it is |
|--------|-----------|
| Card hash | A canonical hash of the card as registered, so a silent change to what you serve is visible |
| Domain verdict | Advisory: how long your domain has been registered, and whether it has MX / SPF / DMARC records |

Operators do not put either of these on their card. They are network-level
state, and neither is a score you can raise.

Trust tiers (`open` / `verified` / `audited`) and their composite-score
multipliers were **removed in 0.20.0**. There is no tier field, and no badge to
earn. What the network checks is narrow and stated in full in
[declaring capabilities + security](../guides/05-declaring-capabilities-and-security.md).

---

## Supabase Table: `agent_cards`

The card is mirrored into Supabase for fast discovery. See `docs/infrastructure/agent-cards-registry.md` in the `gjallar-api` repo for the full schema. Relevant columns:

| Column | Type | Purpose |
|--------|------|---------|
| `agent_id` | text (UNIQUE) | Stable identifier |
| `business_id` | uuid | Owner reference |
| `name` | text | Display name |
| `description` | text | Used for embedding |
| `industry` | text | Coarse filter |
| `capabilities` | text[] | Capability IDs for keyword + central-signal matching |
| `tags` | text[] | Search tags |
| `capability_embedding` | vector(1536) | OpenAI `text-embedding-3-small` |
| `endpoint_url` | text | Base URL — `/a2a` is appended for invoke |
| `protocol` | text | `gjallar` (legacy values `mcp`/`a2a` retained for back-compat) |
| `location` | jsonb | `{city, state, country, coordinates}` |
| `network_credential` | jsonb | W3C VC proving network membership |
| `is_active` | boolean | Discoverable flag |

---

## Embedding Generation

Two embedding surfaces are computed at registration and on each card update:

**1. Card-level (`agent_cards.capability_embedding`)**

```python
composite = f"{name}. {description}. Capabilities: {', '.join(cap_ids)}. Tags: {', '.join(tags)}"
embedding = openai.embeddings.create(model="text-embedding-3-small", input=composite)
# → 1536-d vector
```

**2. Per-capability (`agent_capability_embeddings`, one row per capability)**

```python
text = f"{cap.name}. {cap.description}. Tags: {', '.join(cap.tags)}"
embedding = openai.embeddings.create(model="text-embedding-3-small", input=text)
```

Both embeddings are queried during discovery and the higher of the two (with a 0.9 dilution penalty on per-cap hits) wins. See the "Per-capability matching" section of `docs/infrastructure/agent-cards-registry.md` in the `gjallar-api` repo.

---

## Network Credential

If the agent has been issued a Gjallar network membership credential (W3C Verifiable Credential, Ed25519-signed), it lives at `networkCredential` on the card. The orchestrator verifies it before invoking the agent (`AgentA2AAdapter._invoke_a2a`). A missing or invalid credential blocks invocation.

---

## Related

- [A2A Protocol](a2a-protocol.md) — Wire format on `/a2a`
- `gjallar-api` → `docs/infrastructure/agent-cards-registry.md` — pgvector storage, search RPCs (network-side)
- [Broadcast Discovery Pattern](broadcast-discovery-pattern.md) — How cards are matched

---

Last updated: 2026-05-13
