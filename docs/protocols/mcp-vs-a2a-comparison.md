# MCP vs A2A Comparison

> [!abstract] Summary
> MCP (Model Context Protocol) and A2A (Agent-to-Agent Protocol) sit at different layers of the AgentHub stack. A2A is the **public** protocol for agent-to-agent communication across the network. MCP is each agent's **private** tool-calling protocol — it lives entirely inside the agent and is never exposed to other agents or to AgentHub. Both happen to use JSON-RPC 2.0, but they solve different problems.

---

## Quick Comparison

| Aspect | MCP | A2A |
|--------|-----|-----|
| **Full name** | Model Context Protocol | Agent-to-Agent Protocol |
| **Purpose** | Agent calls a tool | Agent talks to another agent |
| **Direction** | One-way (agent → tool) | Two-way (agent ↔ agent) |
| **Intelligence** | Tool is dumb — executes a function | Both sides reason (LLMs) |
| **Scope** | Private — inside one agent | Public — across the network |
| **Discovery** | `tools/list` (enumerate tools inside an agent) | Agent Card at `/.well-known/agenthub.json` |
| **State** | `Mcp-Session-Id` header | `contextId` / `taskId` in messages |
| **Transport** | HTTP or stdio + JSON-RPC 2.0 | HTTP + JSON-RPC 2.0 |
| **Visibility in AgentHub** | Never seen by other agents | The only network-level protocol |

---

## Where Each Layer Lives

```
                            ┌─────────────────────────────────┐
                            │  Requester (human or external AI) │
                            └──────────────┬───────────────────┘
                                           │ A2A on /a2a
                                           │ message/send
                                           ▼
                            ┌─────────────────────────────────┐
                            │   AgentHub Orchestrator         │
                            │   discover → signal → evaluate  │
                            └──────────────┬──────────────────┘
                                           │ A2A on /a2a
                                           │ message/send to winner
                                           ▼
                            ┌─────────────────────────────────┐
                            │   Agent (Google ADK / etc.)     │
                            │ ─────────────────────────────── │
                            │   LLM ──┐                       │
                            │         │ MCP (inside agent)    │
                            │         ▼                       │
                            │   tool: get_hours()             │
                            │   tool: book_table()            │
                            │   tool: search_faq()            │
                            └─────────────────────────────────┘
```

### Layer 1 — Requester ↔ AgentHub (A2A)

External AIs (Claude, ChatGPT, etc.) or AgentHub's own chat UI send `message/send` over JSON-RPC 2.0. Standard A2A — any conformant client works.

### Layer 2 — AgentHub ↔ Agent (A2A)

The orchestrator POSTs the winning agent's `/a2a` endpoint with `message/send` (A2A standard) or `agenthub/self_evaluate` (AgentHub-defined method on the same endpoint). AgentHub-specific data rides under `params.metadata.agenthub` so the agent stays A2A-spec-conformant.

### Layer 3 — Inside the Agent (MCP)

The agent's own LLM calls its own tools via MCP. These tools are **never** exposed to AgentHub or to other agents. Tool selection is the agent's own concern.

---

## Why Both Protocols Exist

### Different problems

**MCP solves:** "How does an LLM call a function?"
- List tools → pick one → call with args → get result.
- The tool doesn't reason; it executes.

**A2A solves:** "How does one agent talk to another agent?"
- Discover capabilities → send a task → get an intelligent response.
- Both sides reason about the interaction.

### The boundary

AgentHub's invariant: **only A2A crosses the network**. An agent's MCP server is its own internal plumbing — its existence, its tool list, its session state — none of it is visible to AgentHub. This is why an agent can use any MCP toolchain, any framework, any language. The only protocol the network sees is A2A.

---

## When to Use Which

| Scenario | Protocol | Where it happens |
|----------|----------|------------------|
| External AI → AgentHub | A2A | `POST /a2a` to AgentHub's orchestrator card |
| AgentHub → agent (invoke) | A2A `message/send` | `POST {agent}/a2a` |
| AgentHub → agent (self-evaluate) | A2A `agenthub/self_evaluate` | Same `/a2a` endpoint, different JSON-RPC method |
| Agent → its own tools | MCP | Inside the agent runtime, never on the network |
| Agent → another agent (future) | A2A | Direct `/a2a` POST, no orchestrator |

> [!note] Agent-to-agent direct calls
> The last row is supported by the protocol (A2A is symmetric — any agent can be both client and server) but AgentHub currently mediates all inter-agent communication through the orchestrator. Reserve direct calls for cases the orchestrator can't compose.

---

## Common Misconceptions

**"AgentHub exposes MCP tools to external agents."**
No. The agent's MCP server is internal. The only thing on the wire is A2A.

**"AgentHub used to have a `tool/list` surface."**
Earlier designs experimented with a public "single MCP tool" pattern (the `ask_agent` bridge). That layer is gone — AHP unified on A2A 1.0 with method dispatch on `/a2a`.

**"Signal/evaluate are separate HTTP endpoints on the agent."**
No. Signal is computed centrally in AgentHub from the agent's card (no HTTP). Evaluate is a JSON-RPC method (`agenthub/self_evaluate`) on the same `/a2a` endpoint as invoke.

---

## Related

- [A2A Protocol](a2a-protocol.md) — Wire format and methods on `/a2a`
- [Agent Card Schema](agent-card-schema.md) — Single `invoke` endpoint, capability list
- [Broadcast Discovery Pattern](broadcast-discovery-pattern.md) — Three-phase funnel

---

Last updated: 2026-05-13
