# A2A Bidirectional Communication

> [!abstract] Summary
> Agents can have multi-turn conversations over A2A without persistent connections. The `input-required` state and `session_id` / `taskId` enable back-and-forth between external AIs and SMB agents using simple HTTP request-response pairs.

---

## The Pattern

```
External AI                    Orchestrator                  SMB Agent
    │                              │                            │
    │  message/send                │                            │
    │  "I want a reservation"      │                            │
    │─────────────────────────────▶│──── ask_agent ────────────▶│
    │                              │                            │ LLM: "Need details"
    │◀─────────────────────────────│◀───────────────────────────│
    │  status: "input-required"    │                            │
    │  "How many guests?"          │                            │
    │  taskId: "task-abc"          │                            │
    │                              │                            │
    │  message/send                │                            │
    │  taskId: "task-abc"          │                            │
    │  "4 people at 7pm"           │                            │
    │─────────────────────────────▶│──── ask_agent ────────────▶│
    │                              │  (same session_id)         │ LLM: check + book
    │◀─────────────────────────────│◀───────────────────────────│
    │  status: "completed"         │                            │
    │  "Booked! Conf #1234"       │                            │
```

---

## How It Works

### 1. No WebSocket Needed

A2A uses plain HTTP POST for every message. Conversation continuity is maintained by:
- **`taskId`** — returned in the first response, sent back in follow-ups
- **`session_id`** — MCP session ID linking to the same Strands Agent instance

### 2. Session Persistence

After each invocation, the orchestrator stores the session:

```python
# task_session_service.py
await store_session(
    task_id="task-abc",
    agent_id="sakura-sushi-id",
    session_id="mcp-sess-xyz"  # from ask_agent response
)
# Expires after 30 minutes (settings.task_session_ttl_minutes)
```

Storage: Supabase `task_sessions` table (not in-memory).

### 3. Continue Endpoint

Two ways to continue a conversation:

**Via A2A** (standard):
```json
POST /a2a
{
  "jsonrpc": "2.0",
  "method": "message/send",
  "params": {
    "taskId": "task-abc",
    "message": {"parts": [{"kind": "text", "text": "4 people at 7pm"}]}
  }
}
```

**Via REST** (AgentHub-specific):
```
POST /api/v1/network/task/task-abc/continue
{"message": "4 people at 7pm"}
```

Both routes retrieve the stored session and call the same agent with the same `session_id`, preserving the full conversation history in the Strands Agent instance.

---

## The `input-required` State

When an agent needs more information, it returns `input-required` instead of `completed`:

```json
{
  "id": "task-abc",
  "status": {"state": "input-required"},
  "artifacts": [
    {"parts": [{"kind": "text", "text": "How many guests and what time?"}]}
  ]
}
```

The external AI sees this state and knows to prompt the user for more details, then send a follow-up with the same `taskId`.

---

## Session Lifecycle

```
First message          → creates task_sessions row (expires in 30min)
Follow-up message      → looks up session, routes to same agent
30 min inactivity      → session expired, row deleted by cleanup
tasks/cancel           → session explicitly deleted
```

> [!warning] Session Limitation
> Each AgentCore container maintains its own in-memory Strands Agent instances. If the container recycles between messages, the MCP session still works (new handshake), but the agent's conversation history is lost. The `session_id` will create a fresh Strands Agent instance on the new container.

---

## Related

- [A2A Protocol](a2a-protocol.md) — Protocol overview and methods
- [ask_agent — The Single Public Tool](../architecture/ask-agent-public-tool.md) — Session management inside the agent
- [Task Ingestion (Step 1)](../workflow/01-task-ingestion.md) — How tasks enter the system
- [Response Delivery (Step 8)](../workflow/08-response-delivery.md) — How results are returned
