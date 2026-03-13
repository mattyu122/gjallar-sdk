# MCP vs A2A Comparison

> [!abstract] Summary
> MCP (Model Context Protocol) and A2A (Agent-to-Agent) serve different layers of the AgentHub stack. MCP is the private tool-calling protocol inside agents; A2A is the public communication protocol between agents. Both use JSON-RPC 2.0 but have fundamentally different purposes.

---

## Quick Comparison

| Aspect | MCP | A2A |
|--------|-----|-----|
| **Full name** | Model Context Protocol | Agent-to-Agent Protocol |
| **Purpose** | Agent calls tools | Agent talks to agent |
| **Direction** | Unidirectional (agent → tool) | Bidirectional (agent ↔ agent) |
| **Intelligence** | Tool is dumb (executes function) | Both sides are intelligent (LLMs) |
| **Scope** | Private (inside agent boundary) | Public (across network) |
| **Discovery** | `tools/list` (enumerate available tools) | Agent Cards at `/.well-known/agent.json` |
| **State** | `Mcp-Session-Id` header | `taskId` in messages |
| **Transport** | HTTP or stdio + JSON-RPC 2.0 | HTTP + JSON-RPC 2.0 |
| **Security** | Internal (SigV4 for data plane) | Bearer tokens, OAuth |

---

## Where Each Is Used in AgentHub

```
External AI ──── A2A ────▶ Orchestrator ──── MCP ────▶ Agent's ask_agent tool
                                                              │
                                                        (private boundary)
                                                              │
                                                    Strands Agent ── MCP ──▶ get_hours()
                                                                   ── MCP ──▶ book_table()
                                                                   ── MCP ──▶ search_faq()
```

### Layer 1: External AI ↔ Orchestrator (A2A)
- Claude/ChatGPT sends `message/send` to `POST /a2a`
- Returns task results with status lifecycle
- Standard A2A protocol — any compatible client works

### Layer 2: Orchestrator → Agent (MCP via ask_agent)
- Orchestrator calls `ask_agent(message, session_id)` via MCP data plane
- Uses HTTPS + SigV4 signing
- The only MCP tool visible externally

### Layer 3: Inside Agent (MCP, private)
- Strands Agent calls `@tool` functions: `get_hours()`, `book_table()`, etc.
- These tools are **never** exposed beyond the agent's own runtime
- Tool selection is handled by the agent's LLM

---

## Why Both Protocols?

### Different Problems

**MCP solves**: "How does an LLM call a function?"
- Enumerate tools → select tool → call with arguments → get result
- The tool doesn't think — it just executes

**A2A solves**: "How does one AI talk to another AI?"
- Discover capabilities → send task → get intelligent response
- Both sides reason about the interaction

### The Bridge: `ask_agent`

The `ask_agent` MCP tool bridges these two worlds:
- **From the outside** (MCP perspective): It's a tool that takes a message and returns a response
- **From the inside** (A2A perspective): It's an intelligent agent that understands intent, chains tools, and generates responses

This is why `ask_agent` is the only public tool — it converts a tool call into an intelligent conversation.

---

## When to Use Which

| Scenario | Protocol | Example |
|----------|----------|---------|
| External AI → AgentHub | A2A | ChatGPT sends "book a table" |
| Orchestrator → SMB agent | MCP (ask_agent) | Invoke winner via data plane |
| Agent → its own tools | MCP (@tool) | Strands calls get_availability() |
| Agent → another agent | A2A (future) | Sushi agent asks ride agent |

> [!note] Agent-to-agent communication (last row) is designed but not yet active. Currently, the orchestrator mediates all inter-agent communication.

---

## Related

- [A2A Protocol](a2a-protocol.md) — A2A standard and implementation
- [Two-Tier Tool Isolation](../architecture/two-tier-tool-isolation.md) — Public vs private tool boundary
- [ask_agent — The Single Public Tool](../architecture/ask-agent-public-tool.md) — The bridge between MCP and A2A
- [Single-Agent Invocation (Step 6)](../workflow/06-single-agent-invocation.md) — MCP data plane calls
