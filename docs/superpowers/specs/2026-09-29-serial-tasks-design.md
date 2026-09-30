# Serial tasks: one conversation's tasks run one at a time

Status: design proposed 2026-09-29, awaiting the owner's decision (see
"Decisions for the owner"). Nothing is implemented. Both SDKs. Release: the
next minor version the batch integrator assigns; this change bumps nothing
itself.

## Problem

The Gjallar network can send one agent several `message/send` tasks for the
same conversation at the same time. The conversation is `contextId`, the
`agent_conversations` row id the network keeps per (chat, agent). The overlap
comes from ordinary use, not from abuse:

- the orchestrator runs every `ask_agent` call of one model response in
  parallel, with no dedupe by agent (`orchestrator_tools.py` 1895, 2284-2297),
  and nothing caps how many one response makes;
- `ask_multiple_agents` does not dedupe ids (up to 8, `orchestrator_tools.py`
  3845, 3861-3876, 4047-4050);
- two tabs, or cancel-and-resend: `docs/architecture/durable-turn-execution.md`
  184-185 says "No concurrent-turn guard per conversation";
- an abandoned call keeps running (below) while the conversation moves on.

An agent whose memory is a snapshot keyed on `contextId` then loses turns
without anyone being told. Measured on 2026-09-29 (one opening turn, then five
overlapping turns on one thread): the pip LangGraph template with
`InMemorySaver` (langgraph 1.2.12), the npm LangGraph template with
`MemorySaver` (@langchain/langgraph 1.4.18, checkpoint 1.1.5) and the npm
LangChain template around langchain v1 `createAgent` with a checkpointer each
kept **2 of 6** turns: the last snapshot written wins, every caller still gets
a reply, and nothing logs an error. `RunnableWithMessageHistory` appends, so it
kept 6 of 6, out of order. A per-`contextId` lock kept 6 of 6 in all of them;
the cost was that the five turns ran back to back (about 0.4 s to 1.2-1.4 s on
a mock).

Who is exposed: the templates that key memory on the conversation id
(LangGraph in both SDKs and LangChain in npm, all measured; Google ADK's
`InMemorySessionService` and Bedrock's server-side session in pip, not
measured), the `custom` template and quickstart snippet that show a
read-modify-write keyed on `context_id` (`docs/guides/01-quickstart.md`
127-133), and any hand-written agent that does the same. An agent that follows
guide 07's advice and stays stateless (the network already puts a
`[CONVERSATION HISTORY]` block in each message) is not exposed.

## What the network does with a slow or refused task (gjallar-api, verified 2026-09-29)

- The task call is a `requests` POST with `timeout=120`, which bounds the
  connect and **each socket read**, not the whole call (`invoker.py` 665-675,
  `config.py` 190). The agent answers with one JSON body after its handler
  returns, so in practice the agent has 120 s from arrival. There are **no
  retries** (`safe_http.py` 317-355).
- Any non-200 status and any JSON-RPC `error` becomes a `RuntimeError`
  (`invoker.py` 684-711). The orchestrator reports it to the model and the
  customer as a generic "unexpected error" with `failure_class="permanent"`,
  and adds the agent to `failed_agent_ids`: later prompts say "Do NOT route to
  these agents — they failed permanently this session"
  (`orchestrator_tools.py` 1519-1520, 3794-3806; `orchestrator.py` 369-373).
  Only `error.code` and `error.message` are read; `error.data` is ignored.
- A call the orchestrator gives up on is abandoned, not cancelled
  (`orchestrator_tools.py` 1078-1082, 2230-2233, 2286-2299). Its thread keeps
  reading until the reply or the 120 s read timeout, so **the agent sees no
  disconnect before 120 s**, even when the orchestrator stopped waiting
  earlier (its wait is clamped to the turn's remaining budget, `_budget_for`,
  195-211).
- `contextId` on a task is the per-(conversation, agent) id, or omitted when it
  cannot be resolved. Gjallar's self-evaluation question carries the shared
  conversation id instead (`orchestrator_tools.py` 3034 through
  `agent_evaluator.py` 445), and registration's probe carries none
  (`registration.py` 1695-1711).
- The invocation proof signs `{nonce, taskId, agentDid, messageHash}` and no
  time (`credential_service.py` 375-387), so a proof checked after a wait is
  never stale; checking the same proof twice fails as a replay
  (`src/gjallar/signing.py` 387-388). The history-callback token lives
  120 + 60 = 180 s (`invoker.py` 622).

The consequence that shapes this design: **a refused task costs the agent the
rest of that chat session, exactly as a timed-out one does.** So the SDK should
make a task wait wherever waiting can still produce an answer in time, and
refuse only a task that cannot be answered in time anyway.

## Decisions for the owner

1. **Opt-in or on for everyone.** Recommended: opt-in in the SDK runtime,
   switched on with one line by the templates that keep memory (see "Where it
   lives"). The alternative is on by default with an opt-out.
2. **Defaults.** Recommended: `max_waiting=4` (one running + four waiting per
   conversation, which admits the measured 1+5 case) and `max_wait_s=60`.
3. **The overlap warning, on for everyone.** Recommended: yes. With the gate
   off, the SDK logs once per process when two tasks of one conversation
   overlap, so agents already deployed find out without a behaviour change.

Everything else below follows from those three and is the recommendation
unless the owner says otherwise.

## Where it lives (question a)

| | Template code | SDK runtime, opt-in (recommended) | SDK runtime, on by default |
|---|---|---|---|
| Who is protected | projects generated after the release | agents that switch it on: new templates, one line for old ones | every agent, on upgrade |
| Fixable later | no: the code lives in operator repos | yes, with an SDK upgrade | yes |
| Copies | 3+ templates x 2 languages, sync and async variants | one per SDK | one per SDK |
| Cost to stateless agents | none | none | parallel `ask_agent` calls run back to back; a burst past the bounds is refused, and a refusal drops the agent for the session |

Template code is rejected: a lock written into `gjallar_deploy.py` can never be
corrected by an SDK release, and it would be written six times in two
concurrency models.

On-by-default is not recommended, for two reasons. First, guide 07 tells
operators that handlers stay stateless because the network sends the history.
Serializing those agents costs latency and adds a new way to be refused, and
with the network's rules a refusal removes the agent from the session. Second,
it changes the timing of every agent in a minor release. The protection it
would add for agents generated before this release is instead delivered by the
overlap warning (decision 3), which tells those operators the one line to add.

## The gate

### Where in the pipeline

The gate is a new layer of the harness pipeline in both SDKs, owned by the
pipeline object (one per agent, like task health):

```
Size -> Rate -> [task slot] -> Signature -> question? --yes--> task health / eval_llm or handler   (never gated)
                                               |
                                               no
                                               v
                                    SERIAL TASKS GATE (wait for the conversation's turn)
                                               v
                                    Input -> Recall -> needs instruction -> handler -> Output
                                               v
                                    release the gate, then the slot
```

- **After the signature gate.** `contextId` is unsigned and chosen by the
  caller (`harness/guards.ts` says so; `RateLimitGuard` refuses to key on it
  for the same reason). Checking the signature first means only an
  authenticated task can hold a place in a conversation's queue in strict
  mode, and the proof is verified exactly once (a second check would be a
  replay).
- **Tasks only.** Gjallar's question never waits: it has about 20 s, it has
  its own slots when `eval_llm` answers it, and it carries a different
  `contextId` anyway. A question the main handler answers is not gated either;
  every memory-keeping template routes questions to `eval_llm`.
- **Inside the task slot.** A waiting task keeps the handler slot it already
  holds. This is what keeps the gate's memory bounded without a new limit (see
  "Caps and memory"), and it keeps the change to one place in each SDK. The
  cost is stated under "Interactions".
- **Task health measures after the wait.** The gate wraps the whole task path,
  so the call's start time task health records is taken when the handler
  actually starts, not when the task began waiting.

### Behaviour

- The key is `ctx.context_id` exactly as the server parsed it
  (`message.contextId`, else `params.sessionId`, else a minted UUID). A task
  with no id gets a fresh one and so never waits.
- A task whose conversation has nothing running starts at once. Otherwise it
  joins that conversation's queue; tasks start in arrival order, and the
  finishing task hands the gate straight to the next one.
- A task that finishes, raises, or returns a need releases the gate.
- The gate covers one process. Several replicas or `uvicorn --workers N` each
  have their own gate (and, with an in-memory checkpointer, their own memory);
  a checkpointer shared across processes needs routing by `contextId` or the
  store's own concurrency control. The docs say so.

### How each SDK waits

- **pip.** The pipeline runs in a handler-pool worker thread
  (`anyio.to_thread.run_sync`), for sync and async handlers alike. So the gate
  waits there, with `threading` primitives: a per-conversation FIFO of waiters
  under one lock. An `asyncio.Lock` on the shared worker loop would cover only
  `async def` handlers — a plain `def` handler runs on the worker thread and
  never touches that loop — and the worker thread would be held either way.
- **npm.** The gate is a promise hand-off on the one event loop, the same
  hand-off shape as the handler `Semaphore` in `server.ts`.

The two primitives differ; what a caller observes (order, bounds, refusals,
envelopes) is identical and pinned by shared vectors. That is an ecosystem
adaptation, not an accepted deviation.

## Bounded waiting (question b)

A task waits at most `max_wait_s` (default 60) from the moment it reaches the
gate. A task still waiting then is refused and never reaches the handler, so
it writes nothing to memory.

Why 60: the network's 120 s read timeout covers waiting and running together.
A task that starts after 60 s has less than 60 s left to answer, and one that
misses costs the agent the session just as a refusal does, but also writes an
exchange into memory that the network never received. Sixty leaves a typical
task (seconds to a few tens of seconds) its full time, and stays far inside
the 180 s history-callback token.

The refusal is a `HarnessReject`, so it uses the existing envelopes:

| | Value |
|---|---|
| HTTP status | 409 |
| JSON-RPC code | -32004 (next after -32001 signature, -32002 size, -32003 rate) |
| `reason` | `conversation_busy` |
| `what` | queue full: "this conversation already has 5 tasks running or waiting" (1 + `max_waiting`); waited too long: "this conversation's earlier task was still running after 60s" |
| `why` | "tasks of one conversation run one at a time, so that overlapping tasks cannot overwrite each other's memory" |
| `fix` | "send the conversation's next task after the previous one answers, or raise SerialTasks(max_waiting=...)" / "...SerialTasks(max_wait_s=...)" |

The exact strings are pinned in the vectors file and identical in both SDKs,
as the rate-limit texts are today. 409, not 429 or 503: the conversation is
busy, the agent is neither rate limiting nor unhealthy. Today's network reads
every status the same way, so the choice matters only to future network
handling and to logs.

**Not solved, and said plainly in the docs:** a task that has started still
runs to the end after its caller gives up, and still writes its exchange to
memory. The next turn may then see an answer the customer never got. This is
today's behaviour, not something the gate adds. The SDK cannot cancel a
running handler safely: its tools may be half done, and a Python thread cannot
be cancelled.

**Not built: a "has the caller hung up?" check.** The network never closes the
connection before 120 s, and the wait bound refuses at 60 s, so for Gjallar the
check would never fire. For pip it would also need Starlette's
`is_disconnected()` called back from the worker thread, and a false "gone"
behind an operator's middleware would drop a live task and cost the agent its
session. The real fix is the network telling the agent its deadline (network
follow-up 3).

## Caps and memory (question c)

- **Per conversation:** at most `max_waiting` tasks wait (default 4). One more
  is refused at once with the queue-full text. This bounds how many handler
  slots one conversation can hold: 1 + `max_waiting`, 5 of the default 64.
- **The map:** an entry exists only while a task of that conversation is
  running or waiting, and is removed when the last one releases. There is no
  time-based eviction: evicting a live entry would let two tasks run at once
  again without anyone noticing. Because a task waits inside its slot, the map
  never holds more entries than there are task slots
  (`GJALLAR_HANDLER_CONCURRENCY`, default 64), however many distinct ids
  callers invent — for tasks that arrive through the SDK's server; code that
  calls the pipeline directly brings its own concurrency. An id's length is
  already capped by the body limit.
- **Ids a caller invents:** a fresh id never waits and never grows a queue,
  so minting ids gains an attacker nothing here. Request floods stay the rate
  limiter's job.

## Interactions (question d)

| With | Behaviour |
|---|---|
| Rate limit (per client IP) | Counted on arrival, before the gate, as now. A task that waits or is refused was billed once. |
| Task slots (`GJALLAR_HANDLER_CONCURRENCY`) | A waiting task keeps its slot. So a conversation can hold up to 1 + `max_waiting` slots, and with a small slot count it can delay other conversations until its first task finishes; no deadlock, because a task takes its slot before the gate and never the reverse. Operators who lower the slot count should keep it above 1 + `max_waiting`. With `=1` the gate never has waiters. |
| Question slots | Untouched: questions are never gated. |
| Signature gate | Runs first; unsigned tasks in strict mode are refused with 401 before they can queue. |
| Task health | A refusal is a `HarnessReject`, which task health never counts. The recorded start is after the wait. |
| Needs (`NeedInput`) | A continuation carrying answers is a task of the same conversation and is gated like any other. |
| Recall and input validators | Run after the gate, so a refused task spends nothing on them. |
| Direct route (`{"message", "context_id"}`) | Goes through the same dispatch helper, so it is gated too. |
| Several agents in one process | Each pipeline has its own gate. |

Rejected alternative: wait *before* taking a slot and give the slot back while
waiting. It would stop waiting tasks from holding slots, but in pip it splits
the pipeline into two thread hops (signature, then everything else), takes a
second slot per task, must carry "already verified" across without checking
the proof twice, and then needs its own bound on waiters. It pays off only when
slots are saturated. Revisit it if the wait log (below) shows saturation.

## The overlap warning

With the gate off, the pipeline still counts each conversation's tasks in
flight, at the same place (after the signature gate, tasks only), using the
same map. The first time a second task of one conversation starts while one is
running, the SDK logs once per process at WARNING, then at DEBUG, the pattern
`_loops.py` uses for crossed loops:

> Two tasks of one conversation ran at the same time. If this agent keeps
> memory per conversation (a LangGraph checkpointer, or a session or store
> keyed on the context id), they can overwrite each other's memory: pass
> serial_tasks=True. A stateless agent can ignore this.

(npm names `serialTasks: true`.) It changes no behaviour. With the gate on,
each task that had to wait logs one INFO line with how long it waited, next
to the existing proof-of-life lines, so operators can tell whether 60 s and 4
fit their traffic.

## API surface

pip:

- `SerialTasks(max_waiting: int = 4, max_wait_s: float = 60.0)`, a frozen
  dataclass validated at construction like `TaskHealth`:
  `max_waiting` an integer >= 0 (not a bool), `max_wait_s` a finite number
  > 0. Exported from `gjallar` and `gjallar.harness`.
- `HarnessConfig.serial_tasks: SerialTasks | None = None` (off). Anything but
  a `SerialTasks` or `None` raises `TypeError("invalid serial_tasks: expected
  a SerialTasks or None")`.
- `build_agent` / `serve` / `define_agent(..., serial_tasks=...)`: `True`
  means `SerialTasks()`, `False` or `None` means off, a `SerialTasks` is used
  as given; not passing it keeps whatever `harness=` says (the `auto_needs`
  sentinel pattern).

npm: `SerialTasks` (`maxWaiting`, `maxWaitS`), `HarnessConfigInit.serialTasks`
(`SerialTasks | SerialTasksInit | null`, off when absent), and
`serialTasks?: boolean | SerialTasksInit | SerialTasks` on `buildAgent` /
`serve` / `defineAgent`. Error texts identical to pip's, with `null` for
`None`, as task health does.

## Templates

- Switched on (`serial_tasks=True` / `serialTasks: true`, with a two-line
  comment saying why): pip `langgraph`, npm `langgraph`, npm `langchain`. The
  npm adapter spec gets a `serialTasks` flag next to `usesContext`, rendered in
  the shared `defineAgent({...})` block.
- Measured first, as a step of the implementation plan: pip `google-adk`
  (`InMemorySessionService`), with the same 1+5 script. It is switched on if
  turns are lost or interleaved.
- Left off: pip `bedrock` (the session lives at AWS and cannot be measured
  offline; the docs mention it), and every template without per-conversation
  memory. The `custom` template's comment on `ctx.context_id` mentions the
  option.
- Projects generated before this release get nothing automatically; the
  CHANGELOG, the guides and the overlap warning tell them the one line to add.
- Coordination: sibling worktree `goofy-brahmagupta-fc5983` has uncommitted
  edits to `src/gjallar/_adapter_sources.py`. The template change is made on
  top of whatever lands first, and the combination is proven in scratch before
  hand-off.

## Tests (question e)

Mirrored: `tests/test_serial_tasks.py` and `typescript/tests/serialTasks.test.ts`,
plus the existing template suites.

- **Shared vectors, `tests/vectors/serial_tasks.json`** (the state machine,
  written once, replayed by both suites with a fake clock, as
  `task_health.json` is): defaults; invalid policies with their exact error
  texts; the refusal envelope texts; scripted scenarios of arrivals, finishes
  and clock ticks with the expected start order, refusals and map size after
  each step.
- **Through the real server, both SDKs:**
  - a handler doing read-modify-write on a store keyed by `contextId`, with an
    await between the read and the write. Gate off: an update is lost (this
    pins the bug). Gate on: all six turns land, in arrival order;
  - tasks of different conversations still run at the same time;
  - a question flagged `self_evaluate` with a busy task's `contextId` is
    answered while that task holds the gate;
  - the queue-full and waited-too-long refusals: HTTP 409, `-32004`,
    `conversation_busy`, the pinned texts; the handler is not called, task
    health does not count them, and the rate limiter billed once;
  - strict mode: an unsigned task for a busy conversation gets 401 at once,
    without waiting;
  - a handler that raises hands the gate to the next task;
  - a task with no `contextId` never waits; the direct route is gated;
  - the map is empty once all tasks finish;
  - the overlap warning: WARNING once, then DEBUG, and nothing with the gate
    on.
- **Templates:** pip and npm template tests assert the line appears exactly
  in the switched-on templates; `scaffoldTypecheck.test.ts` still compiles
  them under `tsc` strict; `conversationMemory.test.ts` still executes the
  generated langchain handler.
- **Acceptance, once, in scratch** (langgraph is not a dev dependency of
  either SDK): re-run the 2026-09-29 measurement (1 + 5 turns, pip
  `InMemorySaver`, npm `MemorySaver`, npm `createAgent`) through the generated
  templates with the gate on; expect 6 of 6. Record the result in the
  hand-off.
- **Gates:** `pytest tests/ -q`; `cd typescript && npx tsc --noEmit && npx
  vitest run`; `typescript/scripts/cross_check.py` (the card does not change,
  but THE ONE RULE requires it).

## Docs (question f)

- `typescript/DESIGN.md`: `HarnessConfig` defaults (`serialTasks` off); the
  pinned 409 / -32004 / `conversation_busy` envelope; the pipeline order; a row
  in the concurrency section's table for a task waiting for its conversation,
  and the pip-thread / npm-promise note above.
- `docs/guides/05-declaring-capabilities-and-security.md`: the pipeline
  diagram and defaults table gain the gate. The table's rate-limit row also
  gets fixed: it says the limit is "keyed by `contextId` with client-IP
  fallback", but the code keys on the client IP only and refuses `contextId`
  on purpose.
- `docs/guides/01-quickstart.md`: the read-modify-write snippet gets a
  sentence on overlapping tasks and the option.
- `docs/guides/07-existing-agents.md`: the "handlers stay stateless" paragraph
  says what to switch on when a framework keeps its own memory.
- `docs/glossary.md`: a "Serial tasks" entry.
- CHANGELOG paragraph, and the Seam B note for `gjallar-api/COORDINATION.md`
  (new refusal code), handed to the batch integrator and the owner; this
  change edits neither file.

## Network follow-ups (gjallar-api, not in this change)

1. Do not send one agent overlapping tasks of one conversation: dedupe
   `ask_agent` calls to the same agent within one response and ids in
   `ask_multiple_agents`, or hold a per-(conversation, agent) guard. This fixes
   the cause for every agent, including ones that never opt in.
2. Read `error.data.reason` and treat `conversation_busy` as transient: do not
   add the agent to `failed_agent_ids` for it.
3. Send the agent its deadline (the budget `_budget_for` already computes) in
   `metadata.gjallar`, so the SDK can refuse a task that cannot finish in
   time instead of relying on a fixed 60 s.

## Considered and not chosen

- A lock in template code; on by default (both above).
- Refuse any overlap (`max_waiting=0` as default): every refusal drops the
  agent for the session, and parallel `ask_agent` calls are distinct
  questions the orchestrator wants answered. Still allowed as a setting.
- Answer duplicate in-flight tasks (same `contextId` and `messageHash`) with
  one handler run. It needs rules for needs tied to the first task's id,
  replayed errors and task-health counting, and the network adds the history
  block to each message, so a resend often does not match. A candidate
  follow-up, not part of this change.
- Drop a queued task when a newer one arrives: right for cancel-and-resend,
  wrong for parallel questions, and the SDK cannot tell them apart.
- Changing how memory is stored (append-only logs, compare-and-swap
  checkpoints): the memory belongs to the operator's framework, not the SDK.
- Leases that expire while a task runs: the next task would run alongside it,
  which is the bug again.
