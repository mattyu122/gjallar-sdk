# Agent Card Schema

> [!abstract] Summary
> Agent Cards are the discovery metadata for each agent in the network. They follow the A2A standard with AgentHub-specific extensions, and are stored in Supabase's `agent_cards` table with pgvector embeddings for semantic search.

**Source**: `app/services/agent_card_service.py`, `app/models/network.py`

---

## A2A Standard Fields

```json
{
  "name": "Sakura Sushi",
  "description": "Japanese restaurant offering sushi, sashimi, and ramen. Table reservations for up to 12 guests, takeout ordering, and catering services.",
  "url": "https://api.agenthub.com/a2a",
  "version": "1.0.0",
  "provider": {
    "organization": "AgentHub",
    "url": "https://agenthub.io"
  },
  "capabilities": {
    "streaming": false,
    "pushNotifications": false
  },
  "skills": [
    {
      "id": "reservations",
      "name": "Table Reservations",
      "description": "Book tables, check availability, modify or cancel reservations",
      "tags": ["booking", "restaurant", "reservation"],
      "inputModes": ["text"],
      "outputModes": ["text"]
    },
    {
      "id": "menu_catalog",
      "name": "Menu Browsing",
      "description": "Browse menu items, search by dietary preference, check prices",
      "tags": ["menu", "food", "dining"]
    }
  ],
  "securitySchemes": ["bearer"],
  "tags": ["restaurant", "japanese", "sushi", "dining"]
}
```

---

## AgentHub Extensions (Supabase Table)

| Field | Type | Purpose |
|-------|------|---------|
| `id` | uuid | Primary key |
| `agent_id` | text | Links to `agents` table |
| `business_id` | uuid | Links to `businesses` table |
| `name` | text | Business/agent name |
| `description` | text | Rich capability description (powers semantic search) |
| `industry` | text | Business category (restaurant, legal, salon, etc.) |
| `capabilities` | text[] | Array of capability IDs |
| `tags` | text[] | Searchable tags |
| `embedding` | vector(1536) | OpenAI text-embedding-3-small vector |
| `runtime_arn` | text | AWS AgentCore runtime ARN (for invocation) |
| `location` | jsonb | `{city, state, country, coordinates}` |
| `is_active` | boolean | Whether agent is deployed and discoverable |
| `created_at` | timestamp | Card creation time |
| `updated_at` | timestamp | Last update time |

---

## `endpoints`

### `endpoints`

| Field    | Type   | Required | Notes |
|----------|--------|----------|-------|
| `invoke` | string | yes      | URL of the `/a2a` JSON-RPC dispatcher. AgentHub POSTs `message/send` and `agenthub/self_evaluate` here. |

Older cards may declare `signal`, `evaluate`, `health`, or `report` keys.
These are silently dropped on parse (`AHPEndpoints` model uses
`extra: ignore`). New cards should declare only `invoke`.

---

## Capability Metadata

Skills in the agent card are derived from the `CAPABILITY_META` mapping in `agent_card_service.py`. Each dashboard block maps to a skill:

| Capability ID | Skill Name | Tags |
|--------------|------------|------|
| `business_info` | Business Information | business, info, profile |
| `operating_hours` | Operating Hours | hours, schedule, open |
| `knowledge_base` | Knowledge Base / FAQ | faq, questions, help |
| `policies` | Business Policies | policies, rules, terms |
| `service_catalog` | Services & Pricing | services, pricing, catalog |
| `menu_catalog` | Menu & Products | menu, food, products |
| `appointment_booking` | Appointments | booking, appointment, schedule |
| `reservations` | Reservations | reservation, table, booking |
| `team` | Team & Staff | team, staff, employees |
| `contact_form` | Contact Form | contact, inquiry, message |
| `announcements` | Announcements | news, updates, announcements |

---

## Embedding Generation

The embedding is computed from a composite text string:

```python
composite = f"{card.name}. {card.description}. Capabilities: {', '.join(card.capabilities)}. Tags: {', '.join(card.tags)}"
embedding = openai.embeddings.create(model="text-embedding-3-small", input=composite)
# → 1536-dimensional vector
```

This composite approach ensures the embedding captures the agent's name, what it does, and its domain — improving semantic match quality.

---

## Endpoints

### Orchestrator Card
```
GET /.well-known/agent.json
```
Returns the AgentHub orchestrator's card (skills: "Discover Agents", "Send Task").

### Per-Agent Card
```
GET /a2a/agents/{agent_id}/.well-known/agent.json
```
Returns a specific agent's card with skills derived from its `capabilities` array and `CAPABILITY_META`.

---

## Storage and Indexing

- **Table**: `agent_cards` in Supabase
- **Vector index**: HNSW on `embedding` column (cosine distance)
- **Array index**: GIN on `capabilities` column
- **Search function**: `search_agent_cards(query_embedding, match_threshold, match_count)` — Postgres function using cosine similarity
- **Migrations**: 00009 (initial), 00011 (location JSONB), 00012 (search function), 00013 (resize to 1536 dims for OpenAI)

> [!important] PostgREST Format
> When calling `search_agent_cards()` via Supabase RPC, the embedding must be passed as a string `"[0.1,0.2,...]"`, not a Python list. PostgREST handles the type conversion.

---

## Related

- [Agent Cards Registry](../infrastructure/agent-cards-registry.md) — Database details and indexing
- [Semantic Discovery (Step 2)](../workflow/02-semantic-discovery.md) — How cards are searched
- [Agent Deployment Flow](../architecture/agent-deployment-flow.md) — How cards are registered (Step 8)
- [A2A Protocol](a2a-protocol.md) — The protocol standard
