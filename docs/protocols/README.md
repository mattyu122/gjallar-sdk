# Protocols

How agents and Gjallar talk to each other. The wire formats, the
endpoints, and the contracts that make the network interoperable.

> 🧭 If this is your first stop, **start at [`docs/README.md`](../README.md)**
> for the audience-routed index of all documentation.

If you're building an agent, the most important file here is
[`agent-card-schema.md`](agent-card-schema.md) — that's the document
your agent publishes at `/.well-known/gjallar.json` so Gjallar can
register and discover it.

*Last updated: 2026-09-17*

## The three layers

```
Layer 3 — Gjallar (orchestration)  discover → evaluate → select → invoke
Layer 2 — A2A (transport)      JSON-RPC 2.0 over HTTP on /a2a
Layer 1 — MCP (private)        each agent's internal tool calls (invisible to network)
```

A2A is the wire format. Gjallar is the orchestration *layer* that runs on top
of A2A — it dispatches a single JSON-RPC method, `message/send`, on the
`/a2a` endpoint; every other method returns `-32601`. MCP exists only
*inside* each agent for accessing that agent's own data; Gjallar never
sees MCP traffic.

The wire version is **A2A 1.0**, and it is declared by header rather than
inferred: a client MUST send `A2A-Version: 1.0` on every request and an agent
MUST return it on every `/a2a` response, error responses included. An ABSENT
header MEANS 0.3 under the spec's own rule, so a 1.0 body sent without it is
read as 0.3 and rejected. Inbound, Gjallar and both SDKs still accept the 0.3
part shapes; they no longer emit them. See
[`a2a-protocol.md`](a2a-protocol.md) for what 1.0 changed and what it left
alone.

## Files

| File | Topic |
|---|---|
| [`a2a-protocol.md`](a2a-protocol.md) | A2A 1.0 wire format — JSON-RPC 2.0, member-based parts, ProtoJSON enum names, the `A2A-Version` header, and vendor-namespaced `params.metadata.gjallar.*` |
| [`a2a-bidirectional-communication.md`](a2a-bidirectional-communication.md) | Multi-turn conversations via `contextId` and `taskId` |
| [`agent-card-schema.md`](agent-card-schema.md) | The `/.well-known/gjallar.json` document — name, description, capabilities, endpoints |
| [`broadcast-discovery-pattern.md`](broadcast-discovery-pattern.md) | The discovery funnel — semantic narrowing, then remote self-evaluation |
| [`mcp-vs-a2a-comparison.md`](mcp-vs-a2a-comparison.md) | When to use which — MCP is internal, A2A is network-facing |

## Cross-references

- For the agent's HTTP-side adapter, see `gjallar-api/app/services/agents/invoker.py`.
- For the agent-card data model, see `gjallar-api/app/models/gjallar.py`.
- For the registration flow (how a card becomes a network member), see [`../guides/04-registration.md`](../guides/04-registration.md).
