# A2A Protocol

> [!abstract] Summary
> A2A (Agent-to-Agent) is the standard for one HTTP agent talking to another. Gjallar agents are **A2A 1.0 spec-conformant** — the same agent can serve traffic from Gjallar or any other A2A network without changes. Gjallar adds discovery/orchestration on top of A2A via the Gjallar Protocol, with all Gjallar-specific data carried inside `params.metadata.gjallar` so external A2A callers can ignore it.

---

## What an A2A Agent Exposes

Every Gjallar agent ships exactly two HTTP surfaces:

| URL | Purpose |
|-----|---------|
| `GET /.well-known/gjallar.json` | Agent card — discovery metadata. Doubles as the canonical liveness signal. |
| `POST /a2a` | JSON-RPC 2.0 dispatcher. Handles `message/send` (A2A standard) — the ONLY method as of 0.8.0. |

There is no separate `/health`, `/signal`, or `/evaluate` endpoint. Signal is computed centrally by Gjallar from the card's declared capabilities (sub-millisecond, no HTTP). See [Broadcast Discovery Pattern](broadcast-discovery-pattern.md).

---

## JSON-RPC Methods on `/a2a`

| Method | Required? | Budget | Purpose |
|--------|-----------|--------|---------|
| `message/send` | **REQUIRED** | 120s real task / 20s self-eval (`gjallar_invoke_timeout` / `gjallar_evaluate_timeout`) | A2A standard task execution. Self-evaluation rides inside the SAME method (see below) — there is no separate evaluate method. |

As of **0.8.0** the Gjallar-defined `agenthub/self_evaluate` JSON-RPC method was
**removed**. Self-evaluation now travels inside `message/send`, flagged by
`params.metadata.gjallar.intent="self_evaluate"`: Gjallar embeds a structured
prompt + JSON-format spec in the message text, the agent's normal handler
processes it, and Gjallar parses the JSON reply server-side. Operators implement
nothing extra (optionally pass `serve(eval_llm=fn)` for a cheaper dedicated
handler). Agents/clients that still send `agenthub/self_evaluate` get the
standard `-32601` (Method not found).

Source of truth for the wire format: `gjallar-api/app/services/agents/invoker.py::AgentA2AAdapter`.

---

## `message/send` — Wire Format

Gjallar sends bodies that are strictly A2A 1.0 conformant:

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "message/send",
  "params": {
    "message": {
      "messageId": "8c4f...-uuid",
      "role": "user",
      "parts": [{"kind": "text", "text": "Book a table for 4 at 7pm"}],
      "contextId": "conv-7af3-...",
      "taskId": "task-uuid-...",
      "kind": "message"
    },
    "configuration": {
      "acceptedOutputModes": ["text/plain"],
      "blocking": true,
      "historyLength": 0
    },
    "metadata": {
      "gjallar": {
        "contextId": "conv-7af3-...",
        "category": "restaurant",
        "locale": "en-US",
        "turnIndex": 0,
        "invocationProof": { "...": "Ed25519-signed receipt" }
      }
    }
  }
}
```

### Field placement rules

| Block | Owner | What lives there |
|-------|-------|------------------|
| `params.message.*` | A2A 1.0 spec | `messageId`, `role`, `parts`, `contextId`, `taskId`, `kind` |
| `params.configuration.*` | A2A 1.0 spec | `acceptedOutputModes`, `blocking`, `historyLength` |
| `params.metadata.gjallar.*` | Gjallar extension | `contextId` (mirrored), `category`, `locale`, `turnIndex`, `invocationProof`, plus `intent` on a self-evaluate send and `callback` when a history token is issued |

The vendor namespace (`metadata.{vendor}.*`) is what makes the same agent reusable on any A2A network: non-Gjallar callers simply omit the block, and our agents' A2A-standard fields still work.

> [!note] Anti-regression
> The wire shape above is locked in by `tests/agents/test_invoker.py::TestInvokeA2A::test_invoke_a2a_conformance_anti_regression`. Changing field placement will fail CI.

---

## `message/send` — Response Format

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "result": {
    "id": "task-uuid-...",
    "status": {"state": "completed"},
    "artifacts": [
      {"parts": [{"kind": "text", "text": "Booked. Confirmation #1234."}]}
    ],
    "metadata": {"agent_name": "Sakura Sushi"}
  }
}
```

### Task states

| State | Meaning |
|-------|---------|
| `completed` | Task finished successfully |
| `failed` | Task could not be fulfilled |
| `input-required` | Agent needs more info from caller (continue with same `taskId`) |
| `canceled` | Task canceled |

Gjallar tolerates `part.type` from older agents but emits `part.kind` itself (A2A 1.0 spec).

---

## Self-evaluation — inside `message/send` (0.8.0+)

There is **no** `agenthub/self_evaluate` method (removed in 0.8.0). When Gjallar
wants a candidate's self-assessment during the broadcast funnel, it sends a
normal `message/send` carrying `params.metadata.gjallar.intent="self_evaluate"`.
The message text contains a structured prompt that asks the agent to reply in a
specific JSON shape, e.g.:

```json
{
  "confidence": 0.92,
  "reasoning": "Contract review is my primary specialty",
  "capabilities_matched": ["contract_review", "consultation"],
  "estimated_steps": 2
}
```

The agent's **normal handler** processes this like any other message — its LLM
follows the embedded instructions and emits the JSON in its reply text. Gjallar
parses that reply server-side (`AgentA2AAdapter._parse_eval_response`); on a
parse failure it falls back to a capability-intersection default, so the agent
stays in the running without overstating fitness. Budget is 20s
(`gjallar_evaluate_timeout`) vs 120s for real tasks.

Operators implement nothing extra. For a cheaper dedicated path, pass
`serve(eval_llm=fn)` — the SDK routes `intent="self_evaluate"` calls to `fn`
instead of the main handler (see the quickstart).

---

## Liveness and Health

There is no `/health` endpoint in the protocol. Liveness is verified two ways:

1. **Card fetch** — a 200 on `GET /.well-known/gjallar.json` is the canonical signal.
2. **TCP ping** — `AgentA2AAdapter.health()` does a cheap TCP-connect probe (2s for pre-invoke checks, 5s default). Used as a fast filter before broadcast fan-out.

SDKs may serve a `/health` route for their own ops infra, but the protocol does not require it.

---

## Continuation (Multi-Turn)

Continue an existing conversation by reusing `contextId` (and optionally `taskId`):

```json
{
  "jsonrpc": "2.0", "id": 2,
  "method": "message/send",
  "params": {
    "message": {
      "messageId": "new-uuid",
      "role": "user",
      "parts": [{"kind": "text", "text": "Make it 6 people instead"}],
      "contextId": "conv-7af3-...",
      "taskId": "task-uuid-...",
      "kind": "message"
    },
    "configuration": {"acceptedOutputModes": ["text/plain"], "blocking": true, "historyLength": 0}
  }
}
```

See [A2A Bidirectional Communication](a2a-bidirectional-communication.md) for the full multi-turn pattern.

---

## How A2A Differs from MCP

| Aspect | A2A | MCP |
|--------|-----|-----|
| **Purpose** | Agent ↔ agent | Agent → tool |
| **Sides** | Both reasoning (LLMs) | Tool is dumb (executes) |
| **Visibility** | Public, across the network | Private, inside one agent |
| **Discovery** | Agent Card at `/.well-known/gjallar.json` | `tools/list` enumeration |
| **State** | `contextId` / `taskId` in messages | `Mcp-Session-Id` header |
| **Transport** | HTTP + JSON-RPC 2.0 | HTTP or stdio + JSON-RPC 2.0 |

In Gjallar, MCP exists **only inside an agent** as its internal tool-call path. It is never exposed to the network. See [MCP vs A2A Comparison](mcp-vs-a2a-comparison.md).

---

## Related

- [A2A Bidirectional Communication](a2a-bidirectional-communication.md) — Multi-turn pattern
- [Agent Card Schema](agent-card-schema.md) — Card structure and fields
- [Broadcast Discovery Pattern](broadcast-discovery-pattern.md) — How Gjallar selects an agent
- [MCP vs A2A Comparison](mcp-vs-a2a-comparison.md) — Layer boundaries

---

Last updated: 2026-05-13
