# A2A Protocol

> [!abstract] Summary
> A2A (Agent-to-Agent) is the standard for one HTTP agent talking to another. Gjallar agents speak **A2A 1.0 on the wire**, and from SDK 0.31.0 they also publish a standard A2A 1.0 card at `/.well-known/agent-card.json`, so a standard A2A client can both find and call them. Before 0.31.0 an SDK agent published only the Gjallar-only `gjallar.json`, which no A2A client reads: a standard client could call it only if handed the URL. Gjallar adds discovery/orchestration on top of A2A via the Gjallar Protocol, with all Gjallar-specific data carried inside `params.metadata.gjallar` (and, on the card, one optional extension) so external A2A callers can ignore it.

---

## What an A2A Agent Exposes

A Gjallar agent needs two HTTP surfaces: one card and the JSON-RPC
dispatcher. Agents built on either SDK serve both cards, so they answer three
routes:

| URL | Purpose |
|-----|---------|
| `GET /.well-known/gjallar.json` | Gjallar-only agent card — discovery metadata. Doubles as the canonical liveness signal. |
| `GET /.well-known/agent-card.json` | The same agent as a standard A2A 1.0 card ([Gjallar Card Profile](GJALLAR-spec.md#gjallar-card-profile--the-standard-a2a-card)). What any A2A client resolves an agent through; the registry accepts it in place of gjallar.json (production since 2026-10-02), and `gjallar publish` submits it from 0.32.0 when it is complete. |
| `POST /a2a` | JSON-RPC 2.0 dispatcher. Gjallar calls one method, A2A 1.0's `SendMessage` (the legacy `message/send` only as a retry after `-32601`). |

There is no separate `/health`, `/signal`, or `/evaluate` endpoint. Candidate selection is computed centrally by Gjallar, by ranking the published card (no HTTP call to the agent). See [Broadcast Discovery Pattern](broadcast-discovery-pattern.md).

---

## JSON-RPC Methods on `/a2a`

| Method (legacy name) | Required? | Budget | Purpose |
|--------|-----------|--------|---------|
| `SendMessage` (`message/send`) | **REQUIRED** | 120s real task / 20s self-eval (`gjallar_invoke_timeout` / `gjallar_evaluate_timeout`) | A2A standard task execution. Self-evaluation rides inside the SAME method (see below) — there is no separate evaluate method. |
| `GetTask` (`tasks/get`) | no | — | The SDKs keep no tasks and answer `-32001` "Task not found". |
| `CancelTask` (`tasks/cancel`) | no | — | As `GetTask`. |

A2A 1.0 renamed the methods (spec §5.3). The SDKs and Gjallar's own `/a2a`
answer both names, and **the name the caller used decides the dialect of the
answer**: a 1.0 name gets the 1.0 reply described below; a legacy name gets
exactly the reply it got before 1.0 names existed (plus `artifactId` /
`messageId`, which a legacy reader ignores). The `A2A-Version` header cannot
make that choice — every Gjallar build since the 1.0 migration sends `1.0`
with the legacy name — and the name can, which is what lets Gjallar, the SDKs
and deployed agents upgrade in any order.

As a **client**, Gjallar (and `gjallar verify` / the SDK test client) sends
`SendMessage` first, and resends the legacy `message/send` body once only when
the agent answered `-32601` — a method that was never dispatched cannot have
run the work, so the retry cannot run it twice. No other error triggers it.

As of **0.8.0** the Gjallar-defined `agenthub/self_evaluate` JSON-RPC method was
**removed**. Self-evaluation now travels inside the send method, flagged by
`params.metadata.gjallar.intent="self_evaluate"`: Gjallar embeds its "can you
do this?" question — instructions, the customer's task, a quotation of the
agent's card, and the JSON format — in the message text, and parses the JSON
reply server-side. Without `serve(eval_llm=...)` the agent's normal handler
receives it, which is safe only when that handler is a model that does nothing
else; see *Self-evaluation* below. Agents/clients that still send
`agenthub/self_evaluate` get the standard `-32601` (Method not found).

Source of truth for the wire format: `gjallar-api/app/services/agents/a2a_wire.py`
— every envelope Gjallar builds or reads goes through that module, and it is
mirrored byte-for-rule in `gjallar/a2a_wire.py` (Python SDK) and
`typescript/src/a2aWire.ts`. `AgentA2AAdapter` in `invoker.py` is the HTTP
caller that uses it.

---

## `SendMessage` — Wire Format

Gjallar sends bodies that are strictly A2A 1.0 conformant, under an
`A2A-Version: 1.0` request header:

```http
POST /a2a
Content-Type: application/json
A2A-Version: 1.0
```

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "SendMessage",
  "params": {
    "message": {
      "messageId": "8c4f...-uuid",
      "role": "ROLE_USER",
      "parts": [{"text": "Book a table for 4 at 7pm", "mediaType": "text/plain"}],
      "contextId": "conv-7af3-..."
    },
    "configuration": {
      "acceptedOutputModes": ["text/plain"],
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

A first send carries no `taskId`: in 1.0 the agent mints task ids, and an
unknown one is answered `-32001`. `message.taskId` appears only on a
continuation of a task the agent issued, set to the id it returned. There is
no `blocking` (0.3); 1.0's `returnImmediately` defaults to false, which is the
blocking call Gjallar wants. The legacy retry sends the pre-1.0 body
unchanged: `method: "message/send"`, a client-chosen `message.taskId`, and
`configuration.blocking: true`.

The invocation proof binds the call's id: `messageId` on `SendMessage` (plus
`taskId` on a continuation), `taskId` on the legacy retry, beside `nonce`,
`agentDid` and `messageHash`. An SDK agent requires at least one of the two
ids and checks every one the proof carries.

### Field placement rules

| Block | Owner | What lives there |
|-------|-------|------------------|
| `params.message.*` | A2A 1.0 spec | `messageId`, `role`, `parts`, `contextId`, and `taskId` on a continuation |
| `params.configuration.*` | A2A 1.0 spec | `acceptedOutputModes`, `historyLength` (the legacy retry adds `blocking`) |
| `params.metadata.gjallar.*` | Gjallar extension | `contextId` (mirrored), `category`, `locale`, `turnIndex`, `invocationProof`, plus `intent` on a self-evaluate send and `callback` when a history token is issued |

The vendor namespace (`metadata.{vendor}.*`) is what makes the same agent reusable on any A2A network: non-Gjallar callers simply omit the block, and our agents' A2A-standard fields still work.

### What 1.0 changed, and what it did not

A2A 1.0 is a different data model from 0.3, not a rename:

- A **Part** carries exactly one of `text` / `raw` / `url` / `data`, and the
  member present IS the type, protobuf-`oneof` style. The `kind` discriminator
  0.3 put on each part is REMOVED; `mimeType` is now `mediaType`.
- A **Message** has no `kind` member either.
- **Enums serialise as ProtoJSON SCREAMING_SNAKE names, in JSON too**:
  `ROLE_USER` not `"user"`, `TASK_STATE_COMPLETED` not `"completed"`.
- **Version is negotiated by header.** A client MUST send `A2A-Version: 1.0` on
  every request, and an agent MUST return it on every `/a2a` response including
  error responses. An ABSENT header MEANS 0.3 under the spec's own rule, so
  silence is a claim rather than a non-answer — an unversioned 1.0 payload gets
  read as 0.3 and rejected.

- **The JSON-RPC methods were renamed**: `SendMessage`, `GetTask`,
  `CancelTask`. This document used to list the names as unchanged; that came
  from a stale 0.3 example left in spec §9.3 (`"method": "category/action"`),
  while the §5.3 table and the proto are normative. A default official server
  answers `message/send` with `-32601`.
- **`SendMessage` returns a oneof**, `{"task": Task}` or
  `{"message": Message}`, and the official client parses it strictly.
- **The server mints task ids**; `blocking` became `returnImmediately`.

Unchanged: the `{jsonrpc, id, method, params}` envelope, the identity fields
on `params.message`, and `params.metadata.gjallar.*`.

> [!note] Anti-regression
> The wire shape above is locked in by `tests/agents/test_invoker.py::TestInvokeA2A::test_invoke_a2a_conformance_anti_regression`. Changing field placement will fail CI.

---

## `SendMessage` — Response Format

The response carries `A2A-Version: 1.0` as a header, and this body:

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "result": {
    "task": {
      "id": "task-uuid-...",
      "contextId": "conv-7af3-...",
      "status": {"state": "TASK_STATE_COMPLETED"},
      "artifacts": [
        {"artifactId": "art-uuid-...",
         "parts": [{"text": "Booked. Confirmation #1234.", "mediaType": "text/plain"}]}
      ],
      "metadata": {"agent_name": "Sakura Sushi"}
    }
  }
}
```

`result` is a `SendMessageResponse`: `{"task": ...}` or
`{"message": ...}`, never a bare Task. The Task holds only proto members
(`id`, `contextId`, `status`, `artifacts`, `history`, `metadata`); the official
client rejects any other member, so there is no `taskId` echo here. The agent
returns the caller's `contextId`, or the one it minted. Every Artifact carries
an `artifactId` and every Message a `messageId`. Readers unwrap first
(`a2a_wire.unwrap_send_result`), then read either dialect the same way.

Asked by the legacy name `message/send`, an SDK agent answers as it always
did: the bare Task, with `taskId` echoed beside `id` and no `contextId`.

### Task states

| State | Meaning |
|-------|---------|
| `TASK_STATE_SUBMITTED` | Task accepted, not started |
| `TASK_STATE_WORKING` | Task in progress |
| `TASK_STATE_COMPLETED` | Task finished successfully |
| `TASK_STATE_FAILED` | Task could not be fulfilled |
| `TASK_STATE_INPUT_REQUIRED` | Agent needs more info from caller (continue with `message.taskId` set to the task's `id`) |
| `TASK_STATE_CANCELED` | Task canceled |
| `TASK_STATE_REJECTED` | Agent declined the task |

### Inbound tolerance

Gjallar EMITS member-based parts and never writes a discriminator. Inbound it
accepts BOTH legacy spellings: a 0.3 `kind` or the older `type` sitting beside
a `text` member is read as text. We stopped emitting the old shapes; we did not
stop reading them, because refusing callers that work today buys no safety.

The two SDK servers add one tolerance Gjallar's own `/a2a` does not: a bare
string in `parts` (`"parts": ["hello"]`). No version of the spec permits it,
but hand-written and `curl`-driven callers send it constantly, so an agent
built on the SDK reads it rather than rejecting the caller.

The one thing that is refused is a discriminator that CONTRADICTS its member —
`{"kind": "file", "text": "receipt.pdf"}` is malformed, not a hint. Guessing
whether that is a caption or a request is how an attachment's filename becomes
the customer's message, so it is skipped in either direction rather than
resolved. That check is a malformedness test, not a version branch, which is
why it survives the cut.

---

## Self-evaluation — inside `SendMessage` (0.8.0+)

There is **no** `agenthub/self_evaluate` method (removed in 0.8.0). Before
routing a task during the broadcast funnel, Gjallar asks each candidate "can
you do this?" with a normal `SendMessage` carrying
`params.metadata.gjallar.intent="self_evaluate"`. The message text holds
Gjallar's instructions under the header `GJALLAR SELF-EVALUATION REQUEST`, the
customer's task between `<<<USER_TASK_START>>>` and `<<<USER_TASK_END>>>`, a
quotation of the agent's own card, and the JSON to reply with:

```json
{
  "confidence": 0.92,
  "can_handle": true,
  "reasoning": "Contract review is my primary specialty",
  "capabilities_matched": ["contract_review", "consultation"]
}
```

Gjallar parses the reply text server-side (`parse_eval_response` in
`agents/agent_evaluator.py`). Budget is 20s (`gjallar_evaluate_timeout`) vs
120s for real tasks.

**Who answers it.** Without `eval_llm` the SDK hands the question to the
agent's normal handler. That is safe only when the handler is a model that
follows the embedded instructions and does nothing else. A handler that calls
tools or paid APIs, runs a fixed pipeline, or might answer in prose takes the
question for a customer's request: its tools run on the question's own wording
(and the operator pays for them), and its reply is prose. Gjallar, finding no
verdict — as on a timeout or an error — keeps the agent in the round, but
behind every agent that said yes in a readable verdict, and never hands it the
task as its pick; it records that it did not answer.

Such agents pass `serve(eval_llm=...)` (npm: `evalLlm`), and the SDK routes the
question to that callable instead of the main handler — when flagged, and from
0.30.0 also when it arrives with no Gjallar metadata at all, recognised by its
header and both task markers. `eval_llm_from(ask, capabilities)` (npm: `evalLlmFrom`) builds a
checked one from one plain model call: it answers registration's `probe`
handshake without the model, keeps the customer's task as data, checks the
verdict in code, and says "unavailable" instead of inventing one (see the
quickstart). The question is untrusted customer text: never act on an eval
reply or feed it back into the main handler.

---

## Liveness and Health

There is no `/health` endpoint in the protocol. Liveness is verified two ways:

1. **Card fetch** — a 200 on the card the agent registered with (`gjallar.json`, or `agent-card.json`) is the canonical signal.
2. **TCP ping** — `AgentA2AAdapter.health()` does a cheap TCP-connect probe (2s for pre-invoke checks, 5s default). Used as a fast filter before broadcast fan-out.

SDKs may serve a `/health` route for their own ops infra, but the protocol does not require it.

---

## Continuation (Multi-Turn)

Continue an existing conversation by reusing `contextId`, and continue a task
the agent left open (`TASK_STATE_INPUT_REQUIRED`) by also sending the `taskId`
it returned:

```json
{
  "jsonrpc": "2.0", "id": 2,
  "method": "SendMessage",
  "params": {
    "message": {
      "messageId": "new-uuid",
      "role": "ROLE_USER",
      "parts": [{"text": "Make it 6 people instead", "mediaType": "text/plain"}],
      "contextId": "conv-7af3-...",
      "taskId": "task-uuid-..."
    },
    "configuration": {"acceptedOutputModes": ["text/plain"], "historyLength": 0}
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
| **Discovery** | Agent Card at `/.well-known/agent-card.json` (Gjallar also reads its own `/.well-known/gjallar.json`) | `tools/list` enumeration |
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

Last updated: 2026-09-30
