/**
 * node:http server that exposes all Gjallar protocol endpoints for a
 * GjallarAgent. (Port of the Python SDK's FastAPI `server.py` — same routes,
 * same parsing rules, same envelopes.)
 */

import * as http from "node:http";
import { randomUUID } from "node:crypto";
import { HarnessReject } from "./harness/errors.js";
import { Callback, runWithCallback } from "./history.js";
import { pyJsonDumps } from "./pyjson.js";
import { logger, setGjallarLogLevel } from "./logger.js";
import type { GjallarLogLevel } from "./logger.js";
import type { AgentContext } from "./models.js";
import type { GjallarAgent } from "./agent.js";
import type { HarnessPipeline } from "./harness/pipeline.js";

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
// The cheap guards (size/rate) run INLINE before the limiter, so floods are
// shed in microseconds even when every handler slot is saturated — queued
// behind the limiter instead, each rejected-in-waiting request would pin its
// buffered body (up to max_body_bytes) in an unbounded FIFO. Card fetches
// never touch the limiter and stay live regardless.
//
// Sync (blocking) JS handlers block the event loop — that is a JavaScript
// fact, not something the limiter can fix; write `async` handlers for
// long-running work.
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

/** @internal Reset the module-level limiter (test seam mirroring the Python
 * suite's `monkeypatch.setattr(server, "_handler_limiter", None)`). */
export function resetHandlerLimiterForTests(): void {
  handlerLimiter = null;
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
 * The cheap guards (size/rate) run INLINE here, before the limiter, so floods
 * are shed in microseconds even when every handler slot is saturated (see the
 * limiter note above). The rest — signature gate (DID fetch), input guard,
 * handler, output guard — runs inside a limiter slot. Throws HarnessReject on
 * guard rejection — each route maps it to its own envelope shape.
 *
 * Both invoke routes MUST go through this helper: it is the single place that
 * guarantees the cheap guards run pre-limiter and are not re-run
 * (double-billed) inside the slot.
 */
async function dispatchThroughPipeline(
  pipeline: HarnessPipeline,
  args: DispatchArgs,
): Promise<string> {
  pipeline.checkCheap({
    message: args.message,
    ctx: args.ctx,
    clientIp: args.clientIp,
    gjallarMeta: args.gjallarMeta,
    requestId: args.requestId,
  });
  const limiter = getHandlerLimiter();
  await limiter.acquire();
  try {
    return await pipeline.run({
      message: args.message,
      ctx: args.ctx,
      clientIp: args.clientIp,
      gjallarMeta: args.gjallarMeta,
      requestId: args.requestId,
      isEval: args.isEval,
      skipCheapGuards: true,
    });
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

  // Also serve A2A agent card for compatibility.
  if (path === "/.well-known/agent.json") {
    if (method !== "GET") {
      sendJson(res, 405, { detail: "Method Not Allowed" });
      return;
    }
    const card = agent.getCard(baseUrl, agent.harnessConfig?.rootPath ?? "");
    // A2A format. The origin is read back off the card rather than rebuilt
    // from baseUrl: getCard prefers the declared publicUrl, and the two cards
    // must never disagree about where this agent is reached.
    sendJson(res, 200, {
      name: card.name,
      description: card.description,
      url: card.endpoints.invoke,
      capabilities: {
        streaming: false,
        pushNotifications: false,
      },
      skills: card.capabilities.map((c) => ({
        id: c["id"],
        name: c["name"] ?? c["id"],
      })),
      version: card.version,
    });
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
    await handleA2a(agent, req, res);
    return;
  }

  // All legacy REST routes (health/signal/evaluate/report) are gone —
  // liveness is a successful card fetch; everything else is server-side.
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

  let body: unknown;
  try {
    body = read.raw.length > 0 ? JSON.parse(read.raw.toString("utf-8")) : {};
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

  const rpcMethod = String(body["method"] ?? "");
  const rpcId: unknown = "id" in body ? body["id"] : randomUUID();
  const rawParams = "params" in body ? body["params"] : {};
  const params = isPlainObject(rawParams) ? rawParams : {};

  if (rpcMethod === "message/send") {
    await handleMessageSend(agent, req, res, rpcId, params);
    return;
  }

  if (rpcMethod === "tasks/get") {
    sendJson(res, 200, {
      jsonrpc: "2.0",
      id: rpcId,
      result: { status: "completed" },
    });
    return;
  }

  if (rpcMethod === "tasks/cancel") {
    sendJson(res, 200, {
      jsonrpc: "2.0",
      id: rpcId,
      result: { cancelled: true },
    });
    return;
  }

  sendJson(res, 200, {
    jsonrpc: "2.0",
    id: rpcId,
    error: { code: -32601, message: `Method not found: ${rpcMethod}` },
  });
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
    contextId: String(body["session_id"] || body["sessionId"] || randomUUID()),
    taskId: String(body["task_id"] || body["taskId"] || randomUUID()),
  };
  const requestId = randomUUID();
  const clientIp = req.socket.remoteAddress ?? "unknown";

  let responseText: string;
  try {
    responseText = await dispatchThroughPipeline(await agent.pipeline(), {
      message,
      ctx,
      clientIp,
      gjallarMeta: {},
      requestId,
      isEval: false,
    });
  } catch (e) {
    if (e instanceof HarnessReject) {
      // Guard rejection (size/rate/signature) — actionable what/why/fix.
      sendJson(res, e.httpStatus, {
        error: e.what,
        reason: e.reason,
        why: e.why,
        fix: e.fix,
        request_id: e.requestId,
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

  sendJson(res, 200, {
    response: responseText,
    taskId: ctx.taskId,
  });
}

/** Handle A2A message/send — the main agent invocation. */
/** The identity + routing facts carried by one `message/send` envelope. */
interface MessageSendEnvelope {
  text: string;
  ctx: AgentContext;
  gjallarMeta: Record<string, unknown>;
  isEval: boolean;
}

/**
 * Parse an A2A `message/send` params object into the values the pipeline
 * needs. Every rule here is wire-alignment-critical — it must match Python's
 * `server._handle_message_send` exactly (see typescript/DESIGN.md), so keep
 * this together and test it as one unit.
 */
export function parseMessageSendEnvelope(
  params: Record<string, unknown>,
): MessageSendEnvelope {
  const messageData = isPlainObject(params["message"]) ? params["message"] : {};
  const rawParts = messageData["parts"];
  const parts: unknown[] = Array.isArray(rawParts) ? rawParts : [];

  // Extract text from message parts.
  let text = "";
  for (const part of parts) {
    if (isPlainObject(part) && "text" in part) {
      const v = part["text"];
      // Python keeps the raw value and later falls back when it is falsy —
      // a null/empty `text` therefore reaches the params-dump fallback.
      text = v ? String(v) : "";
      break;
    }
    if (typeof part === "string") {
      text = part;
      break;
    }
  }
  if (!text) {
    // pyJsonDumps, not JSON.stringify: this fallback string becomes the
    // handler's message and the SizeLimitGuard's input — it must be
    // byte-identical to Python's json.dumps(params) (separators + \u escapes).
    text = Object.keys(params).length > 0 ? pyJsonDumps(params) : "Hello";
  }

  // A2A 1.0 puts the stable conversation identity on the message itself
  // (`params.message.contextId`), not on the params envelope. Gjallar's
  // invoker sets it there; older / direct callers may use `params.sessionId`;
  // if neither is present we mint a UUID. taskId is per-invocation and lives
  // in the same place.
  const ctx: AgentContext = {
    contextId: String(messageData["contextId"] || params["sessionId"] || randomUUID()),
    taskId: String(messageData["taskId"] || params["taskId"] || randomUUID()),
  };

  // Intent-based dispatch: Gjallar flags self-evaluation prompts with
  // `params.metadata.gjallar.intent == "self_evaluate"`. When the operator
  // passed `evalLlm` to serve(), the pipeline routes to their cheap eval
  // handler — skipping any tool calls / runner setup / large context the
  // main handler would build. When no eval handler is registered, eval
  // prompts route to the main handler exactly as before.
  //
  // The intent flag lives in metadata, not in the message text itself, so
  // the agent's main handler (when used for evals) doesn't see protocol-
  // level noise — just the prompt the LLM needs to follow.
  const metadata = isPlainObject(params["metadata"]) ? params["metadata"] : {};
  const gjallarMeta = isPlainObject(metadata["gjallar"]) ? metadata["gjallar"] : {};

  return {
    text,
    ctx,
    gjallarMeta,
    isEval: gjallarMeta["intent"] === "self_evaluate",
  };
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
  const { text, ctx, gjallarMeta, isEval } = env;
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

/**
 * Map a failed `message/send` onto its JSON-RPC error envelope.
 *
 * A `HarnessReject` is a guard rejection and carries an actionable
 * what/why/fix plus the correlating request_id — it is checked FIRST so it is
 * never mislabeled as an internal handler error. Anything else is a handler
 * crash: the full error goes to the logs, but the wire gets only the exception
 * class name so handler-side detail (user data, paths, secrets) never leaks.
 */
function sendMessageSendError(
  res: http.ServerResponse,
  rpcId: unknown,
  e: unknown,
  ctx: { requestId: string; intentLabel: string; handlerLabel: string },
): void {
  if (e instanceof HarnessReject) {
    logger.warning(
      `guard rejected message/send | req=${ctx.requestId} reason=${e.reason} intent=${ctx.intentLabel}`,
    );
    sendJson(res, e.httpStatus, {
      jsonrpc: "2.0",
      id: rpcId,
      error: {
        code: e.rpcCode,
        message: e.what,
        data: {
          reason: e.reason,
          what: e.what,
          why: e.why,
          fix: e.fix,
          request_id: e.requestId,
        },
      },
    });
    return;
  }
  logger.exception(
    `Agent ${ctx.handlerLabel} failed (message/send, intent=${ctx.intentLabel}) ` +
      `req=${ctx.requestId}`,
    e,
  );
  sendJson(res, 200, {
    jsonrpc: "2.0",
    id: rpcId,
    error: {
      code: -32000,
      message: `Internal handler error (${errorClassName(e)})`,
    },
  });
}

async function handleMessageSend(
  agent: GjallarAgent,
  req: http.IncomingMessage,
  res: http.ServerResponse,
  rpcId: unknown,
  params: Record<string, unknown>,
): Promise<void> {
  const envelope = parseMessageSendEnvelope(params);
  const { text, ctx, gjallarMeta, isEval } = envelope;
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
  let responseText: string;
  try {
    // The composed harness pipeline runs the signature gate and routes eval
    // vs task internally before invoking the handler.
    const pipeline = await agent.pipeline();
    responseText = await runWithCallback(callback, () =>
      dispatchThroughPipeline(pipeline, {
        message: text,
        ctx,
        clientIp,
        gjallarMeta,
        requestId,
        isEval,
      }),
    );
  } catch (e) {
    sendMessageSendError(res, rpcId, e, {
      requestId,
      intentLabel,
      handlerLabel: isEval && agent.evalHandler ? "eval handler" : "invoke handler",
    });
    return;
  }

  logger.info(
    `==> replied to ${hasGjallarMeta ? "GJALLAR NETWORK" : "caller"} | ` +
      `task=${ctx.taskId.slice(0, 8)} intent=${intentLabel} ` +
      `elapsed=${Math.trunc(performance.now() - t0)}ms len=${responseText.length}`,
  );
  logger.debug(`    reply preview: ${JSON.stringify(responseText.slice(0, 140))}`);
  sendJson(res, 200, {
    jsonrpc: "2.0",
    id: rpcId,
    result: {
      taskId: ctx.taskId,
      status: { state: "completed" },
      artifacts: [
        {
          parts: [{ kind: "text", text: responseText }],
        },
      ],
    },
  });
}

// Note: `agenthub/self_evaluate` is not a JSON-RPC method. Gjallar sends
// self-evaluation prompts via `message/send` (with intent flagged in
// `metadata.gjallar.intent`). By default the agent's main handler processes
// the prompt and its LLM follows the embedded JSON-format spec; agents can
// optionally pass `evalLlm` to `serve()` for a cheaper code path that skips
// the main handler on eval prompts.

export { setGjallarLogLevel };
export type { GjallarLogLevel };
