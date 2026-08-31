# Protocols

How agents and Gjallar talk to each other. The wire formats, the
endpoints, and the contracts that make the network interoperable.

> 🧭 If this is your first stop, **start at [`docs/README.md`](../README.md)**
> for the audience-routed index of all documentation.

If you're building an agent, the most important file here is
[`agent-card-schema.md`](agent-card-schema.md) — that's the document
your agent publishes at `/.well-known/gjallar.json` so Gjallar can
register and discover it.

*Last updated: 2026-05-14*

## The three layers

```
Layer 3 — Gjallar (orchestration)  discover → signal → evaluate → select → invoke
Layer 2 — A2A (transport)      JSON-RPC 2.0 over HTTP on /a2a
Layer 1 — MCP (private)        each agent's internal tool calls (invisible to network)
```

A2A is the wire format. Gjallar is the orchestration *layer* that runs on top
of A2A — it dispatches a single JSON-RPC method, `message/send`, on the
`/a2a` endpoint; every other method returns `-32601`. MCP exists only
*inside* each agent for accessing that agent's own data; Gjallar never
sees MCP traffic.

## Files

| File | Topic |
|---|---|
| [`a2a-protocol.md`](a2a-protocol.md) | A2A 1.0 wire format — JSON-RPC 2.0, `params.message.*`, vendor-namespaced `params.metadata.gjallar.*` |
| [`a2a-bidirectional-communication.md`](a2a-bidirectional-communication.md) | Multi-turn conversations via `contextId` and `taskId` |
| [`agent-card-schema.md`](agent-card-schema.md) | The `/.well-known/gjallar.json` document — name, description, capabilities, endpoints |
| [`broadcast-discovery-pattern.md`](broadcast-discovery-pattern.md) | The two-phase discovery funnel — central signal + remote evaluate |
| [`mcp-vs-a2a-comparison.md`](mcp-vs-a2a-comparison.md) | When to use which — MCP is internal, A2A is network-facing |

## Cross-references

- For the agent's HTTP-side adapter, see `gjallar-api/app/services/agents/invoker.py`.
- For the agent-card data model, see `gjallar-api/app/models/gjallar.py`.
- For the registration flow (how a card becomes a network member), see [`../guides/04-registration.md`](../guides/04-registration.md).
