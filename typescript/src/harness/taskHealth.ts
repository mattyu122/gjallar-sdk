/**
 * Task health: decline Gjallar's question while this agent's recent tasks
 * keep failing (Python: `gjallar.harness.task_health`).
 *
 * With `evalLlm` a cheap model answers Gjallar's "can you do this?" and the
 * main handler never sees it, so a handler that has broken for good — the
 * vendor removed the API it calls — leaves an agent that answers "yes",
 * passes registration and fails every task. The SDK keeps the run of tasks
 * that failed in a row. Once `tripAfter` of them, from `minConversations`
 * conversations, span at least `minSpanS` seconds, the agent is tripped:
 * Gjallar's question gets a decline at once, from neither the model nor the
 * handler, and registration's bare `probe` gets `RecentTasksFailed`, which
 * the server sends as its usual `-32000` handler error. Tasks still run, and
 * one that succeeds heals the agent. `retryAfterS` after the last failure it
 * answers normally again and the next task decides; a failure then doubles
 * the wait, up to `maxRetryAfterS`.
 *
 * A run in time, not the error's type, because a 404 is what a removed API
 * answers and also what a customer asking for a missing order causes. A
 * decline, not an error, because Gjallar reads an error, a timeout or a
 * verdict-less reply as "yes, 50% sure". Every value the agent's own code
 * throws on a task, from the first input validator through recall, the
 * handler and the last output filter, is a failure: a `HarnessReject`
 * included (it leaves as an `AgentRefusal`), and so is a reply left blank
 * after the filters and the cap (`EmptyReply`). A reply or a `NeedInput` is a
 * success. Only the SDK's own guards (size, rate, signature) are neither, and
 * Gjallar's question is never counted. Once tripped, only calls that started
 * at or after the latest trip count. State lives in this process; a restart
 * clears it. The rules are pinned by ../../tests/vectors/task_health.json.
 */

import { declineVerdict, pyStrip } from "../evaluation.js";
import { logger } from "../logger.js";

export type Status = "healthy" | "tripped" | "trial";

/** Registration checks reachability with this word under the self-evaluation
 * flag; it is the one flagged message that gets an error. */
export const PROBE_TEXT = "probe";

/** Customers read this: Gjallar relays a decline's reasoning. It names no error. */
export const TRIPPED_REASONING =
  "This agent is not taking tasks right now: its recent tasks failed.";
export const TRIPPED_VERDICT = declineVerdict(TRIPPED_REASONING);

const MAX_ERROR_NAMES = 5;

/** A misspelled option is refused, as Python refuses an unknown keyword. */
const OPTIONS: ReadonlySet<string> = new Set([
  "tripAfter",
  "minConversations",
  "minSpanS",
  "retryAfterS",
  "maxRetryAfterS",
]);

/**
 * Registration's probe, answered while this agent is tripped. The server
 * sends it as `-32000 "Internal handler error (RecentTasksFailed)"`.
 */
export class RecentTasksFailed extends Error {
  constructor() {
    super("this agent's recent tasks failed");
    this.name = "RecentTasksFailed";
  }
}

export interface TaskHealthInit {
  readonly tripAfter?: number;
  readonly minConversations?: number;
  readonly minSpanS?: number;
  readonly retryAfterS?: number;
  readonly maxRetryAfterS?: number;
}

/** When a run of failed tasks trips the agent, and how long it waits. */
export class TaskHealth {
  readonly tripAfter: number;
  readonly minConversations: number;
  readonly minSpanS: number;
  readonly retryAfterS: number;
  readonly maxRetryAfterS: number;

  constructor(init: TaskHealthInit = {}) {
    for (const key of Object.keys(init)) {
      if (!OPTIONS.has(key)) throw new TypeError(`unknown task_health option '${key}'`);
    }
    // `!== undefined`, not `??`: an explicit null is refused, as Python's None is.
    this.tripAfter = init.tripAfter !== undefined ? init.tripAfter : 3;
    this.minConversations = init.minConversations !== undefined ? init.minConversations : 2;
    this.minSpanS = init.minSpanS !== undefined ? init.minSpanS : 60;
    this.retryAfterS = init.retryAfterS !== undefined ? init.retryAfterS : 120;
    this.maxRetryAfterS = init.maxRetryAfterS !== undefined ? init.maxRetryAfterS : 1800;
    // At construction, as rateLimit is: a bad value found on the first failure
    // would surface as a handler error that never names it.
    requireInteger("trip_after", this.tripAfter, "an integer >= 1", 1);
    requireInteger(
      "min_conversations",
      this.minConversations,
      "an integer from 1 to trip_after",
      1,
      this.tripAfter,
    );
    requireNumber("min_span_s", this.minSpanS, ">= 0", (v) => v >= 0);
    requireNumber("retry_after_s", this.retryAfterS, "> 0", (v) => v > 0);
    requireNumber(
      "max_retry_after_s",
      this.maxRetryAfterS,
      ">= retry_after_s",
      (v) => v >= this.retryAfterS,
    );
    Object.freeze(this);
  }
}

/** The run of failed tasks so far, and whether it tripped the agent. */
export interface HealthState {
  readonly failures: number;
  readonly conversations: readonly string[];
  readonly firstFailure: number;
  readonly lastFailure: number;
  readonly trippedAt: number | null;
  readonly cooldown: number;
  readonly errors: readonly (readonly [string, number])[];
}

export const HEALTHY: HealthState = Object.freeze({
  failures: 0,
  conversations: Object.freeze([]) as readonly string[],
  firstFailure: 0,
  lastFailure: 0,
  trippedAt: null,
  cooldown: 0,
  errors: Object.freeze([]) as readonly (readonly [string, number])[],
});

export interface FailureEvent {
  readonly now: number;
  readonly startedAt: number;
  readonly conversation: string;
  readonly error: string;
}

/** Healthy, tripped or in trial, worked out from the clock — never a timer. */
export function statusAt(state: HealthState, now: number): Status {
  if (state.trippedAt === null) return "healthy";
  return now - state.lastFailure >= state.cooldown ? "trial" : "tripped";
}

/** The state once a task whose call began at `startedAt` failed at `now`. */
export function afterFailure(
  state: HealthState,
  policy: TaskHealth,
  event: FailureEvent,
): HealthState {
  const trippedAt = state.trippedAt;
  if (trippedAt === null) {
    const grown: HealthState = Object.freeze({
      ...state,
      failures: state.failures + 1,
      conversations: withConversation(state.conversations, event.conversation, policy),
      firstFailure: state.failures === 0 ? event.now : state.firstFailure,
      lastFailure: event.now,
      errors: withError(state.errors, event.error),
    });
    return trips(grown, policy, event.now)
      ? Object.freeze({ ...grown, trippedAt: event.now, cooldown: policy.retryAfterS })
      : grown;
  }
  if (event.startedAt < trippedAt) return state; // began before the latest trip
  const counted: HealthState = Object.freeze({
    ...state,
    failures: state.failures + 1,
    lastFailure: event.now,
    errors: withError(state.errors, event.error),
  });
  if (statusAt(state, event.now) === "trial") {
    const cooldown = Math.min(state.cooldown * 2, policy.maxRetryAfterS);
    return Object.freeze({ ...counted, trippedAt: event.now, cooldown });
  }
  return counted;
}

/** The state once a task whose call began at `startedAt` succeeded. */
export function afterSuccess(
  state: HealthState,
  event: { readonly startedAt: number },
): HealthState {
  if (state.trippedAt !== null && event.startedAt < state.trippedAt) return state;
  return HEALTHY;
}

/**
 * What Gjallar's question gets while tripped: the decline, or an error for the
 * probe. The probe is told by its exact word, not by missing task markers —
 * were a question to lose its markers, a marker test would answer it with an
 * error, which Gjallar reads as "yes". The exact word fails safe.
 */
export function answerWhileTripped(message: string): string {
  if (pyStrip(message ?? "") === PROBE_TEXT) throw new RecentTasksFailed();
  return TRIPPED_VERDICT;
}

/**
 * A thrown value's class name, read the way server.ts reads it for the
 * `-32000` text. Kept here rather than imported: server.ts imports the
 * pipeline, which imports this module.
 */
export function errorName(e: unknown): string {
  if (typeof e === "object" && e !== null) {
    const name = (e as { constructor?: { name?: string } }).constructor?.name;
    if (name) return name;
  }
  return typeof e;
}

/** One agent's task health. Node runs one event loop, so no lock. */
export class TaskHealthMonitor {
  private state: HealthState = HEALTHY;
  private notedTrip: number | null = null;
  private noted: Status = "healthy";

  constructor(
    private readonly policy: TaskHealth,
    private readonly clock: () => number = () => performance.now() / 1000,
  ) {}

  /** When a task starts, on the clock `failed` and `succeeded` compare. */
  now(): number {
    return this.clock();
  }

  /** Whether Gjallar's question gets the decline now. */
  declining(): boolean {
    const now = this.clock();
    log(this.note(now, ""));
    return statusAt(this.state, now) === "tripped";
  }

  failed(event: {
    readonly startedAt: number;
    readonly conversation: string;
    readonly error: string;
  }): void {
    const now = this.clock();
    this.state = afterFailure(this.state, this.policy, { now, ...event });
    log(this.note(now, event.error));
  }

  succeeded(event: { readonly startedAt: number }): void {
    const now = this.clock();
    this.state = afterSuccess(this.state, event);
    log(this.note(now, ""));
  }

  /** One line per change of state, never one per decline. */
  private note(now: number, error: string): string | null {
    const state = this.state;
    const current = statusAt(state, now);
    if (state.trippedAt !== null && state.trippedAt !== this.notedTrip) {
      const first = this.notedTrip === null;
      this.notedTrip = state.trippedAt;
      this.noted = current;
      return first ? trippedNote(state) : trippedAgainNote(state, error);
    }
    if (state.trippedAt === null && this.notedTrip !== null) {
      this.notedTrip = null;
      this.noted = current;
      return HEALED_NOTE;
    }
    if (current === "trial" && this.noted !== "trial") {
      this.noted = current;
      return TRIAL_NOTE;
    }
    this.noted = current;
    return null;
  }
}

const TRIAL_NOTE =
  "Offering this agent to Gjallar again after its failures: the next task decides.";
const HEALED_NOTE = 'A task succeeded: answering Gjallar\'s "can you do this?" normally again.';

function trippedNote(state: HealthState): string {
  return (
    `${state.failures} tasks in a row failed (${errorList(state.errors)}) ` +
    `over ${duration(state.lastFailure - state.firstFailure)}. ` +
    'Answering Gjallar\'s "can you do this?" with a decline until a task succeeds; ' +
    `offering again in ${duration(state.cooldown)}.`
  );
}

function trippedAgainNote(state: HealthState, error: string): string {
  return (
    `A task failed again (${error}). Declining Gjallar's "can you do this?" again; ` +
    `offering again in ${duration(state.cooldown)}.`
  );
}

function errorList(errors: HealthState["errors"]): string {
  return errors.map(([name, count]) => `${name} ×${count}`).join(", ");
}

/** Whole seconds under 120, whole minutes under 7200, else whole hours — as Python. */
function duration(seconds: number): string {
  const whole = Math.floor(seconds);
  if (whole < 120) return `${whole} s`;
  if (whole < 7200) return `${Math.floor(whole / 60)} min`;
  return `${Math.floor(whole / 3600)} h`;
}

function log(note: string | null): void {
  if (note !== null) logger.warning(note);
}

function trips(state: HealthState, policy: TaskHealth, now: number): boolean {
  return (
    state.failures >= policy.tripAfter &&
    state.conversations.length >= policy.minConversations &&
    now - state.firstFailure >= policy.minSpanS
  );
}

/** Only whether the run reached minConversations matters, so keep no more. */
function withConversation(
  seen: readonly string[],
  conversation: string,
  policy: TaskHealth,
): readonly string[] {
  if (seen.includes(conversation) || seen.length >= policy.minConversations) return seen;
  return Object.freeze([...seen, conversation]);
}

function withError(errors: HealthState["errors"], name: string): HealthState["errors"] {
  if (errors.some(([known]) => known === name)) {
    return Object.freeze(
      errors.map(([known, count]) =>
        Object.freeze([known, known === name ? count + 1 : count] as const),
      ),
    );
  }
  if (errors.length >= MAX_ERROR_NAMES) return errors;
  return Object.freeze([...errors, Object.freeze([name, 1] as const)]);
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function requireInteger(
  name: string,
  value: unknown,
  rule: string,
  low: number,
  high?: number,
): void {
  // The guard stays in the condition, as in requireNumber, so `value` is
  // narrowed to a number for the comparisons without relying on an alias.
  if (
    !isFiniteNumber(value) ||
    !Number.isInteger(value) ||
    value < low ||
    (high !== undefined && value > high)
  ) {
    throw new Error(`invalid task_health.${name}: expected ${rule}`);
  }
}

function requireNumber(
  name: string,
  value: unknown,
  rule: string,
  ok: (v: number) => boolean,
): void {
  if (!isFiniteNumber(value) || !ok(value)) {
    throw new Error(`invalid task_health.${name}: expected a finite number ${rule}`);
  }
}
