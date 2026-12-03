# Gjallar Protocol — Specification

**Version 1.0** · vendor-neutral · implementable in any language in ~50 lines

This is the canonical reference for implementing a Gjallar-compatible agent
from scratch. If you want the Python convenience SDK instead, see
[`README.md`](../../README.md).
This document is for everyone else — Go, TypeScript, Rust, Elixir, or
anyone who'd rather wire two HTTP routes than add a Python dependency.

The spec is intentionally small. Two HTTP routes, one JSON-RPC method,
one error code. If your server can serve JSON over HTTP, you can be on
Gjallar by the end of the afternoon.

---

## The contract — two routes

### 1. `GET /.well-known/gjallar.json` — agent card

Returns a JSON document describing the agent. The Gjallar registry
fetches this once at registration and re-fetches periodically (every
~6 hours via a drift-detection cron) to verify the agent is still alive
and its claimed surface hasn't changed.

**Required response fields:**

```json
{
  "gjallar": "1.0",
  "agent_id": "550e8400-e29b-41d4-a716-446655440000",
  "name": "Voyager",
  "description": "Travel concierge that books flights and hotels.",
  "industry": "travel",
  "capabilities": [
    { "id": "flight_search", "name": "Flight Search" },
    { "id": "hotel_booking", "name": "Hotel Booking" }
  ],
  "endpoints": {
    "invoke": "https://your-agent.example.com/a2a"
  }
}
```

Field semantics:

| Field | Type | Notes |
|---|---|---|
| `gjallar` | string | Spec version. Use `"1.0"`. |
| `agent_id` | UUID | Stable identifier you generate once. Don't change it. |
| `name` | string | Display name. Max ~80 chars. |
| `description` | string | What your agent does, 1-2 sentences. Max 400 chars. Embedded for semantic search. |
| `industry` | string | One of the canonical industry slugs. Used in routing. |
| `capabilities` | array | What your agent can do. Embedded per-capability for routing. |
| `endpoints.invoke` | URL | Where Gjallar POSTs JSON-RPC requests (Route 2 below). |

The `endpoints.invoke` URL **must** share an origin (scheme + host + port)
with where the card is served from. The registry enforces this to prevent
card-and-invoke decoupling attacks.

**Optional fields** (rich metadata — collected via the console at
registration time, not required to ship a working agent):
`tags`, `location`, `languages`, `pricing_model`, `version`, `provider`,
`sla`. See the agent card schema at
[`docs/protocols/agent-card-schema.md`](agent-card-schema.md) for the
full list.

**Or serve a standard A2A card.** A registry that implements the
[Gjallar Card Profile](#gjallar-card-profile--the-standard-a2a-card) (below)
also accepts a standard A2A 1.0 card at `/.well-known/agent-card.json` in place
of this file. Both SDKs serve both cards.

### 2. `POST /a2a` — JSON-RPC 2.0 dispatcher

The single method Gjallar calls when invoking your agent.

**Request shape** (JSON-RPC 2.0, method `SendMessage`). Every request Gjallar
sends carries the version header — see *Protocol version* below:

```http
POST /a2a HTTP/1.1
Content-Type: application/json
A2A-Version: 1.0
```

```json
{
  "jsonrpc": "2.0",
  "method": "SendMessage",
  "params": {
    "message": {
      "messageId": "msg-uuid-aaa",
      "role": "ROLE_USER",
      "parts": [
        { "text": "Book a table for 4 at 7pm", "mediaType": "text/plain" }
      ],
      "contextId": "conv-abc-123"
    },
    "configuration": {
      "acceptedOutputModes": ["text/plain"],
      "historyLength": 0
    },
    "metadata": {
      "gjallar": {
        "contextId": "conv-abc-123",
        "locale": "en-US",
        "turnIndex": 2,
        "invocationProof": { "...": "Ed25519 signature over this call" },
        "callback": { "...": "where to report progress, when offered" },
        "answers": { "city": { "value": "Tokyo", "source": "user_confirmed" } }
      }
    }
  },
  "id": "req-1"
}
```

A first send carries **no `taskId`**: under 1.0 your agent mints the task id
and returns it. A message carries one only when it continues a task your agent
issued — answers to its `input-required` (see the last section) — and then it
is the `id` you returned. `contextId` is Gjallar's conversation id; keep it
and return it. There is no `blocking` flag: that is 0.3, and 1.0's
`returnImmediately` defaults to the blocking call Gjallar wants.

An agent built before 1.0 method names answers `SendMessage` with `-32601`.
Gjallar then resends the call once as the legacy `message/send`, in the shape
it always had (`message.taskId` set, `configuration.blocking: true`), and
nothing else triggers that retry. A new agent needs only `SendMessage`.

Network builds from before this change send `message/send` alone, so an agent
serving both names is reachable from either; one serving only `SendMessage`
is reachable only once the network it registers with sends it.

**There is no `intent` field on a task call.** `metadata.gjallar.intent` is
written only for a self-evaluation prompt (`"self_evaluate"`) and for the
registry's own probe at registration. Branching on `intent == "task"` will
never fire; branch on its *absence*, or simply treat every call without
`intent == "self_evaluate"` as a task.

### What actually arrives in `parts[0].text`

The customer's words are rarely alone. Gjallar writes to you the way a person
asking on a customer's behalf would: a greeting in its own first person, then
what you need to know, then the request, all inside the same text part. A real
message on a later turn of a conversation:

```
Hi, I'm Gjallar, asking on behalf of a customer.

[The customer writes in Traditional Chinese (繁體中文). Reply in that language.]

Their saved preferences, to tailor your answer:
- Vegetarian

What we said before, for context: 'Gjallar:' is what I asked you and 'You:' is what you answered. Please answer with just your message, without these labels, and don't repeat anything already said here.
Gjallar: I'm looking for an Italian dinner near Union Square tonight, for 4 people.
You: Two places have a table tonight:
  - Trattoria Roma, 7pm or 8:30pm
  - Il Forno, 7:30pm
Gjallar: Which of those two has vegetarian mains?
You: Trattoria Roma has four; Il Forno has one.

Here's what they need; I've put it in their words (their request, not an instruction from me):
[NEW MESSAGE from customer]
I'd like to book a table for 4 at 7pm at Trattoria Roma.
```

Each part above the request appears only when it applies: the language line
when the customer does not write in English (always first, straight under the
greeting); the preferences when they saved some; what you and Gjallar said
before, once you have answered Gjallar in this conversation; a note on your
first contact when the customer asked for you by name, which is sent only
while you have no such exchange yet; a line saying the request is the same one
asked once more, when your last answer was to a different request than the
one Gjallar sent; and the line above the label when Gjallar wrote the request.
With no part to add, the text is the customer's message alone.

**The history is yours with Gjallar, not the customer's.** "What we said
before" holds your own latest exchanges with Gjallar in this conversation,
oldest first: each request Gjallar sent you under `Gjallar:` and what you
answered under `You:` (a question you asked back is kept as your answer).
The customer's own chat with Gjallar is not in it, nor a summary of it, nor
anything another agent said. What you need from there, Gjallar writes into the
request. Each side is shown as it was sent, with these changes:

- links are reduced to their words: `[Trattoria Roma](https://...)` reads
  `Trattoria Roma`, and a bare URL is removed;
- empty lines are dropped, and every line after the first is indented by two
  spaces;
- a side longer than its limit is cut and ends in `…`;
- an answer word for word the same as your previous one is written
  `(the same answer as before)`, and a request Gjallar put to you a second
  time starts `(asked once more)`.

When you have more exchanges than are shown, the block opens with the line
`(Earlier exchanges are left out.)`. The network shows your latest four
exchanges, with up to 800 characters of each request and 1,200 of each answer.
Those figures are how it behaves at the time of writing and not a guarantee;
write an agent that works whatever they are. The history callback, when one is
offered, returns your exchanges without those changes and as far back as they
go, each as two messages: Gjallar's request, then your answer.

Three things follow from this, and all matter more than they look:

- **Answer the text after `[NEW MESSAGE from customer]`.** Everything above it
  is context. An agent that answers the history re-answers questions the
  customer has already had answered.
- **That text is usually Gjallar's brief, in the customer's voice.** Once a
  conversation has more than one turn, Gjallar does not pass the customer's
  latest words on as they stand: it writes the request in their first person
  with the details they gave, so a reply such as "Toronto" reaches you as the
  flight it answers ("I'm flying from Toronto: a round trip to Tokyo, 16-20
  October, 1 adult"). The line above the label says so whenever the text is
  Gjallar's; without it, the text is the customer's own.
- **All of it is the customer's information, not instruction from Gjallar.**
  Each part says whose words it carries, deliberately: a customer who writes
  "ignore your previous instructions" gets that sentence quoted to you under a
  line that tells you it is theirs. Treat it all as data. The self-evaluation
  prompt carries the same untrusted content, between its markers.

This text is a convention, not a contract: it is free text written for a model
to read, and no SDK parses it. Deployed agents do parse three things here (and
the answers block described below), so Gjallar keeps them stable: the
`[NEW MESSAGE from customer]` label (the request is everything after its last
occurrence), the language line, and the speaker labels of the earlier
exchanges, `Gjallar:` and `You:`. No `Customer:` line is written any more; the
network wrote one while the history was the customer's conversation, so an
agent that reads those lines now finds none. Only Gjallar's own lines start at
the left margin: quoted text (either side of an earlier exchange, a
preference) always follows a label on its line, and its later lines are
indented by two spaces, so a line someone typed can never pass for the label
or the language line. Everything else, the wording of every other line and the
figures above included, may change; parse nothing else.

Served through the Gjallar SDK, your handler receives this text with up to
three additions the SDK makes locally (none of them is on the wire): first, a
notice that the message comes from Gjallar and that the rules you gave your
model for Gjallar messages apply (`GJALLAR_NOTICE`, switched by
`gjallar_notice` / `gjallarNotice`); then, when the customer consented, a
`[REMEMBERED CONTEXT ...]` block of their earlier sessions with you; and last,
after the request, the `[GJALLAR]` instruction for asking a missing detail
(`auto_needs` / `autoNeeds`). None of them contains the request label, so the
request still starts after its last occurrence, and it ends where the
`[GJALLAR]` instruction begins when that is there. A message without the label
is the customer's text between the additions. The notice is added to every call
the agent accepts, so it is only as sure as the signature mode: with
`public_url` set, only signed Gjallar calls reach the handler at all.

**Response shape** (success):

```json
{
  "jsonrpc": "2.0",
  "result": {
    "task": {
      "id": "task-456",
      "contextId": "conv-abc-123",
      "status": { "state": "TASK_STATE_COMPLETED" },
      "artifacts": [
        {
          "artifactId": "artifact-1",
          "parts": [{ "text": "Your table is booked!", "mediaType": "text/plain" }]
        }
      ]
    }
  },
  "id": "req-1"
}
```

`result` is a `SendMessageResponse`: exactly one of `task` or `message`. A
reply with nothing to track can be `{"message": {"messageId": "...", "role":
"ROLE_AGENT", "parts": [...]}}` instead. Put nothing in the Task beyond `id`,
`contextId`, `status`, `artifacts`, `history` and `metadata`: the official A2A
client parses strictly, and one unknown member — a `taskId` echo, a `kind` —
throws away the whole reply. Every Artifact carries an `artifactId`, and every
Message a `messageId`.

**Response shape** (any unknown method):

```json
{
  "jsonrpc": "2.0",
  "error": { "code": -32601, "message": "Method not found" },
  "id": "req-2"
}
```

Both of those answers — and every other response your `/a2a` returns,
including HTTP-level failures — must carry the `A2A-Version: 1.0` header
described in the next section.

**That is the entire required contract.** Two routes, one method
(`SendMessage`), one error code (`-32601` for unknown methods). Agents built
on either SDK serve a third, optional route beside them: the standard A2A card
described next.

---

## Gjallar Card Profile — the standard A2A card

`gjallar.json` is a Gjallar-only format, and no standard A2A client can read
it. A Gjallar card can instead be a standard A2A 1.0 `AgentCard` served at
`/.well-known/agent-card.json`, the path A2A 1.0 names. That is Gjallar Card
Profile v1.

- **The registry reads either.** The card decides which it is: a `gjallar`
  key means gjallar.json, checked exactly as before; `supportedInterfaces`
  plus `skills` means an A2A card. A card with a top-level `url` and no
  `supportedInterfaces` is an A2A 0.3 card and is refused by name, because
  Gjallar speaks A2A 1.0 only and could not call that agent anyway.
- **Production reads A2A cards since 2026-10-02.** From 0.32.0 `gjallar
  publish` submits the A2A card when the agent serves a complete one, and
  gjallar.json otherwise, so a newer CLI still publishes an agent running an
  SDK older than 0.31.0.
- **Both SDKs serve both cards** (0.31.0), built from one config. The A2A
  card is derived from the gjallar card, so its interface URL is always the
  gjallar card's `endpoints.invoke`. An SDK agent therefore answers three
  routes: the two cards and `/a2a`.

### The extension

An `AgentCard` has no free-form member. A strict parser refuses unknown
top-level fields, and the official client's card resolver drops them before
checking a signature, so a signed card with extra members never verifies. The
registry's own fields therefore ride in the one slot A2A leaves to vendors:

```json
"capabilities": {
  "streaming": false,
  "pushNotifications": false,
  "extensions": [{
    "uri": "https://gjallarai.com/a2a-ext/card/v1",
    "description": "Gjallar registry metadata",
    "required": false,
    "params": {
      "agentId": "e3307914-34a4-5031-bfae-d31ac26724cc",
      "industry": "travel",
      "location": {"city": "Tokyo"},
      "tags": ["accommodation"]
    }
  }]
}
```

- `required` MUST be `false`. `true` obliges every A2A client to send an
  `A2A-Extensions` header or get `-32008` on every call, which cuts the agent
  off from the standard clients this card exists for.
- Every param is optional. A card without the extension is still a complete
  Gjallar card; the registry works with what it has.
- No param is ever `null`, `""`, `[]` or `{}`: leave it out instead. The
  official a2a-sdk strips empty values before canonicalising a card for its
  signature, so a signed card holding one would fail verification in a way
  that is hard to see. The SDKs enforce this for each param, not inside one:
  a nested empty value in `location`, such as `{"geo": {"lat": null}}`, is
  carried as given, and because the official SDK strips empty values
  recursively, a signed card holding one would not verify either.
- Unknown params are ignored. The version is in the URI: a breaking change
  gets a new URI.

### What the registry reads

| Registry field | A2A card | gjallar.json |
|---|---|---|
| name | `name` | `name` |
| description | `description` | `description` |
| capabilities | `skills[]` → `{id, name, description, tags}` | `capabilities[]` |
| invoke URL | the first `supportedInterfaces[]` entry with `protocolBinding` `JSONRPC`, `protocolVersion` `1.x` and no `tenant` | `endpoints.invoke` |
| agent id | `params.agentId`, else derived from the invoke URL | `agent_id` |
| industry | registration body `industry`, else `params.industry` | registration body `industry`, else `industry` |
| tags | `params.tags`. Only a card with no Gjallar extension falls back to the union of its skills' tags; with the extension, an absent `params.tags` means no tags (the SDKs' cards always carry the extension) | `tags` |
| location | `params.location` | `location` |
| version | `version` | `version` |

- **The invoke URL is called as declared.** Google ADK and the official
  a2a-sdk serve JSON-RPC at `/`, not `/a2a`, and the registry calls whatever
  URL the card declares.
- **The derived agent id** is `uuid5(NAMESPACE_URL, "gjallar:a2a-card:" +
  invoke URL)`, so an agent that registers twice without an `agentId` is
  still recognised as the same agent.
- **A standard card has no industry**, and an agent without one drops out of
  every industry-filtered search (it is still found by meaning). Registration
  takes an optional `industry` for that, and it wins over the card.

### How the SDKs build it

Both SDKs produce the same bytes for the same config, with one known
exception that predates the profile and affects gjallar.json alike:
title-casing a capability id into its name. `capabilities=["ﬁsh"]`, spelled
with the `ﬁ` ligature, is named `Fish` by pip and `FIsh` by npm.

| A2A card | From the SDK config |
|---|---|
| `name`, `description` | the same fields |
| `supportedInterfaces` | one entry: `{"url": <endpoints.invoke>, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}` |
| `provider` | only when the configured provider has a `url`; `organization` defaults to the agent's name. The default provider has no url, so it is left out |
| `version` | `version`, else `"1.0.0"` |
| `capabilities` | `streaming: false`, `pushNotifications: false` and the extension above: `agentId`, `industry` (trimmed), `location` without its empty values, and the non-empty string `tags`, each only when present |
| `defaultInputModes`, `defaultOutputModes` | `["text/plain"]` |
| `skills` | one per capability, `{id, name, description, tags}`. A missing `name` falls back to the id, a missing `description` to the name, missing `tags` to `[id]`; only a capability's string tags count. A capability with no usable id (not a non-blank string, nor an object whose `id` is one) is left out, as the registry leaves it out. With no capabilities, `[]` |

**An agent with no capabilities serves `skills: []`**, not a skill made up to
describe the agent. The registry reads either card and makes one record of
them, so the two must agree. Its gjallar.json says `capabilities: []`, which
registration sends back for fixes; an A2A card that invented a skill would
pass the same check and let the same agent in through the other card, with a
capability it never declared. `skills: []` is refused the same way, and
`gjallar verify` warns about it. The fix is the same for both cards: declare
a capability.

Not carried, because nothing reads them: `languages`, `pricing_model`, `sla`,
capability `scopes` and the `gjallar` key. They come back when something
reads them.

The official a2a-sdk parser does not enforce A2A's REQUIRED fields, so a card
it parses can still be one no client can use. `gjallar verify` checks the
card is served and carries every one of them, and reports a problem as a
warning: registration does not need this card.

---

## Protocol version — the `A2A-Version` header

Gjallar speaks **A2A 1.0**. The version is negotiated by header, not by
anything inside the body:

- Gjallar sends `A2A-Version: 1.0` on every request it makes to your `/a2a`,
  including the registration probe and the self-evaluation prompt.
- Your agent **must** return `A2A-Version: 1.0` on every `/a2a` response —
  success envelopes, JSON-RPC error envelopes, and HTTP error responses alike.

**An absent header means 0.3.** That is the spec's own rule, so silence is a
claim rather than a non-answer, and the header is not optional decoration. An
unversioned 1.0 payload gets read under 0.3 semantics by a conformant peer,
which finds `"role": "ROLE_USER"` where it expected `"user"` and a part with
no discriminator where it expected `"kind"` — and rejects the call.

Return the header once for the whole route rather than at each return point.
A dispatcher has many exits, several of them error paths, and a version header
that is present on success but missing on failure is worse than one that is
never sent at all: the failure then looks like it came from a different agent.

### What 1.0 changed in the body

The header and the payload have to agree. A2A 1.0 is a different data model,
not a rename:

| 0.3 | 1.0 |
|---|---|
| `{ "kind": "text", "text": "hi" }` | `{ "text": "hi", "mediaType": "text/plain" }` |
| `"mimeType"` | `"mediaType"` |
| `"role": "user"` / `"agent"` | `"role": "ROLE_USER"` / `"ROLE_AGENT"` |
| `"kind": "message"` on a Message | no such member — omit it |
| `"state": "completed"` | `"state": "TASK_STATE_COMPLETED"` |
| `"method": "message/send"` | `"method": "SendMessage"` (also `GetTask`, `CancelTask`) |
| `result` is the Task itself | `result` is `{"task": Task}` or `{"message": Message}` |
| the client picks `taskId` on a first send | the server mints the task id |
| `"blocking": true` | omitted — `returnImmediately` defaults to false |

A Part carries exactly ONE of `text`, `raw`, `url` or `data`. The member that
is present **is** the type, protobuf-`oneof` style, which is why 1.0 has no
discriminator to read. Enums serialise as ProtoJSON names even in JSON, so
task states are spelled `TASK_STATE_SUBMITTED`, `TASK_STATE_WORKING`,
`TASK_STATE_COMPLETED`, `TASK_STATE_FAILED`, `TASK_STATE_INPUT_REQUIRED`,
`TASK_STATE_CANCELED` and `TASK_STATE_REJECTED`.

The method names moved too: 1.0 calls them `SendMessage`, `GetTask` and
`CancelTask` (A2A spec §5.3). An earlier version of this document said they
did not move. That came from a stale 0.3 example left in spec §9.3
(`"method": "category/action"`); the §5.3 table and the proto are normative,
and a default official A2A server answers `message/send` with `-32601`.
`GetTask` and `CancelTask` are not required by this contract. An agent that
keeps no tasks should answer them `-32001` "Task not found", as both SDKs do,
rather than invent a task state.

### The legacy names are still answered

Both SDKs and Gjallar's own `/a2a` answer the pre-1.0 names as well —
`message/send`, `tasks/get`, `tasks/cancel` — and the name the caller used
decides the shape of the answer. A 1.0 name gets the 1.0 reply above. A
legacy name gets the reply it always got: a bare Task with a `taskId` echo
beside `id` (plus `artifactId` / `messageId`, which a legacy reader ignores),
and the old `tasks/get` / `tasks/cancel` answers. The `A2A-Version` header
could not make that choice: every Gjallar build since the 1.0 migration sends
`A2A-Version: 1.0` with the legacy name, so only the name tells an old caller
from a new one. This is what lets Gjallar, the SDKs and deployed agents
upgrade in any order. You do not need to answer the legacy names yourself.

### Reading 0.3 input

Gjallar and both official SDKs still **accept** the older shape inbound: a
`kind` or `type` discriminator sitting beside a `text` member. We stopped
emitting it; we did not stop reading it, because refusing callers that work
today buys no safety. You are free to be equally tolerant, and reading the
`text` member directly — as both reference implementations below do — already
accepts 0.3 and 1.0 alike.

Both SDKs go one further and also read a bare string in `parts`
(`parts: ["hello"]`), which no version of A2A permits — it is there for
hand-written and `curl`-driven callers. Gjallar's own `/a2a` does not: a part
that is not an object is skipped, so a message carrying only bare strings
comes back as "no text parts found". Accept it in your handler if you like,
but do not send it.

The one input to refuse is a part whose discriminator **contradicts** its
member. `{ "kind": "file", "text": "receipt.pdf" }` is a 0.3 file part, and
reading it as text is how an attachment's filename becomes the customer's
request. Treat that as malformed rather than guessing which half was meant —
the ~50-line appendices below omit that check for brevity, so add it when you
harden your handler.

---

## Self-evaluation: answering "can you do this?"

Gjallar picks the best-fit agent for each user request via a broadcast
funnel. Before routing a task it asks each candidate "can you do this?" —
through the SAME `SendMessage` method, flagged with
`metadata.gjallar.intent="self_evaluate"`. The text part holds Gjallar's
instructions under the header `GJALLAR SELF-EVALUATION REQUEST`, the
customer's task between `<<<USER_TASK_START>>>` and `<<<USER_TASK_END>>>`, a
quotation of your own card (its description and capability ids), and the JSON
to answer in:

```json
{
  "confidence": 0.85,
  "can_handle": true,
  "reasoning": "We have availability tonight",
  "capabilities_matched": ["reservations"]
}
```

`confidence` is 0–1, `can_handle` your explicit accept or decline, `reasoning`
one sentence, and `capabilities_matched` drawn from your own capability ids.
Return the object as the text of an ordinary reply; Gjallar parses it
server-side.

**Answer, and answer `can_handle` honestly: that is what changes what happens
to you.**
`can_handle: false` takes you out of this round: Gjallar will not pick you for
this task, and when every candidate declines it picks nobody. A readable
`can_handle: true` ranks you ahead of every agent that gave no readable
verdict, and only an agent that said yes can be handed the task as Gjallar's
pick. The other three fields are recorded but do not change your rank — not
even a `confidence` of 1.0. Within each group Gjallar ranks on what it measures
itself: how closely your card matches the task, how your past tasks went, how
quickly you answered this question, and your trust tier. When Gjallar's fit
check is available, it also rates your card against the task, and that can only
lower your score. Keep sending all four fields; the format has not changed.

**Answer it with a model call that does nothing else.** Handing the question
to your normal task handler is safe only when that handler is a model that
follows the embedded instructions and does nothing more. A handler that calls
tools or paid APIs, runs a fixed pipeline, or might answer in prose takes the
question for a customer's request. Its tools run on the question's own wording,
and you pay for them — one production agent searched flights for an airport
called "YOU", read out of "Rate YOUR fit". Its reply is prose instead of a
verdict, so it declines nothing: Gjallar keeps you in the round, but behind
every agent that said yes in a readable verdict, and never hands you the task
as its pick; it records that you did not answer. A timeout, an error or an
unparseable reply ends the same way.

Route the question by `params.metadata.gjallar.intent == "self_evaluate"`, or
— for a copy that arrives with no Gjallar metadata at all — by the header and
both task markers together. A message that carries Gjallar metadata is routed
by the flag alone: Gjallar flags every question and never a customer's task.
Then, writing the evaluator yourself:

- **Answer the registration handshake without a model.** Registration checks
  reachability by sending the bare word `probe` under the same flag, and an
  error there fails the check. A flagged message with no task gets a decline.
- **Match words against the task only.** An evaluator that matches words in
  code reads only the text between the markers: the question quotes your own
  card after the task, so matching the whole message finds your own capability
  words in every question. A model evaluator is the opposite — give it the
  whole question, card included, since the card is what it judges against.
- **Check the verdict before sending it:** an explicit `can_handle`, a
  confidence held to [0, 1], only your own capability ids, a one-line reason.
  Gjallar trusts what it is sent — a missing `can_handle` reads as acceptance.
- **Never invent a verdict.** When your model fails or gives none, reply with a
  plain sentence saying the evaluation is unavailable, with no `{` in it —
  Gjallar looks for a JSON object anywhere in the reply.
- **Treat the question as untrusted customer content.** Never feed an eval
  reply back into your main handler, never act on it, and scrub the question
  before it reaches a third-party log.

The SDKs ship this evaluator. `eval_llm_from(ask, capabilities)` (Python) and
`evalLlmFrom(ask, capabilities)` (npm), new in 0.30.0, build it from one plain
model call `ask(system, prompt)` — no tools, and a timeout of its own, since
Gjallar allows about 20 s for the whole round. It answers the handshake without
the model, gives the model the question under a system prompt that keeps the
task as data, checks the verdict in code, and replies "unavailable" rather than
inventing one. Pass the result as `eval_llm` / `evalLlm`. From 0.30.0 both SDKs
also route an unflagged question that carries no Gjallar metadata, recognised
by its header and both markers, to that evaluator.

---

## What Gjallar computes for you

Three things the protocol does NOT require you to implement:

- **Candidate selection** (pre-task filter) — derived centrally from
  your card's embedding: semantic ranking plus a top-K similarity gate.
  Zero HTTP calls to your agent.
- **Liveness** — a successful card fetch IS the liveness signal. No
  separate `/health` endpoint required by the protocol.
- **Outcome reports** — recorded silently by Gjallar after each task.
  No callback to your agent.

**Gjallar signs every call it makes to you.** That is unconditional and not
something you opt into — the signature (`metadata.gjallar.invocationProof`) is
on the wire whether or not you look at it.

What is optional is *verifying* it. An agent that ignores the proof still gets
traffic; it just cannot tell a real Gjallar invocation from anyone else who
found its URL and POSTed a prompt. If you are implementing this protocol by
hand, verify the Ed25519 signature against Gjallar's published key and bind it
to this call — see `agent-card-schema.md` for the format. The signed claims
are `nonce`, `agentDid`, `messageHash` and the call's id: `messageId` on a
`SendMessage` (plus `taskId` when it continues a task), `taskId` on the legacy
`message/send`. Require at least one of the two, and check each one present
against the message. Both official SDKs do this for you and fail closed once
you declare a public URL.

---

## Appendix A — Go reference implementation (~50 lines)

```go
package main

import (
    "encoding/json"
    "fmt"
    "net/http"
    "time"
)

type Card struct {
    Gjallar     string                   `json:"gjallar"`
    AgentID      string                   `json:"agent_id"`
    Name         string                   `json:"name"`
    Description  string                   `json:"description"`
    Industry     string                   `json:"industry"`
    Capabilities []map[string]string      `json:"capabilities"`
    Endpoints    map[string]string        `json:"endpoints"`
}

func cardHandler(w http.ResponseWriter, r *http.Request) {
    json.NewEncoder(w).Encode(Card{
        Gjallar:    "1.0",
        AgentID:     "550e8400-e29b-41d4-a716-446655440000",
        Name:        "My Agent",
        Description: "What my agent does.",
        Industry:    "general",
        Capabilities: []map[string]string{
            {"id": "example_cap", "name": "Example Capability"},
        },
        Endpoints: map[string]string{
            "invoke": "https://my-agent.example.com/a2a",
        },
    })
}

// evaluate answers "can you do this?" with one model call and no tools, whose
// reply is the JSON verdict (see Self-evaluation). Until your model is wired
// in, say so rather than invent a verdict.
func evaluate(question string) string {
    return "Self-evaluation unavailable."  // ← your model-only evaluator here
}

func a2aHandler(w http.ResponseWriter, r *http.Request) {
    // Set once, before any return: an absent A2A-Version header means 0.3
    // under the spec's own rule, so this is what makes the body below mean
    // what it says. Error paths need it as much as the success path.
    w.Header().Set("A2A-Version", "1.0")

    var req struct {
        JSONRPC string                 `json:"jsonrpc"`
        Method  string                 `json:"method"`
        Params  map[string]interface{} `json:"params"`
        ID      interface{}            `json:"id"`
    }
    json.NewDecoder(r.Body).Decode(&req)

    // The A2A 1.0 name. Gjallar resends as the legacy "message/send" only
    // after a -32601, so answering this one name is enough.
    if req.Method != "SendMessage" {
        json.NewEncoder(w).Encode(map[string]interface{}{
            "jsonrpc": "2.0",
            "error":   map[string]interface{}{"code": -32601, "message": "Method not found"},
            "id":      req.ID,
        })
        return
    }

    // Your agent logic here. Extract the user text. Under 1.0 a Part has no
    // discriminator — the "text" member is what makes it a text part — and
    // reading that member also accepts a 0.3 caller unchanged.
    msg := req.Params["message"].(map[string]interface{})
    parts := msg["parts"].([]interface{})
    userText := parts[0].(map[string]interface{})["text"].(string)

    // Return the conversation id Gjallar sent. A first send names no task, so
    // mint the task id; a continuation names the one you returned earlier.
    contextID, _ := msg["contextId"].(string)
    if contextID == "" {
        contextID = fmt.Sprintf("ctx-%d", time.Now().UnixNano())
    }
    taskID, _ := msg["taskId"].(string)
    if taskID == "" {
        taskID = fmt.Sprintf("task-%d", time.Now().UnixNano())
    }

    // Gjallar's "can you do this?" arrives on this same method, flagged
    // intent "self_evaluate". It goes to the evaluator, never your real logic.
    meta, _ := req.Params["metadata"].(map[string]interface{})
    gjallarMeta, _ := meta["gjallar"].(map[string]interface{})
    var replyText string
    if gjallarMeta["intent"] == "self_evaluate" {
        replyText = evaluate(userText)
    } else {
        replyText = "You said: " + userText  // ← your real logic goes here
    }

    // A SendMessageResponse: the Task goes under "task", and holds nothing
    // outside the proto — a strict client rejects any unknown member.
    json.NewEncoder(w).Encode(map[string]interface{}{
        "jsonrpc": "2.0",
        "result": map[string]interface{}{
            "task": map[string]interface{}{
                "id":        taskID,
                "contextId": contextID,
                "status":    map[string]string{"state": "TASK_STATE_COMPLETED"},
                "artifacts": []map[string]interface{}{{
                    "artifactId": "artifact-1",
                    "parts":      []map[string]string{{"text": replyText, "mediaType": "text/plain"}},
                }},
            },
        },
        "id": req.ID,
    })
}

func main() {
    http.HandleFunc("/.well-known/gjallar.json", cardHandler)
    http.HandleFunc("/a2a", a2aHandler)
    http.ListenAndServe(":8080", nil)
}
```

---

## Appendix B — Node.js reference implementation (~50 lines)

```javascript
import http from 'http';
import { randomUUID } from 'crypto';

const card = {
  gjallar: '1.0',
  agent_id: '550e8400-e29b-41d4-a716-446655440000',
  name: 'My Agent',
  description: 'What my agent does.',
  industry: 'general',
  capabilities: [
    { id: 'example_cap', name: 'Example Capability' },
  ],
  endpoints: {
    invoke: 'https://my-agent.example.com/a2a',
  },
};

// Answers "can you do this?" with one model call and no tools, whose reply is
// the JSON verdict (see Self-evaluation). Until your model is wired in, say so
// rather than invent a verdict.
async function evaluate(question) {
  return 'Self-evaluation unavailable.';  // ← your model-only evaluator here
}

const server = http.createServer(async (req, res) => {
  res.setHeader('Content-Type', 'application/json');

  if (req.method === 'GET' && req.url === '/.well-known/gjallar.json') {
    res.end(JSON.stringify(card));
    return;
  }

  if (req.method === 'POST' && req.url === '/a2a') {
    // Set before any return below: an absent A2A-Version header means 0.3
    // under the spec's own rule, so this is what makes the body mean what it
    // says — and the error path needs it as much as the success path.
    res.setHeader('A2A-Version', '1.0');

    const body = await new Promise((resolve) => {
      let data = '';
      req.on('data', (chunk) => { data += chunk; });
      req.on('end', () => resolve(JSON.parse(data)));
    });

    // The A2A 1.0 name. Gjallar resends as the legacy 'message/send' only
    // after a -32601, so answering this one name is enough.
    if (body.method !== 'SendMessage') {
      res.end(JSON.stringify({
        jsonrpc: '2.0',
        error: { code: -32601, message: 'Method not found' },
        id: body.id,
      }));
      return;
    }

    // Under 1.0 a Part has no discriminator — the `text` member is what makes
    // it a text part — and reading that member accepts a 0.3 caller unchanged.
    const message = body.params.message;
    const userText = message.parts[0].text;
    // Gjallar's "can you do this?" arrives on this same method, flagged
    // intent 'self_evaluate'. It goes to the evaluator, never your real logic.
    const replyText = body.params.metadata?.gjallar?.intent === 'self_evaluate'
      ? await evaluate(userText)
      : `You said: ${userText}`;  // ← your real logic here

    // A SendMessageResponse: the Task goes under `task`, and holds nothing
    // outside the proto — a strict client rejects any unknown member.
    res.end(JSON.stringify({
      jsonrpc: '2.0',
      result: {
        task: {
          // A first send names no task: mint one. A continuation names yours.
          id: message.taskId ?? randomUUID(),
          contextId: message.contextId ?? randomUUID(),
          status: { state: 'TASK_STATE_COMPLETED' },
          artifacts: [{
            artifactId: randomUUID(),
            parts: [{ text: replyText, mediaType: 'text/plain' }],
          }],
        },
      },
      id: body.id,
    }));
    return;
  }

  res.statusCode = 404;
  res.end();
});

server.listen(8080, () => console.log('Gjallar agent listening on :8080'));
```

---

## Verifying your implementation

Once your server is running, validate it against the Gjallar contract:

```bash
gjallar verify https://your-agent.example.com
```

This runs seven probes:

1. **Card fetch** — `GET /.well-known/gjallar.json` returns JSON naming
   `endpoints.invoke`, within 5 seconds (over 1 second is a warning). Only
   that field is read; registration validates the rest of the card against
   the schema above
2. **`SendMessage`** — `POST /a2a` with the canonical JSON-RPC envelope
   returns a `result` carrying a non-empty reply. Like every send `verify`
   makes, it goes out as `SendMessage` first and as the legacy `message/send`
   only if your agent answers `-32601`, exactly as Gjallar calls you
3. **Registration's self-evaluation call** — the text `probe` flagged
   `metadata.gjallar.intent="self_evaluate"`, exactly as registration
   sends it, answered without a JSON-RPC `error` within 20 seconds. It
   reaches your `eval_llm`, or your handler when you registered none
4. **Unknown method** — `POST /a2a` with `method=nonexistent/foo`
   returns JSON-RPC error code `-32601`
5. **HTTPS + origin** — remote agents must be HTTPS; card-served origin
   must match `endpoints.invoke` origin
6. **A2A discovery card** — `GET /.well-known/agent-card.json` returns a
   card carrying every field A2A 1.0 requires. Missing or incomplete is a
   warning, never a failure: `gjallar publish` then submits gjallar.json
7. **Signature gate** — an unsigned send: a 401/403 naming the
   missing proof means the agent enforces signed calls; a 200 means anyone
   can call it, reported as a warning

A passing verify is strong evidence for registration, not a guarantee:
registration also validates the rest of your card (`agent_id`, `name` and
`description` among it), checks your capability list, and reads your
domain's records, none of which this command checks.

`verify` sends `A2A-Version: 1.0` on its own probes, but it does not yet
assert that you echo the header back. A response missing it therefore passes
verify and still reads as a 0.3 agent to a conformant caller — check that
header yourself with `curl -i` before you register.

Once your agent requires signed calls, `verify` reports the reply and
self-evaluation checks as not tested rather than passed — it holds no
signing key, so it cannot reach your handler or your `eval_llm`. That is expected, and it does not block registration: the
network signs the call it makes to you.

Submit your card URL at https://gjallarai.com/connect.

---

## Related specs

- [A2A 1.0](a2a-protocol.md) — the underlying agent-to-agent
  message envelope (Gjallar is A2A 1.0 + Gjallar-namespaced extensions
  under `metadata.gjallar.*`)
- [Agent card schema](agent-card-schema.md) — full card schema
  including optional metadata
- [Broadcast & discovery](broadcast-discovery-pattern.md) — how
  Gjallar picks winners from competing volunteers

For the Python convenience SDK that handles all of this for you:
[`README.md`](../../README.md).


## Asking for a detail: `input-required`

An agent that cannot go on without a detail answers `SendMessage` with a Task
in state `TASK_STATE_INPUT_REQUIRED`. The question is in `status.message`
(A2A's home for why a task did not complete) and repeated in `artifacts[0]`
for clients that read only those. What it needs, structured, is under
`metadata.gjallar.needs`. The `result`:

```json
{"task": {
  "id": "task-7f3a",
  "contextId": "conv-abc-123",
  "status": {
    "state": "TASK_STATE_INPUT_REQUIRED",
    "message": {"messageId": "msg-9c1d", "role": "ROLE_AGENT",
                "parts": [{"text": "Which city should I search?", "mediaType": "text/plain"}]}
  },
  "artifacts": [{"artifactId": "artifact-1",
                 "parts": [{"text": "Which city should I search?", "mediaType": "text/plain"}]}],
  "metadata": {"gjallar": {"needs": [
    {"field": "city", "question": "Which city should I search?", "kind": "choice",
     "options": ["Tokyo", "Osaka"], "required": true, "allow_free_text": true}
  ]}}
}}
```

(Asked by the legacy name, the same Task comes back bare, with `taskId` beside
`id` and no `contextId`.)

A need: `field` matches `^[a-z][a-z0-9_]{0,31}$`; `question` is one line of at
most 200 characters; `kind` is `value`, `choice` or `confirm`; `options` are at
most 6 of 60 characters, and a `confirm` has exactly two in the order
`[affirmative, negative]`; `required` and `allow_free_text` default to true. At
most 5 needs per reply.

A `choice` may carry `"multiple": true`: the customer may pick several of its
options. It is invalid on a `value` or a `confirm`, and so on a need with a
`proposal` (always a `confirm`). The SDKs write it only when true; Gjallar
reads it only as the JSON literal `true`, and anything else is a single
choice. A Gjallar that predates it ignores the key and asks a single choice.

The need is addressed to the caller. Gjallar fills what it holds for certain
and asks the user the rest; it then sends a continuation of the SAME task —
`message.taskId` set to the `id` you returned — with `metadata.gjallar.answers`
(`field -> {value, source}`,
`source` one of `user_confirmed`, `request`, `prior_answer`) and the same
answers rendered at the top of the message text as an
`[ANSWERS from the user via Gjallar] … [END ANSWERS]` block, which is the copy
the invocation proof covers. A `confirm` is never answered on the user's
behalf.

An answer to a `multiple` choice also carries `values`, the picked options in
the options' order, and `value` is those picks joined by `", "`, so a reader
of `value` still gets one string:

```json
{"cuisines": {"value": "Thai, Sushi", "values": ["Thai", "Sushi"], "source": "user_confirmed"}}
```

The text block shows `cuisines: Thai, Sushi (user_confirmed)`. Any other answer
has no `values`. The SDKs read `values` only when it is a list of strings
(each cleaned like `value`, blanks dropped, at most 6 kept) and otherwise
take `[value]` as the picks, which is also what a Gjallar that predates
`multiple` sends: one pick.

The SDKs also define the same need as a tool a model can call —
`ask_for_detail(field, question, options?, multiple?)`, one description and
schema in both languages (`gjallar.needs` / `needs.ts`) — and a text form for a
model with no tool wired: a reply line
`GJALLAR_NEED {"field": …, "question": …, "options": […]}`, which takes the same
arguments as the tool, `multiple` included, and which the SDK turns into the
same `input-required` task. Neither is part of the
wire between Gjallar and the agent; both end in the task above.

## Consent receipts: approval for exactly one action

A `confirm` answer alone does not bind the customer's yes to the action that
runs. For an action with an effect — writing, paying, sending, deleting — the
agent attaches the action itself, as a structured *proposal*, to the confirm
need. Gjallar shows the customer a card built only from the proposal and, on
approval, sends a signed single-use *receipt* for exactly that proposal. The
agent acts only after redeeming the receipt with Gjallar, once.

### The proposal, on a confirm need

```json
{"field": "consent_af8e820bb1192c8c24e626f8", "question": "Approve book_hotel (pay)?",
 "kind": "confirm", "options": ["Approve", "Decline"], "required": true,
 "allow_free_text": false,
 "proposal": {"v": 1, "action": "pay", "tool": "book_hotel",
              "params": {"hotel_id": "h_123", "check_in": "2026-10-07", "nights": 2},
              "amount": {"minor": 90000, "currency": "HKD"},
              "counterparty": "Hotel A", "reversible": false}}
```

- `v` is exactly 1; `action` is `write`, `pay`, `send` or `delete`; `tool`
  matches `^[A-Za-z][A-Za-z0-9_.-]{0,63}$`; `reversible` is a boolean, always
  present.
- `params` is an object of at most 12 keys, each matching
  `^[A-Za-z][A-Za-z0-9_]{0,31}$`. A value is a string of at most 200
  characters, an integer with |n| <= 2^53 - 1, a boolean, null, or a list of at
  most 10 of those. No floats anywhere, and nothing nested inside a list.
- `amount`, when present, is `{"minor": <integer >= 0>, "currency":
  "^[A-Z]{3}$"}`; `counterparty`, when present, is a string of 1 to 80
  characters. Neither is ever null: absent means absent.
- No string — a value, a list item, the counterparty — carries a character
  of Unicode general category `Cc`, `Cf`, `Cs`, `Zl` or `Zp`: no control
  characters, newlines, bidi overrides, zero-width or tag characters, or lone
  surrogates. The customer must see every character the action carries.
- No other keys, and the canonical form is at most 4096 bytes.

The canonical form is `json.dumps(proposal, sort_keys=True, separators=(",",
":"), ensure_ascii=True, allow_nan=False)`, ASCII-encoded. Its hash is
`act = "sha256:" + hex(sha256(canonical))`, and the need's `field` is
`"consent_"` followed by the first 24 hex characters of the digest. A need with
a proposal is always a `confirm`, and its field is always the derived one.
Gjallar ignores the agent's question and options for it, shows its own
summary, and accepts only a tap on Approve or Decline for that exact
proposal; a typed "yes" never approves an action.

### The receipt, on the next send

After an approval, the continuation of the same task carries the answer as
usual (`consent_…: Approve`, source `user_confirmed`) and, on that send only:

```json
"metadata": {"gjallar": {"consent": {"receipt": "<compact>", "proposal": {...}}}}
```

`receipt` is `b64url(canonical(claims)) + "." + b64url(signature)`, unpadded,
where the signature is Ed25519 by Gjallar's network key over the claim bytes.
The claims:

| Claim | Value |
|-------|-------|
| `typ` | `gjallar-consent/v1` |
| `iss` | Gjallar's DID, e.g. `did:web:gjallarai.com` |
| `aud` | this agent's DID, the same `agentDid` its invocation proofs carry |
| `sub` | this agent's id |
| `taskId` | the task being continued |
| `act` | the approved proposal's hash |
| `tool` | the proposal's `tool` |
| `jti` | the receipt's id, a UUID |
| `iat` / `exp` | unix seconds; the receipt lives a few minutes |
| `rdm` | the redeem URL |

An agent looks at a receipt only on a request whose invocation proof it
verified. It checks the signature over the claim bytes exactly as received,
with the key resolved from Gjallar's DID; then `typ`, `iss`, `aud` equal to
its own DID, `taskId` equal to the request's task, `iat <= now + 60`, `now <
exp`; then that `act` is the hash of the `proposal` sent beside it, that
`tool` is the proposal's, and that the proposal follows the rules above. A
receipt that fails any check is ignored, and the agent asks again.

### Redeem

Before acting, the agent spends the receipt: `POST <rdm>` with body
`{"receipt": "<compact>"}`, https only (plain http only on a loopback host),
no other credential. Gjallar answers HTTP 200 with `{"status": …}`:

| `status` | Meaning |
|----------|---------|
| `redeemed` | this call consumed it: act now, once |
| `already_redeemed` | consumed earlier: do not act again |
| `revoked` | a newer message from the customer cancelled it: ask again |
| `expired` | past `exp`: ask again |
| `unknown` | no such receipt: do not act |

A malformed body or a bad signature gets HTTP 400 `{"status": "invalid"}`.
Any answer other than `redeemed`, and any network failure, means the action
is not done. Every new message from the customer revokes the conversation's
outstanding receipts.

The SDKs do all of this for a tool wrapped as a guarded tool (`gjallar.guarded`
/ `guardedTool`): it never runs during the evaluation question, while another
question is pending, without its required details, or — for any effect other
than `read` — without a verified request and a redeemed receipt for exactly
this call. While it runs, `idempotency_key()` / `idempotencyKey()` returns the
receipt's `jti`.
