/**
 * node:http server that exposes all Gjallar protocol endpoints for a
 * GjallarAgent. (Port of the Python SDK's FastAPI `server.py` — same routes,
 * same parsing rules, same envelopes.)
 */

import * as http from "node:http";
import { randomUUID } from "node:crypto";
import { A2A_CARD_PATH } from "./a2aCard.js";
import {
  A2A_VERSION,
  A2A_VERSION_HEADER,
  ERROR_INVALID_PARAMS,
  ERROR_METHOD_NOT_FOUND,
  ERROR_TASK_NOT_FOUND,
  LEGACY_METHOD_SEND_MESSAGE,
  METHOD_GET_TASK,
  METHOD_SEND_MESSAGE,
  TASK_STATE_COMPLETED,
  describeParts,
  partText,
  resolveMethod,
} from "./a2aWire.js";
import { isSelfEvaluation } from "./evaluation.js";
import { runWithInvocation } from "./guard.js";
import {
  AGENT_REFUSAL_RPC_CODE,
  AgentRefusal,
  EMPTY_REPLY_CLASS,
  EmptyReply,
  HarnessReject,
} from "./harness/errors.js";
import { networkFloorProblems } from "./harness/floors.js";
import { RateLimited } from "./harness/guards.js";
import { routesToEvaluator } from "./harness/pipeline.js";
import { RecentTasksFailed } from "./harness/taskHealth.js";
import { Callback, runWithCallback } from "./history.js";
import { NeedInputValidationError, parseAnswers, runWithNeedRecording } from "./needs.js";
import type { NeedInput } from "./needs.js";
import { parseJsonWithinDepth } from "./pyjson.js";
import { directReplyBody, taskReplyResult } from "./replyShapes.js";
import { logger, setGjallarLogLevel } from "./logger.js";
import type { GjallarLogLevel } from "./logger.js";
import type { AgentContext } from "./models.js";
import type { GjallarAgent } from "./agent.js";

// ---------------------------------------------------------------------------
// Logging — minimal leveled `[gjallar]` logger on console (zero deps).
// Default level mirrors Python's unconfigured `gjallar.*` logger (WARNING);
// `serve()` raises it to the operator's log_level so the proof-of-life lines
// reach the console in real deployments.
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// Handler-concurrency limiter.
//
// Python bounds a dedicated threadpool (NOT anyio's process-global default —
// long-running LLM handlers hold their token for tens of seconds, and a
// shared pool would silently re-freeze the agent). Node is a single-threaded
// event loop, so the port bounds **concurrent in-flight handler invocations**
// (async handlers) with a semaphore sized via GJALLAR_HANDLER_CONCURRENCY.
// Admission (size, rate, signature) runs BEFORE the limiter, so floods, junk
// proofs and a verified call over Gjallar's budget are answered even when
// every handler slot is saturated — queued behind the limiter instead, each
// rejected-in-waiting request would pin its buffered body (up to
// max_body_bytes) in an unbounded FIFO. Python checks a proof in slots of its
// own, because its DID fetch blocks a thread; here it is an await, which
// holds nothing. Card fetches never touch the limiter and stay live
// regardless.
//
// Sync (blocking) JS handlers block the event loop — that is a JavaScript
// fact, not something the limiter can fix; write `async` handlers for
// long-running work.
//
// Gjallar's self-evaluation question gets slots of its own when an evalLlm
// answers it, as many as the tasks get: with the slots shared, a question
// queued behind tasks that run for tens of seconds, and Gjallar allows about
// 20. GJALLAR_HANDLER_CONCURRENCY=1 still means no callable runs twice at
// once — one task at a time, one question at a time. A question the handler
// itself answers takes a task slot, so a handler that must not run twice at
// once never does.
// ---------------------------------------------------------------------------

export const HANDLER_CONCURRENCY_DEFAULT = 64;

/** Async counting semaphore bounding concurrent handler invocations. */
export class Semaphore {
  readonly totalTokens: number;
  private inUse = 0;
  private readonly waiters: Array<() => void> = [];

  constructor(tokens: number) {
    this.totalTokens = Math.max(1, tokens);
  }

  /** @internal Test hook. */
  get inFlight(): number {
    return this.inUse;
  }

  async acquire(): Promise<void> {
    if (this.inUse < this.totalTokens) {
      this.inUse += 1;
      return;
    }
    // Park until release() hands us its token directly (inUse stays counted
    // for the handed-off token, so a racing fresh acquire cannot overshoot).
    await new Promise<void>((resolve) => {
      this.waiters.push(resolve);
    });
  }

  release(): void {
    const next = this.waiters.shift();
    if (next !== undefined) {
      // Hand the token to the waiter without ever returning it to the pool.
      next();
      return;
    }
    this.inUse -= 1;
  }
}

let handlerLimiter: Semaphore | null = null;

export function getHandlerLimiter(): Semaphore {
  if (handlerLimiter === null) {
    const raw = process.env["GJALLAR_HANDLER_CONCURRENCY"] ?? "";
    const trimmed = raw.trim();
    let tokens: number;
    if (/^[+-]?\d+$/.test(trimmed)) {
      tokens = Math.max(1, Number.parseInt(trimmed, 10));
    } else {
      if (raw) {
        // Loud, not silent: this env var is the documented escape hatch (=1)
        // for handlers that must not run concurrently, so a typo that
        // silently fell back to 64-way concurrency would hand the operator
        // the exact data races they tried to opt out of. Unset stays silent —
        // the default is the normal case.
        logger.warning(
          `GJALLAR_HANDLER_CONCURRENCY='${raw}' is not an integer; using the ` +
            `default of ${HANDLER_CONCURRENCY_DEFAULT} concurrent handlers`,
        );
      }
      tokens = HANDLER_CONCURRENCY_DEFAULT;
    }
    handlerLimiter = new Semaphore(tokens);
  }
  return handlerLimiter;
}

let evalLimiter: Semaphore | null = null;

/** The evalLlm's slots: as many as the tasks get, and never theirs. */
export function getEvalLimiter(): Semaphore {
  if (evalLimiter === null) {
    evalLimiter = new Semaphore(getHandlerLimiter().totalTokens);
  }
  return evalLimiter;
}

/** The slots one invocation waits for, by the rule the pipeline routes by:
 * a question leaves the task slots only when the eval handler answers it. */
function dispatchLimiter(agent: GjallarAgent, isEval: boolean): Semaphore {
  return routesToEvaluator(agent, isEval) ? getEvalLimiter() : getHandlerLimiter();
}

/** @internal Reset the module-level limiters (test seam mirroring the Python
 * suite's `monkeypatch.setattr(server, "_handler_limiter", None)`). */
export function resetHandlerLimiterForTests(): void {
  handlerLimiter = null;
  evalLimiter = null;
}

interface DispatchArgs {
  message: string;
  ctx: AgentContext;
  clientIp: string;
  gjallarMeta: Record<string, unknown>;
  requestId: string;
  isEval: boolean;
}

/**
 * Run the guard pipeline + handler for one invocation.
 *
 * `pipeline.admit` runs here, before the limiter: size, the proof's shape and
 * signature, and the rate charge its verdict picks, so a call the SDK's
 * guards refuse is answered even when every handler slot is saturated (see
 * the limiter note above). The rest — input guard, handler, output guard —
 * runs inside a limiter slot. Throws HarnessReject on guard rejection,
 * AgentRefusal when the agent's own code refuses and EmptyReply on a blank
 * reply — each route maps them to its own envelope shape.
 *
 * Both invoke routes MUST go through this helper: it is the single place that
 * guarantees admission runs pre-limiter and is not re-run (double-billed)
 * inside the slot, and that picks the invocation's slots. A pipeline written
 * without `admit` admits the call in `run`, inside the slot.
 */
async function dispatchThroughPipeline(
  agent: GjallarAgent,
  args: DispatchArgs,
): Promise<string | NeedInput> {
  const pipeline = await agent.pipeline();
  const call = {
    message: args.message,
    ctx: args.ctx,
    clientIp: args.clientIp,
    gjallarMeta: args.gjallarMeta,
    requestId: args.requestId,
    isEval: args.isEval,
  };
  const verified = pipeline.admit === undefined ? undefined : await pipeline.admit(call);
  const limiter = dispatchLimiter(agent, args.isEval);
  await limiter.acquire();
  try {
    return await pipeline.run({ ...call, verified });
  } finally {
    limiter.release();
  }
}

// ---------------------------------------------------------------------------
// Wire helpers
// ---------------------------------------------------------------------------

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function sendJson(res: http.ServerResponse, status: number, payload: unknown): void {
  const body = JSON.stringify(payload);
  res.writeHead(status, {
    "content-type": "application/json",
    "content-length": Buffer.byteLength(body),
  });
  res.end(body);
}

const EMPTY_REPLY_MESSAGE = `Internal handler error (${EMPTY_REPLY_CLASS})`;

/** The what/why/fix a guard's rejection or the agent's refusal carries, and
 * the bucket a rate-limited call was charged to. */
function rejectionData(e: HarnessReject | AgentRefusal): Record<string, string> {
  const data: Record<string, string> = {
    reason: e.reason,
    what: e.what,
    why: e.why,
    fix: e.fix,
    request_id: e.requestId,
  };
  if (e instanceof RateLimited) data["bucket"] = e.bucket;
  return data;
}

/** The same, in the direct `{"message"}` shape's flat body. */
function flatRejection(e: HarnessReject | AgentRefusal): Record<string, string> {
  const { what, ...rest } = rejectionData(e);
  return { error: what!, ...rest };
}

function logRefusal(e: AgentRefusal, method: string, intent: string): void {
  logger.warning(`agent refused ${method} | req=${e.requestId} reason=${e.reason} intent=${intent}`);
}

function logEmptyReply(requestId: string, method: string, intent: string): void {
  logger.warning(
    `agent's reply to ${method} was blank after the output filters | req=${requestId} intent=${intent}`,
  );
}

function errorClassName(e: unknown): string {
  if (typeof e === "object" && e !== null) {
    const name = (e as { constructor?: { name?: string } }).constructor?.name;
    if (name) return name;
  }
  return typeof e;
}

/**
 * Build a Callback from `metadata.gjallar.callback`, or null.
 *
 * Gjallar sends `{url, token, expires_at}` plus an optional `recall_url`.
 * Both url and token are required; a malformed or absent block yields null,
 * in which case `history.fetch()` throws a clear Error if the handler tries
 * it. `recall_url` is present only when the network grants L3 cross-session
 * memory (customer consented); absent ⇒ `history.recall()` is locked for
 * this invocation.
 */
export function extractCallback(gjallarMeta: Record<string, unknown>): Callback | null {
  const cb = gjallarMeta["callback"];
  if (!isPlainObject(cb)) {
    return null;
  }
  const url = cb["url"];
  const token = cb["token"];
  if (!url || !token) {
    return null;
  }
  const expiresAt = cb["expires_at"];
  const recallUrl = cb["recall_url"];
  return new Callback({
    url: String(url),
    token: String(token),
    // `|| ""` collapses a JSON null to "" — `String(null)` would be the
    // truthy string "null", which for recall_url would walk past the consent
    // gate. The empty default keeps recall locked when not granted.
    expiresAt: expiresAt ? String(expiresAt) : "",
    recallUrl: recallUrl ? String(recallUrl) : "",
  });
}

/** `{ok: true, raw}` on success; `{ok: false}` when the body exceeded `cap`
 * — buffering stops immediately and the rest of the stream is discarded. */
function readBodyWithCap(
  req: http.IncomingMessage,
  cap: number | null,
): Promise<{ ok: true; raw: Buffer } | { ok: false }> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    let total = 0;
    let done = false;
    req.on("data", (chunk: Buffer) => {
      if (done) return;
      total += chunk.length;
      if (cap !== null && total > cap) {
        done = true;
        // Stop buffering the instant we exceed the cap (transport DoS);
        // the remaining stream is drained (this listener keeps consuming)
        // and discarded so the client can still read our 413.
        chunks.length = 0;
        resolve({ ok: false });
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => {
      if (!done) {
        done = true;
        resolve({ ok: true, raw: Buffer.concat(chunks) });
      }
    });
    req.on("error", (err) => {
      if (!done) {
        done = true;
        reject(err);
      }
    });
  });
}

export interface GjallarApp {
  /** Attachable request listener for embedding in an existing node:http
   * (or compatible) server. */
  handler: http.RequestListener;
  /** Create and start an `http.Server` bound to `port`/`host`. */
  listen(port: number, host?: string): http.Server;
}

/** Create the Gjallar HTTP app serving the Gjallar protocol endpoints. */
export function createGjallarApp(agent: GjallarAgent): GjallarApp {
  if (agent.harnessConfig !== null) {
    for (const problem of networkFloorProblems(agent.harnessConfig)) logger.warning(problem);
  }
  const handler: http.RequestListener = (req, res) => {
    handleRequest(agent, req, res).catch((err: unknown) => {
      logger.exception("unhandled server error", err);
      if (!res.headersSent) {
        sendJson(res, 500, { error: "Internal server error" });
      } else {
        res.end();
      }
    });
  };
  return {
    handler,
    listen(port: number, host = "0.0.0.0"): http.Server {
      const server = http.createServer(handler);
      server.listen(port, host);
      return server;
    },
  };
}

async function handleRequest(
  agent: GjallarAgent,
  req: http.IncomingMessage,
  res: http.ServerResponse,
): Promise<void> {
  const baseUrl = `http://${req.headers.host ?? "localhost"}`;
  let path: string;
  try {
    path = new URL(req.url ?? "/", baseUrl).pathname;
  } catch {
    path = "/";
  }
  const method = (req.method ?? "GET").toUpperCase();

  // -----------------------------------------------------------------
  // Gjallar Agent Card (canonical liveness signal — never touches the
  // handler limiter, so it stays live while every slot is busy).
  // -----------------------------------------------------------------
  if (path === "/.well-known/gjallar.json") {
    if (method !== "GET") {
      sendJson(res, 405, { detail: "Method Not Allowed" });
      return;
    }
    sendJson(res, 200, agent.getCard(baseUrl, agent.harnessConfig?.rootPath ?? ""));
    return;
  }

  // -----------------------------------------------------------------
  // The standard A2A 1.0 card (Gjallar Card Profile v1) — how every A2A
  // client discovers an agent. Built from the gjallar card with the same
  // base URL and prefix, so the two always name the same invoke URL; like
  // it, it never touches the handler limiter.
  // -----------------------------------------------------------------
  if (path === A2A_CARD_PATH) {
    if (method !== "GET") {
      sendJson(res, 405, { detail: "Method Not Allowed" });
      return;
    }
    sendJson(res, 200, agent.getA2ACard(baseUrl, agent.harnessConfig?.rootPath ?? ""));
    return;
  }

  // -----------------------------------------------------------------
  // A2A Invoke (JSON-RPC 2.0)
  // -----------------------------------------------------------------
  if (path === "/a2a") {
    if (method !== "POST") {
      sendJson(res, 405, { detail: "Method Not Allowed" });
      return;
    }
    // An ABSENT `A2A-Version` header MEANS 0.3 under the spec's own rule, so
    // without this a caller negotiating with us concludes we are a 0.3 agent
    // no matter what we put in the body. Set once here rather than at each
    // return point: `handleA2a` has eight of them, several on error paths,
    // and a version header present on success but missing on failure is worse
    // than none — it makes the failure look like a different agent answered.
    // Node merges `setHeader` values into every later `writeHead`.
    res.setHeader(A2A_VERSION_HEADER, A2A_VERSION);
    await handleA2a(agent, req, res);
    return;
  }

  // All legacy REST routes (health/signal/evaluate/report) are gone —
  // liveness is a successful card fetch; everything else is server-side.
  //
  // That 404 also covers `/docs`, `/redoc` and `/openapi.json`. This server
  // generates no OpenAPI document and mounts no docs routes; Python's FastAPI
  // would serve all three unless told not to, so `create_gjallar_app` there
  // passes `docs_url=None`. Neither SDK publishes a schema: an agent is a
  // public endpoint, and a route nothing in the protocol reads is only ever
  // surface to defend. If a schema route is ever added here, it must not be
  // mounted unconditionally.
  sendJson(res, 404, { detail: "Not Found" });
}

async function handleA2a(
  agent: GjallarAgent,
  req: http.IncomingMessage,
  res: http.ServerResponse,
): Promise<void> {
  // Hard body cap BEFORE parsing — a huge or chunked body must not be
  // buffered/parsed into memory before any guard runs (transport DoS). We
  // stop buffering the instant we exceed the cap. The in-handler
  // SizeLimitGuard is a secondary check on the extracted message field.
  const maxBody = agent.harnessConfig !== null ? agent.harnessConfig.maxBodyBytes : 1_048_576;
  const read = await readBodyWithCap(req, maxBody);
  if (!read.ok) {
    sendJson(res, 413, {
      error: `request body exceeds the ${maxBody}-byte limit`,
      reason: "body_too_large",
      request_id: randomUUID(),
    });
    return;
  }

  // Nested past MAX_DECODE_DEPTH is refused like undecodable text, where
  // Python's json.loads gives up (DESIGN.md, accepted deviations).
  let body: unknown;
  try {
    body = read.raw.length > 0 ? parseJsonWithinDepth(read.raw.toString("utf-8")) : {};
  } catch {
    sendJson(res, 400, { error: "invalid JSON body", reason: "bad_json" });
    return;
  }
  if (!isPlainObject(body)) {
    sendJson(res, 400, { error: "JSON body must be an object", reason: "bad_json" });
    return;
  }

  // Direct-invoke form: `{"message": "..."}` → `{"response": "..."}`.
  // Clients that don't want to wrangle a JSON-RPC envelope (scripts, curl,
  // simple integrations, legacy probes) can POST the message directly and
  // receive a flat response. JSON-RPC callers are detected by the presence
  // of either `jsonrpc` or `method` and get the full envelope back.
  if ("message" in body && !("method" in body) && !("jsonrpc" in body)) {
    await handleDirectMessage(agent, req, res, body);
    return;
  }

  const rpcId: unknown = "id" in body ? body["id"] : randomUUID();
  const rawParams = "params" in body ? body["params"] : {};
  const params = isPlainObject(rawParams) ? rawParams : {};

  // Both names for each method; the name the caller used picks the dialect of
  // the answer (a2aWire.resolveMethod is the one place names are mapped).
  const [method, legacy] = resolveMethod(body["method"]);

  if (method === METHOD_SEND_MESSAGE) {
    await handleMessageSend(agent, req, res, rpcId, params, legacy);
    return;
  }

  if (method !== null) {
    sendJson(res, 200, taskQueryReply(method, legacy, rpcId, params));
    return;
  }

  sendJson(
    res,
    200,
    rpcError(rpcId, ERROR_METHOD_NOT_FOUND, `Method not found: ${String(body["method"] ?? "")}`),
  );
}

function rpcError(rpcId: unknown, code: number, message: string): Record<string, unknown> {
  return { jsonrpc: "2.0", id: rpcId, error: { code, message } };
}

/**
 * GetTask / CancelTask. This server keeps no tasks.
 *
 * The legacy names keep the fixed answers they always had. A 1.0 name gets the
 * honest one — no such task — because a fabricated COMPLETED Task is exactly
 * the false answer a 1.0 client cannot detect.
 */
function taskQueryReply(
  method: string,
  legacy: boolean,
  rpcId: unknown,
  params: Record<string, unknown>,
): Record<string, unknown> {
  if (legacy) {
    // 0.3 answered `{status: "completed"}` — a bare string where 1.0 has a
    // TaskStatus object, which a conformant client cannot parse at all.
    const result =
      method === METHOD_GET_TASK ? { status: { state: TASK_STATE_COMPLETED } } : { cancelled: true };
    return { jsonrpc: "2.0", id: rpcId, result };
  }
  const taskId = params["id"];
  if (typeof taskId !== "string") {
    return rpcError(rpcId, ERROR_INVALID_PARAMS, "Invalid params: params.id must be the task id, a string");
  }
  return rpcError(rpcId, ERROR_TASK_NOT_FOUND, `Task not found: ${taskId}`);
}

/**
 * Flat `{"message": ...}` → flat `{"response": ...}` invoke.
 *
 * No JSON-RPC envelope either direction. Useful for curl, smoke tests, and
 * simple integrations that don't speak A2A.
 */
async function handleDirectMessage(
  agent: GjallarAgent,
  req: http.IncomingMessage,
  res: http.ServerResponse,
  body: Record<string, unknown>,
): Promise<void> {
  const rawMessage = body["message"];
  const message = rawMessage ? String(rawMessage) : "";
  const ctx: AgentContext = {
    // `context_id`, as Python has read it since 0.17.0 renamed `session_id`.
    contextId: String(body["context_id"] || body["sessionId"] || randomUUID()),
    taskId: String(body["task_id"] || body["taskId"] || randomUUID()),
  };
  const requestId = randomUUID();
  const clientIp = req.socket.remoteAddress ?? "unknown";

  let responseText: string | NeedInput;
  try {
    // The tool form of needInput records into an AsyncLocalStorage opened
    // around dispatch (see needs.ts); guarded tools read the request's
    // record from another (guard.ts). This shape carries no Gjallar
    // metadata, so no proof and no receipt: its side-effecting tools never run.
    responseText = await runWithInvocation({ isEval: false, taskId: ctx.taskId }, () =>
      runWithNeedRecording(() =>
        dispatchThroughPipeline(agent, {
          message,
          ctx,
          clientIp,
          gjallarMeta: {},
          requestId,
          isEval: false,
        }),
      ),
    );
  } catch (e) {
    if (e instanceof HarnessReject) {
      // Guard rejection (size/rate/signature) — actionable what/why/fix.
      sendJson(res, e.httpStatus, flatRejection(e));
      return;
    }
    if (e instanceof AgentRefusal) {
      // The agent's own code refused: what/why/fix, but a failure's 500,
      // never the status the author chose.
      logRefusal(e, "direct", "task");
      sendJson(res, 500, flatRejection(e));
      return;
    }
    if (e instanceof EmptyReply) {
      logEmptyReply(requestId, "direct", "task");
      sendJson(res, 500, { error: EMPTY_REPLY_MESSAGE });
      return;
    }
    if (e instanceof NeedInputValidationError) {
      sendJson(res, 500, {
        error: "Agent produced invalid need_input parameters",
        ...needInputFailure(e, requestId),
      });
      return;
    }
    // Server-side gets the full error; the wire body gets the exception
    // class name only. The handler exception body could carry user data /
    // internal paths / secrets, and Gjallar or any other caller has no need
    // for that detail.
    logger.exception(`Agent invoke failed (direct shape) req=${requestId}`, e);
    sendJson(res, 500, { error: `Internal handler error (${errorClassName(e)})` });
    return;
  }

  sendJson(res, 200, directReplyBody(responseText, ctx.taskId));
}

/** The identity + routing facts carried by one send's envelope. */
interface MessageSendEnvelope {
  /** The customer's text, or null when the request carried no text part. */
  text: string | null;
  /**
   * The raw parts, kept so a textless request can be REPORTED rather than
   * just refused. Under 1.0 there is no discriminator to name in the log, so
   * the operator needs to be told which member each part actually carried.
   */
  parts: unknown[];
  ctx: AgentContext;
  gjallarMeta: Record<string, unknown>;
  isEval: boolean;
}

/**
 * Parse a send's params object (`SendMessage` or `message/send` — the params
 * are the same) into the values the pipeline needs. `method` is the name the
 * caller used, for the log line. Every rule here is wire-alignment-critical —
 * it must match Python's `server._handle_message_send` exactly (see
 * typescript/DESIGN.md), so keep this together and test it as one unit.
 */
export function parseMessageSendEnvelope(
  params: Record<string, unknown>,
  method: string = METHOD_SEND_MESSAGE,
): MessageSendEnvelope {
  const messageData = isPlainObject(params["message"]) ? params["message"] : {};
  const rawParts = messageData["parts"];
  const parts: unknown[] = Array.isArray(rawParts) ? rawParts : [];

  // Extract the first TEXT part. The A2A rule itself lives in `a2aWire`, shared verbatim with the Python
  // SDK and the network so no end can disagree about what a Part is. In 1.0 a
  // Part carries exactly one of `text`/`raw`/`url`/`data` and there is no
  // discriminator; `partText` additionally refuses a leftover 0.3
  // discriminator that CONTRADICTS the member, which is what keeps
  // `{kind: "file", text: "receipt.pdf"}` from becoming the request. That was
  // a real bug here once — a filename was answered as if the customer had
  // typed it.
  //
  // The ONE thing added on top is not A2A at all: a bare string in `parts`.
  // No version of the spec permits it, but hand-written and curl-driven
  // callers send `parts: ["hello"]` constantly, and refusing it would break
  // working agents to enforce a rule those callers never claimed to follow.
  //
  // There is deliberately no fallback beyond that. `text` used to become a
  // byte-exact Python-style JSON dump of params — the whole JSON-RPC
  // envelope, invocation proof included — handed to the handler as if the
  // customer had typed it. The agent then spent a model call answering a JSON
  // document with nothing logged, so the only visible symptom was a nonsense
  // reply. `null` lets the caller answer "invalid params", which is what it is.
  //
  // Mirrors Python's `server._first_text_part` exactly (see DESIGN.md).
  let text: string | null = null;
  for (const part of parts) {
    if (typeof part === "string") {
      text = part;
      break;
    }
    const parsed = partText(part);
    if (parsed !== null) {
      text = parsed;
      break;
    }
  }

  // A2A 1.0 puts the stable conversation identity on the message itself
  // (`params.message.contextId`), not on the params envelope. Gjallar's
  // invoker sets it there; older / direct callers may use `params.sessionId`;
  // if neither is present we mint a UUID, which the 1.0 answer returns.
  // taskId lives in the same place: a 1.0 first send carries none and the id
  // is minted here; a continuation (and every legacy send) names one.
  // messageId is what a 1.0 invocation proof binds.
  const metadata = isPlainObject(params["metadata"]) ? params["metadata"] : {};
  const gjallarMeta = isPlainObject(metadata["gjallar"]) ? metadata["gjallar"] : {};
  // Answers to a need this agent raised, on a continuation of that task (see
  // needs.ts), and the caller's messageId: each present only when there is
  // one, so a plain first send's context is the {contextId, taskId} pair.
  const answers = parseAnswers(gjallarMeta);
  const messageId = String(messageData["messageId"] || "");
  const ctx: AgentContext = {
    contextId: String(messageData["contextId"] || params["sessionId"] || randomUUID()),
    taskId: String(messageData["taskId"] || params["taskId"] || randomUUID()),
    ...(messageId ? { messageId } : {}),
    ...(Object.keys(answers).length > 0 ? { answers } : {}),
  };

  // Intent-based dispatch: Gjallar flags self-evaluation prompts with
  // `params.metadata.gjallar.intent == "self_evaluate"`. When the operator
  // passed `evalLlm` to serve(), the pipeline routes to their eval handler
  // — skipping any tool calls / runner setup / large context the main
  // handler would build. When no eval handler is registered, eval prompts
  // route to the main handler, which is safe only when that handler is a
  // model and nothing else (see evaluation.ts).
  //
  // The intent flag lives in metadata, not in the message text itself, so
  // the agent's main handler (when used for evals) doesn't see protocol-
  // level noise — just the prompt the LLM needs to follow. A message with NO
  // Gjallar metadata is also read by its text (0.30.0): the question copied
  // by another caller used to reach the main handler as a customer's
  // request, whose tools then ran on the question's own wording. A message
  // that carries Gjallar metadata is routed by the flag alone — Gjallar flags
  // every question and never a customer's task, so reading the text there
  // would let a task shaped like the question be answered with a verdict.
  const flagged = gjallarMeta["intent"] === "self_evaluate";
  const recognised = Object.keys(gjallarMeta).length === 0 && isSelfEvaluation(text);
  if (recognised) {
    logger.info(`${method} routed as Gjallar's question by its text (no Gjallar metadata)`);
  }
  return { text, parts, ctx, gjallarMeta, isEval: flagged || recognised };
}

/**
 * Proof-of-life logging: make it visible in the agent's console that the
 * GJALLAR NETWORK is really invoking this agent. A request carrying
 * `metadata.gjallar` came from the Gjallar orchestrator (not a random
 * A2A/curl client); an `invocationProof` means the call was
 * cryptographically signed by the network. `intent` shows whether this is
 * the broadcast self-eval pass or a real task. Logged at INFO so operators
 * see it without DEBUG.
 *
 * INFO logs metadata ONLY (no message content) so the operator's log sink
 * never receives user PII by default; the verbatim preview is at DEBUG for
 * opt-in troubleshooting.
 */
function logProofOfLife(env: MessageSendEnvelope): void {
  const { ctx, gjallarMeta, isEval } = env;
  // Null when the request carried no text part. The proof-of-life line is
  // most valuable on exactly those requests, so it logs rather than skips.
  const text = env.text ?? "";
  if (Object.keys(gjallarMeta).length > 0) {
    logger.info(
      `<== GJALLAR NETWORK invoked this agent | intent=${isEval ? "self_evaluate" : "task"} | ` +
        `context=${ctx.contextId.slice(0, 8)} task=${ctx.taskId.slice(0, 8)} | ` +
        `invocationProof=${gjallarMeta["invocationProof"] ? "present(signed)" : "absent"} | ` +
        `msglen=${text.length}`,
    );
  } else {
    logger.info(
      `<== A2A invoke (no gjallar metadata; direct/non-network caller) | ` +
        `task=${ctx.taskId.slice(0, 8)} | msglen=${text.length}`,
    );
  }
  logger.debug(`    inbound msg preview: ${JSON.stringify(text.slice(0, 140))}`);
}

/** Report SDK validation failures using fixed metadata, without raw arguments or stacks. */
function needInputFailure(error: NeedInputValidationError, requestId: string): Record<string, string> {
  const data: Record<string, string> = {
    ...error.asDict(),
    fix: "Correct the indicated need_input parameter and retry the tool call.",
    request_id: requestId,
  };
  logger.warning(`Invalid need_input | req=${requestId} parameter=${data.parameter} issue=${data.issue}`);
  return data;
}

/**
 * Map a failed send onto its JSON-RPC error envelope in both dialects.
 * Guards carry their actionable rejection; the agent's own refusal keeps its
 * what/why/fix under -32000; invalid need_input parameters use bounded
 * validation metadata. Other handler crashes, a blank reply included, expose
 * only the class.
 */
function sendMessageSendError(
  res: http.ServerResponse,
  rpcId: unknown,
  e: unknown,
  ctx: { method: string; requestId: string; intentLabel: string; handlerLabel: string },
): void {
  if (e instanceof HarnessReject) {
    logger.warning(
      `guard rejected ${ctx.method} | req=${ctx.requestId} reason=${e.reason} intent=${ctx.intentLabel}`,
    );
    sendJson(res, e.httpStatus, {
      jsonrpc: "2.0",
      id: rpcId,
      error: { code: e.rpcCode, message: e.what, data: rejectionData(e) },
    });
    return;
  }
  if (e instanceof AgentRefusal) {
    // The agent's own code refused (a validator, the handler, a filter, the
    // eval handler). It keeps its what/why/fix but leaves as the handler
    // error it is: only the SDK's guards answer 401/413/429.
    logRefusal(e, ctx.method, ctx.intentLabel);
    sendJson(res, 200, {
      jsonrpc: "2.0",
      id: rpcId,
      error: { code: AGENT_REFUSAL_RPC_CODE, message: e.what, data: rejectionData(e) },
    });
    return;
  }
  if (e instanceof EmptyReply) {
    logEmptyReply(ctx.requestId, ctx.method, ctx.intentLabel);
    sendJson(res, 200, {
      jsonrpc: "2.0",
      id: rpcId,
      error: { code: AGENT_REFUSAL_RPC_CODE, message: EMPTY_REPLY_MESSAGE },
    });
    return;
  }
  if (e instanceof NeedInputValidationError) {
    sendJson(res, 200, {
      jsonrpc: "2.0", id: rpcId,
      error: {
        code: -32000,
        message: "Agent produced invalid need_input parameters",
        data: needInputFailure(e, ctx.requestId),
      },
    });
    return;
  }
  if (e instanceof RecentTasksFailed) {
    // Registration's probe, answered on purpose while this agent's recent
    // tasks keep failing; the task-health log already said why, so one line
    // rather than a stack trace.
    logger.warning(`answered registration's probe with RecentTasksFailed | req=${ctx.requestId}`);
  } else {
    logger.exception(
      `Agent ${ctx.handlerLabel} failed (${ctx.method}, intent=${ctx.intentLabel}) ` +
        `req=${ctx.requestId}`,
      e,
    );
  }
  sendJson(res, 200, {
    jsonrpc: "2.0",
    id: rpcId,
    error: {
      code: -32000,
      message: `Internal handler error (${errorClassName(e)})`,
    },
  });
}

/**
 * Handle SendMessage (or its legacy name, message/send) — the main agent
 * invocation. `legacy` picks the dialect of the answer; errors are JSON-RPC
 * errors in both dialects.
 */
async function handleMessageSend(
  agent: GjallarAgent,
  req: http.IncomingMessage,
  res: http.ServerResponse,
  rpcId: unknown,
  params: Record<string, unknown>,
  legacy: boolean,
): Promise<void> {
  // The name the caller used, for the operator's log lines.
  const method = legacy ? LEGACY_METHOD_SEND_MESSAGE : METHOD_SEND_MESSAGE;
  const envelope = parseMessageSendEnvelope(params, method);
  const { text, ctx, gjallarMeta, isEval } = envelope;
  if (text === null) {
    // A request we cannot read is a malformed request. Saying so lets the
    // caller fix it; guessing does not.
    logger.warning(
      `[gjallar] ${method} carried no text part ` +
        `(part members: ${describeParts(envelope.parts).join(", ")}) ` +
        `rpc_id=${String(rpcId)}`,
    );
    sendJson(
      res,
      200,
      rpcError(
        rpcId,
        ERROR_INVALID_PARAMS,
        "Invalid params: message.parts carries no text part. " +
          'Send at least one part shaped {"text": "...", "mediaType": "text/plain"} ' +
          "(A2A 1.0 parts are member-based; there is no 'kind').",
      ),
    );
    return;
  }
  const intentLabel = isEval ? "self_evaluate" : "task";
  const hasGjallarMeta = Object.keys(gjallarMeta).length > 0;
  logProofOfLife(envelope);
  const t0 = performance.now();

  // Stash the history-callback token (if Gjallar sent one) for the duration
  // of this handler call so the handler can use `history.fetch()` without
  // token wrangling. Scoped via AsyncLocalStorage so it never leaks into the
  // next request (and propagates correctly across await boundaries).
  const requestId = randomUUID();
  const clientIp = req.socket.remoteAddress ?? "unknown";
  const callback = extractCallback(gjallarMeta);
  let responseText: string | NeedInput;
  try {
    // The composed harness pipeline runs the signature gate and routes eval
    // vs task internally before invoking the handler. The tool form of
    // needInput records into an AsyncLocalStorage opened here (needs.ts), and
    // guarded tools read this request's record from another (guard.ts).
    responseText = await runWithCallback(callback, () =>
      runWithInvocation({ isEval, taskId: ctx.taskId, ...(ctx.answers ? { answers: ctx.answers } : {}) }, () =>
        runWithNeedRecording(() =>
          dispatchThroughPipeline(agent, {
            message: text,
            ctx,
            clientIp,
            gjallarMeta,
            requestId,
            isEval,
          }),
        ),
      ),
    );
  } catch (e) {
    sendMessageSendError(res, rpcId, e, {
      method,
      requestId,
      intentLabel,
      handlerLabel: routesToEvaluator(agent, isEval) ? "eval handler" : "invoke handler",
    });
    return;
  }

  logger.info(
    `==> replied to ${hasGjallarMeta ? "GJALLAR NETWORK" : "caller"} | ` +
      `task=${ctx.taskId.slice(0, 8)} intent=${intentLabel} ` +
      `elapsed=${Math.trunc(performance.now() - t0)}ms len=${String(responseText).length}`,
  );
  logger.debug(`    reply preview: ${JSON.stringify(String(responseText).slice(0, 140))}`);
  // A NeedInput leaves the task in input-required with what it needs, and
  // Gjallar decides who answers; a string completes it (see replyShapes.ts).
  sendJson(res, 200, {
    jsonrpc: "2.0",
    id: rpcId,
    result: taskReplyResult(responseText, { taskId: ctx.taskId, contextId: ctx.contextId, legacy }),
  });
}

// Note: `agenthub/self_evaluate` is not a JSON-RPC method. Gjallar sends
// self-evaluation prompts via `SendMessage` / `message/send` (with intent flagged in
// `metadata.gjallar.intent`). Without `evalLlm` the agent's main handler
// processes the prompt, which is safe only for a model-only handler (no
// tools, no paid APIs, no fixed pipeline): one that runs tools takes it for
// a customer's request. `evalLlm` routes the prompt past the main handler;
// `evalLlmFrom` (0.30.0) builds a checked one.

export { setGjallarLogLevel };
export type { GjallarLogLevel };
