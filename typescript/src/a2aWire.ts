/**
 * The A2A 1.0 wire format, in one place.
 *
 * This is the TypeScript third of a deliberate three-way mirror. The same
 * rules live in `src/gjallar/a2a_wire.py` (the Python SDK) and in
 * `app/services/agents/a2a_wire.py` (the network). A protocol whose ends each
 * keep their own idea of what a Part looks like is a protocol that drifts —
 * which is precisely what happened before the 1.0 cut, when three envelope
 * builders agreed only by accident.
 *
 * WHAT CHANGED FROM 0.3
 * ---------------------
 * A2A 1.0 (2026-04, Linux Foundation) is a different data model, not a rename:
 *
 * - **Part** (spec 4.1.6) MUST carry exactly ONE of `text` / `raw` / `url` /
 *   `data`. The `kind` discriminator 0.3 used is GONE — the member present IS
 *   the type, protobuf-`oneof` style. `mimeType` became `mediaType`.
 * - **Message** (4.1.4) has no `kind` member either.
 * - **Enums serialise as ProtoJSON names, in JSON too** (ADR-001):
 *   `ROLE_USER` not `"user"`, `TASK_STATE_COMPLETED` not `"completed"`.
 * - **Method names are PascalCase** (spec 5.3, 9.1): `SendMessage`,
 *   `GetTask`, `CancelTask`. This module said for months that the names
 *   "survived" as `message/send` — read off a stale `"method":
 *   "category/action"` example left in spec 9.3. The normative method table
 *   and the proto disagree, and the official a2a-sdk answers `message/send`
 *   with -32601.
 * - **`SendMessage` returns a oneof**: `{task: ...}` or `{message: ...}`,
 *   never a bare Task. The official client refuses a bare one, and any member
 *   the proto does not define, with a ParseError.
 * - **Task ids are the server's.** A client names a task only to continue one
 *   the agent issued; an official server answers an unknown `taskId` with
 *   -32001 "Task not found".
 * - **Version is negotiated by header.** A client MUST send `A2A-Version`; an
 *   ABSENT header means 0.3. Silence is a claim, not a non-answer.
 *
 * TWO DIALECTS, CHOSEN BY THE METHOD NAME
 * ---------------------------------------
 * Every build between the 1.0 migration and this change sent and answered
 * `message/send` with a 1.0 body and `A2A-Version: 1.0` — a hybrid no other
 * implementation speaks, and the deployed fleet speaks it too, so it cannot
 * simply be dropped. The method name is the one signal that tells a pre-fix
 * caller from a conformant one (the header cannot: both send 1.0), so:
 *
 * - a server answers a 1.0 name in the 1.0 dialect, and a legacy name exactly
 *   as it always has (`resolveMethod`);
 * - a sender tries `SendMessage` first and re-sends the legacy body only when
 *   the agent answers -32601 (`postSendMessage`).
 *
 * Design: gjallar-api `docs/design/specs/2026-09-29-a2a-1-0-conformance.md`.
 */

import { randomUUID } from "node:crypto";

export const A2A_VERSION = "1.0";
export const A2A_VERSION_HEADER = "A2A-Version";

// ProtoJSON enum names. 0.3's lowercase strings are not accepted by a 1.0
// parser and vice versa — this is the field that makes the cut a cut.
export const ROLE_USER = "ROLE_USER";
export const ROLE_AGENT = "ROLE_AGENT";

export const TASK_STATE_SUBMITTED = "TASK_STATE_SUBMITTED";
export const TASK_STATE_WORKING = "TASK_STATE_WORKING";
export const TASK_STATE_COMPLETED = "TASK_STATE_COMPLETED";
export const TASK_STATE_FAILED = "TASK_STATE_FAILED";
export const TASK_STATE_CANCELED = "TASK_STATE_CANCELED";
export const TASK_STATE_INPUT_REQUIRED = "TASK_STATE_INPUT_REQUIRED";
export const TASK_STATE_REJECTED = "TASK_STATE_REJECTED";

export const TEXT_MEDIA_TYPE = "text/plain";

// JSON-RPC method names: A2A 1.0's, and the ones every build before this
// change used, which a server still answers in the legacy dialect.
export const METHOD_SEND_MESSAGE = "SendMessage";
export const METHOD_GET_TASK = "GetTask";
export const METHOD_CANCEL_TASK = "CancelTask";

export const LEGACY_METHOD_SEND_MESSAGE = "message/send";
export const LEGACY_METHOD_GET_TASK = "tasks/get";
export const LEGACY_METHOD_CANCEL_TASK = "tasks/cancel";

/** Each legacy name, and the 1.0 method it names. */
export const LEGACY_METHOD_NAMES: Readonly<Record<string, string>> = Object.freeze({
  [LEGACY_METHOD_SEND_MESSAGE]: METHOD_SEND_MESSAGE,
  [LEGACY_METHOD_GET_TASK]: METHOD_GET_TASK,
  [LEGACY_METHOD_CANCEL_TASK]: METHOD_CANCEL_TASK,
});

const METHODS: ReadonlySet<string> = new Set([
  METHOD_SEND_MESSAGE,
  METHOD_GET_TASK,
  METHOD_CANCEL_TASK,
]);

// JSON-RPC error codes a server answers with. -32001 is A2A's TaskNotFound.
export const ERROR_TASK_NOT_FOUND = -32001;
export const ERROR_METHOD_NOT_FOUND = -32601;
export const ERROR_INVALID_PARAMS = -32602;

/**
 * Every part member 1.0 defines. A dict carrying more than one of these is not
 * a valid Part; one carrying none of them is not a Part at all.
 */
const PART_CONTENT_MEMBERS = ["text", "raw", "url", "data"] as const;

/**
 * Discriminator keys from the two pre-1.0 spellings. We never EMIT these. We
 * read them only to refuse a part whose discriminator contradicts its member:
 * `{kind: "file", text: "receipt.pdf"}` is a 0.3 file part, and reading it as
 * text is how an attachment's filename becomes the customer's request. 1.0
 * alone would not catch that — the part HAS a `text` member — so the check
 * survives the version cut as a malformedness test, not a version branch.
 */
const LEGACY_DISCRIMINATORS = ["kind", "type"] as const;

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** Headers every A2A request and response carries. */
export function versionHeaders(): Record<string, string> {
  return { [A2A_VERSION_HEADER]: A2A_VERSION };
}

/**
 * The 1.0 method a JSON-RPC method name names, and whether the caller used the
 * legacy name — which decides the dialect of the answer. `[null, false]` for
 * anything else, including an inherited Object member such as `toString`.
 */
export function resolveMethod(name: unknown): readonly [method: string | null, legacy: boolean] {
  if (typeof name !== "string") return [null, false];
  if (METHODS.has(name)) return [name, false];
  if (Object.hasOwn(LEGACY_METHOD_NAMES, name)) return [LEGACY_METHOD_NAMES[name]!, true];
  return [null, false];
}

/**
 * Whether a JSON-RPC response is the error `-32601` — the agent never
 * dispatched the method, so re-sending under the legacy name cannot run the
 * work twice. Nothing else qualifies: not a status, not a timeout, not a code
 * spelled as a string.
 */
export function isMethodNotFound(response: unknown): boolean {
  if (!isPlainObject(response)) return false;
  const error = response["error"];
  return isPlainObject(error) && error["code"] === ERROR_METHOD_NOT_FOUND;
}

/** One A2A 1.0 text Part. No `kind`: the `text` member is what types it. */
export function textPart(text: string): Record<string, unknown> {
  return { text, mediaType: TEXT_MEDIA_TYPE };
}

/**
 * The text of `part`, or null when it is not a text part.
 *
 * A Part carries exactly one content member. Anything carrying `raw`, `url` or
 * `data` is a file or structured part and is NOT text, even if some other
 * member happens to hold a string — a filename is not a message.
 *
 * A leftover pre-1.0 discriminator that DISAGREES with the member present is
 * treated as malformed rather than resolved in either direction. Guessing
 * would mean deciding whether `{kind: "file", text: "receipt.pdf"}` is a
 * caption or a request, and the safe answer is neither.
 *
 * Returns null rather than "" so the caller can tell "no text part" from a
 * part that legitimately carries the empty string.
 */
export function partText(part: unknown): string | null {
  if (!isPlainObject(part)) return null;
  const present = PART_CONTENT_MEMBERS.filter((m) => m in part);
  if (present.length !== 1 || present[0] !== "text") return null;
  for (const key of LEGACY_DISCRIMINATORS) {
    const marker = part[key];
    if (marker !== undefined && marker !== null && marker !== "text") return null;
  }
  const value = part["text"];
  return typeof value === "string" ? value : null;
}

/** Every text part's text, in order. Non-text parts are skipped. */
export function partsText(parts: unknown): string[] {
  if (!Array.isArray(parts)) return [];
  const out: string[] = [];
  for (const part of parts) {
    const text = partText(part);
    if (text !== null) out.push(text);
  }
  return out;
}

/** The first text part's text, or null when there is none. */
export function firstText(parts: unknown): string | null {
  const texts = partsText(parts);
  return texts.length > 0 ? texts[0]! : null;
}

/**
 * One short label per part, for the log line when none of them is text.
 *
 * Under 1.0 a part has no discriminator to print, so the useful thing to show
 * an operator debugging a rejected call is which MEMBER each part carried —
 * that is what decides how it was read.
 */
export function describeParts(parts: unknown): string[] {
  if (!Array.isArray(parts)) return [];
  return parts.map((part) => {
    // No A2A version permits a bare string here. This SDK accepts one anyway
    // because curl-driven callers send it constantly; the network's own /a2a
    // does not, so name the shape rather than printing "string".
    if (typeof part === "string") return "bare-string (not a Part)";
    if (!isPlainObject(part)) return `${typeof part} (not a Part)`;
    const present = PART_CONTENT_MEMBERS.filter((m) => m in part);
    const legacy = LEGACY_DISCRIMINATORS.filter((k) => k in part).map(
      (k) => `${k}=${JSON.stringify(part[k])}`,
    );
    const labels = [...present, ...legacy];
    return labels.length > 0 ? labels.join("+") : "no-content-member";
  });
}

interface SendOptionsBase {
  message: string;
  messageId: string;
  contextId?: string | null;
  gjallarMeta?: Record<string, unknown> | null;
  rpcId?: unknown;
  acceptedOutputModes?: string[];
}

export interface SendMessageOptions extends SendOptionsBase {
  /** Only when continuing a task the AGENT issued; never on a first send. */
  taskId?: string | null;
}

export interface LegacyMessageSendOptions extends SendOptionsBase {
  /** The legacy dialect always named the task, minted by the caller. */
  taskId: string;
}

/** The request both dialects share; only the method and configuration differ. */
function sendRequest(
  method: string,
  opts: SendMessageOptions,
  configuration: Record<string, unknown>,
): Record<string, unknown> {
  const message: Record<string, unknown> = {
    messageId: opts.messageId,
    role: ROLE_USER,
    parts: [textPart(opts.message)],
  };
  if (opts.taskId !== undefined && opts.taskId !== null) {
    message["taskId"] = opts.taskId;
  }
  if (opts.contextId !== undefined && opts.contextId !== null) {
    message["contextId"] = opts.contextId;
  }

  const params: Record<string, unknown> = { message, configuration };
  if (opts.gjallarMeta && Object.keys(opts.gjallarMeta).length > 0) {
    params["metadata"] = { gjallar: opts.gjallarMeta };
  }

  return { jsonrpc: "2.0", id: opts.rpcId ?? 1, method, params };
}

/**
 * The A2A 1.0 `SendMessage` request body a CLIENT sends to an agent — the
 * first attempt of every send.
 *
 * No `taskId` unless continuing a task the agent issued: task ids are the
 * server's, and an official server answers a client-chosen one with -32001.
 * No `blocking`: that is 0.3, and 1.0's `returnImmediately` defaults to the
 * blocking call wanted here.
 *
 * The SDK is a client in one place — `gjallar verify`, whose smoke probe,
 * self-evaluation call and signature-gate probe all build their bodies here,
 * so `verify` proves the wire the network actually speaks.
 */
export function buildSendMessageBody(opts: SendMessageOptions): Record<string, unknown> {
  return sendRequest(METHOD_SEND_MESSAGE, opts, {
    acceptedOutputModes: opts.acceptedOutputModes ?? [TEXT_MEDIA_TYPE],
    historyLength: 0,
  });
}

/**
 * The legacy `message/send` request body, byte for byte what every build
 * before the 1.0 method names sent: sent only after an agent answers
 * `SendMessage` with -32601.
 */
export function buildLegacyMessageSendBody(
  opts: LegacyMessageSendOptions,
): Record<string, unknown> {
  return sendRequest(LEGACY_METHOD_SEND_MESSAGE, opts, {
    acceptedOutputModes: opts.acceptedOutputModes ?? [TEXT_MEDIA_TYPE],
    blocking: true,
    historyLength: 0,
  });
}

/** An Artifact holding one text part. `artifactId` is REQUIRED in 1.0. */
function textArtifact(text: string): Record<string, unknown> {
  return { artifactId: randomUUID(), parts: [textPart(text)] };
}

/** An agent Message holding one text part. `messageId` is REQUIRED in 1.0. */
function agentMessage(text: string): Record<string, unknown> {
  return { messageId: randomUUID(), role: ROLE_AGENT, parts: [textPart(text)] };
}

/**
 * A Task holding only proto members, in proto order.
 *
 * The official client refuses any member outside the proto with a ParseError,
 * so nothing but `id` / `contextId` / `status` / `artifacts` / `metadata` goes
 * in here. What a legacy caller also reads is added by `legacyTaskResult`,
 * never by a builder.
 */
function specTask(opts: {
  taskId: string;
  contextId?: string | null;
  status: Record<string, unknown>;
  artifacts?: Record<string, unknown>[];
  metadata?: Record<string, unknown> | null;
}): Record<string, unknown> {
  const task: Record<string, unknown> = { id: opts.taskId };
  if (opts.contextId !== undefined && opts.contextId !== null) {
    task["contextId"] = opts.contextId;
  }
  task["status"] = opts.status;
  if (opts.artifacts !== undefined) task["artifacts"] = opts.artifacts;
  if (opts.metadata && Object.keys(opts.metadata).length > 0) {
    task["metadata"] = opts.metadata;
  }
  return task;
}

/**
 * The A2A 1.0 Task an agent answers a send with. Render it for the caller
 * with `sendMessageResult`. A 1.0 server that minted the `contextId` MUST
 * return it, so the server passes one.
 */
export function buildTaskResult(opts: {
  taskId: string;
  text: string;
  state?: string;
  contextId?: string | null;
  metadata?: Record<string, unknown> | null;
}): Record<string, unknown> {
  return specTask({
    taskId: opts.taskId,
    contextId: opts.contextId,
    status: { state: opts.state ?? TASK_STATE_COMPLETED },
    artifacts: [textArtifact(opts.text)],
    metadata: opts.metadata,
  });
}

/**
 * The Task an agent returns when it cannot proceed without a detail.
 *
 * `status.message` is A2A's home for why a task did not complete; the same
 * question is repeated in `artifacts` because `gjallar verify` and older
 * clients read only `artifacts[0]` and would grade the reply "empty"
 * otherwise. What the agent needs, structured, travels under
 * `metadata.gjallar.needs` — Gjallar reads it, any other A2A client ignores it.
 */
export function buildInputRequiredTask(opts: {
  taskId: string;
  question: string;
  needs: Record<string, unknown>[];
  contextId?: string | null;
}): Record<string, unknown> {
  return specTask({
    taskId: opts.taskId,
    contextId: opts.contextId,
    status: { state: TASK_STATE_INPUT_REQUIRED, message: agentMessage(opts.question) },
    artifacts: [textArtifact(opts.question)],
    metadata: { gjallar: { needs: opts.needs } },
  });
}

/**
 * A failed Task, with the explanation in `status.message`.
 *
 * `status.message` is A2A's canonical home for why a task did not finish; the
 * text is NOT duplicated into artifacts, because a failure produced no output
 * to carry there.
 */
export function buildFailedTask(opts: {
  taskId: string;
  message: string;
  state?: string;
  contextId?: string | null;
}): Record<string, unknown> {
  return specTask({
    taskId: opts.taskId,
    contextId: opts.contextId,
    status: { state: opts.state ?? TASK_STATE_FAILED, message: agentMessage(opts.message) },
  });
}

/** A 1.0 `SendMessage` result: the oneof `{task: Task}`. */
export function wrapSendResult(task: Record<string, unknown>): Record<string, unknown> {
  return { task };
}

/**
 * `task` as the legacy dialect answers it: a bare Task.
 *
 * Frozen at what this SDK answered `message/send` before 1.0 names existed:
 * `taskId` echoed right after `id` (deployed callers read it), and no
 * `contextId`, which that answer never carried. Those callers only ever ask
 * with a legacy name; in the 1.0 dialect the echo would be a ParseError.
 * Returns a new object.
 */
export function legacyTaskResult(task: Record<string, unknown>): Record<string, unknown> {
  const { id, contextId: _dropped, ...rest } = task;
  return { id, taskId: id, ...rest };
}

/** The result for the dialect the caller spoke — the method name it used. */
export function sendMessageResult(
  task: Record<string, unknown>,
  legacy: boolean,
): Record<string, unknown> {
  return legacy ? legacyTaskResult(task) : wrapSendResult(task);
}

/**
 * Members a Task or a Message carries at its own root. An object carrying any
 * of them IS the Task or Message, whatever else it holds.
 */
const TASK_OR_MESSAGE_MEMBERS = ["id", "status", "artifacts", "parts", "messageId", "role"] as const;

/**
 * The Task or Message a `SendMessage` result carries.
 *
 * An object is a `SendMessageResponse` wrapper only when its payload — `task`,
 * else `message` — is an object and it has none of a Task's or Message's own
 * members at its root; then the payload is returned. Anything else, a legacy
 * bare Task included, is returned unchanged, so every reader can unwrap first
 * and then read either dialect the same way.
 */
export function unwrapSendResult(result: unknown): unknown {
  if (!isPlainObject(result)) return result;
  if (TASK_OR_MESSAGE_MEMBERS.some((member) => member in result)) return result;
  for (const key of ["task", "message"] as const) {
    if (isPlainObject(result[key])) return result[key];
  }
  return result;
}

/** What a POST hands back: its status now, its body once. A fetch
 * `Response` is one. */
export interface PostedReply {
  readonly status: number;
  text(): Promise<string>;
}

/** The transport: POST `body` as JSON to `url` with the extra headers. */
export type A2aPost<R extends PostedReply> = (
  url: string,
  body: Record<string, unknown>,
  timeoutMs: number,
  extraHeaders?: Record<string, string>,
) => Promise<R>;

/** A send's final answer, its body already read, and whether the legacy
 * retry produced it. */
export interface SendOutcome<R extends PostedReply> {
  readonly reply: R;
  readonly text: string;
  readonly legacy: boolean;
}

function parseJsonOrUndefined(text: string): unknown {
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return undefined;
  }
}

/**
 * POST the 1.0 `body`; re-send `legacyBody()` once, only on -32601.
 *
 * -32601 means the agent never dispatched the method, so the retry cannot run
 * the work twice. No other answer — a result, another error, a non-200, a body
 * that is not JSON — and no transport failure is retried: each may already
 * have reached the handler. An agent built before the 1.0 names answers
 * `SendMessage` with -32601 before any guard runs, so the retry is also what
 * reaches such an agent's signature gate. `legacyBody` is called only when it
 * is sent, so any ids it mints are fresh. Both attempts carry
 * `A2A-Version: 1.0` and get the whole `timeoutMs`; the answer returned is the
 * last attempt's. (Python: `post_send_message`.)
 */
export async function postSendMessage<R extends PostedReply>(
  post: A2aPost<R>,
  url: string,
  opts: {
    body: Record<string, unknown>;
    legacyBody: () => Record<string, unknown>;
    timeoutMs: number;
  },
): Promise<SendOutcome<R>> {
  const first = await post(url, opts.body, opts.timeoutMs, versionHeaders());
  const firstText = await first.text();
  if (!isMethodNotFound(parseJsonOrUndefined(firstText))) {
    return { reply: first, text: firstText, legacy: false };
  }
  const retry = await post(url, opts.legacyBody(), opts.timeoutMs, versionHeaders());
  return { reply: retry, text: await retry.text(), legacy: true };
}

/**
 * Pull the reply text out of an A2A result, wherever the agent put it.
 *
 * 1.0 lets a conformant agent answer in three places and all three are legal:
 * artifacts, a bare Message result (`parts` at the root), or a Task whose final
 * agent turn sits in `status.message.parts`. Every text part across all
 * artifacts is kept and newline-joined — an agent may legitimately split one
 * answer, and returning only the first silently truncates it. A 1.0
 * `SendMessage` result is unwrapped first.
 */
export function resultText(wireResult: unknown): string | null {
  const result = unwrapSendResult(wireResult);
  if (!isPlainObject(result)) return null;

  const artifacts = result["artifacts"];
  if (Array.isArray(artifacts)) {
    const collected: string[] = [];
    for (const artifact of artifacts) {
      if (isPlainObject(artifact)) collected.push(...partsText(artifact["parts"]));
    }
    if (collected.length > 0) return collected.join("\n");
  }

  const rootParts = partsText(result["parts"]);
  if (rootParts.length > 0) return rootParts.join("\n");

  const status = result["status"];
  if (isPlainObject(status) && isPlainObject(status["message"])) {
    const statusParts = partsText(
      (status["message"] as Record<string, unknown>)["parts"],
    );
    if (statusParts.length > 0) return statusParts.join("\n");
  }
  return null;
}

/** The Task state an agent declared, or null for a Message result. A 1.0
 * `SendMessage` result is unwrapped first. */
export function resultState(wireResult: unknown): string | null {
  const result = unwrapSendResult(wireResult);
  if (!isPlainObject(result)) return null;
  const status = result["status"];
  if (!isPlainObject(status)) return null;
  const state = status["state"];
  return typeof state === "string" ? state : null;
}
