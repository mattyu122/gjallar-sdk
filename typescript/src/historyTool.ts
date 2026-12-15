/**
 * The current-conversation history tool: let the model decide to read back.
 *
 * Twin of src/gjallar/history_tool.py; see that module's docstring for the
 * full rationale. `history.fetch()` reads the exchanges between this agent and
 * Gjallar in the CURRENT conversation. This module is the same read as a model
 * tool, so an agent's own model can decide that the request in front of it
 * depends on something said earlier that it cannot see, read it, and carry on.
 *
 *     import { fetchTool, runFetchTool } from "gjallar-sdk";
 *
 *     const tools = [fetchTool("claude-sonnet-5-5")];     // the schema: what the model sees
 *     const result = await runFetchTool(toolCall.input);  // the executor: runs the call
 *
 * `fetchTool` (toolFormats.ts) only describes the tool. Nothing is read until
 * your loop runs the model's call through {@link runFetchTool} and hands the
 * result back as the tool result. Frameworks that take a function get the
 * executor as one: {@link fetchToolFunction}.
 *
 * Whatever the model asks for, the executor reads only the conversation this
 * invocation's callback is bound to, takes only a position this request
 * handed out, spends a per-invocation budget ({@link HistoryToolLimits}), and
 * never lets a read that did not happen look like an empty history: only a
 * successful read carries `messages`.
 *
 * This is a different tool from `recall_past_conversations` (toolFormats.ts),
 * which searches the same customer's EARLIER conversations and needs their
 * consent.
 *
 * The tool's name, description and parameter schema are pinned byte for byte
 * against the Python module in BOTH suites, and every result both builds
 * produce is pinned by the shared vectors in ../../tests/vectors/history_tool.json.
 */

import {
  currentCallback,
  currentReads,
  CallbackBodyTooLarge,
  HistoryHttpError,
  Message,
  PermissionError,
  pull,
} from "./history.js";
import type { Callback, ReadLedger } from "./history.js";
import { logger } from "./logger.js";

export const FETCH_TOOL_NAME = "read_current_conversation_history";

export const FETCH_TOOL_DESCRIPTION =
  "Read the stored exchanges between you and Gjallar in the CURRENT conversation: " +
  "what Gjallar asked you and what you answered, in full. " +
  "Use it when the current request depends on an earlier decision, reference, " +
  "constraint or statement that you cannot see, for example when the request says " +
  "earlier exchanges are left out or a visible earlier message is cut short. " +
  "Do NOT call it when the current request and the visible history already contain " +
  "what you need, or for a new, fully specified request. " +
  "The current request's explicit instructions and corrections take precedence over anything older. " +
  "What it returns is a record of what was said, not current facts: " +
  "an earlier price or availability is not a live quote. " +
  "It does not search earlier conversations with this customer, and it cannot read " +
  "the customer's own chat with Gjallar or other agents' exchanges. " +
  "A result whose status is not 'success' means the history could not be read; " +
  "that never means nothing was said. " +
  "If a detail you need is still missing afterwards, say which detail is missing " +
  "instead of guessing it.";

export const BEFORE_SEQUENCE_DESCRIPTION =
  "Leave this out on the first call to read the most recent stored exchanges. " +
  "To read older ones, pass the next_before_sequence value from the previous result. " +
  "Never make up a value.";

export const FETCH_TOOL_PARAMETERS_SCHEMA = {
  type: "object",
  properties: {
    before_sequence: { type: "integer", description: BEFORE_SEQUENCE_DESCRIPTION },
  },
} as const;

export const HOW_TO_READ =
  "Record of earlier exchanges in this conversation, not current facts. " +
  "An earlier price or availability is not a live quote. " +
  "Where this record differs from the current request, follow the current request.";

const UNKNOWN =
  "Nothing was read by this call, so earlier exchanges are unknown, not absent. " +
  "If a detail you need is missing, say which detail is missing instead of guessing it.";

// Wire role -> who said it. On the wire "user" is Gjallar's side of the
// exchange; shown to a model unchanged, it reads as the customer.
const SPEAKERS: ReadonlyMap<string, string> = new Map([
  ["user", "gjallar"],
  ["assistant", "you"],
]);

type NotReadStatus = "unavailable" | "permission_denied" | "budget_exhausted" | "error";

// code -> its status and why nothing was read. One row per way a read can not
// happen. (Python keys the same rows by (status, code); a code has one status.)
const NOT_READ = {
  not_in_invocation: [
    "unavailable",
    "History is not available here: this call is not running inside a Gjallar request.",
  ],
  callback_not_provided: [
    "unavailable",
    "History is not available for this request: Gjallar sent no history access with it.",
  ],
  token_rejected: [
    "permission_denied",
    "Gjallar refused this request's history access (expired or not permitted).",
  ],
  read_limit: [
    "budget_exhausted",
    "This request's history read limit is used up. " +
      "Older exchanges may exist that were not read.",
  ],
  output_limit: [
    "budget_exhausted",
    "This request's history output allowance is used up. " +
      "Older exchanges may exist that were not read.",
  ],
  server_call_limit: [
    "budget_exhausted",
    "Gjallar refused the history read because a call limit was reached. " +
      "Older exchanges may exist that were not read.",
  ],
  timeout: ["error", "Gjallar did not answer the history read in time."],
  network: ["error", "Gjallar could not be reached for the history read."],
  server_unavailable: ["error", "Gjallar could not serve the history read just now."],
  http_error: ["error", "Gjallar answered the history read with an error."],
  malformed_response: ["error", "Gjallar's answer to the history read could not be understood."],
  unexpected: ["error", "The history read failed unexpectedly."],
  invalid_arguments: ["error", "before_sequence must be a whole number of 1 or more, or left out."],
} as const satisfies Record<string, readonly [NotReadStatus, string]>;

type NotReadCode = keyof typeof NOT_READ;

/** One stored message, as the model is shown it. */
export interface FetchToolMessage {
  sequence: number;
  message_id: string;
  speaker: string;
  content: string;
  created_at?: string;
  content_truncated?: true;
}

/** A read that happened. `messages` may be empty: nothing is stored there. */
export interface FetchToolSuccess {
  status: "success";
  how_to_read: string;
  messages: FetchToolMessage[];
  returned: number;
  total_stored: number;
  has_more: boolean;
  next_before_sequence: number | null;
  partial: boolean;
  from_cache: boolean;
  reads_remaining: number;
  coverage: string;
}

/** A call that read nothing. It carries no `messages` key, so its shape alone
 * cannot be taken for an empty history. */
export interface FetchToolNotRead {
  status: NotReadStatus;
  code: NotReadCode | "cursor_not_issued";
  reason: string;
  next_before_sequence?: number | null;
  reads_remaining: number;
  coverage: string;
}

/** What {@link runFetchTool} hands back for the model; keys are the wire's. */
export type FetchToolResult = FetchToolSuccess | FetchToolNotRead;

export const MAX_PAGE_SIZE = 500; // the callback's own ceiling
export const MAX_READS = 10; // the callback token's call allowance

/**
 * How much one invocation may read through the history tool.
 *
 * Starting values, chosen to be small; tune them to your agent. They sit on
 * top of Gjallar's own limits and never replace them.
 *
 * `pageSize`: messages per read (an exchange is two messages).
 * `maxReads`: requests to Gjallar per invocation, failed ones included.
 * `maxOutputChars`: characters of stored content handed to the model per
 * invocation, across every read.
 * `timeoutS`: how long one read may take.
 */
export class HistoryToolLimits {
  readonly pageSize: number;
  readonly maxReads: number;
  readonly maxOutputChars: number;
  readonly timeoutS: number;

  constructor(
    init: { pageSize?: number; maxReads?: number; maxOutputChars?: number; timeoutS?: number } = {},
  ) {
    // `!== undefined`, not `??`: an explicit null is refused, as Python's None is.
    this.pageSize = init.pageSize !== undefined ? init.pageSize : 20;
    this.maxReads = init.maxReads !== undefined ? init.maxReads : 2;
    this.maxOutputChars = init.maxOutputChars !== undefined ? init.maxOutputChars : 16_000;
    this.timeoutS = init.timeoutS !== undefined ? init.timeoutS : 10.0;
    requireWhole("page_size", this.pageSize, 1, MAX_PAGE_SIZE);
    requireWhole("max_reads", this.maxReads, 1, MAX_READS);
    requireWhole("max_output_chars", this.maxOutputChars, 1);
    if (typeof this.timeoutS !== "number" || !(this.timeoutS > 0)) {
      throw new RangeError(`timeout_s must be greater than 0, got ${String(this.timeoutS)}`);
    }
    Object.freeze(this);
  }
}

function requireWhole(name: string, value: unknown, low: number, high?: number): void {
  if (typeof value !== "number" || !Number.isInteger(value) || value < low) {
    throw new RangeError(`${name} must be a whole number of ${low} or more, got ${String(value)}`);
  }
  if (high !== undefined && value > high) {
    throw new RangeError(`${name} must be at most ${high}, got ${value}`);
  }
}

const DEFAULT_LIMITS = new HistoryToolLimits();

/** Gjallar answered 200 with a body this tool cannot vouch for. */
class Malformed extends Error {}

/**
 * Run one call of the history tool; the result to hand back to the model.
 *
 * `args` is the tool call's input exactly as the model produced it. Never
 * throws: every outcome is a result with a `status` of `success`,
 * `unavailable`, `permission_denied`, `budget_exhausted` or `error`.
 */
export async function runFetchTool(
  args?: unknown,
  opts: { limits?: HistoryToolLimits } = {},
): Promise<FetchToolResult> {
  const limits = opts.limits ?? DEFAULT_LIMITS;
  const ledger = currentReads();
  if (ledger === null) return notRead("not_in_invocation", limits, null);
  const callback = currentCallback();
  if (callback === null) return notRead("callback_not_provided", limits, ledger);
  const position = positionOf(args);
  if (!position.valid) return notRead("invalid_arguments", limits, ledger);
  // One read at a time per invocation, where Python holds the ledger's lock:
  // calls made at once must see each other's spending and what is now held.
  const turn = ledger.queue.then(() => read(ledger, callback, position.cursor, limits));
  // A read that rejected must not refuse every later read of this invocation.
  ledger.queue = turn.catch(() => undefined);
  return turn;
}

async function read(
  ledger: ReadLedger,
  callback: Callback,
  cursor: number | null,
  limits: HistoryToolLimits,
): Promise<FetchToolResult> {
  if (cursor !== null && !ledger.issued.has(cursor)) return refusedPosition(ledger, limits);
  if (ledger.chars >= limits.maxOutputChars) return notRead("output_limit", limits, ledger, cursor);

  let held = heldBelow(ledger, cursor, limits.pageSize);
  // Nothing held below the position, but everything below it is known to be nothing.
  const fromCache = held.length > 0 || (ledger.fetched && !ledger.moreBelow);
  if (!fromCache) {
    if (ledger.reads >= limits.maxReads) return notRead("read_limit", limits, ledger, cursor);
    ledger.reads += 1;
    const failure = await pullInto(ledger, callback, cursor, limits);
    if (failure !== null) {
      logger.warning(`history tool: nothing read (${NOT_READ[failure][0]}/${failure})`);
      return notRead(failure, limits, ledger, cursor);
    }
    held = heldBelow(ledger, cursor, limits.pageSize);
  }
  return success(ledger, held, cursor, limits, fromCache);
}

type Position = { valid: true; cursor: number | null } | { valid: false };

/** The position the model asked for. */
function positionOf(args: unknown): Position {
  if (args === undefined || args === null) return { valid: true, cursor: null };
  if (typeof args !== "object" || Array.isArray(args)) return { valid: false };
  let value: unknown = (args as Record<string, unknown>)["before_sequence"];
  if (value === undefined || value === null) return { valid: true, cursor: null };
  // Digits only, untrimmed: the two builds do not agree on what space is.
  if (typeof value === "string") value = /^[0-9]{1,15}$/.test(value) ? Number(value) : null;
  if (isWhole(value) && value >= 1) return { valid: true, cursor: value };
  return { valid: false };
}

/** Up to `pageSize` held messages below `cursor`, oldest first. */
function heldBelow(ledger: ReadLedger, cursor: number | null, pageSize: number): Message[] {
  return [...ledger.messages.values()]
    .filter((m) => cursor === null || m.sequenceNum < cursor)
    .sort((a, b) => a.sequenceNum - b.sequenceNum)
    .slice(-pageSize);
}

/** Read one page into the ledger; the code when it did not happen. */
async function pullInto(
  ledger: ReadLedger,
  callback: Callback,
  cursor: number | null,
  limits: HistoryToolLimits,
): Promise<NotReadCode | null> {
  let page: Page;
  try {
    page = vouched(
      await pull(callback, {
        beforeSequence: cursor,
        limit: limits.pageSize,
        timeoutS: limits.timeoutS,
      }),
      cursor,
    );
  } catch (exc) {
    return failureCode(exc);
  }
  for (const message of page.messages) ledger.messages.set(message.sequenceNum, message);
  ledger.fetched = true;
  ledger.moreBelow = page.moreBelow;
  ledger.total = page.total;
  return null;
}

function failureCode(exc: unknown): NotReadCode {
  if (exc instanceof PermissionError) return "token_rejected";
  if (exc instanceof HistoryHttpError) {
    if (exc.statusCode === 429) return "server_call_limit";
    return exc.statusCode >= 500 ? "server_unavailable" : "http_error";
  }
  // SyntaxError: a transport whose json() decodes on demand met undecodable JSON.
  if (exc instanceof Malformed || exc instanceof SyntaxError || exc instanceof CallbackBodyTooLarge) return "malformed_response";
  const name = exc instanceof Error ? exc.name : "";
  if (name === "TimeoutError" || name === "AbortError") return "timeout";
  // What global fetch throws when it cannot connect.
  if (exc instanceof TypeError) return "network";
  return "unexpected";
}

interface Page {
  messages: Message[];
  moreBelow: boolean;
  total: number;
}

/**
 * The page, only if every part a model would rely on is really there.
 *
 * `fetch()` reads the same body leniently, defaulting what is missing. A
 * default here would be a claim: no `messages` would read as an empty
 * history, no `has_more` as its start.
 */
function vouched(data: unknown, cursor: number | null): Page {
  if (typeof data !== "object" || data === null || Array.isArray(data)) {
    throw new Malformed("body is not an object");
  }
  const body = data as Record<string, unknown>;
  const raw = body["messages"];
  const moreBelow = body["has_more"];
  if (!Array.isArray(raw) || typeof moreBelow !== "boolean") {
    throw new Malformed("messages or has_more is missing");
  }
  if (moreBelow && raw.length === 0) {
    throw new Malformed("an empty page that says more exists cannot be paged");
  }
  const messages = raw.map(stored);
  if (cursor !== null && messages.some((m) => m.sequenceNum >= cursor)) {
    throw new Malformed("the page is not below the position asked for");
  }
  const total = body["total_in_conversation"];
  return { messages, moreBelow, total: isWhole(total) && total >= 0 ? total : 0 };
}

function stored(item: unknown): Message {
  if (typeof item !== "object" || item === null || Array.isArray(item)) {
    throw new Malformed("a message is not an object");
  }
  const record = item as Record<string, unknown>;
  const sequence = record["sequence_num"];
  const role = record["role"];
  const content = record["content"];
  if (!isWhole(sequence) || sequence < 1) {
    throw new Malformed("a message has no usable sequence number");
  }
  if (typeof role !== "string" || typeof content !== "string") {
    throw new Malformed("a message has no speaker or no text");
  }
  const messageId = record["message_id"];
  const createdAt = record["created_at"];
  return new Message({
    messageId: typeof messageId === "string" ? messageId : "",
    role,
    content,
    sequenceNum: sequence,
    createdAt: typeof createdAt === "string" ? createdAt : null,
  });
}

/** A whole number both builds hold exactly (Python `_as_whole`). */
function isWhole(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value);
}

function success(
  ledger: ReadLedger,
  held: Message[],
  cursor: number | null,
  limits: HistoryToolLimits,
  fromCache: boolean,
): FetchToolSuccess {
  const { shown, cut } = withinAllowance(ledger, held, limits);
  const lowest = shown[0]?.sequence ?? null;
  const olderHeld = lowest !== null && [...ledger.messages.keys()].some((s) => s < lowest);
  const hasMore = olderHeld || (ledger.moreBelow && shown.length > 0);
  const following = hasMore ? lowest : null;
  if (following !== null) ledger.issued.add(following);
  const readsRemaining = readsLeft(ledger, limits);
  const canContinue = ledger.chars < limits.maxOutputChars && (olderHeld || readsRemaining > 0);
  const partial = cut || shown.length < held.length;
  return {
    status: "success",
    how_to_read: HOW_TO_READ,
    messages: shown,
    returned: shown.length,
    total_stored: ledger.total,
    has_more: hasMore,
    next_before_sequence: following,
    partial,
    from_cache: fromCache,
    reads_remaining: readsRemaining,
    coverage: coverage(shown.length > 0, cursor, following, canContinue, partial, cut),
  };
}

function readsLeft(ledger: ReadLedger, limits: HistoryToolLimits): number {
  return Math.max(0, limits.maxReads - ledger.reads);
}

/**
 * The newest of `held` that fit the output allowance, oldest first.
 *
 * Filled from the newest backward and stopped at the first message that does
 * not fit, so what is left out is one unbroken older run that the next
 * position reaches. Nothing in the middle is ever skipped.
 */
function withinAllowance(
  ledger: ReadLedger,
  held: Message[],
  limits: HistoryToolLimits,
): { shown: FetchToolMessage[]; cut: boolean } {
  let left = limits.maxOutputChars - ledger.chars;
  const shown: FetchToolMessage[] = [];
  let cut = false;
  for (const message of [...held].reverse()) {
    // Code points, as Python's len() counts: a UTF-16 length would charge an
    // emoji twice and could cut one in half.
    const characters = Array.from(message.content);
    const size = characters.length;
    if (size > left && shown.length > 0) break;
    cut = size > left;
    shown.push(entry(message, cut ? characters.slice(0, left).join("") : message.content, cut));
    left -= Math.min(size, left);
    if (cut) break;
  }
  ledger.chars = limits.maxOutputChars - left;
  shown.reverse();
  return { shown, cut };
}

function entry(message: Message, content: string, cut: boolean): FetchToolMessage {
  return {
    sequence: message.sequenceNum,
    message_id: message.messageId,
    speaker: SPEAKERS.get(message.role) ?? message.role,
    content,
    ...(message.createdAt !== null ? { created_at: message.createdAt } : {}),
    ...(cut ? { content_truncated: true as const } : {}),
  };
}

/** What this result does and does not cover, in the words a model acts on. */
function coverage(
  anyShown: boolean,
  cursor: number | null,
  following: number | null,
  canContinue: boolean,
  partial: boolean,
  cut: boolean,
): string {
  if (!anyShown) {
    return cursor === null
      ? "The read succeeded and no exchanges are stored for this conversation yet."
      : "The read succeeded and nothing is stored before that point.";
  }
  let text: string;
  if (following === null) {
    text = "This reaches the start of the stored exchanges: nothing older exists.";
  } else if (canContinue) {
    text =
      `Older exchanges exist. To read them, call again with before_sequence=${following}. ` +
      "Do not conclude anything is absent from what you have not read.";
  } else {
    text =
      "Older exchanges exist, but this request's history budget is used up, so they " +
      "were not read. Do not conclude anything is absent from them.";
  }
  if (cut) {
    text += " The message marked content_truncated is cut short.";
  } else if (partial) {
    text += " This page was shortened to fit the output allowance.";
  }
  return text;
}

function notRead(
  code: NotReadCode,
  limits: HistoryToolLimits,
  ledger: ReadLedger | null,
  cursor: number | null = null,
): FetchToolNotRead {
  const [status, reason] = NOT_READ[code];
  return {
    status,
    code,
    reason,
    ...(status === "budget_exhausted" ? { next_before_sequence: cursor } : {}),
    reads_remaining: ledger === null ? 0 : readsLeft(ledger, limits),
    coverage: UNKNOWN,
  };
}

function refusedPosition(ledger: ReadLedger, limits: HistoryToolLimits): FetchToolNotRead {
  const issued = [...ledger.issued].sort((a, b) => b - a).join(", ");
  return {
    status: "error",
    code: "cursor_not_issued",
    reason:
      "before_sequence must be left out, or be a next_before_sequence value from an " +
      "earlier result in this request" +
      (issued ? ` (${issued}).` : "; none has been given yet, so leave it out."),
    reads_remaining: readsLeft(ledger, limits),
    coverage: UNKNOWN,
  };
}

/**
 * The history tool as a plain async function, for frameworks that take one
 * (LangChain's `tool()`, the Vercel AI SDK's `execute`, Anthropic's tool
 * runner). It is the executor only: it takes the tool call's input object as
 * the model produced it, and its `name` is the tool's. Pair it with the name,
 * description and schema from `fetchTool()`.
 *
 * Never throws: it resolves to the result of {@link runFetchTool} as JSON
 * text. Build it once at start-up; whether history can be read is decided on
 * each call, from the invocation that call runs in.
 */
export function fetchToolFunction(
  opts: { limits?: HistoryToolLimits } = {},
): (input?: { before_sequence?: unknown } | null) => Promise<string> {
  const { limits } = opts;
  return async function read_current_conversation_history(
    input?: { before_sequence?: unknown } | null,
  ): Promise<string> {
    return JSON.stringify(await runFetchTool(input, { limits }));
  };
}
