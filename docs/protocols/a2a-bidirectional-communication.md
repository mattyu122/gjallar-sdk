# A2A Bidirectional Communication

> [!abstract] Summary
> Agents have multi-turn conversations over plain HTTP — no WebSockets, no persistent connections. Continuity is carried by `contextId` (conversation grouping) and `taskId` (per-task identifier), both A2A-standard fields on `params.message`. When an agent needs more info, it returns `TASK_STATE_INPUT_REQUIRED` and the caller continues with the same identifiers.

---

## The Pattern

```
Requester (human or AI)        Gjallar Orchestrator            Agent
       │                              │                           │
       │  POST /api/v1/network/...    │                           │
       │  "I want a reservation"      │                           │
       │─────────────────────────────▶│                           │
       │                              │ POST /a2a                 │
       │                              │ message/send              │
       │                              │ message.contextId=C1      │
       │                              │ message.taskId=T1         │
       │                              │──────────────────────────▶│ LLM: "need details"
       │                              │◀──────────────────────────│
       │                              │ TASK_STATE_INPUT_REQUIRED │
       │◀─────────────────────────────│                           │
       │  "How many guests?"          │                           │
       │  contextId: C1, taskId: T1   │                           │
       │                              │                           │
       │  Follow-up                   │                           │
       │  "4 people at 7pm"           │                           │
       │─────────────────────────────▶│ POST /a2a                 │
       │                              │ message/send              │
       │                              │ message.contextId=C1      │
       │                              │ message.taskId=T1         │
       │                              │──────────────────────────▶│ LLM: book it
       │                              │◀──────────────────────────│
       │◀─────────────────────────────│ TASK_STATE_COMPLETED      │
       │  "Booked. #1234"             │                           │
```

---

## How Continuity Works

### Plain HTTP, no sockets

Every turn is a fresh `POST /a2a` with JSON-RPC 2.0. There are no long-lived connections to drop.

### Identifiers

Both fields live on `params.message` (A2A 1.0 spec):

| Field | Scope | Lifetime |
|-------|-------|----------|
| `contextId` | A whole conversation, possibly spanning many tasks | Stable across turns; mirrored under `metadata.gjallar.contextId` |
| `taskId` | One in-flight task within that conversation | Lives until the task reaches `TASK_STATE_COMPLETED` / `TASK_STATE_FAILED` / `TASK_STATE_CANCELED` |

Pass both fields back to the same agent and it can rehydrate per-conversation state (calibration loops, accumulated user preferences, prior tool results).

### Session storage (orchestrator-side)

After each call, the orchestrator persists the binding so follow-ups route to the same agent without re-running the broadcast funnel:

```python
# task_sessions row
{
  "task_id": "T1",
  "agent_id": "...",
  "session_id": "...",
  "expires_at": "...",   # default 30 minutes (settings.task_session_ttl_minutes)
}
```

Storage: Supabase `task_sessions` table (not in-memory) — see `docs/infrastructure/supabase-schema.md` in the `gjallar-api` repo (network-side, and not part of this SDK's contract).

---

## The `TASK_STATE_INPUT_REQUIRED` State

When the agent needs more from the user, it returns `TASK_STATE_INPUT_REQUIRED` instead of `TASK_STATE_COMPLETED`:

```json
{
  "jsonrpc": "2.0", "id": 1,
  "result": {
    "id": "T1",
    "taskId": "T1",
    "status": {"state": "TASK_STATE_INPUT_REQUIRED"},
    "artifacts": [
      {"parts": [{"text": "How many guests and what time?", "mediaType": "text/plain"}]}
    ]
  }
}
```

That response carries an `A2A-Version: 1.0` header like every other `/a2a`
answer; an absent header means 0.3 under the spec's own rule, so leaving it
off makes a 1.0 body unreadable to a 1.0 caller.

The caller sees `TASK_STATE_INPUT_REQUIRED`, prompts the user, and sends a follow-up with the same `contextId` and `taskId`.

---

## Continuation Routes

Two ways to continue, both end up at the same agent with the same identifiers:

**Standard A2A path (external A2A clients):**

```json
POST /a2a
A2A-Version: 1.0

{
  "jsonrpc": "2.0", "id": 2,
  "method": "message/send",
  "params": {
    "message": {
      "messageId": "new-uuid",
      "role": "ROLE_USER",
      "parts": [{"text": "4 people at 7pm", "mediaType": "text/plain"}],
      "contextId": "C1",
      "taskId": "T1"
    },
    "configuration": {"acceptedOutputModes": ["text/plain"], "blocking": true, "historyLength": 0}
  }
}
```

**Gjallar REST shortcut (used by `/chat`):**

```
POST /api/v1/network/task/{task_id}/continue
{"message": "4 people at 7pm"}
```

The REST shortcut looks up the stored session, then dispatches the same A2A body shown above. Same agent, same `contextId`, same `taskId`.

---

## Session Lifecycle

```
First message          → orchestrator creates task_sessions row (expires in 30min)
Follow-up message      → row reused, agent receives same contextId/taskId
30 min inactivity      → row expires, next message starts a new task
tasks/cancel           → row explicitly deleted
```

> [!warning] Container recycles
> AgentCore containers maintain their own in-memory state inside each agent. If the container recycles between turns, the agent's local working memory may be lost. Continuity of `contextId` lets the agent rebuild from durable storage (its own DB, prior tool results, etc.) — design accordingly.

---

## Related

- [A2A Protocol](a2a-protocol.md) — Wire format and methods
- [Broadcast Discovery Pattern](broadcast-discovery-pattern.md) — How the first turn picks an agent
- `gjallar-api` → `docs/infrastructure/supabase-schema.md` — the `task_sessions` table (network-side)

---

Last updated: 2026-09-17
