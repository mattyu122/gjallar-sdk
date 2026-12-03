/**
 * SDK-side protocol models.
 *
 * The unified A2A contract (`POST /a2a` with method `SendMessage`) means
 * operators don't construct A2A envelopes by hand. The SDK does that for them.
 * What stays here is the small set of types operators actually touch:
 *
 *   - `AgentContext` — passed to a context-aware invoke handler.
 *   - `Capability` / `InvokeRequest` / `InvokeResponse` — the class-based
 *     `GjallarAgent` + `agent.onInvoke` shape. The `serve()` entry point
 *     accepts plain strings instead, so most new code never touches these.
 */

/**
 * Invocation context passed to the invoke handler.
 *
 * The SDK dispatcher populates `contextId`, `taskId`, `messageId` when the
 * caller sent one, and, on a continuation, `answers`. Gjallar puts this
 * agent's earlier exchanges with it INTO the message text (see the "What we
 * said before" section written server-side): what Gjallar asked and what the
 * agent answered, never the customer's own conversation with Gjallar. Operator
 * handlers don't need to manage per-conversation state.
 *
 * `contextId` is the A2A `contextId` — stable across all turns of a
 * conversation. Safe to use as a key for any per-conversation caching you do
 * inside your handler. (There is no `id` property; this comment named one
 * until 0.23.0, mirroring the same error in the Python `models.py`.)
 *
 * `taskId` is the A2A task id — unique to a single invocation, so it
 * identifies one turn rather than the conversation it belongs to. On an A2A
 * 1.0 first send the caller names none and the SDK mints it; a continuation
 * carries the one this agent returned.
 */
export interface AgentContext {
  contextId: string;
  taskId: string;
  /**
   * The caller's `messageId` for this message; absent when it sent none. A
   * 1.0 invocation proof binds it (a first send has no task id to bind).
   * Python's `ctx.message_id`, which is "" in that case.
   */
  messageId?: string;
  /**
   * Answers Gjallar attached on a continuation of a task this agent left in
   * `input-required` (see `needs.ts`), by field. Absent or empty on a first
   * send. Also rendered into the message text as an `[ANSWERS …]` block,
   * which is the copy the invocation proof signs.
   */
  answers?: Record<string, Answer>;
}

/**
 * One answer to a need, with where Gjallar got it.
 *
 * `source` is `user_confirmed` (the user answered, by button or by typing),
 * `request` (a field on the request: time zone, locale) or `prior_answer`
 * (the user answered the same field earlier in the conversation). An agent
 * about to act on the user's behalf — book, pay — may insist on
 * `user_confirmed`.
 */
export interface Answer {
  value: string;
  source: string;
  /**
   * Every option picked for a need asked with `multiple: true`, in the
   * options' order; `value` is then those picks joined by `", "`. For any
   * other answer it is `[value]`. `parseAnswers` always sets it; it is
   * optional so an answer written by hand stays valid (Python's default) —
   * read it through `answerValuesFor`, which supplies the default.
   */
  values?: readonly string[];
}

/** The value Gjallar sent for `field`, or null. */
export function answerFor(ctx: AgentContext, field: string): string | null {
  return ctx.answers?.[field]?.value ?? null;
}

/**
 * Every option the user picked for `field`, or null. For a need asked with
 * `multiple: true`; a single answer is a one-item list, so this reads any
 * need, and copes with a Gjallar that answered a multi-choice need with one
 * pick.
 */
export function answerValuesFor(ctx: AgentContext, field: string): readonly string[] | null {
  const found = ctx.answers?.[field];
  if (!found) return null;
  if (found.values?.length) return found.values;
  return Object.freeze(found.value ? [found.value] : []);
}

/**
 * A single capability an agent advertises on the network — the WIRE model.
 *
 * This is the shape that goes on the agent card, so its fields must stay a
 * subset of the server's `GjallarCapability` (`gjallar-api` enforces this as
 * Seam-B contract #1 — see `scripts/check_sdk_schema.py`). Do NOT add
 * builder-local fields here.
 *
 * For a *verifiable* capability (one carrying a probe), declare a
 * `CapabilitySpec` (see `capabilities.ts`) instead — that carries the
 * builder-local metadata and never touches the card. The simple API accepts
 * plain strings, dicts, `Capability`, and `CapabilitySpec` interchangeably.
 */
export interface Capability {
  /** Capability identifier (e.g. "reservations"). */
  id: string;
  /** Human-readable name (defaults to "" in the Python wire model). */
  name?: string;
  /** What this capability does. */
  description?: string;
  tags?: string[];
}

/**
 * A2A send payload — the actual task-execution request.
 *
 * Convenience wrapper for the subset of A2A envelope fields most handlers
 * care about. The library's `/a2a` route unwraps the full JSON-RPC envelope
 * into this shape before handing off to `agent.onInvoke` in the class-based
 * API.
 */
export interface InvokeRequest {
  message: string;
  sessionId?: string;
}

/**
 * Agent's response to an invocation.
 *
 * Convenience wrapper. Returning a bare `string` from your handler is also
 * supported — the library wraps either shape into the A2A envelope before
 * replying to Gjallar.
 */
export interface InvokeResponse {
  response: string;
  sessionId?: string;
}
