# A2A Protocol

> [!abstract] Summary
> Google's Agent-to-Agent (A2A) protocol enables standardized communication between AI agents over HTTP. AgentHub uses A2A as the public-facing protocol for external AIs to discover and interact with SMB agents.

---

## Core Concepts

### Transport
- **HTTP** with **JSON-RPC 2.0** message format
- No persistent connections required (stateless HTTP, session via IDs)
- Standard REST semantics for discovery (`GET`), task execution (`POST`)

### Agent Cards
Every A2A-compatible agent publishes a **card** at a well-known URL:
```
GET /.well-known/agent.json
```
The card describes the agent's capabilities, skills, and how to interact with it.

### Task Lifecycle
```
submitted → working → completed
                    → failed
                    → input-required → (continue) → working → ...
                    → canceled
```

---

## AgentHub Implementation

**Source**: `app/routers/a2a.py`

### Endpoints

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/.well-known/agent.json` | GET | Orchestrator's agent card |
| `/a2a/agents/{agent_id}/.well-known/agent.json` | GET | Per-agent card with skills |
| `/a2a` | POST | JSON-RPC 2.0 task handler |

### Supported JSON-RPC Methods

| Method | Purpose |
|--------|---------|
| `message/send` | Submit a new task or continue an existing one |
| `tasks/get` | Retrieve task status and agent name |
| `tasks/cancel` | Cancel a task and delete its session |

---

## Request Format

### New Task
```json
{
  "jsonrpc": "2.0",
  "id": "request-123",
  "method": "message/send",
  "params": {
    "message": {
      "role": "user",
      "parts": [
        {"type": "text", "text": "Book a table for 4 at 7pm"}
      ]
    }
  }
}
```

### Continue Existing Task
```json
{
  "jsonrpc": "2.0",
  "id": "request-456",
  "method": "message/send",
  "params": {
    "taskId": "abc-123-def",
    "message": {
      "role": "user",
      "parts": [
        {"type": "text", "text": "Make it for 6 people instead"}
      ]
    }
  }
}
```

---

## Response Format

```json
{
  "jsonrpc": "2.0",
  "id": "request-123",
  "result": {
    "id": "task-abc-123",
    "status": {
      "state": "completed"
    },
    "artifacts": [
      {
        "parts": [
          {"type": "text", "text": "I've booked a table for 4 at 7pm. Confirmation #1234."}
        ]
      }
    ],
    "metadata": {
      "agent_name": "Sakura Sushi"
    }
  }
}
```

### Status States

| State | Meaning |
|-------|---------|
| `completed` | Task finished successfully |
| `failed` | Task could not be fulfilled |
| `input-required` | Agent needs more information from the caller |
| `canceled` | Task was canceled via `tasks/cancel` |

---

## How A2A Differs from MCP

| Aspect | A2A | MCP |
|--------|-----|-----|
| **Purpose** | Agent ↔ Agent communication | Agent → Tool invocation |
| **Direction** | Bidirectional (both sides are intelligent) | Unidirectional (agent calls tool) |
| **Transport** | HTTP + JSON-RPC 2.0 | HTTP or stdio + JSON-RPC 2.0 |
| **Discovery** | Agent Cards at well-known URLs | Tool listings via `tools/list` |
| **State** | Task lifecycle (submitted → completed) | Session-based (Mcp-Session-Id) |

See [MCP vs A2A Comparison](mcp-vs-a2a-comparison.md) for a deeper analysis.

---

## Related

- [A2A Bidirectional Communication](a2a-bidirectional-communication.md) — Multi-turn pattern
- [Agent Card Schema](agent-card-schema.md) — Card structure and fields
- [Task Ingestion (Workflow Step 1)](../workflow/01-task-ingestion.md) — How tasks enter the system
