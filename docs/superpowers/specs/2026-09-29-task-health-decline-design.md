# Task health: decline Gjallar's question while recent tasks keep failing

Status: design approved by the owner on 2026-09-29 (approach A, all four
design sections). Target release: 0.32.0, after 0.31.0 publishes. Both SDKs.

## Problem

Before Gjallar routes some tasks it asks each candidate agent "can you do
this?": a `message/send` flagged `metadata.gjallar.intent="self_evaluate"`.
Since 0.30.0 an agent can answer that question with `eval_llm`, a cheap model
call, so the question never runs the main handler's tools or paid APIs. 0.31.0
wires `eval_llm` into every tool-running `gjallar init` template.

The main handler can then break in a way retrying will not fix while the
evaluator still works. OpenAI removed the Assistants API on 2026-08-26 and
every call to it now answers 404. An agent in that state answers "yes",
passes registration — whose probe the evaluator declines without touching the
handler — and fails every task it is given.

## What the network does with each answer (gjallar-api, verified)

- Only an explicit `can_handle: false` removes an agent from a round. A reply
  with no verdict, a JSON-RPC error, a non-200 or a timeout is read as "not
  answered": `can_handle` is forced true and confidence guessed at 0.5, so the
  agent stays eligible (`app/services/pipeline/broadcast.py`, the
  `EvaluationResult` construction and the decline filter below it). The "no"
  must therefore be the existing decline verdict, and the path that sends it
  must not be able to fail.
- The question is sent only on `decide` rounds and plan decomposition. The
  default `match` routing, a clear sole candidate, direct mode and Connect send
  tasks without asking (`orchestrator_prompts.py`, fidelity rules;
  `discovery.py`, direct-invoke shortcut).
- Registration's probe (`message/send`, text `probe`, flagged
  `self_evaluate`) passes on HTTP 200 with a JSON body and no `error` member.
  It was hardened specifically to reject an agent whose handler raises on
  every call (`registration.py`). There is no re-probe after registration.
- A failed task is remembered for one orchestrator turn and never written to
  the agent's reputation.
- The decline's `reasoning` (up to 400 characters, sanitized) is shown to the
  orchestrator model and to customers in the transparency drawer.

## What the SDK can observe (verified)

- Every `gjallar init` template the research checked lets a vendor failure
  escape the handler as an exception, and nothing in either SDK catches it
  before the server turns it into `-32000 "Internal handler error
  (<ExceptionClass>)"` (HTTP 500 on the direct route).
- An HTTP status cannot tell "the vendor removed the endpoint" from "this
  customer asked for an order that does not exist": 401, 403 and 404 are the
  codes customer input produces, and several failures carry no status at all.
  Time can: a removed API never succeeds again, while a missing order sits
  between successful tasks.

## Decision

Approach A, a failure streak, with the owner's choices on 2026-09-29: the
registration probe gets a JSON-RPC error while tripped, and every task failure
that reached the handler counts, whatever the signature mode.

Rejected: an operator-supplied readiness check (B) — a check aimed at a
different endpoint than the handler passes during the outage, and it edits
every template; classifying failures by HTTP status (C) — the categories that
trip fastest are the ones customers cause.

## The rule

The SDK keeps, per agent process, the current run of task failures: its
length, the conversations it came from, when its first and latest failure
happened, when the agent tripped, and the current cooldown.

A task outcome is everything from the handler call through the operator's
output filters, on a call that is not Gjallar's question:

- failure: it raised an `Exception` other than `HarnessReject`;
- success: it returned a reply or a `NeedInput`;
- not counted: guard rejections and input validators (they run before the
  handler and judge one request), `HarnessReject`, and cancellation
  (`BaseException` that is not an `Exception`: `KeyboardInterrupt`,
  `SystemExit`, `asyncio.CancelledError`).

States and transitions:

- Healthy. A failure extends the run; a success clears it. The agent trips
  when the run has at least `trip_after` failures, from at least
  `min_conversations` distinct conversations (`context_id`), with at least
  `min_span_s` seconds between the run's first and latest failure.
- Once tripped, only outcomes of calls that started at or after the latest
  trip count. A call that began before the outage cannot heal the agent, and a
  stale failure cannot re-trip it.
- Tripped vs trial is not kept by a timer. Whenever it is asked, the agent is
  in trial if at least the current cooldown has passed since the last counted
  failure, and tripped otherwise.
- A counted success in either state heals the agent: back to healthy, run
  cleared, cooldown reset.
- A counted failure during trial trips it again at that moment and doubles the
  cooldown, up to `max_retry_after_s`. A counted failure while tripped moves
  the last failure forward, so the next trial moves later; it does not double.
- A restart clears everything. A redeploy is how an operator fixes a removed
  API, and remembered state would keep the fixed agent declining.

Defaults: `trip_after=3`, `min_conversations=2`, `min_span_s=60`,
`retry_after_s=120`, `max_retry_after_s=1800`. Valid values: `trip_after` an
integer >= 1; `min_conversations` an integer from 1 to `trip_after` (more
could never be reached); `min_span_s` >= 0; `retry_after_s` > 0;
`max_retry_after_s` >= `retry_after_s`; every number finite. Anything else
raises `ValueError` naming the field.

## What the network sees

| State | Gjallar's question | Registration's `probe` | A task |
|---|---|---|---|
| healthy, trial | unchanged: `eval_llm`, or the handler if there is none | unchanged | runs |
| tripped | the decline below; no model or handler call | `-32000 "Internal handler error (RecentTasksFailed)"` | runs; a counted success heals |

- The decline is `decline_verdict(TRIPPED_REASONING)`, built once, the same
  bytes from both SDKs:
  `{"confidence": 0.0, "can_handle": false, "reasoning": "This agent is not
  taking tasks right now: its recent tasks failed.", "capabilities_matched":
  []}`. Customers can read the sentence, so it names no error.
- A flagged (or recognised) message whose text, stripped, is exactly `probe`
  gets the error; every other one gets the decline. Matching the exact word
  fails safe: the question's wording is not a wire contract, and if a future
  question lost its markers a marker-based test would answer real questions
  with an error, which the network reads as "yes". At worst the exact-word
  test gives the probe a decline, which passes.
- The error is `RecentTasksFailed`, raised by the pipeline and carried by the
  server's existing handler-error path; `gjallar verify` prints
  `JSON-RPC error -32000: Internal handler error (RecentTasksFailed)`. The
  server logs it as one warning line instead of a traceback.
- The rule applies whether or not the agent has `eval_llm`. Without one, a
  question reaches the broken handler today and its error reads as "yes".
- The check runs after the size, rate and signature guards and before the
  operator's input validators. The answer uses none of the text but the probe
  word, and a validator that raised, hid the probe or rewrote a question into
  it would turn the decline into an error, which the network reads as "yes".

## Where it lives

| Piece | Python | TypeScript |
|---|---|---|
| Policy, pure transitions, monitor | `src/gjallar/harness/task_health.py` (new) | `typescript/src/harness/taskHealth.ts` (new) |
| Wiring at the question/task fork | `harness/__init__.py`, `compose()._Pipeline.run` | `harness/pipeline.ts`, `composePipeline().run` |
| Setting | `HarnessConfig.task_health: TaskHealth \| None` | `HarnessConfig.taskHealth: TaskHealth \| null` |
| Warning instead of traceback | `server.py`, `_handle_message_send` | `server.ts`, the message/send error path |

- The transitions are pure functions over a frozen state record and an
  explicit time; the monitor holds the current record and swaps it. Python
  guards the swap with one lock (handlers run on up to 64 worker threads);
  TypeScript needs none.
- `None` / `null` switches the rule off. Bad values fail at construction, as
  `rate_limit` does. No `serve()` keyword: the setting is reached through
  `harness=`, as `auto_recall` is.
- Times are monotonic seconds.

## Operator signal

One warning per change of state, never one per decline:

- tripped: the count, the exception class names seen (at most five) with how
  often each, how long the run lasted, and how long until the agent is offered
  again. Durations, not clock times: a wall-clock time would print differently
  in each language and time zone, and the log text is pinned to be identical;
- tripped again, after a failed trial: the error and the new, longer wait;
- trial: that the agent answers normally again and the next task decides;
- healed.

## Parity and tests

- `tests/vectors/task_health.json`: timed event sequences with the expected
  state after each step, plus the decline bytes and the error class name.
  Replayed by `tests/test_task_health.py` and
  `typescript/tests/taskHealth.test.ts`, as `invocation_proof.json` is.
- Pipeline tests in both SDKs: a tripped question calls neither `eval_llm`
  nor the handler; the probe raises `RecentTasksFailed`; tasks still run while
  tripped; guard rejections and input validators do not count; `NeedInput`
  counts as success; cancellation counts as nothing; the straggler rule;
  agents without `eval_llm`; `task_health=None`.
- Server wire tests in both SDKs: the exact decline bytes and the exact
  `-32000` text over `/a2a`; the direct route counts.
- Python: many concurrent tasks against one monitor.
- Gates: `pytest tests/ -q`, `npx tsc --noEmit`, `npx vitest run`,
  `typescript/scripts/cross_check.py` (unchanged card and envelope, so it
  should pass as it is).
- Found in review: the npm direct route read `session_id` where Python has
  read `context_id` since 0.17.0, so the same calls counted as different
  conversations in each SDK. npm reads `context_id` now.

## Docs

`typescript/DESIGN.md` (module map, pinned defaults, accepted deviations),
`docs/glossary.md` (a "Task health" entry), the `eval_llm` docstrings in both
SDKs, a paragraph in the quickstart's self-evaluation section, and a bullet in
the registration guide on what `RecentTasksFailed` from `gjallar verify`
means. The CHANGELOG paragraph goes to 0.32.0's integrator; version files,
`CHANGELOG.md` and `tasks/todo.md` are left to them.

## Limits

- Most tasks never meet the question. A tripped agent still receives
  `match`-routed, sole-candidate, direct-mode and Connect tasks and still fails
  them. The rule narrows the harm to `decide` rounds and plans.
- An agent broken from its first request registers: nothing has failed yet.
- State is per process. With N workers each trips on its own failures; a
  scale-to-zero instance may restart before it trips.
- A failure that does not raise is invisible: a hung vendor call (the SDK
  enforces no handler timeout) or a framework that turns an error into a
  reply.
- A false trip is bounded, not prevented: on a quiet agent, two customers
  whose inputs make the handler raise can keep it out of `decide` rounds for
  one cooldown.
- Without `GJALLAR_PUBLIC_URL` (signature mode `warn`, or `open`) anyone can
  send the agent tasks. Anyone who can make the handler raise can then trip
  it, and — since a failure while tripped moves the trial later — keep it
  tripped for as long as no real task succeeds; a real task routed without
  the question still heals it. In strict mode only the network's signed calls
  reach the handler. Counting only verified calls would close this, but no
  real network proof verifies without a public URL, so the rule would be off
  there; the owner chose to count every failure.

## Follow-ups outside this change

- gjallar-api: re-send the registration probe on a schedule and skip agents
  that fail it in default routing — with this rule the probe carries the
  agent's task health, so that would cover the routes that never ask, with no
  wire change. Remember failed agents across turns.
- gjallar-api: calibration pairs a task with the agent's latest claimed
  confidence from the last hour, whatever it was claimed for; a decline's 0.0
  makes the success that heals the agent read as a confident miss.
- `docs/glossary.md`, "Post-hoc enforcement": says misbehaving agents are
  demoted off the network; nothing does that automatically today.
- `EVALUATION_UNAVAILABLE` also reads as "yes" on the network.
