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
 * - **Method names survived**: the JSON-RPC binding still uses
 *   `{category}/{action}`, so `message/send` and `tasks/get` are unchanged.
 * - **Version is negotiated by header.** A client MUST send `A2A-Version`; an
 *   ABSENT header means 0.3. Silence is a claim, not a non-answer.
 */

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

export interface MessageSendOptions {
  message: string;
  taskId: string;
  messageId: string;
  contextId?: string | null;
  gjallarMeta?: Record<string, unknown> | null;
  rpcId?: unknown;
  acceptedOutputModes?: string[];
}

/**
 * The JSON-RPC `message/send` request body a CLIENT sends to an agent.
 *
 * The SDK is a client in two places — `gjallar verify`'s smoke probe and its
 * signature-gate probe — and both used to build this by hand. One definition
 * means `verify` proves the wire the network actually speaks, instead of a
 * hand-copy of it that agreed only by accident.
 */
export function buildMessageSendBody(
  opts: MessageSendOptions,
): Record<string, unknown> {
  const message: Record<string, unknown> = {
    messageId: opts.messageId,
    role: ROLE_USER,
    parts: [textPart(opts.message)],
    taskId: opts.taskId,
  };
  if (opts.contextId !== undefined && opts.contextId !== null) {
    message["contextId"] = opts.contextId;
  }

  const params: Record<string, unknown> = {
    message,
    configuration: {
      acceptedOutputModes: opts.acceptedOutputModes ?? [TEXT_MEDIA_TYPE],
      blocking: true,
      historyLength: 0,
    },
  };
  if (opts.gjallarMeta && Object.keys(opts.gjallarMeta).length > 0) {
    params["metadata"] = { gjallar: opts.gjallarMeta };
  }

  return {
    jsonrpc: "2.0",
    id: opts.rpcId ?? 1,
    method: "message/send",
    params,
  };
}

/**
 * The A2A 1.0 Task an agent returns from `message/send`.
 *
 * `taskId` is echoed alongside the spec's `id` because Gjallar has read the
 * former since before 1.0 and dropping it would strand every deployed agent's
 * caller for no protocol gain — an unknown extra member is legal, a missing
 * expected one is not.
 */
export function buildTaskResult(opts: {
  taskId: string;
  text: string;
  state?: string;
  contextId?: string | null;
  metadata?: Record<string, unknown> | null;
}): Record<string, unknown> {
  const result: Record<string, unknown> = {
    id: opts.taskId,
    taskId: opts.taskId,
    status: { state: opts.state ?? TASK_STATE_COMPLETED },
    artifacts: [{ parts: [textPart(opts.text)] }],
  };
  if (opts.contextId !== undefined && opts.contextId !== null) {
    result["contextId"] = opts.contextId;
  }
  if (opts.metadata && Object.keys(opts.metadata).length > 0) {
    result["metadata"] = opts.metadata;
  }
  return result;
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
  const result: Record<string, unknown> = {
    id: opts.taskId,
    taskId: opts.taskId,
    status: {
      state: TASK_STATE_INPUT_REQUIRED,
      message: { role: ROLE_AGENT, parts: [textPart(opts.question)] },
    },
    artifacts: [{ parts: [textPart(opts.question)] }],
    metadata: { gjallar: { needs: opts.needs } },
  };
  if (opts.contextId !== undefined && opts.contextId !== null) {
    result["contextId"] = opts.contextId;
  }
  return result;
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
}): Record<string, unknown> {
  return {
    id: opts.taskId,
    taskId: opts.taskId,
    status: {
      state: opts.state ?? TASK_STATE_FAILED,
      message: { role: ROLE_AGENT, parts: [textPart(opts.message)] },
    },
  };
}

/**
 * Pull the reply text out of an A2A result, wherever the agent put it.
 *
 * 1.0 lets a conformant agent answer in three places and all three are legal:
 * artifacts, a bare Message result (`parts` at the root), or a Task whose final
 * agent turn sits in `status.message.parts`. Every text part across all
 * artifacts is kept and newline-joined — an agent may legitimately split one
 * answer, and returning only the first silently truncates it.
 */
export function resultText(result: unknown): string | null {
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

/** The Task state an agent declared, or null for a Message result. */
export function resultState(result: unknown): string | null {
  if (!isPlainObject(result)) return null;
  const status = result["status"];
  if (!isPlainObject(status)) return null;
  const state = status["state"];
  return typeof state === "string" ? state : null;
}
