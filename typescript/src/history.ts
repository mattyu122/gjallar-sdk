/**
 * Conversation-history pull: read this agent's earlier exchanges with Gjallar.
 *
 * Network agents are stateless. With each request Gjallar sends the latest few
 * exchanges between itself and this agent, shortened, as text above the new
 * message (its "What we said before" section). When older exchanges exist it
 * says so with one line, `(Earlier exchanges are left out.)`, and the agent
 * can read the stored ones from here: what Gjallar asked and what this agent
 * answered, in full. The customer's own chat with Gjallar and other agents'
 * exchanges are never part of it.
 *
 * Gjallar embeds a short-lived callback token in every invocation
 * (`metadata.gjallar.callback`), bound to this agent and this conversation.
 * The SDK stashes it for the duration of the handler call, so your handler
 * just calls `history.fetch()` with no token wrangling.
 *
 * `fetch()` only works from inside an active invoke handler: the token is
 * scoped to one invocation and expires shortly after it.
 *
 * To let your MODEL decide when an earlier exchange is worth reading, give it
 * the tool form instead: `fetchTool(target)` is the schema, and
 * `runFetchTool(args)` or `fetchToolFunction()` runs the model's call within
 * a small per-request budget (see historyTool.ts).
 *
 * For an agent that talks to the same customer many times, `fetch()` (THIS
 * conversation) isn't enough. Cross-session memory (L3) is
 * bounded retrieval from this customer's earlier conversations with THIS
 * agent. Account-level consent is off by default; the network binds customer
 * and agent scope into the callback token before issuing `recall_url`. The
 * current network uses lexical PostgreSQL ranking over bounded recent
 * candidates, not embeddings, and returns an empty summary. Other agents'
 * conversations and global preference memories are excluded. Deployment and
 * the consent migration are required; SDK support alone grants no access.
 *
 * **You normally don't call this yourself.** When the network grants recall,
 * the harness retrieves the relevant memory and prepends it to the message
 * *before* your handler runs — the agent "just knows" the customer's past, no
 * boilerplate (see `HarnessConfig.autoRecall`, on by default). Opt out with
 * `buildAgent({harness: new HarnessConfig({autoRecall: false})})` and call
 * `recall()` yourself only when you need the structured result or a custom
 * query.
 */

import { AsyncLocalStorage } from "node:async_hooks";
import { readCapped } from "./consent.js";
import { logger } from "./logger.js";

export const DEFAULT_TIMEOUT_S = 10.0;

/**
 * What a callback may answer: above the largest page the network sends (500
 * messages of 8,000 characters), and a bound on what an endpoint the network
 * named can make this agent hold.
 * An object so a test can lower it.
 */
export const callbackLimits = { maxBodyBytes: 16 * 1024 * 1024 };

/** A callback answered a body over {@link callbackLimits}`.maxBodyBytes`. */
export class CallbackBodyTooLarge extends Error {
  constructor() {
    super(`a callback answered over ${callbackLimits.maxBodyBytes} bytes`);
    this.name = "CallbackBodyTooLarge";
  }
}

/**
 * Callback coordinates Gjallar embedded in the current invocation.
 *
 * `url` + `token` back {@link fetch} (L2 — this agent's stored exchanges
 * with Gjallar in THIS conversation).
 * `recallUrl` is set ONLY when the network grants L3 cross-session memory
 * (the customer consented). It backs {@link recall}; absent ⇒ recall is
 * locked.
 */
export class Callback {
  readonly url: string;
  readonly token: string;
  readonly expiresAt: string;
  readonly recallUrl: string;

  constructor(init: { url: string; token: string; expiresAt?: string; recallUrl?: string }) {
    this.url = init.url;
    this.token = init.token;
    this.expiresAt = init.expiresAt ?? "";
    this.recallUrl = init.recallUrl ?? "";
    Object.freeze(this);
  }
}

/** One stored message. From {@link fetch}, `role` is `"user"` for what
 * Gjallar asked this agent and `"assistant"` for what this agent answered. */
export class Message {
  readonly messageId: string;
  readonly role: string;
  readonly content: string;
  readonly sequenceNum: number;
  readonly createdAt: string | null;

  constructor(init: {
    messageId: string;
    role: string;
    content: string;
    sequenceNum: number;
    createdAt?: string | null;
  }) {
    this.messageId = init.messageId;
    this.role = init.role;
    this.content = init.content;
    this.sequenceNum = init.sequenceNum;
    this.createdAt = init.createdAt ?? null;
    Object.freeze(this);
  }
}

/** A page of this agent's stored exchanges with Gjallar, oldest-first. */
export class HistoryPage {
  readonly contextId: string;
  readonly messages: readonly Message[];
  readonly hasMore: boolean;
  readonly totalInConversation: number;

  constructor(
    init: {
      contextId?: string;
      messages?: readonly Message[];
      hasMore?: boolean;
      totalInConversation?: number;
    } = {},
  ) {
    this.contextId = init.contextId ?? "";
    this.messages = Object.freeze([...(init.messages ?? [])]);
    this.hasMore = init.hasMore ?? false;
    this.totalInConversation = init.totalInConversation ?? 0;
    Object.freeze(this);
  }
}

/**
 * Cross-session memory for the bound customer (L3).
 *
 * The wire shape contains an optional `summary` and bounded message snippets.
 * The current network returns an empty summary and lexical-ranked snippets
 * from earlier sessions between the bound customer and this agent only.
 * Scoped callbacks exclude other customers, agents and global preferences.
 * Compatible networks may populate the summary; the SDK does not generate it.
 */
export class Recollection {
  readonly summary: string;
  readonly snippets: readonly Message[];

  constructor(init: { summary?: string; snippets?: readonly Message[] } = {}) {
    this.summary = init.summary ?? "";
    this.snippets = Object.freeze([...(init.snippets ?? [])]);
    Object.freeze(this);
  }
}

/** The callback token was rejected — expired, invalid, revoked, or
 * insufficient scope (HTTP 401/403). Port of Python's `PermissionError`. */
export class PermissionError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "PermissionError";
  }
}

/** Non-2xx (non-auth) response from a history/recall endpoint. Port of the
 * `httpx.HTTPError` surface — the message contains `HTTP <status>`. */
export class HistoryHttpError extends Error {
  readonly statusCode: number;

  constructor(statusCode: number) {
    super(`HTTP ${statusCode}`);
    this.name = "HistoryHttpError";
    this.statusCode = statusCode;
  }
}

/**
 * Internal: what the history tool (historyTool.ts) has read during one
 * invocation.
 *
 * It is opened beside the callback, so a budget belongs to the invocation and
 * not to whichever tool wrapper happened to be called: a second wrapper finds
 * the same count, and the next invocation finds a new one. A handler cannot
 * rebind what its scope holds, so this is one object changed in place, one
 * read at a time (`queue`, where Python holds a lock).
 *
 * `messages` is always one unbroken run of stored messages ending at the
 * newest, because a read only ever continues from the oldest message already
 * held.
 */
export interface ReadLedger {
  reads: number;
  chars: number;
  readonly messages: Map<number, Message>;
  fetched: boolean;
  moreBelow: boolean;
  total: number;
  readonly issued: Set<number>;
  queue: Promise<unknown>;
}

// ---------------------------------------------------------------------------
// Invocation-scoped callback context.
//
// Set by server.ts around each handler dispatch; empty outside one. An
// AsyncLocalStorage (not a module global) so concurrent invocations don't leak
// tokens into each other — it propagates correctly across await boundaries.
// (Port of Python's two ContextVars; `runWithCallback` replaces the
// set-token/reset-token pair because ALS scopes are structured.)
// ---------------------------------------------------------------------------

interface InvocationScope {
  readonly callback: Callback | null;
  readonly reads: ReadLedger;
}

const invocationStorage = new AsyncLocalStorage<InvocationScope>();

/**
 * Internal: server.ts scopes the active callback around a handler call. Every
 * invocation gets a read ledger of its own, whether or not Gjallar sent a
 * callback.
 */
export function runWithCallback<T>(cb: Callback | null, fn: () => T): T {
  const reads: ReadLedger = {
    reads: 0,
    chars: 0,
    messages: new Map(),
    fetched: false,
    moreBelow: false,
    total: 0,
    issued: new Set(),
    queue: Promise.resolve(),
  };
  return invocationStorage.run({ callback: cb, reads }, fn);
}

/**
 * Internal: the harness withdraws the callback from a call nobody vouched for.
 *
 * The callback is a capability the network grants, so it is usable only when
 * the call's invocation proof was verified. Anyone can send an unverified call
 * (warn and open mode let it in), and its callback names the URLs this agent
 * would POST its bearer token to. Withdrawn, the handler sees what it sees
 * when Gjallar sent no callback; the read ledger stays the invocation's.
 */
export function runOnlyOnAVerifiedCall<T>(verified: boolean, fn: () => T): T {
  const scope = invocationStorage.getStore();
  if (verified || scope === undefined || scope.callback === null) return fn();
  warnOnceCallbackIgnored();
  return invocationStorage.run({ callback: null, reads: scope.reads }, fn);
}

const callbackNotice = { warned: false };

/** Internal: lets a test see the once-per-process warning again. */
export function resetCallbackNotice(): void {
  callbackNotice.warned = false;
}

function warnOnceCallbackIgnored(): void {
  if (callbackNotice.warned) return;
  callbackNotice.warned = true;
  logger.warning(
    "ignored the history/recall callback on a call whose signature was not verified: " +
      "history.fetch(), the history tool and automatic recall work only on verified calls. " +
      "For Gjallar's calls to verify, set GJALLAR_PUBLIC_URL (or publicUrl) to this agent's " +
      "public base URL, not its card URL, and do not use signature mode open.",
  );
}

/** The callback active for the current invocation, or null outside one. */
export function currentCallback(): Callback | null {
  return invocationStorage.getStore()?.callback ?? null;
}

/** Internal: the current invocation's read ledger. Null outside an
 * invocation; present inside one, with or without a callback. */
export function currentReads(): ReadLedger | null {
  return invocationStorage.getStore()?.reads ?? null;
}

/**
 * True when `fetch()` is usable — i.e. inside a handler that received a
 * callback token. Lets a handler decide whether to attempt a pull without
 * catching an Error.
 */
export function callbackAvailable(): boolean {
  return currentCallback() !== null;
}

// ---------------------------------------------------------------------------
// Transport seam (hermetic tests inject `transport.post`, mirroring the
// Python suite's monkeypatch of `history.httpx.post`).
// ---------------------------------------------------------------------------

export interface HistoryResponse {
  statusCode: number;
  json(): unknown;
}

export interface HistoryPostOptions {
  headers: Record<string, string>;
  json: unknown;
  timeoutS: number;
}

export type HistoryPost = (
  url: string,
  opts: HistoryPostOptions,
) => HistoryResponse | Promise<HistoryResponse>;

async function defaultPost(url: string, opts: HistoryPostOptions): Promise<HistoryResponse> {
  const resp = await globalThis.fetch(url, {
    method: "POST",
    headers: { "content-type": "application/json", ...opts.headers },
    body: JSON.stringify(opts.json),
    signal: AbortSignal.timeout(opts.timeoutS * 1000),
    // A redirect is never followed: the callback's URL is the only place the
    // token goes. A 3xx is refused by raiseForStatus, its body unread.
    redirect: "manual",
  });
  if (resp.status >= 300 && resp.status < 400) {
    await resp.body?.cancel().catch(() => undefined);
    return { statusCode: resp.status, json: () => null };
  }
  const text = await readCapped(resp, callbackLimits.maxBodyBytes);
  if (text === null) throw new CallbackBodyTooLarge();
  let data: unknown = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  return { statusCode: resp.status, json: () => data };
}

/** Injectable HTTP seam. Tests replace `transport.post`; production uses the
 * global-fetch default. */
export const transport: { post: HistoryPost } = { post: defaultPost };

function raiseForStatus(resp: HistoryResponse): void {
  if (resp.statusCode >= 300) {
    throw new HistoryHttpError(resp.statusCode);
  }
}

function asRecord(v: unknown): Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v)
    ? (v as Record<string, unknown>)
    : {};
}

/**
 * Coerce a wire value to int, defaulting on malformed/absent input rather
 * than crashing the whole turn over one bad field in a list of turns.
 * (Python `int()` semantics: integer-literal strings only — `"5.5"` and
 * `"not-an-int"` both fall back to the default.)
 */
function asInt(value: unknown, defaultValue = 0): number {
  if (typeof value === "number") {
    return Number.isFinite(value) ? Math.trunc(value) : defaultValue;
  }
  if (typeof value === "boolean") {
    return value ? 1 : 0;
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (/^[+-]?\d+$/.test(trimmed)) {
      return Number.parseInt(trimmed, 10);
    }
  }
  return defaultValue;
}

/**
 * Parse a JSON list of turns into `Message` objects.
 *
 * Shared by {@link fetch} (`messages`) and {@link recall} (`snippets`) — both
 * are the same wire shape, so one parser keeps them in lockstep. Skips
 * non-dict entries and tolerates a malformed `sequence_num` (defaults to 0)
 * rather than crashing on one bad item.
 */
function parseMessages(raw: unknown): Message[] {
  const out: Message[] = [];
  for (const m of Array.isArray(raw) ? raw : []) {
    if (typeof m !== "object" || m === null || Array.isArray(m)) {
      continue;
    }
    const rec = m as Record<string, unknown>;
    const rawCreated = rec["created_at"];
    out.push(
      new Message({
        messageId: String(rec["message_id"] ?? ""),
        role: String(rec["role"] ?? ""),
        content: String(rec["content"] ?? ""),
        sequenceNum: asInt(rec["sequence_num"]),
        createdAt: rawCreated == null ? null : String(rawCreated),
      }),
    );
  }
  return out;
}

/**
 * Read this agent's stored exchanges with Gjallar in the current conversation.
 *
 * Without `beforeSequence` this is the newest page. Page backward by passing
 * the lowest `sequenceNum` you've seen. Messages come back in ascending order
 * plus pagination metadata. It reads neither the customer's own chat with
 * Gjallar nor other agents' exchanges.
 *
 * Throws:
 * - `Error` — called outside an invoke handler (no token available).
 * - {@link PermissionError} — token rejected: expired, invalid, revoked, or
 *   insufficient scope (HTTP 401/403).
 * - {@link HistoryHttpError} — non-2xx response.
 */
export async function fetch(
  opts: { beforeSequence?: number | null; limit?: number; timeoutS?: number } = {},
): Promise<HistoryPage> {
  const cb = currentCallback();
  if (cb === null) {
    throw new Error(
      "history.fetch() can only be called from inside an invoke handler " +
        "— the callback token is scoped to a single invocation.",
    );
  }
  const data = asRecord(
    await pull(cb, {
      beforeSequence: opts.beforeSequence ?? null,
      limit: opts.limit ?? 100,
      timeoutS: opts.timeoutS ?? DEFAULT_TIMEOUT_S,
    }),
  );
  return new HistoryPage({
    contextId: String(data["context_id"] ?? ""),
    messages: parseMessages(data["messages"] ?? []),
    hasMore: Boolean(data["has_more"] ?? false),
    totalInConversation: asInt(data["total_in_conversation"] ?? 0),
  });
}

/**
 * Internal: one request to the history callback; the decoded body as Gjallar
 * sent it.
 *
 * `fetch()` reads that body leniently. The history tool reads it strictly
 * (historyTool.ts), because a body it cannot vouch for must not reach a model
 * looking like an empty history.
 */
export async function pull(
  cb: Callback,
  opts: { beforeSequence: number | null; limit: number; timeoutS: number },
): Promise<unknown> {
  const payload: Record<string, unknown> = { limit: opts.limit };
  if (opts.beforeSequence !== null) {
    payload["before_sequence"] = opts.beforeSequence;
  }

  const resp = await transport.post(cb.url, {
    headers: { Authorization: `Bearer ${cb.token}` },
    json: payload,
    timeoutS: opts.timeoutS,
  });
  if (resp.statusCode === 401 || resp.statusCode === 403) {
    throw new PermissionError(
      `Gjallar rejected the history callback token (HTTP ${resp.statusCode}).`,
    );
  }
  raiseForStatus(resp);
  return resp.json();
}

/**
 * True when {@link recall} is usable — i.e. inside a handler whose callback
 * carries a network-issued `recallUrl` (the customer consented to
 * cross-session memory). Lets a handler decide whether to attempt L3 recall
 * without catching the Error.
 */
export function recallAvailable(): boolean {
  const cb = currentCallback();
  // `.trim()` so a malformed-but-truthy value (whitespace) can't masquerade
  // as a granted recall_url — the gate must agree with recall()'s own check.
  return cb !== null && cb.recallUrl.trim() !== "";
}

/**
 * Recall cross-session memory for the bound customer (L3).
 *
 * Returns bounded snippets from the consenting customer's earlier sessions
 * with this agent. The current network uses lexical PostgreSQL ranking over
 * bounded recent candidates and returns an empty `summary`. The callback
 * binds customer and agent scope; no customer/context id argument can widen
 * access. Other agents' conversations and global preferences are excluded.
 *
 * Throws:
 * - `RangeError` — `k` is less than 1.
 * - `Error` — called outside an invoke handler (no token), OR the network did
 *   not grant recall for this conversation (no `recall_url` — consent off or
 *   the feature is disabled). Guard with {@link recallAvailable} to avoid the
 *   second case.
 * - {@link PermissionError} — token rejected (HTTP 401/403).
 * - {@link HistoryHttpError} — non-2xx response.
 */
export async function recall(
  query: string,
  opts: { k?: number; timeoutS?: number } = {},
): Promise<Recollection> {
  const cb = currentCallback();
  if (cb === null) {
    throw new Error(
      "history.recall() can only be called from inside an invoke handler " +
        "— the callback token is scoped to a single invocation.",
    );
  }
  const k = opts.k ?? 5;
  if (k < 1) {
    throw new RangeError(`k must be >= 1, got ${k}`);
  }
  // Strip so a whitespace-only / null-coerced recall_url can't slip past the
  // consent gate; the same stripped value is what we POST to.
  const recallUrl = cb.recallUrl.trim();
  if (!recallUrl) {
    throw new Error(
      "history.recall() is not available for this conversation: the network " +
        "did not grant cross-session memory (consent off or feature disabled). " +
        "Guard with history.recallAvailable() before calling.",
    );
  }

  const resp = await transport.post(recallUrl, {
    headers: { Authorization: `Bearer ${cb.token}` },
    json: { query, k },
    timeoutS: opts.timeoutS ?? DEFAULT_TIMEOUT_S,
  });
  if (resp.statusCode === 401 || resp.statusCode === 403) {
    throw new PermissionError(
      `Gjallar rejected the recall callback token (HTTP ${resp.statusCode}).`,
    );
  }
  raiseForStatus(resp);
  const data = asRecord(resp.json());
  const rawSummary = data["summary"];
  return new Recollection({
    // `|| ""` so a JSON null summary becomes "", never the string "null".
    summary: rawSummary ? String(rawSummary) : "",
    snippets: parseMessages(data["snippets"] ?? []),
  });
}

/**
 * Render recalled cross-session memory as a compact, model-readable context
 * block suitable for prepending to the agent's message.
 *
 * Returns `""` when there is nothing to inject (no summary and no snippets),
 * so the harness can call it unconditionally. This mirrors how the network
 * bundles the conversation so far into the message for the *current*
 * conversation — the same idea, applied to *cross-session* memory.
 */
export function formatRecall(recollection: Recollection): string {
  if (!recollection.summary && recollection.snippets.length === 0) {
    return "";
  }
  const lines = ["[REMEMBERED CONTEXT — from this customer's earlier conversations]"];
  if (recollection.summary) {
    lines.push(recollection.summary);
  }
  const snippetLines = recollection.snippets
    .filter((m) => m.content)
    .map((m) => `- ${m.content}`);
  if (snippetLines.length > 0) {
    lines.push("Relevant past snippets:");
    lines.push(...snippetLines);
  }
  return lines.join("\n");
}

/**
 * Best-effort cross-session memory as a ready-to-prepend context block.
 *
 * This is the **automatic** path the harness uses: it checks consent
 * ({@link recallAvailable}), runs {@link recall}, and formats the result —
 * returning `""` whenever recall isn't granted, the lookup fails, or there is
 * nothing to recall. It NEVER throws, so the harness can inject memory
 * unconditionally without risking the turn. Call {@link recall} directly only
 * if you want the structured {@link Recollection} or a custom query / `k`.
 */
export async function recallContext(query: string, opts: { k?: number } = {}): Promise<string> {
  if (!recallAvailable()) {
    return "";
  }
  let recollection: Recollection;
  try {
    recollection = await recall(query, { k: opts.k ?? 5 });
  } catch (exc) {
    // Memory is an enhancement, never a hard dependency: a flaky recall
    // endpoint must not fail an otherwise-serviceable turn. Logged (not
    // swallowed silently) so operators can see when memory is degraded.
    logger.warning(
      `auto-recall skipped — recall lookup failed: ${
        exc instanceof Error ? `${exc.name}: ${exc.message}` : String(exc)
      }`,
    );
    return "";
  }
  return formatRecall(recollection);
}
