# A2A Protocol

> [!abstract] Summary
> A2A (Agent-to-Agent) is the standard for one HTTP agent talking to another. AgentHub agents are **A2A 1.0 spec-conformant** — the same agent can serve traffic from AgentHub or any other A2A network without changes. AgentHub adds discovery/orchestration on top of A2A via the AgentHub Protocol (AHP), with all AgentHub-specific data carried inside `params.metadata.agenthub` so external A2A callers can ignore it.

---

## What an A2A Agent Exposes

Every AgentHub agent ships exactly two HTTP surfaces:

| URL | Purpose |
|-----|---------|
| `GET /.well-known/agenthub.json` | Agent card — discovery metadata. Doubles as the canonical liveness signal. |
| `POST /a2a` | JSON-RPC 2.0 dispatcher. Handles `message/send` (A2A standard) and `agenthub/self_evaluate` (AgentHub-defined, optional). |

There is no separate `/health`, `/signal`, or `/evaluate` endpoint. Signal is computed centrally by AgentHub from the card's declared capabilities (sub-millisecond, no HTTP). See [Broadcast Discovery Pattern](broadcast-discovery-pattern.md).

---

## JSON-RPC Methods on `/a2a`

| Method | Required? | Budget | Purpose |
|--------|-----------|--------|---------|
| `message/send` | **REQUIRED** | 120s (`ahp_invoke_timeout`) | A2A standard task execution |
| `agenthub/self_evaluate` | OPTIONAL | 20s (`ahp_evaluate_timeout`) | Agent's own confidence rating for broadcast funnel. Return JSON-RPC `-32601` (Method not found) and AgentHub falls back to a default capability-match response. |

Source of truth for the wire format: `apps/api/app/services/agents/invoker.py::AgentA2AAdapter`.

---

## `message/send` — Wire Format

AgentHub sends bodies that are strictly A2A 1.0 conformant:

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
      "agenthub": {
        "contextId": "conv-7af3-...",
        "signalConfidence": 0.83,
        "category": "restaurant",
        "userPreferences": ["prefers window seating"],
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
| `params.metadata.agenthub.*` | AgentHub extension | `contextId` (mirrored), `signalConfidence`, `category`, `userPreferences`, `locale`, `turnIndex`, `invocationProof` |

The vendor namespace (`metadata.{vendor}.*`) is what makes the same agent reusable on any A2A network: non-AgentHub callers simply omit the block, and our agents' A2A-standard fields still work.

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

AgentHub tolerates `part.type` from older agents but emits `part.kind` itself (A2A 1.0 spec).

---

## `agenthub/self_evaluate` — Wire Format

AgentHub-defined method (not A2A spec), so params stay flat snake_case:

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "agenthub/self_evaluate",
  "params": {
    "task_id": "task-uuid-...",
    "message": "I need a lawyer to review a contract",
    "user_preferences": [],
    "signal_confidence": 0.6,
    "category": "law_firm",
    "context_id": "conv-7af3-...",
    "locale": "en-US"
  }
}
```

Expected agent response (`result` envelope):

```json
{
  "jsonrpc": "2.0", "id": 1,
  "result": {
    "confidence": 0.92,
    "reasoning": "Contract review is my primary specialty",
    "capabilities_matched": ["contract_review", "consultation"],
    "estimated_steps": 2,
    "can_handle": true
  }
}
```

If the agent doesn't implement this method, return `-32601` and AgentHub plugs in a default capability-match response — the agent stays in the running without overstating fitness.

---

## Liveness and Health

There is no `/health` endpoint in the protocol. Liveness is verified two ways:

1. **Card fetch** — a 200 on `GET /.well-known/agenthub.json` is the canonical signal.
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
| **Discovery** | Agent Card at `/.well-known/agenthub.json` | `tools/list` enumeration |
| **State** | `contextId` / `taskId` in messages | `Mcp-Session-Id` header |
| **Transport** | HTTP + JSON-RPC 2.0 | HTTP or stdio + JSON-RPC 2.0 |

In AgentHub, MCP exists **only inside an agent** as its internal tool-call path. It is never exposed to the network. See [MCP vs A2A Comparison](mcp-vs-a2a-comparison.md).

---

## Related

- [A2A Bidirectional Communication](a2a-bidirectional-communication.md) — Multi-turn pattern
- [Agent Card Schema](agent-card-schema.md) — Card structure and fields
- [Broadcast Discovery Pattern](broadcast-discovery-pattern.md) — How AgentHub selects an agent
- [MCP vs A2A Comparison](mcp-vs-a2a-comparison.md) — Layer boundaries

---

Last updated: 2026-05-13
