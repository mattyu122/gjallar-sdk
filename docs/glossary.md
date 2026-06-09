# Gjallar Glossary

One-page definitions for the jargon you'll hit in the rest of the docs.
If a term isn't here, it's either standard CS or genuinely missing — open
an issue.

*Last updated: 2026-05-14 · Last code-verified against `gjallar-api/`: 2026-05-13*

---

## Protocols and transport

**A2A** — Agent-to-Agent protocol. JSON-RPC 2.0 over HTTP. Google's open standard. Gjallar uses it as the wire format for both customer→orchestrator and orchestrator→agent invocations. See [`protocols/a2a-protocol.md`](protocols/a2a-protocol.md).

**Gjallar** — Gjallar Protocol. The orchestration *layer* (discover → signal → evaluate → select → invoke) that sits on top of A2A. Not a separate wire protocol — it dispatches over the same `/a2a` endpoint via JSON-RPC method names (`message/send`, `agenthub/self_evaluate`).

**MCP** — Model Context Protocol. Anthropic's standard for an agent's *internal* tool calls. Agents use MCP inside their own process to access their own data; the Gjallar network never sees MCP traffic. See [`protocols/mcp-vs-a2a-comparison.md`](protocols/mcp-vs-a2a-comparison.md).

**Agent card** — Public-facing metadata document at `/.well-known/gjallar.json` on every agent. Declares name, description, industry, capabilities, endpoints, version. The network registers each card in `agent_cards` with a 1536-dim embedding for semantic search. See [`protocols/agent-card-schema.md`](protocols/agent-card-schema.md).

---

## Discovery funnel

**Signal phase** — Pre-filter that decides whether a candidate agent *plausibly* handles a query. Computed **centrally inside Gjallar** in pure Python (no HTTP to the agent) from `card.capabilities` + `INDUSTRY_KEYWORDS` + `CAPABILITY_KEYWORDS`. Sub-millisecond, deterministic. See [`workflow/04-broadcast-self-evaluation.md`](workflow/04-broadcast-self-evaluation.md).

**Evaluate phase** — Behavioral confirmation. Gjallar POSTs `agenthub/self_evaluate` to the agent's `/a2a` endpoint and the agent's own LLM self-assesses (returns confidence + reasoning + capabilities matched). 20s per-agent timeout. Only runs when signal can't decide on its own.

**Fast path** — Signal-only winner. When the top signal-confidence ≥ 0.80 AND the gap to second place ≥ 0.15, the funnel skips evaluate and returns immediately. Zero LLM cost. See `broadcast.py:run_funnel` lines 232–261.

**Anti-bragging** — 5-layer defense against agents inflating their evaluate confidence to get selected. Combines calibration factor (success rate / claimed confidence), max premium cap, Brier score in reputation, confidence ceiling, and probation-level weight redistribution. See [`workflow/05-scoring-and-selection.md`](workflow/05-scoring-and-selection.md).

**Composite score** — Final ranking after evaluate + anti-bragging. Weighted blend: `effective_confidence × 0.25 + similarity × 0.25 + capability × 0.20 + reputation × 0.15 + speed × 0.10 + signal × 0.05`. Trust-tier multiplier (1.00 / 1.05 / 1.10 for Open / Verified / Audited) is the final step.

**Per-capability embedding** — Each declared capability gets its own 1536-dim vector row in `agent_capability_embeddings` (migration 00049). Multi-capability agents are scored as `max(agent_sim, max(per_cap_sim) × 0.9)` so a strong single-capability hit beats a diluted agent-level match. See [`workflow/02b-per-capability-matching.md`](workflow/02b-per-capability-matching.md).

---

## Routing

**Orchestrator** — The Claude Sonnet 4.6 ReAct agent that sits at the front of the network. Sees user message, picks tools (`find_agents`, `ask_agent`, etc.), loops until it has an answer. See [`workflow/03-routing-decision.md`](workflow/03-routing-decision.md).

**Discovery mode** — Orchestrator's full ReAct loop, used when no agent is locked in for the conversation. The orchestrator decides which tools to call.

**Direct mode** — Bypass the orchestrator LLM. When the previous turn locked in an agent (via `NetworkTaskRequest.pinned_agent_id`), the next user message goes straight to that agent over A2A. Saves an LLM hop. See `OrchestratorDirectMixin.handle_direct` in `orchestrator_direct.py` (extracted from `orchestrator.py` 2026-05-20 as part of a file-size refactor — `OrchestratorAgent` inherits the mixin, so the call site `orch.handle_direct(...)` still works).

**Unified Routing Layer (URL)** — New code-side router under `gjallar-api/app/services/pipeline/routing/`. Composes 4 evaluators (similarity, trust, user-context, density) and a 13-clause decision table to pick the right funnel depth automatically. Runs in **shadow mode** today — every `find_agents` call also fires `RoutingLayer.route()` for telemetry, but the LLM still uses legacy paths. Phase 4 will swap to inline dispatch. See [`workflow/03c-unified-routing-layer.md`](workflow/03c-unified-routing-layer.md) and [`design/specs/2026-05-12-unified-routing-layer-design.md`](design/specs/2026-05-12-unified-routing-layer-design.md).

**Decompose** — Split a complex multi-domain query into N subtasks via Claude Haiku, run discovery per subtask, execute waves with topological dependency resolution, synthesize results. See [`workflow/07-multi-agent-composition.md`](workflow/07-multi-agent-composition.md).

**Capability gap** — A recorded event where a user query had no agent to satisfy it. Persisted to `capability_gaps` (migration 00040) for operator-side recruitment prioritization.

**Soft match** — Fallback when pgvector similarity is below the strong-match floor (`MIN_PRESENTABLE_SIMILARITY=0.45`) but above the floor for surfacing. Returns `strategy="semantic_search_soft"` so the LLM presents as best-effort suggestion ("closest I could find") rather than empty.

---

## Trust layer

**Tier** — Operator commitment level for an agent. Three values: `open` (default, no extra commitments), `verified` (RDAP age + DNS hygiene + DNS key proof), `audited` (third-party attestation). Live dashboard at `/trust`. See [`design/specs/2026-05-08-tiered-trust-design.md`](design/specs/2026-05-08-tiered-trust-design.md).

**Drift** — Change in an agent's published card between fetches. Detected by a 6-hour cron (`gjallar-api/scripts/audit_card_drift.py`) that re-fetches `/.well-known/gjallar.json`, RFC 8785-canonicalizes it, and compares hashes. Values: `none` / `cosmetic` (description-only) / `significant` (structural) / `unverifiable` (fetch failed).

**Domain verdict** — Composite trust signal for an agent's domain. RDAP age + DNS hygiene (MX / SPF / DMARC presence). Values: `trusted` / `unknown` / `suspicious`. Advisory — never auto-rejects, but pushes registration to `needs_fixes` status.

**Brier score** — Calibration metric for an agent's evaluate-confidence claims. `mean((claimed_confidence - actual_outcome)²)`. Lower is better. Folded into the reputation score used in composite ranking.

**Reputation** — Score in [0, 1] derived from agent_task_reports (success rate, Brier, anti-bragging profile, temporal decay). Plugs into composite scoring at 0.15 weight.

---

## Infrastructure

**pgvector** — PostgreSQL extension for vector similarity search. Gjallar uses it with HNSW indexes on 1536-dim OpenAI `text-embedding-3-small` vectors. Two index targets today: `agent_cards.capability_embedding` (agent-level) and `agent_capability_embeddings.embedding` (per-capability).

**RLS** — PostgreSQL Row-Level Security. Gjallar uses it as the multi-tenancy boundary: `owner_id = auth.uid()` on `businesses`, business_id membership on child tables.

**SSE** — Server-Sent Events. Gjallar streams the orchestrator's pipeline progress (`tool_use`, `broadcast_signal_done`, `agent_response_chunk`, etc.) over SSE so the frontend renders real-time status.

**Shadow mode** — Running new code alongside existing code, recording telemetry but not changing user-visible behavior. The Unified Routing Layer is in shadow mode today.

---

## Repo terms

**Workflow step Nb / Nc** — Workflow files like `02b-per-capability-matching.md` and `03c-unified-routing-layer.md` are sub-steps of the parent number, added when a new concern doesn't fit cleanly into one of the 8 numbered steps. They're real, active concepts — not drafts.

**Migration NNNNN** — SQL migration file at `gjallar-api/migrations/NNNNN_description.sql`. Currently at 00052. 00047 and 00048 are intentionally reserved for v2 work that hasn't shipped yet.

**Superpowers** — Historical name for `docs/design/` (renamed 2026-05-13). If you see external references to `docs/superpowers/specs/...`, they mean `docs/design/specs/...`.
