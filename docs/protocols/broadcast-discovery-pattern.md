# Broadcast Discovery Pattern

> [!abstract] Summary
> AgentHub uses a two-phase discovery pattern: **semantic narrowing** (fast, imprecise) followed by **behavioral validation** (slow, accurate). This avoids both false positives (wrong agent) and false negatives (missing the right agent).

---

## Two Phases

```
Phase 1: Semantic Narrowing          Phase 2: Behavioral Validation
(pgvector cosine similarity)         (agent self-evaluation via ask_agent)

  "book a table for dinner"          "Can you handle: book a table for dinner?"
         │                                    │
    ┌────▼────┐                        ┌──────▼──────┐
    │ Embed   │                        │ Ask each    │
    │ query   │                        │ candidate   │
    └────┬────┘                        │ to self-    │
         │                             │ evaluate    │
    ┌────▼──────────┐                  └──────┬──────┘
    │ Search        │                         │
    │ agent_cards   │                  ┌──────▼──────┐
    │ (threshold    │                  │ Filter by   │
    │  0.15)        │                  │ confidence  │
    └────┬──────────┘                  │ (> 0.1)     │
         │                             └──────┬──────┘
    Max 5 candidates                          │
                                        Ranked by composite score
```

---

## Phase 1 — Semantic Narrowing

**Source**: `app/services/agent_card_service.py`

Uses pgvector cosine similarity to find agents whose capability descriptions match the query:

- **Embedding model**: OpenAI text-embedding-3-small (1536 dims)
- **Threshold**: 0.15 (intentionally low to avoid missing candidates)
- **Max candidates**: 5
- **Index**: HNSW for fast approximate nearest neighbor

### Why 0.15 Is So Low

OpenAI embedding cosine similarities for business-domain queries tend to be moderate:
- Strong match: 0.5+ (e.g., "sushi restaurant" → Sakura Sushi: **0.569**)
- Moderate match: 0.2-0.5 (e.g., "lawyer for contracts" → Chen Law: **0.356**)
- Weak but valid: 0.15-0.3 (e.g., "book dinner" → Sakura Sushi: **0.245**)

Setting the threshold at 0.15 ensures we don't miss valid candidates. Phase 2 handles precision.

---

## Phase 2 — Behavioral Validation (Broadcast)

**Source**: `app/services/broadcast_service.py`

Each candidate agent is asked to self-evaluate via its `ask_agent` MCP tool:

- **Parallelism**: ThreadPoolExecutor with max 5 workers
- **Timeout**: 10 seconds
- **Prompt**: Structured self-assessment returning confidence, reasoning, capabilities

### When Phase 2 Triggers

| Scenario | Phase 2? | Reason |
|----------|----------|--------|
| Top similarity ≥ 0.7 | **No** | High confidence — direct invoke |
| Single candidate | **No** | Only one option — no need to compare |
| Multiple candidates, top < 0.7 | **Yes** | Need to differentiate moderate matches |
| Zero candidates | **No** | Nothing to broadcast to |

---

## Why Two Phases?

| Phase | Speed | Precision | Purpose |
|-------|-------|-----------|---------|
| **Semantic narrowing** | Fast (~50ms) | Low-moderate | Eliminate obviously irrelevant agents |
| **Behavioral validation** | Slow (~3-8s) | High | Confirm actual capability fit |

Using only Phase 1 would route to the wrong agent when multiple agents have similar descriptions. Using only Phase 2 would be too slow (can't ask every agent in the network to self-evaluate).

The two-phase approach gives us the best of both worlds: fast pruning followed by accurate selection.

---

## End-to-End Flow

```
Query: "I need a lawyer to review a contract"

Phase 1 (50ms):
  → Embed query
  → pgvector search returns:
    1. Chen Law (0.356)
    2. Mario's Barbershop (0.18)
    3. Sakura Sushi (0.16)

Phase 2 (triggered: top < 0.7, multiple candidates):
  → Broadcast to all 3:
    1. Chen Law: confidence 0.92 ("contract review is my specialty")
    2. Mario's Barbershop: confidence 0.02 ("I'm a barber, not a lawyer")
    3. Sakura Sushi: confidence 0.01 ("I serve sushi, not legal advice")

  → Filter (> 0.1): Chen Law only
  → Composite score: 0.92 * 0.5 + 0.356 * 0.3 + speed * 0.2 = 0.67+

Result: Route to Chen Law (correct!)
```

Without Phase 2, the orchestrator would have had to choose between three moderate-similarity agents with no way to differentiate.

---

## Related

- [Semantic Discovery (Step 2)](../workflow/02-semantic-discovery.md) — Phase 1 details
- [Broadcast Self-Evaluation (Step 4)](../workflow/04-broadcast-self-evaluation.md) — Phase 2 details
- [Routing Decision (Step 3)](../workflow/03-routing-decision.md) — When to skip Phase 2
- [Broadcast Self-Evaluate Network](../architecture/broadcast-self-evaluate-network.md) — Architecture deep dive
